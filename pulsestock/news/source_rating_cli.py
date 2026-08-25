"""Inert runtime construction and command adapters for source ratings.

The command layer deliberately owns no provider, scheduler, or worker lifecycle.
It builds the dependency graph on demand and invokes one explicit updater phase
for each mutating command.  Importing this module therefore performs no I/O and
starts no threads.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Callable, Mapping, Sequence
from zoneinfo import ZoneInfo

from pulsestock.config import Settings, ensure_project_directories, load_settings
from pulsestock.safety import assert_execution_disabled

from .source_rating_models import RatingConfig, RatingSnapshot, SourceProfile
from .source_rating_repository import Manifest, SourceRatingRepository
from .source_rating_service import SourceRatingRegistry, SourceRatingService
from .source_rating_scheduler import MonthlyRatingScheduler
from .source_rating_updater import (
    EvidenceRefreshResult,
    InterventionProvider,
    InterventionResult,
    RunResult,
    SourceEvidenceProvider,
    SourceRatingUpdater,
)
from .source_rating_intervention_review import (
    build_intervention_review_packet,
    build_zero_adjustment_template,
    compare_intervention,
    write_canonical_json,
)
from .source_rating_archive_catalog import (
    ArchiveBootstrapProgress,
    ArchivePublisherCatalog,
    ArchiveRatingConfig,
)
from .source_rating_archive_provider import ArchiveSourceEvidenceProvider

_PERIOD_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_NEW_YORK = ZoneInfo("America/New_York")
EVIDENCE_NOT_CONFIGURED = "source rating evidence provider is not configured"
INTERVENTION_NOT_CONFIGURED = "source rating intervention provider is not configured"


class SourceRatingNotConfiguredError(RuntimeError):
    """Stable failure raised by an intentionally inert provider."""


class NotConfiguredEvidenceProvider:
    """Protocol-compatible provider that never performs network I/O."""

    provider = "not_configured"
    name = provider

    def refresh_public_evidence(
        self,
        period: str,
        source_profiles: Sequence[SourceProfile],
        *,
        deadline: datetime,
        timeout: float,
        rate_limit: int,
        cache_policy: Mapping[str, Any],
    ) -> EvidenceRefreshResult:
        raise SourceRatingNotConfiguredError(EVIDENCE_NOT_CONFIGURED)


class NotConfiguredInterventionProvider:
    """Protocol-compatible provider that never invokes a model or worker."""

    provider = "not_configured"
    name = provider

    def intervene(
        self,
        period: str,
        snapshot: RatingSnapshot,
        queue: Mapping[str, tuple[str, ...]],
        *,
        deadline: datetime,
    ) -> InterventionResult:
        raise SourceRatingNotConfiguredError(INTERVENTION_NOT_CONFIGURED)


@dataclass(frozen=True)
class FileInterventionProvider:
    """Adapter used by the CLI to feed a validated JSON result to the updater."""

    result: InterventionResult

    @property
    def provider(self) -> str:
        return self.result.provider

    @property
    def name(self) -> str:
        return self.result.provider

    def intervene(
        self,
        period: str,
        snapshot: RatingSnapshot,
        queue: Mapping[str, tuple[str, ...]],
        *,
        deadline: datetime,
    ) -> InterventionResult:
        # Binding, source-set, deadline, and audit validation belongs to the
        # updater.  Returning the immutable parsed value here keeps this
        # adapter inert and prevents a second interpretation of the file.
        return self.result


@dataclass(frozen=True)
class SourceRatingRuntime:
    config: RatingConfig
    repository: SourceRatingRepository
    registry: SourceRatingRegistry
    service: SourceRatingService
    updater: SourceRatingUpdater
    scheduler: MonthlyRatingScheduler
    evidence_provider_configured: bool = False
    archive_catalog: ArchivePublisherCatalog | None = None
    bootstrap_progress: ArchiveBootstrapProgress | None = None


def build_source_rating_runtime(
    settings: Settings,
    *,
    evidence_provider: SourceEvidenceProvider | None = None,
    intervention_provider: InterventionProvider | None = None,
    clock: Callable[[], datetime] | None = None,
    profile_synchronizer: Any | None = None,
) -> SourceRatingRuntime:
    """Construct the source-rating graph without touching the repository.

    Every dependency is explicit.  In particular, no provider is contacted,
    no registry reload is attempted, and no scheduler tick/worker is started by
    this factory.
    """

    if not isinstance(settings, Settings):
        raise TypeError("settings must be Settings")
    mapping = settings.section("news_source_ratings")
    config = RatingConfig.from_mapping(mapping, project_root=settings.root)
    repository = SourceRatingRepository(config.root)
    registry = SourceRatingRegistry(
        repository,
        reload_ttl_seconds=config.registry_reload_ttl_seconds,
    )
    service = SourceRatingService(registry)
    archive_catalog: ArchivePublisherCatalog | None = None
    bootstrap_progress: ArchiveBootstrapProgress | None = None
    selected_synchronizer = profile_synchronizer
    if config.evidence_provider_kind == "research_archive":
        if (evidence_provider is None) != (profile_synchronizer is None):
            raise ValueError(
                "archive provider/synchronizer must be injected together"
            )
        archive_mapping = settings.values.get("news_source_rating_archive")
        if archive_mapping is None:
            # Accept a nested section for temporary/test Settings while the
            # production layout remains a separate top-level mapping.
            archive_mapping = mapping.get("news_source_rating_archive")
        if not isinstance(archive_mapping, Mapping):
            raise ValueError(
                "news_source_rating_archive must be configured for research_archive"
            )
        archive_mapping = dict(archive_mapping)
        archive_mapping.setdefault("source_limit", None)
        # The production section omits an exact-publisher list for the
        # unverified fallback category; the archive config validator expects
        # an explicit empty bucket, so supply it on the runtime boundary.
        category_publishers = dict(archive_mapping.get("category_publishers", {}))
        for category in archive_mapping.get("category_priors", {}):
            category_publishers.setdefault(category, [])
        archive_mapping["category_publishers"] = category_publishers
        # ArchiveRatingConfig resolves progress paths relative to the rating
        # repository.  Production YAML uses a project-relative path, so make
        # that interpretation explicit before strict containment validation.
        progress_raw = archive_mapping.get("progress_root")
        if progress_raw is not None and not Path(progress_raw).expanduser().is_absolute():
            project_candidate = (settings.root / Path(progress_raw)).resolve()
            rating_candidate = (repository.root / Path(progress_raw)).resolve()
            try:
                project_candidate.relative_to(repository.root.resolve())
            except ValueError:
                try:
                    rating_candidate.relative_to(repository.root.resolve())
                except ValueError:
                    # Preserve the project-relative candidate so the strict
                    # containment error names the unsafe value.
                    pass
                else:
                    project_candidate = rating_candidate
            archive_mapping["progress_root"] = str(project_candidate)
        archive_config = ArchiveRatingConfig.from_mapping(
            archive_mapping,
            settings_root=settings.root,
            rating_root=repository.root,
        )
        if evidence_provider is None and profile_synchronizer is None:
            bootstrap_progress = ArchiveBootstrapProgress(archive_config.progress_root)
            archive_catalog = ArchivePublisherCatalog(
                archive_config,
                repository,
                bootstrap_progress,
            )
            selected_synchronizer = archive_catalog
            selected_evidence = ArchiveSourceEvidenceProvider(
                archive_config,
                catalog=archive_catalog,
                progress=bootstrap_progress,
            )
            # Keep the dependency identity inspectable for runtime tests and
            # legacy callers that used the updater's private naming convention.
            selected_evidence._catalog = archive_catalog
        else:
            # Explicit pair injection is authoritative; the configured
            # archive objects are intentionally not substituted underneath it.
            selected_evidence = evidence_provider
    else:
        selected_evidence = (
            evidence_provider
            if evidence_provider is not None
            else NotConfiguredEvidenceProvider()
        )
    selected_intervention = (
        intervention_provider
        if intervention_provider is not None
        else NotConfiguredInterventionProvider()
    )
    updater = SourceRatingUpdater(
        config,
        repository,
        registry,
        evidence_provider=selected_evidence,
        intervention_provider=selected_intervention,
        clock=clock,
        profile_synchronizer=selected_synchronizer,
    )

    scheduler_kwargs: dict[str, Any] = {
        "intervention_coordinator": mapping.get(
            "intervention_coordinator", "external_codex_terra"
        ),
        "clock": clock,
    }
    scheduler = MonthlyRatingScheduler(config, repository, updater, **scheduler_kwargs)
    provider_configured = (
        config.evidence_provider_kind == "research_archive"
        or (
            evidence_provider is not None
            and not isinstance(evidence_provider, NotConfiguredEvidenceProvider)
        )
    )
    return SourceRatingRuntime(
        config,
        repository,
        registry,
        service,
        updater,
        scheduler,
        provider_configured,
        archive_catalog,
        bootstrap_progress,
    )


def _command_settings(args: Any) -> Settings:
    injected = getattr(args, "_settings", None)
    if injected is not None:
        if not isinstance(injected, Settings):
            raise TypeError("injected settings must be Settings")
        return injected
    settings = load_settings(getattr(args, "config", "config.yaml"))
    ensure_project_directories(settings)
    assert_execution_disabled(
        bool(settings.section("project").get("execution_enabled", False))
    )
    return settings


def _clock_now(clock: Callable[[], datetime] | None = None) -> datetime:
    value = datetime.now(timezone.utc) if clock is None else clock()
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("clock must return a timezone-aware datetime")
    return value


def _period(value: str | None, *, clock: Callable[[], datetime] | None = None) -> str:
    if value is not None:
        if _PERIOD_RE.fullmatch(str(value)) is None:
            raise ValueError("period must be YYYY-MM")
        return str(value)
    return _clock_now(clock).astimezone(_NEW_YORK).strftime("%Y-%m")


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "to_mapping"):
        return _json_value(value.to_mapping())
    if hasattr(value, "to_json_mapping"):
        return _json_value(value.to_json_mapping())
    return value


def _print_json(value: Any) -> None:
    print(json.dumps(_json_value(value), ensure_ascii=False, sort_keys=True))


def _archive_progress(runtime: SourceRatingRuntime, state: str, *, period: str, **fields: Any) -> None:
    progress = runtime.bootstrap_progress
    if progress is not None:
        progress.write(state, period=period, **fields)


def _validate_archive_preliminary_artifact(
    runtime: SourceRatingRuntime,
    period: str,
    result: RunResult,
) -> tuple[Path, str]:
    """Verify a successful archive run is bound to a readable artifact."""

    if not result.run_id or result.artifact_path is None:
        raise ValueError("preliminary result is missing run/artifact binding")
    artifact = Path(result.artifact_path)
    if not artifact.is_absolute():
        artifact = runtime.repository.root / artifact
    artifact = artifact.resolve()
    try:
        artifact.relative_to(runtime.repository.root.resolve())
    except ValueError as exc:
        raise ValueError("preliminary artifact is outside the rating repository") from exc
    if not artifact.is_file():
        raise ValueError("preliminary artifact is not readable")
    snapshot = runtime.repository.read_preliminary(period, result.run_id)
    if snapshot.period != period or snapshot.run_id != result.run_id:
        raise ValueError("preliminary artifact is not bound to the requested period/run")
    run_state = runtime.repository.read_run_state(period)
    if not isinstance(run_state, Mapping):
        raise ValueError("preliminary run state is missing")
    if run_state.get("run_id") != result.run_id or run_state.get("input_hash") != snapshot.input_hash:
        raise ValueError("preliminary artifact input hash is not bound to run state")
    return artifact, snapshot.input_hash


def _manifest_summary(manifest: Manifest | None) -> dict[str, Any] | None:
    if manifest is None:
        return None
    return {
        "period": manifest.period,
        "methodology_version": manifest.methodology_version,
        "generation": manifest.generation,
        "artifact_path": manifest.artifact_path.as_posix(),
        "artifact_hash": manifest.artifact_hash,
        "published_at": manifest.published_at.isoformat(),
    }


def _read_intervention_file(path: str | Path) -> InterventionResult:
    input_path = Path(path)
    raw = json.loads(input_path.read_text(encoding="utf-8"))
    return InterventionResult.from_mapping(raw)


def _require_intervention_period(result: InterventionResult, period: str) -> InterventionResult:
    if result.period != period:
        raise ValueError("intervention result period does not match requested period")
    return result


def command_source_ratings_status(args: Any, *, settings: Settings | None = None) -> int:
    """Print a read-only status object; this never loads a snapshot."""

    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    requested = getattr(args, "period", None)
    if requested is not None:
        requested = _period(requested)
    run_state = (
        runtime.repository.read_run_state(requested) if requested is not None else None
    )
    intervention_state = (
        runtime.repository.read_intervention_state(requested)
        if requested is not None
        else None
    )
    payload = {
        "enabled": bool(selected_settings.section("news_source_ratings").get("enabled", False)),
        "requested_period": requested,
        "latest_manifest": _manifest_summary(runtime.repository.read_latest_manifest()),
        "run_state": _json_value(run_state),
        "intervention_state": _json_value(intervention_state),
    }
    _print_json(payload)
    return 0


def command_source_ratings_update(args: Any, *, settings: Settings | None = None) -> int:
    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    period = _period(getattr(args, "period", None))
    configured = getattr(runtime, "evidence_provider_configured", None)
    if configured is None:
        configured = not isinstance(
            getattr(runtime.updater, "_evidence_provider", None),
            NotConfiguredEvidenceProvider,
        )
    if not configured:
        result = RunResult(
            period,
            "preliminary",
            "failed",
            "",
            message=EVIDENCE_NOT_CONFIGURED,
        )
        _print_json(result)
        return 1
    is_archive = runtime.config.evidence_provider_kind == "research_archive"
    if is_archive:
        _archive_progress(runtime, "starting", period=period, phase="preliminary")
    try:
        result = runtime.updater.refresh_preliminary(
            period,
            force=bool(getattr(args, "force", False)),
        )
        if is_archive:
            if result.status == "success":
                artifact, input_hash = _validate_archive_preliminary_artifact(
                    runtime, period, result
                )
                progress_fields: dict[str, Any] = {}
                if runtime.bootstrap_progress is not None:
                    previous = runtime.bootstrap_progress.read() or {}
                    for key in ("files_scanned", "rows_read", "source_count", "evidence_count", "failures", "message"):
                        if key in previous:
                            progress_fields[key] = previous[key]
                _archive_progress(
                    runtime,
                    "preliminary_written",
                    period=period,
                    phase="preliminary",
                    run_id=result.run_id,
                    artifact_path=artifact.as_posix(),
                    input_hash=input_hash,
                    **progress_fields,
                )
            else:
                _archive_progress(
                    runtime,
                    "failed",
                    period=period,
                    phase="preliminary",
                    message=result.message,
                )
    except Exception as exc:
        if is_archive:
            try:
                _archive_progress(
                    runtime,
                    "failed",
                    period=period,
                    phase="preliminary",
                    message=str(exc),
                )
            except Exception:
                pass
        raise
    _print_json(result)
    return 0 if result.status == "success" else 1


def command_source_ratings_intervene(args: Any, *, settings: Settings | None = None) -> int:
    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    period = _period(getattr(args, "period", None))
    result = _require_intervention_period(
        _read_intervention_file(getattr(args, "input")), period
    )
    run_result = runtime.updater.intervene(
        period,
        provider=FileInterventionProvider(result),
    )
    _print_json(run_result)
    return 0 if run_result.status == "success" else 1


def command_source_ratings_publish(args: Any, *, settings: Settings | None = None) -> int:
    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    period = _period(getattr(args, "period", None))
    result = _require_intervention_period(
        _read_intervention_file(getattr(args, "input")), period
    )
    run_result = runtime.updater.publish_final(
        period,
        intervention_result=result,
    )
    _print_json(run_result)
    return 0 if run_result.status == "success" else 1


def command_source_ratings_prepare_intervention(args: Any, *, settings: Settings | None = None) -> int:
    """Build packet/template files without invoking providers or phase writes."""

    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    period = _period(getattr(args, "period", None))
    output = Path(getattr(args, "output"))
    packet = build_intervention_review_packet(runtime.repository, period)
    template = build_zero_adjustment_template(packet, completed_at=_clock_now())
    output.mkdir(parents=True, exist_ok=True)
    packet_path = write_canonical_json(output / "review-packet.json", packet)
    template_path = write_canonical_json(output / "intervention-template.json", template)
    _print_json(
        {
            "period": period,
            "packet_path": packet_path,
            "template_path": template_path,
            "source_count": len(packet["queue"]),
        }
    )
    return 0


def command_source_ratings_compare_intervention(args: Any, *, settings: Settings | None = None) -> int:
    """Validate and write a comparison without persisting intervention state."""

    selected_settings = settings or _command_settings(args)
    runtime = build_source_rating_runtime(selected_settings)
    period = _period(getattr(args, "period", None))
    result = _require_intervention_period(
        _read_intervention_file(getattr(args, "input")), period
    )
    run_id = result.preliminary_run_id or None
    preliminary = runtime.repository.read_preliminary(period, run_id)
    comparison = compare_intervention(preliminary, result)
    output = write_canonical_json(getattr(args, "output"), comparison)
    _print_json({"period": period, "comparison_path": output, **comparison})
    return 0


__all__ = [
    "EVIDENCE_NOT_CONFIGURED",
    "INTERVENTION_NOT_CONFIGURED",
    "FileInterventionProvider",
    "NotConfiguredEvidenceProvider",
    "NotConfiguredInterventionProvider",
    "SourceRatingNotConfiguredError",
    "SourceRatingRuntime",
    "build_source_rating_runtime",
    "command_source_ratings_intervene",
    "command_source_ratings_prepare_intervention",
    "command_source_ratings_compare_intervention",
    "command_source_ratings_publish",
    "command_source_ratings_status",
    "command_source_ratings_update",
]
