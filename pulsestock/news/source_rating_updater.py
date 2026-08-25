"""Provider-backed orchestration for preliminary, intervention, and final ratings.

The updater intentionally contains no provider implementation.  Providers are
injected fakes (or an application-owned adapter) and all persistence is routed
through :class:`SourceRatingRepository` so phases remain atomic and auditable.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Any, Callable, Literal, Mapping, Protocol, Sequence, runtime_checkable
from zoneinfo import ZoneInfo

from .source_rating_models import (
    EvidenceRecord,
    InterventionAdjustment,
    RatingConfig,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
    quantize_score,
)
from .source_rating_repository import RepositoryError, SourceRatingRepository
from .source_rating_scoring import build_intervention_reasons, compute_source_rating, tier_for_reliability
from .source_rating_service import SourceRatingRegistry


_PERIOD_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_NY = ZoneInfo("America/New_York")
_MAX_FAILURES = 20
_MAX_FAILURE_TEXT = 500
_VALID_PHASES = {"preliminary", "intervention", "publish"}
_VALID_SOURCE_STATES = {"active", "frozen", "isolated"}


def _aware(value: datetime, name: str = "now") -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _canonical(value: Any) -> Any:
    """Convert nested model values to deterministic JSON-compatible values."""

    if isinstance(value, Mapping):
        return {str(key): _canonical(value[key]) for key in sorted(value, key=lambda item: str(item))}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_canonical(item) for item in sorted(value, key=lambda item: str(item))]
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _freeze_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if value is None:
        return MappingProxyType({})
    frozen: dict[str, Any] = {}
    for key, item in sorted(value.items(), key=lambda pair: str(pair[0])):
        if not isinstance(key, str):
            raise TypeError("failures mapping keys must be strings")
        frozen[key] = _freeze_value(item)
    return MappingProxyType(frozen)


def _freeze_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _freeze_mapping(value)
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(item) for item in value)
    if isinstance(value, (set, frozenset)):
        # Sets are not part of the JSON domain and their cross-type ordering
        # is not stable enough to persist as deterministic audit data.
        raise TypeError("failures must contain JSON-compatible values; sets are unsupported")
    if isinstance(value, float) and not math.isfinite(value):
        raise TypeError("failures must contain JSON-compatible values")
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise TypeError("failures must contain JSON-compatible values")


def _strict_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} must be a non-empty string")
    return value


def _text_type(value: Any, name: str) -> str:
    """Validate a raw text field without changing its value.

    Dataclass construction remains usable for provider objects that are later
    rejected by phase validation (for example, an empty audit reason).  The
    persisted ``from_mapping`` path below applies the stricter non-empty rule.
    """

    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    return value


def _strict_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a bool")
    return value


def _required(mapping: Mapping[str, Any], fields: Sequence[str], name: str) -> None:
    missing = [field for field in fields if field not in mapping]
    if missing:
        raise ValueError(f"{name} missing fields: {', '.join(missing)}")


def _iso(value: datetime) -> str:
    return _aware(value).isoformat()


def _parse_datetime(value: Any, name: str) -> datetime:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{name} must be a timezone-aware datetime") from exc
    return _aware(value, name)


def _decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


@dataclass(frozen=True)
class EvidenceRefreshResult:
    records: tuple[EvidenceRecord, ...]
    failures: tuple[Mapping[str, Any], ...] = ()
    cached_count: int = 0

    def __post_init__(self) -> None:
        records = tuple(self.records)
        if any(not isinstance(item, EvidenceRecord) for item in records):
            raise TypeError("records must contain EvidenceRecord values")
        if not isinstance(self.failures, (tuple, list)):
            raise TypeError("failures must be a sequence of mappings")
        frozen_failures: list[Mapping[str, Any]] = []
        for item in self.failures:
            if not isinstance(item, Mapping):
                raise TypeError("failures must contain mappings")
            frozen_failures.append(_freeze_mapping(item))
        failures = tuple(frozen_failures)
        if isinstance(self.cached_count, bool) or int(self.cached_count) < 0:
            raise ValueError("cached_count must be non-negative")
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "failures", failures)
        object.__setattr__(self, "cached_count", int(self.cached_count))

    def to_mapping(self) -> dict[str, Any]:
        return _canonical(
            {
                "cached_count": self.cached_count,
                "failures": self.failures,
                "records": [item.to_mapping() for item in sorted(self.records, key=lambda record: (record.evidence_id, record.source_id))],
            }
        )

    to_json_mapping = to_mapping
    to_dict = to_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "EvidenceRefreshResult":
        if not isinstance(mapping, Mapping):
            raise TypeError("EvidenceRefreshResult mapping must be a mapping")
        _required(mapping, ("records", "failures", "cached_count"), "EvidenceRefreshResult")
        if not isinstance(mapping["records"], (list, tuple)) or not isinstance(mapping["failures"], (list, tuple)):
            raise TypeError("EvidenceRefreshResult records/failures must be sequences")
        records = tuple(
            item if isinstance(item, EvidenceRecord) else EvidenceRecord.from_mapping(item)
            for item in mapping["records"]
        )
        failures = tuple(mapping["failures"])
        return cls(records=records, failures=failures, cached_count=mapping["cached_count"])


@dataclass(frozen=True)
class ProfileSyncResult:
    """Immutable result returned by a profile synchronization hook."""

    complete: bool
    profile_count: int
    failures: Sequence[Mapping[str, Any]] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "complete", _strict_bool(self.complete, "complete"))
        if isinstance(self.profile_count, bool) or not isinstance(self.profile_count, int):
            raise TypeError("profile_count must be a non-negative int")
        if self.profile_count < 0:
            raise ValueError("profile_count must be non-negative")
        if isinstance(self.failures, (str, bytes)) or not isinstance(self.failures, (tuple, list)):
            raise TypeError("failures must be a sequence of mappings")
        frozen_failures: list[Mapping[str, Any]] = []
        for item in self.failures:
            if not isinstance(item, Mapping):
                raise TypeError("failures must contain mappings")
            frozen_failures.append(_freeze_mapping(item))
        object.__setattr__(self, "profile_count", self.profile_count)
        object.__setattr__(self, "failures", tuple(frozen_failures))
        if not isinstance(self.metadata, Mapping):
            raise TypeError("metadata must be a mapping")
        object.__setattr__(self, "metadata", _freeze_mapping(self.metadata))

    def to_mapping(self) -> dict[str, Any]:
        return _canonical(
            {
                "complete": self.complete,
                "failures": self.failures,
                "metadata": self.metadata,
                "profile_count": self.profile_count,
            }
        )

    to_json_mapping = to_mapping
    to_dict = to_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "ProfileSyncResult":
        if not isinstance(mapping, Mapping):
            raise TypeError("ProfileSyncResult mapping must be a mapping")
        _required(mapping, ("complete", "profile_count", "failures", "metadata"), "ProfileSyncResult")
        return cls(
            complete=mapping["complete"],
            profile_count=mapping["profile_count"],
            failures=mapping["failures"],
            metadata=mapping["metadata"],
        )


@dataclass(frozen=True)
class SourceInterventionDecision:
    source_id: str
    reliability_adjustment: Decimal
    influence_adjustment: Decimal
    reason: str
    evidence_references: tuple[str, ...]
    decided_at: datetime
    executor: str
    provider: str
    method_version: str
    override_limit: bool = False
    source_state: Literal["active", "frozen", "isolated"] = "active"

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_id", _strict_text(self.source_id, "source_id"))
        object.__setattr__(self, "reliability_adjustment", _decimal(self.reliability_adjustment, "reliability_adjustment"))
        object.__setattr__(self, "influence_adjustment", _decimal(self.influence_adjustment, "influence_adjustment"))
        object.__setattr__(self, "reason", _text_type(self.reason, "reason"))
        if isinstance(self.evidence_references, (str, bytes)):
            raise TypeError("evidence_references must be a sequence of strings")
        references = tuple(_text_type(item, "evidence_reference") for item in self.evidence_references)
        object.__setattr__(self, "evidence_references", references)
        object.__setattr__(self, "decided_at", _aware(self.decided_at, "decided_at"))
        object.__setattr__(self, "executor", _text_type(self.executor, "executor"))
        object.__setattr__(self, "provider", _text_type(self.provider, "provider"))
        object.__setattr__(self, "method_version", _text_type(self.method_version, "method_version"))
        object.__setattr__(self, "override_limit", _strict_bool(self.override_limit, "override_limit"))
        if not isinstance(self.source_state, str) or self.source_state not in _VALID_SOURCE_STATES:
            raise ValueError("source_state must be active, frozen, or isolated")
        object.__setattr__(self, "source_state", self.source_state)

    def to_mapping(self) -> dict[str, Any]:
        return _canonical(
            {
                "decided_at": self.decided_at,
                "evidence_references": self.evidence_references,
                "executor": self.executor,
                "influence_adjustment": f"{quantize_score(self.influence_adjustment):.2f}",
                "method_version": self.method_version,
                "override_limit": self.override_limit,
                "provider": self.provider,
                "reason": self.reason,
                "reliability_adjustment": f"{quantize_score(self.reliability_adjustment):.2f}",
                "source_id": self.source_id,
                "source_state": self.source_state,
            }
        )

    to_json_mapping = to_mapping
    to_dict = to_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "SourceInterventionDecision":
        if not isinstance(mapping, Mapping):
            raise TypeError("SourceInterventionDecision mapping must be a mapping")
        _required(
            mapping,
            (
                "source_id", "reliability_adjustment", "influence_adjustment", "reason",
                "evidence_references", "decided_at", "executor", "provider", "method_version",
                "override_limit", "source_state",
            ),
            "SourceInterventionDecision",
        )
        references = mapping["evidence_references"]
        if isinstance(references, (str, bytes)) or not isinstance(references, (list, tuple)) or not references:
            raise ValueError("evidence_references must be a non-empty sequence")
        strict_references = tuple(_strict_text(item, "evidence_reference") for item in references)
        return cls(
            source_id=mapping["source_id"],
            reliability_adjustment=mapping["reliability_adjustment"],
            influence_adjustment=mapping["influence_adjustment"],
            reason=_strict_text(mapping["reason"], "reason"),
            evidence_references=strict_references,
            decided_at=_parse_datetime(mapping["decided_at"], "decided_at"),
            executor=_strict_text(mapping["executor"], "executor"),
            provider=_strict_text(mapping["provider"], "provider"),
            method_version=_strict_text(mapping["method_version"], "method_version"),
            override_limit=mapping["override_limit"],
            source_state=mapping["source_state"],
        )


@dataclass(frozen=True)
class InterventionResult:
    period: str
    decisions: Mapping[str, SourceInterventionDecision]
    completed_at: datetime
    provider: str
    complete: bool
    # Binding fields were appended after the original five positional fields
    # for public-constructor compatibility.  Direct legacy construction is
    # representable, but phase validation below rejects the empty binding.
    preliminary_run_id: str = ""
    preliminary_input_hash: str = ""
    methodology_version: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "period", _strict_text(self.period, "period"))
        decisions: dict[str, SourceInterventionDecision] = {}
        if not isinstance(self.decisions, Mapping):
            raise TypeError("decisions must be a mapping")
        for key, decision in self.decisions.items():
            if not isinstance(key, str) or not key.strip():
                raise TypeError("decision keys must be non-empty strings")
            if not isinstance(decision, SourceInterventionDecision):
                raise TypeError("decisions must contain SourceInterventionDecision values")
            if decision.source_id != key:
                raise ValueError("decision source_id must match mapping key")
            decisions[key] = decision
        object.__setattr__(self, "decisions", MappingProxyType(dict(sorted(decisions.items()))))
        object.__setattr__(self, "completed_at", _aware(self.completed_at, "completed_at"))
        object.__setattr__(self, "provider", _strict_text(self.provider, "provider"))
        object.__setattr__(self, "complete", _strict_bool(self.complete, "complete"))
        object.__setattr__(self, "preliminary_run_id", _text_type(self.preliminary_run_id, "preliminary_run_id"))
        object.__setattr__(self, "preliminary_input_hash", _text_type(self.preliminary_input_hash, "preliminary_input_hash"))
        object.__setattr__(self, "methodology_version", _text_type(self.methodology_version, "methodology_version"))

    def to_mapping(self) -> dict[str, Any]:
        return _canonical(
            {
                "complete": self.complete,
                "completed_at": self.completed_at,
                "decisions": {key: self.decisions[key].to_mapping() for key in sorted(self.decisions)},
                "period": self.period,
                "preliminary_input_hash": self.preliminary_input_hash,
                "preliminary_run_id": self.preliminary_run_id,
                "provider": self.provider,
                "methodology_version": self.methodology_version,
            }
        )

    to_json_mapping = to_mapping
    to_dict = to_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "InterventionResult":
        if not isinstance(mapping, Mapping):
            raise TypeError("InterventionResult mapping must be a mapping")
        _required(
            mapping,
            ("period", "decisions", "completed_at", "provider", "complete", "preliminary_run_id", "preliminary_input_hash", "methodology_version"),
            "InterventionResult",
        )
        raw_decisions = mapping["decisions"]
        if not isinstance(raw_decisions, Mapping):
            raise TypeError("decisions must be a mapping")
        preliminary_run_id = _strict_text(mapping["preliminary_run_id"], "preliminary_run_id")
        preliminary_input_hash = _strict_text(mapping["preliminary_input_hash"], "preliminary_input_hash")
        methodology_version = _strict_text(mapping["methodology_version"], "methodology_version")
        return cls(
            period=mapping["period"],
            decisions={key: value if isinstance(value, SourceInterventionDecision) else SourceInterventionDecision.from_mapping(value) for key, value in raw_decisions.items()},
            completed_at=_parse_datetime(mapping["completed_at"], "completed_at"),
            provider=mapping["provider"],
            complete=mapping["complete"],
            preliminary_run_id=preliminary_run_id,
            preliminary_input_hash=preliminary_input_hash,
            methodology_version=methodology_version,
        )


@dataclass(frozen=True)
class RunResult:
    period: str
    phase: Literal["preliminary", "intervention", "publish"]
    status: Literal["success", "failed", "in_progress", "not_due"]
    run_id: str
    artifact_path: Path | None = None
    message: str = ""
    idempotent: bool = False

    def __post_init__(self) -> None:
        if self.phase not in _VALID_PHASES:
            raise ValueError("invalid run phase")
        if self.status not in {"success", "failed", "in_progress", "not_due"}:
            raise ValueError("invalid run status")
        object.__setattr__(self, "period", str(self.period))
        object.__setattr__(self, "run_id", str(self.run_id))
        object.__setattr__(self, "artifact_path", None if self.artifact_path is None else Path(self.artifact_path))
        object.__setattr__(self, "message", str(self.message))
        object.__setattr__(self, "idempotent", bool(self.idempotent))

    def to_mapping(self) -> dict[str, Any]:
        return _canonical(
            {
                "artifact_path": self.artifact_path,
                "idempotent": self.idempotent,
                "message": self.message,
                "period": self.period,
                "phase": self.phase,
                "run_id": self.run_id,
                "status": self.status,
            }
        )

    to_json_mapping = to_mapping
    to_dict = to_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "RunResult":
        if not isinstance(mapping, Mapping):
            raise TypeError("RunResult mapping must be a mapping")
        return cls(
            period=mapping.get("period", ""),
            phase=mapping.get("phase", "preliminary"),
            status=mapping.get("status", "failed"),
            run_id=mapping.get("run_id", ""),
            artifact_path=mapping.get("artifact_path"),
            message=mapping.get("message", ""),
            idempotent=mapping.get("idempotent", False),
        )


@runtime_checkable
class SourceEvidenceProvider(Protocol):
    def refresh_public_evidence(
        self,
        period: str,
        source_profiles: Sequence[SourceProfile],
        *,
        deadline: datetime,
        timeout: float,
        rate_limit: int,
        cache_policy: Mapping[str, Any],
    ) -> EvidenceRefreshResult: ...


@runtime_checkable
class SourceProfileSynchronizer(Protocol):
    def sync_profiles(self, period: str, *, deadline: datetime) -> ProfileSyncResult: ...


@runtime_checkable
class InterventionProvider(Protocol):
    def intervene(
        self,
        period: str,
        snapshot: RatingSnapshot,
        queue: Mapping[str, tuple[str, ...]],
        *,
        deadline: datetime,
    ) -> InterventionResult: ...


class SourceRatingUpdater:
    """Coordinate provider refresh, intervention, and immutable publication."""

    def __init__(
        self,
        config: RatingConfig,
        repository: SourceRatingRepository,
        registry: SourceRatingRegistry,
        evidence_provider: SourceEvidenceProvider | None = None,
        intervention_provider: InterventionProvider | None = None,
        clock: Callable[[], datetime] | None = None,
        aware_clock: Callable[[], datetime] | None = None,
        owner: str = "source-rating-updater",
        source_evidence_provider: SourceEvidenceProvider | None = None,
        profile_synchronizer: SourceProfileSynchronizer | None = None,
    ) -> None:
        if evidence_provider is None:
            evidence_provider = source_evidence_provider
        elif source_evidence_provider is not None:
            raise TypeError("provide only one evidence provider")
        if not isinstance(config, RatingConfig):
            raise TypeError("config must be RatingConfig")
        # The production dependency is SourceRatingRepository.  A narrow
        # repository fake is intentionally accepted for deterministic tests,
        # provided it exposes the injected phase methods.
        required_repository_methods = (
            "load_profiles",
            "load_evidence",
            "append_evidence",
            "acquire_period_lease",
            "write_preliminary",
            "read_preliminary",
            "write_run_state",
            "read_run_state",
            "write_intervention_state",
            "read_intervention_state",
            "publish_final",
            "read_latest_manifest",
            "read_snapshot",
        )
        if not all(hasattr(repository, name) for name in required_repository_methods):
            raise TypeError("repository must provide the SourceRatingRepository phase methods")
        if not isinstance(registry, SourceRatingRegistry):
            # Test doubles can implement the same narrow registry protocol;
            # keep constructor injection explicit without requiring a subclass.
            if not hasattr(registry, "reload_if_changed"):
                raise TypeError("registry must provide reload_if_changed")
        if evidence_provider is None or not hasattr(evidence_provider, "refresh_public_evidence"):
            raise TypeError("evidence_provider must provide refresh_public_evidence")
        if profile_synchronizer is not None and not hasattr(profile_synchronizer, "sync_profiles"):
            raise TypeError("profile_synchronizer must provide sync_profiles")
        if clock is not None and aware_clock is not None:
            raise TypeError("provide only one clock callable")
        selected_clock = aware_clock or clock or (lambda: datetime.now(timezone.utc))
        if not callable(selected_clock):
            raise TypeError("clock must be callable")
        self._config = config
        self._repository = repository
        self._registry = registry
        self._evidence_provider = evidence_provider
        self._intervention_provider = intervention_provider
        self._profile_synchronizer = profile_synchronizer
        self._clock = selected_clock
        self._owner = str(owner)
        if not self._owner or "\n" in self._owner or "\r" in self._owner:
            raise ValueError("owner must be a non-empty single-line string")

    # ------------------------------------------------------------------
    # Public phases
    # ------------------------------------------------------------------
    def refresh_preliminary(self, period: str, *, now: datetime | None = None, force: bool = False) -> RunResult:
        period = self._validate_period(period)
        current = self._now(now)
        run_id = self._new_id("run")
        artifact_path: Path | None = None
        failures: tuple[Mapping[str, Any], ...] = ()
        profile_sync_state: Mapping[str, Any] | None = None
        try:
            lease = self._repository.acquire_period_lease(
                period,
                self._owner,
                ttl_seconds=max(1, self._config.preliminary_minutes * 60),
            )
        except Exception as exc:
            # A failed lease acquisition must not overwrite the active run's
            # state.  The caller can retry after the competing lease expires.
            return self._lease_failed(period, "preliminary", run_id, exc)

        try:
            # Every read used for idempotence, validation, and scoring occurs
            # under the period lease.  This closes the read/lease TOCTOU gap.
            if self._profile_synchronizer is not None:
                sync = self._profile_synchronizer.sync_profiles(
                    period,
                    deadline=self._deadline(current, self._config.preliminary_minutes),
                )
                if not isinstance(sync, ProfileSyncResult):
                    raise ValueError("source profile synchronization did not complete")
                profile_sync_state = self._profile_sync_mapping(sync)
                if not sync.complete:
                    raise ValueError("source profile synchronization did not complete")
            profiles = self._load_profiles()
            self._validate_profiles(profiles)
            evidence_before = tuple(self._repository.load_evidence(period))
            refresh: EvidenceRefreshResult | None = None
            returned: tuple[EvidenceRecord, ...] = ()
            if self._is_archive_provider():
                # Archive idempotency is conditional on a current provider
                # refresh: stale/current failures must never reuse persisted
                # proxy evidence as a successful run.
                validator = getattr(self._evidence_provider, "validate_cached_snapshot", None)
                if callable(validator):
                    validator(
                        period,
                        now=current,
                        cache_policy={"max_staleness_days": int(self._config.max_staleness_days)},
                    )
                refresh = self._call_evidence_provider(period, profiles, current)
                returned = tuple(refresh.records)
                if not returned and refresh.failures:
                    raise RuntimeError(str(refresh.failures[0].get("error") or refresh.failures[0].get("message") or "archive evidence refresh failed"))
                self._validate_provider_records(returned, period, profiles)
                prospective_evidence = self._archive_current_batch_evidence(evidence_before, returned)
                current_input_hash = self._input_hash(profiles, prospective_evidence)
            else:
                current_input_hash = self._input_hash(profiles, evidence_before)
            if not force:
                idempotent = self._idempotent_preliminary(period, current_input_hash)
                if idempotent is not None:
                    try:
                        self._write_run_state(
                            period,
                            {
                                "phase": "preliminary",
                                "status": "success",
                                "period": period,
                                "run_id": idempotent.run_id,
                                "methodology_version": self._config.methodology_version,
                                "input_hash": current_input_hash,
                                "artifact_path": self._relative_path(idempotent.artifact_path),
                                "provider_failures": [],
                                "idempotent": True,
                                "completed_at": _iso(current),
                                **({"profile_sync": profile_sync_state} if profile_sync_state is not None else {}),
                            },
                        )
                    except Exception as exc:
                        failed = self._failed(
                            period,
                            "preliminary",
                            "preliminary idempotent state repair failed",
                            exc,
                            run_id=idempotent.run_id,
                            artifact_path=idempotent.artifact_path,
                        )
                        return self._release_result(failed, lease, period, "preliminary")
                    return self._release_result(idempotent, lease, period, "preliminary")

            # Provider refresh is deliberately before any scoring call.
            if refresh is None:
                refresh = self._call_evidence_provider(period, profiles, current)
            failures = self._bounded_failures(refresh.failures)
            returned = tuple(refresh.records)
            if self._is_archive_provider() and not returned and failures:
                raise RuntimeError(str(failures[0].get("error") or failures[0].get("message") or "archive evidence refresh failed"))
            self._validate_provider_records(returned, period, profiles)
            if self._is_archive_provider():
                # Archive evidence is append-only.  A returned record with a
                # stable ID is a newer observation and must be retained so
                # current-batch reconstruction can select it over history.
                self._repository.append_evidence(returned)
            else:
                self._append_new_evidence(returned, evidence_before)
            all_evidence = tuple(self._repository.load_evidence(period))
            if self._is_archive_provider():
                all_evidence = self._archive_current_batch_evidence(all_evidence, returned)

            records = self._compute_records(period, profiles, all_evidence, current)
            input_hash = self._input_hash(profiles, all_evidence)
            previous_records = self._previous_final_records()
            queue = {
                source_id: tuple(sorted(reason.code for reason in build_intervention_reasons(record, previous_records.get(source_id), self._config)))
                for source_id, record in sorted(records.items())
            }
            records = {
                source_id: self._record_with_input_hash(record, input_hash)
                for source_id, record in records.items()
            }
            snapshot = RatingSnapshot(
                period=period,
                status="preliminary",
                generation=self._new_id("generation"),
                methodology_version=self._config.methodology_version,
                run_id=run_id,
                evaluated_at=current,
                published_at=None,
                input_hash=input_hash,
                records=records,
                metadata={
                    "phase": "preliminary",
                    "provider_failures": _canonical(failures),
                    "cached_count": refresh.cached_count,
                    **({"profile_sync": profile_sync_state} if profile_sync_state is not None else {}),
                },
            )
            artifact_path = self._repository.write_preliminary(snapshot)
            self._repository.write_intervention_state(
                period,
                self._intervention_state_pending(period, snapshot, artifact_path, queue),
            )
            run_state = {
                    "phase": "preliminary",
                    "status": "success",
                    "period": period,
                    "run_id": run_id,
                    "methodology_version": self._config.methodology_version,
                    "input_hash": input_hash,
                    "artifact_path": self._relative_path(artifact_path),
                    "provider_failures": _canonical(failures),
                    "completed_at": _iso(current),
                }
            if profile_sync_state is not None:
                run_state["profile_sync"] = profile_sync_state
            self._write_run_state(period, run_state)
            result = RunResult(period, "preliminary", "success", run_id, artifact_path, idempotent=False)
        except Exception as exc:
            result = self._failed(
                period,
                "preliminary",
                "preliminary phase failed",
                exc,
                run_id=run_id,
                artifact_path=artifact_path,
                failures=failures,
                profile_sync=profile_sync_state,
            )
        return self._release_result(result, lease, period, "preliminary")

    def intervene(
        self,
        period: str,
        provider: InterventionProvider | None = None,
        *,
        now: datetime | None = None,
    ) -> RunResult:
        period = self._validate_period(period)
        explicit_now = now is not None
        start = self._now(now)
        validation_now = start
        deadline = self._deadline(start, self._config.intervention_minutes)
        run_id = ""
        artifact_path: Path | None = None
        state_persisted = False
        try:
            lease = self._repository.acquire_period_lease(
                period,
                self._owner,
                ttl_seconds=max(1, self._config.intervention_minutes * 60),
            )
        except Exception as exc:
            return self._lease_failed(period, "intervention", run_id, exc)

        run_id = ""
        try:
            state = self._repository.read_intervention_state(period)
            if not state:
                result = self._intervention_failed(period, run_id, artifact_path, "intervention_state_missing", validation_now)
                return self._release_result(result, lease, period, "intervention")
            preliminary, artifact_path = self._load_preliminary_from_state(period, state)
            run_id = preliminary.run_id
            self._validate_preliminary(preliminary)
            queue = self._validated_queue(state.get("queue"), preliminary)
            selected_provider = provider or self._intervention_provider
            if state.get("phase") == "intervention_complete":
                persisted = InterventionResult.from_mapping(state.get("result", state))
                if selected_provider is not None:
                    expected = getattr(selected_provider, "provider", None) or getattr(selected_provider, "name", None)
                    if expected and str(expected) != persisted.provider:
                        raise ValueError("intervention provider mismatch")
                self._validate_intervention_result(
                    persisted,
                    preliminary,
                    queue,
                    None,
                    now=validation_now,
                    deadline=deadline,
                )
                if persisted.complete and self._intervention_matches_preliminary(persisted, preliminary):
                    # The intervention artifact is durable, but the run-state
                    # record may be missing or stale.  Repair it strictly
                    # before exposing idempotent success.
                    state_persisted = True
                    try:
                        self._write_run_state(
                            period,
                            {
                                "phase": "intervention",
                                "status": "success",
                                "period": period,
                                "run_id": run_id,
                                "methodology_version": preliminary.methodology_version,
                                "input_hash": preliminary.input_hash,
                                "artifact_path": self._relative_path(artifact_path),
                                "provider": persisted.provider,
                                "idempotent": True,
                                "completed_at": _iso(persisted.completed_at),
                                "validation_ended_at": _iso(validation_now),
                            },
                        )
                    except Exception as exc:
                        failed = self._failed(
                            period,
                            "intervention",
                            "intervention idempotent state repair failed",
                            exc,
                            run_id=run_id,
                            artifact_path=artifact_path,
                        )
                        return self._release_result(failed, lease, period, "intervention")
                    result = RunResult(period, "intervention", "success", run_id, artifact_path, idempotent=True)
                    return self._release_result(result, lease, period, "intervention")

            if selected_provider is None:
                result = self._intervention_failed(period, run_id, artifact_path, "provider_not_configured", validation_now)
                return self._release_result(result, lease, period, "intervention")
            result = selected_provider.intervene(
                period,
                preliminary,
                MappingProxyType(dict(queue)),
                deadline=deadline,
            )
            if not isinstance(result, InterventionResult):
                raise ValueError("provider returned an invalid InterventionResult")
            if not explicit_now:
                validation_now = self._now(None)
            self._validate_intervention_result(
                result,
                preliminary,
                queue,
                selected_provider,
                now=validation_now,
                deadline=deadline,
            )
            persisted_state = self._intervention_state_complete(period, preliminary, artifact_path, queue, result)
            self._repository.write_intervention_state(period, persisted_state)
            state_persisted = True
            self._write_run_state(
                period,
                {
                    "phase": "intervention",
                    "status": "success",
                    "period": period,
                    "run_id": run_id,
                    "methodology_version": self._config.methodology_version,
                    "input_hash": preliminary.input_hash,
                    "provider": result.provider,
                    "completed_at": _iso(result.completed_at),
                    "validation_ended_at": _iso(validation_now),
                },
            )
            phase_result = RunResult(period, "intervention", "success", run_id, artifact_path)
        except Exception as exc:
            if not explicit_now:
                try:
                    validation_now = self._now(None)
                except Exception:
                    pass
            if state_persisted:
                phase_result = self._failed(
                    period,
                    "intervention",
                    "intervention phase failed after state persistence",
                    exc,
                    run_id=run_id,
                    artifact_path=artifact_path,
                    completed_at=validation_now,
                )
            else:
                phase_result = self._intervention_failed(period, run_id, artifact_path, str(exc), validation_now, exc)
        return self._release_result(phase_result, lease, period, "intervention")

    def publish_final(
        self,
        period: str,
        *,
        now: datetime | None = None,
        intervention_result: InterventionResult | None = None,
    ) -> RunResult:
        period = self._validate_period(period)
        current = self._now(now)
        run_id = ""
        artifact_path: Path | None = None
        try:
            lease = self._repository.acquire_period_lease(
                period,
                self._owner,
                ttl_seconds=max(1, self._config.intervention_minutes * 60),
            )
        except Exception as exc:
            return self._lease_failed(period, "publish", run_id, exc)

        state_persisted = False
        try:
            state = self._repository.read_intervention_state(period)
            if not state:
                phase_result = self._failed(period, "publish", "intervention_state_missing", None)
                return self._release_result(phase_result, lease, period, "publish")
            preliminary, artifact_path = self._load_preliminary_from_state(period, state)
            run_id = preliminary.run_id
            self._validate_preliminary(preliminary)
            queue = self._validated_queue(state.get("queue"), preliminary)
            result = intervention_result
            persisted_result: InterventionResult | None = None
            if state.get("phase") == "intervention_complete":
                persisted_result = InterventionResult.from_mapping(state.get("result", state))
            if result is None:
                if state.get("phase") != "intervention_complete":
                    phase_result = self._failed(period, "publish", "intervention_not_complete", None, run_id=run_id, artifact_path=artifact_path)
                    return self._release_result(phase_result, lease, period, "publish")
                result = persisted_result
            elif persisted_result is not None and result.to_mapping() != persisted_result.to_mapping():
                raise ValueError("explicit intervention result does not match persisted result")
            expected_provider = state.get("provider")
            if expected_provider is not None and result.provider != expected_provider:
                raise ValueError("intervention provider mismatch")
            self._validate_intervention_result(
                result,
                preliminary,
                queue,
                None,
                now=current,
                deadline=self._deadline(current, self._config.intervention_minutes),
            )
            if not self._config.allow_unrated_final and any(
                record.unrated for record in preliminary.records.values()
            ):
                raise ValueError("unrated final publication is disabled")

            # Publishing may be invoked directly with an explicit provider
            # result while the intervention state is still pending.  Persist
            # the complete result and immutable preliminary binding before any
            # final artifact is written so a reload failure can recover using
            # the implicit persisted result on retry.
            if state.get("phase") != "intervention_complete":
                state = self._intervention_state_complete(period, preliminary, artifact_path, queue, result)
                self._repository.write_intervention_state(period, state)
                state_persisted = True

            publication = state.get("publication")
            publication_status = publication.get("status") if isinstance(publication, Mapping) else None
            if publication_status == "reload_incomplete":
                published_path = self._published_path_from_state(publication, preliminary)
                if published_path is None:
                    raise ValueError("published artifact for reload recovery is missing")
                try:
                    self._registry.reload_if_changed(force=True)
                except Exception as exc:
                    message = f"registry_reload_failed: {self._bound_text(exc)}"
                    failed_state = dict(state)
                    failed_state["phase"] = "intervention_complete"
                    failed_state["publication"] = {
                        **dict(publication),
                        "status": "reload_incomplete",
                        "failure": message,
                        "published": True,
                    }
                    try:
                        self._repository.write_intervention_state(period, failed_state)
                    except Exception as state_exc:
                        message = f"{message}; intervention_state_write_failed: {self._bound_text(state_exc)}"
                    self._best_effort_write_run_state(
                        period,
                        {
                            "phase": "published_but_reload_failed",
                            "status": "failed",
                            "period": period,
                            "run_id": run_id,
                            "methodology_version": preliminary.methodology_version,
                            "input_hash": preliminary.input_hash,
                            "artifact_path": self._relative_path(published_path),
                            "published": True,
                            "recovery_required": True,
                            "message": message,
                            "completed_at": _iso(current),
                        },
                    )
                    phase_result = RunResult(period, "publish", "failed", run_id, published_path, message)
                    return self._release_result(phase_result, lease, period, "publish")
                complete_state = dict(state)
                complete_state["phase"] = "intervention_complete"
                complete_state["publication"] = {
                    **dict(publication),
                    "status": "complete",
                    "published": True,
                    "reloaded_at": _iso(current),
                }
                self._repository.write_intervention_state(period, complete_state)
                state_persisted = True
                self._write_run_state(
                    period,
                    {
                        "phase": "publish",
                        "status": "success",
                        "period": period,
                        "run_id": run_id,
                        "methodology_version": preliminary.methodology_version,
                        "input_hash": preliminary.input_hash,
                        "artifact_path": self._relative_path(published_path),
                        "idempotent": True,
                        "recovered_reload": True,
                        "completed_at": _iso(current),
                    },
                )
                phase_result = RunResult(period, "publish", "success", run_id, published_path, idempotent=True)
                return self._release_result(phase_result, lease, period, "publish")

            existing_final = self._existing_final_path(preliminary)
            if existing_final is not None:
                persisted_reloaded_at = self._publication_reloaded_at(publication)
                if persisted_reloaded_at is not None:
                    # A durable complete publication already proves that the
                    # registry was reloaded.  Preserve its timestamp exactly
                    # and do not invoke or synthesize another reload.
                    self._write_run_state(
                        period,
                        {
                            "phase": "publish",
                            "status": "success",
                            "period": period,
                            "run_id": run_id,
                            "methodology_version": preliminary.methodology_version,
                            "input_hash": preliminary.input_hash,
                            "artifact_path": self._relative_path(existing_final),
                            "idempotent": True,
                            "reloaded_at": persisted_reloaded_at,
                            "completed_at": _iso(current),
                        },
                    )
                    phase_result = RunResult(period, "publish", "success", run_id, existing_final, idempotent=True)
                    return self._release_result(phase_result, lease, period, "publish")

                # A final artifact without an explicit, valid reload marker is
                # only a published-but-unreloaded candidate.  Reconcile the
                # registry before marking the intervention state complete.
                try:
                    self._registry.reload_if_changed(force=True)
                except Exception as exc:
                    message = f"registry_reload_failed: {self._bound_text(exc)}"
                    failed_state = dict(state)
                    failed_state["phase"] = "intervention_complete"
                    failed_state["publication"] = {
                        **(dict(publication) if isinstance(publication, Mapping) else {}),
                        "status": "reload_incomplete",
                        "published": True,
                        "artifact_path": self._relative_path(existing_final),
                        "input_hash": preliminary.input_hash,
                        "run_id": preliminary.run_id,
                        "methodology_version": preliminary.methodology_version,
                        "failure": message,
                    }
                    try:
                        self._repository.write_intervention_state(period, failed_state)
                    except Exception as state_exc:
                        message = f"{message}; intervention_state_write_failed: {self._bound_text(state_exc)}"
                    self._best_effort_write_run_state(
                        period,
                        {
                            "phase": "published_but_reload_failed",
                            "status": "failed",
                            "period": period,
                            "run_id": run_id,
                            "methodology_version": preliminary.methodology_version,
                            "input_hash": preliminary.input_hash,
                            "artifact_path": self._relative_path(existing_final),
                            "published": True,
                            "recovery_required": True,
                            "message": message,
                            "completed_at": _iso(current),
                        },
                    )
                    phase_result = RunResult(period, "publish", "failed", run_id, existing_final, message)
                    return self._release_result(phase_result, lease, period, "publish")

                complete_state = dict(state)
                complete_state["phase"] = "intervention_complete"
                complete_state["publication"] = {
                    **(dict(publication) if isinstance(publication, Mapping) else {}),
                    "status": "complete",
                    "published": True,
                    "artifact_path": self._relative_path(existing_final),
                    "input_hash": preliminary.input_hash,
                    "run_id": preliminary.run_id,
                    "methodology_version": preliminary.methodology_version,
                    "reloaded_at": _iso(current),
                }
                self._repository.write_intervention_state(period, complete_state)
                state_persisted = True
                self._write_run_state(
                    period,
                    {
                        "phase": "publish",
                        "status": "success",
                        "period": period,
                        "run_id": run_id,
                        "methodology_version": preliminary.methodology_version,
                        "input_hash": preliminary.input_hash,
                        "artifact_path": self._relative_path(existing_final),
                        "idempotent": True,
                        "completed_at": _iso(current),
                    },
                )
                phase_result = RunResult(period, "publish", "success", run_id, existing_final, idempotent=True)
                return self._release_result(phase_result, lease, period, "publish")

            final_records = {
                source_id: self._final_record(preliminary.records[source_id], result.decisions[source_id])
                for source_id in sorted(preliminary.records)
            }
            final_snapshot = RatingSnapshot(
                period=preliminary.period,
                status="final",
                generation=self._new_id("generation"),
                methodology_version=preliminary.methodology_version,
                run_id=preliminary.run_id,
                evaluated_at=preliminary.evaluated_at,
                published_at=current,
                input_hash=preliminary.input_hash,
                records=final_records,
                metadata={
                    **dict(preliminary.metadata),
                    "phase": "publish",
                    "intervention": result.to_mapping(),
                },
            )
            manifest = self._repository.publish_final(final_snapshot)
            published_path = self._repository.root / manifest.artifact_path
            artifact_path = published_path
            try:
                self._registry.reload_if_changed(force=True)
            except Exception as exc:
                message = f"registry_reload_failed: {self._bound_text(exc)}"
                failed_state = dict(state)
                failed_state["phase"] = "intervention_complete"
                failed_state["publication"] = {
                    "status": "reload_incomplete",
                    "published": True,
                    "artifact_path": manifest.artifact_path.as_posix(),
                    "generation": manifest.generation,
                    "input_hash": preliminary.input_hash,
                    "run_id": preliminary.run_id,
                    "methodology_version": preliminary.methodology_version,
                    "failure": message,
                }
                try:
                    self._repository.write_intervention_state(period, failed_state)
                except Exception as state_exc:
                    message = f"{message}; intervention_state_write_failed: {self._bound_text(state_exc)}"
                self._best_effort_write_run_state(
                    period,
                    {
                        "phase": "published_but_reload_failed",
                        "status": "failed",
                        "period": period,
                        "run_id": run_id,
                        "methodology_version": preliminary.methodology_version,
                        "input_hash": preliminary.input_hash,
                        "artifact_path": manifest.artifact_path.as_posix(),
                        "published": True,
                        "recovery_required": True,
                        "message": message,
                        "completed_at": _iso(current),
                    },
                )
                phase_result = RunResult(period, "publish", "failed", run_id, published_path, message)
                return self._release_result(phase_result, lease, period, "publish")
            complete_state = dict(state)
            complete_state["phase"] = "intervention_complete"
            complete_state["publication"] = {
                "status": "complete",
                "published": True,
                "artifact_path": manifest.artifact_path.as_posix(),
                "generation": manifest.generation,
                "input_hash": preliminary.input_hash,
                "run_id": preliminary.run_id,
                "methodology_version": preliminary.methodology_version,
                "reloaded_at": _iso(current),
            }
            self._repository.write_intervention_state(period, complete_state)
            state_persisted = True
            self._write_run_state(
                period,
                {
                    "phase": "publish",
                    "status": "success",
                    "period": period,
                    "run_id": run_id,
                    "methodology_version": preliminary.methodology_version,
                    "input_hash": preliminary.input_hash,
                    "artifact_path": manifest.artifact_path.as_posix(),
                    "completed_at": _iso(current),
                },
            )
            phase_result = RunResult(period, "publish", "success", run_id, published_path)
        except Exception as exc:
            phase_result = self._failed(
                period,
                "publish",
                "publish phase failed",
                exc,
                run_id=run_id,
                artifact_path=artifact_path,
            )
        return self._release_result(phase_result, lease, period, "publish")

    # ------------------------------------------------------------------
    # Preliminary helpers
    # ------------------------------------------------------------------
    def _validate_period(self, period: str) -> str:
        if not isinstance(period, str) or _PERIOD_RE.fullmatch(period) is None:
            raise ValueError("period must be YYYY-MM")
        return period

    def _now(self, now: datetime | None) -> datetime:
        value = self._clock() if now is None else now
        return _aware(value)

    def _deadline(self, now: datetime, minutes: int) -> datetime:
        return (now.astimezone(_NY) + timedelta(minutes=minutes)).astimezone(_NY)

    def _load_profiles(self) -> tuple[SourceProfile, ...]:
        return tuple(self._repository.load_profiles())

    def _validate_profiles(self, profiles: Sequence[SourceProfile]) -> None:
        if not profiles:
            raise ValueError("no source profiles configured")
        seen: set[str] = set()
        source_ids = {profile.source_id for profile in profiles}
        for profile in profiles:
            if not isinstance(profile, SourceProfile):
                raise TypeError("profiles must contain SourceProfile values")
            if not profile.source_id or profile.source_id in seen:
                raise ValueError("duplicate source profile")
            seen.add(profile.source_id)
            if not profile.parent_source_id:
                raise ValueError("parent_source_id is required")
            if profile.parent_source_id != profile.source_id and profile.parent_source_id not in source_ids:
                raise ValueError(f"missing parent profile: {profile.parent_source_id}")

        # Parent references form a finite forest.  Cycles are rejected before
        # any scoring so a partial preliminary can never be emitted.
        for profile in profiles:
            current = profile.source_id
            trail: set[str] = set()
            while current in source_ids:
                if current in trail:
                    raise ValueError("cyclic parent profile")
                trail.add(current)
                parent = next(item.parent_source_id for item in profiles if item.source_id == current)
                if parent == current:
                    break
                current = parent

    def _call_evidence_provider(self, period: str, profiles: Sequence[SourceProfile], now: datetime) -> EvidenceRefreshResult:
        try:
            result = self._evidence_provider.refresh_public_evidence(
                period,
                tuple(profiles),
                deadline=self._deadline(now, self._config.preliminary_minutes),
                timeout=float(self._config.request_timeout_seconds),
                rate_limit=int(self._config.per_host_requests_per_minute),
                cache_policy={
                    "ttl_hours": int(self._config.cache_ttl_hours),
                    "max_staleness_days": int(self._config.max_staleness_days),
                    "max_retries": int(self._config.max_retries),
                    "retry_backoff_seconds": list(self._config.retry_backoff_seconds),
                    "policy": "refresh",
                },
            )
        except Exception as exc:
            if self._is_archive_provider():
                raise
            return EvidenceRefreshResult(records=(), failures=({"error": self._bound_text(exc)},))
        if not isinstance(result, EvidenceRefreshResult):
            raise ValueError("evidence provider returned an invalid EvidenceRefreshResult")
        return result

    def _is_archive_provider(self) -> bool:
        return str(getattr(self._evidence_provider, "provider", getattr(self._evidence_provider, "name", ""))) == "research_archive"

    @staticmethod
    def _archive_current_batch_evidence(
        persisted: Sequence[EvidenceRecord],
        refreshed: Sequence[EvidenceRecord],
    ) -> tuple[EvidenceRecord, ...]:
        def is_archive(record: EvidenceRecord) -> bool:
            provider = record.metadata.get("provider") if isinstance(record.metadata, Mapping) else None
            return provider == "research_archive" or (record.evidence_type or "").startswith("archive_")

        unrelated = [record for record in persisted if not is_archive(record)]
        returned = [record for record in refreshed if is_archive(record)]
        by_id = {record.evidence_id: record for record in (*unrelated, *returned)}
        return tuple(by_id[key] for key in sorted(by_id))

    def _validate_provider_records(self, records: Sequence[EvidenceRecord], period: str, profiles: Sequence[SourceProfile]) -> None:
        source_ids = {profile.source_id for profile in profiles}
        for record in records:
            if not isinstance(record, EvidenceRecord):
                raise TypeError("provider records must contain EvidenceRecord values")
            if record.source_id not in source_ids:
                raise ValueError(f"provider returned unknown source_id: {record.source_id}")
            if record.period and record.period != period:
                raise ValueError("provider evidence period does not match requested period")

    def _append_new_evidence(self, records: Sequence[EvidenceRecord], existing: Sequence[EvidenceRecord]) -> None:
        known = {record.evidence_id for record in existing if record.evidence_id}
        fresh: list[EvidenceRecord] = []
        for record in records:
            if record.evidence_id and record.evidence_id in known:
                continue
            fresh.append(record)
            if record.evidence_id:
                known.add(record.evidence_id)
        if fresh:
            self._repository.append_evidence(fresh)

    def _compute_records(
        self,
        period: str,
        profiles: Sequence[SourceProfile],
        evidence: Sequence[EvidenceRecord],
        now: datetime,
    ) -> dict[str, RatingRecord]:
        profile_map = {profile.source_id: profile for profile in profiles}
        evidence_map: dict[str, tuple[EvidenceRecord, ...]] = {
            source_id: tuple(item for item in evidence if item.source_id == source_id)
            for source_id in profile_map
        }
        records: dict[str, RatingRecord] = {}

        def compute(source_id: str, trail: set[str]) -> RatingRecord:
            if source_id in records:
                return records[source_id]
            if source_id in trail:
                raise ValueError("cyclic parent profile")
            profile = profile_map[source_id]
            parent_rating = None
            if profile.parent_source_id != source_id:
                parent_rating = compute(profile.parent_source_id, trail | {source_id})
            channel_evidence = evidence_map[source_id]
            if not channel_evidence and parent_rating is None and not self._has_explicit_prior(profile):
                raise ValueError(f"source has no evidence or explicit prior: {source_id}")
            result = compute_source_rating(profile, channel_evidence, self._config, parent_rating=parent_rating)
            result = self._record_with_as_of(result, now)
            records[source_id] = result
            return result

        for profile in sorted(profiles, key=lambda item: (0 if item.parent_source_id == item.source_id else 1, item.source_id)):
            compute(profile.source_id, set())
        return records

    @staticmethod
    def _has_explicit_prior(profile: SourceProfile) -> bool:
        return any(value is not None for value in profile.reliability_dimensions.values()) or any(
            value is not None for value in profile.influence_dimensions.values()
        )

    def _input_hash(self, profiles: Sequence[SourceProfile], evidence: Sequence[EvidenceRecord]) -> str:
        payload = {
            "methodology": self._config.to_mapping(),
            "profiles": [item.to_mapping() for item in sorted(profiles, key=lambda profile: profile.source_id)],
            "evidence": [item.to_mapping() for item in sorted(evidence, key=lambda record: (record.source_id, record.evidence_id, record.period))],
        }
        encoded = json.dumps(_canonical(payload), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def _idempotent_preliminary(self, period: str, input_hash: str) -> RunResult | None:
        state = self._repository.read_intervention_state(period)
        if not state:
            return None
        if state.get("preliminary_input_hash") != input_hash:
            return None
        run_id = str(state.get("preliminary_run_id", ""))
        if state.get("preliminary_methodology_version") != self._config.methodology_version:
            return None
        artifact_raw = state.get("preliminary_artifact_path")
        try:
            artifact = self._repository.root / Path(str(artifact_raw)) if artifact_raw else None
            snapshot = self._repository.read_preliminary(period, run_id)
            if artifact is not None:
                artifact = artifact.resolve()
                artifact.relative_to(self._repository.root.resolve())
            if (
                artifact is None
                or not artifact.is_file()
                or snapshot.input_hash != input_hash
                or snapshot.methodology_version != self._config.methodology_version
                or snapshot.run_id != run_id
                or state.get("period") != period
            ):
                return None
            return RunResult(period, "preliminary", "success", run_id, artifact, "", True)
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Intervention / publication validation and persistence
    # ------------------------------------------------------------------
    def _load_preliminary_from_state(self, period: str, state: Mapping[str, Any]) -> tuple[RatingSnapshot, Path]:
        if state.get("period") != period:
            raise ValueError("intervention state period mismatch")
        run_id = state.get("preliminary_run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("preliminary run_id is missing")
        input_hash = state.get("preliminary_input_hash")
        if not isinstance(input_hash, str) or not input_hash.strip():
            raise ValueError("preliminary input hash is missing")
        methodology_version = state.get("preliminary_methodology_version")
        if methodology_version != self._config.methodology_version:
            raise ValueError("preliminary methodology binding mismatch")
        snapshot = self._repository.read_preliminary(period, run_id)
        raw_path = state.get("preliminary_artifact_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("preliminary artifact path is missing")
        artifact_path = self._repository.root / Path(raw_path)
        try:
            artifact_path = artifact_path.resolve()
            artifact_path.relative_to(self._repository.root.resolve())
        except (OSError, ValueError) as exc:
            raise ValueError("preliminary artifact path escapes repository root") from exc
        if not artifact_path.is_file():
            raise ValueError("preliminary artifact is missing")
        if input_hash != snapshot.input_hash:
            raise ValueError("preliminary input hash mismatch")
        return snapshot, artifact_path

    def _validate_preliminary(self, snapshot: RatingSnapshot) -> None:
        if snapshot.status != "preliminary":
            raise ValueError("snapshot status must be preliminary")
        if snapshot.methodology_version != self._config.methodology_version:
            raise ValueError("stale methodology")
        if not snapshot.input_hash or not re.fullmatch(r"[0-9a-f]{64}", snapshot.input_hash):
            raise ValueError("preliminary input hash is invalid")

    def _validated_queue(self, raw_queue: Any, snapshot: RatingSnapshot) -> dict[str, tuple[str, ...]]:
        if not isinstance(raw_queue, Mapping):
            raise ValueError("intervention queue is missing")
        queue: dict[str, tuple[str, ...]] = {}
        for source_id, reasons in raw_queue.items():
            source_id = str(source_id)
            if source_id not in snapshot.records:
                raise ValueError("queue contains unknown source")
            if not isinstance(reasons, (list, tuple)):
                raise ValueError("queue reasons must be a sequence")
            queue[source_id] = tuple(sorted(str(reason) for reason in reasons))
        if set(queue) != set(snapshot.records):
            raise ValueError("queue source set does not match preliminary")
        return dict(sorted(queue.items()))

    def _validate_intervention_result(
        self,
        result: InterventionResult,
        preliminary: RatingSnapshot,
        queue: Mapping[str, tuple[str, ...]],
        provider: InterventionProvider | None,
        *,
        now: datetime | None = None,
        deadline: datetime | None = None,
    ) -> None:
        if not result.complete:
            raise ValueError("intervention provider did not complete")
        if result.period != preliminary.period:
            raise ValueError("intervention period mismatch")
        if not result.preliminary_run_id or not result.preliminary_input_hash or not result.methodology_version:
            raise ValueError("intervention preliminary binding is required")
        if result.preliminary_run_id != preliminary.run_id:
            raise ValueError("intervention preliminary run mismatch")
        if result.preliminary_input_hash != preliminary.input_hash:
            raise ValueError("intervention preliminary input mismatch")
        if result.methodology_version != preliminary.methodology_version:
            raise ValueError("intervention methodology mismatch")
        _aware(result.completed_at, "completed_at")
        if not result.provider:
            raise ValueError("intervention provider is required")
        if provider is not None:
            expected = getattr(provider, "provider", None) or getattr(provider, "name", None)
            if expected and str(expected) != result.provider:
                raise ValueError("intervention provider mismatch")
        if set(result.decisions) != set(queue):
            raise ValueError("intervention decisions must exactly match queue")
        bounds: list[datetime] = []
        now_bound = _aware(now, "intervention now") if now is not None else None
        deadline_bound = _aware(deadline, "intervention deadline") if deadline is not None else None
        if now_bound is not None:
            bounds.append(now_bound)
        if deadline_bound is not None:
            bounds.append(deadline_bound)
        if now_bound is not None and result.completed_at > now_bound:
            raise ValueError("intervention completed_at exceeds now")
        if deadline_bound is not None and result.completed_at > deadline_bound:
            raise ValueError("intervention completed_at exceeds deadline")
        if result.completed_at < preliminary.evaluated_at:
            raise ValueError("intervention completed_at precedes preliminary evaluation")
        for source_id, decision in result.decisions.items():
            if decision.source_id != source_id:
                raise ValueError("decision source_id does not match mapping key")
            _aware(decision.decided_at, "decided_at")
            if decision.decided_at < preliminary.evaluated_at:
                raise ValueError("decision timestamp precedes preliminary evaluation")
            decision_upper = min([result.completed_at, *bounds]) if bounds else result.completed_at
            if decision.decided_at > decision_upper:
                if decision.decided_at > result.completed_at:
                    raise ValueError("decision timestamp follows intervention completion")
                if now_bound is not None and decision.decided_at > now_bound:
                    raise ValueError("decision timestamp exceeds now")
                raise ValueError("decision timestamp exceeds deadline")
            if not decision.reason.strip() or not decision.executor.strip() or not decision.provider.strip() or not decision.method_version.strip():
                raise ValueError("intervention audit fields are required")
            if decision.provider != result.provider:
                raise ValueError("decision provider does not match intervention provider")
            if not decision.evidence_references or any(not str(reference).strip() for reference in decision.evidence_references):
                raise ValueError("intervention evidence references are required")
            if decision.source_state not in _VALID_SOURCE_STATES:
                raise ValueError("invalid source state")
            reliability = _decimal(decision.reliability_adjustment, "reliability_adjustment")
            influence = _decimal(decision.influence_adjustment, "influence_adjustment")
            for value in (reliability, influence):
                if abs(value) > Decimal("100"):
                    raise ValueError("adjustment is out of range")
                if abs(value) > self._config.default_max_adjustment and not decision.override_limit:
                    raise ValueError("adjustment exceeds default limit")
            if decision.override_limit and max(abs(reliability), abs(influence)) <= self._config.default_max_adjustment:
                raise ValueError("override_limit is not justified")
            record = preliminary.records[source_id]
            if record.reliability_score is None and reliability != 0:
                raise ValueError("unrated reliability accepts only zero adjustment")
            if record.influence_score is None and influence != 0:
                raise ValueError("unrated influence accepts only zero adjustment")

    def _intervention_matches_preliminary(self, result: InterventionResult, preliminary: RatingSnapshot) -> bool:
        return (
            result.period == preliminary.period
            and result.complete
            and result.preliminary_run_id == preliminary.run_id
            and result.preliminary_input_hash == preliminary.input_hash
            and result.methodology_version == preliminary.methodology_version
        )

    def _final_record(self, record: RatingRecord, decision: SourceInterventionDecision) -> RatingRecord:
        reliability_adjustment = _decimal(decision.reliability_adjustment, "reliability_adjustment")
        influence_adjustment = _decimal(decision.influence_adjustment, "influence_adjustment")
        raw_reliability = record.reliability_score_raw
        raw_influence = record.influence_score_raw
        reliability = None if raw_reliability is None else quantize_score(max(Decimal("0"), min(Decimal("100"), raw_reliability + reliability_adjustment)))
        influence = None if raw_influence is None else quantize_score(max(Decimal("0"), min(Decimal("100"), raw_influence + influence_adjustment)))
        audit = InterventionAdjustment(
            code="provider_intervention",
            reason=decision.reason,
            severity="critical" if decision.source_state != "active" else "warning",
            details={
                "decided_at": decision.decided_at,
                "evidence_references": decision.evidence_references,
                "executor": decision.executor,
                "influence_adjustment": influence_adjustment,
                "method_version": decision.method_version,
                "override_limit": decision.override_limit,
                "provider": decision.provider,
                "reliability_adjustment": reliability_adjustment,
                "source_state": decision.source_state,
            },
        )
        return RatingRecord(
            source_id=record.source_id,
            period=record.period,
            reliability_score=reliability,
            influence_score=influence,
            reliability_score_raw_value=record.reliability_score_raw,
            influence_score_raw_value=record.influence_score_raw,
            reliability_adjustment=reliability_adjustment,
            influence_adjustment=influence_adjustment,
            confidence=record.confidence,
            coverage=record.coverage,
            tier=tier_for_reliability(reliability),
            reliability_dimensions=record.reliability_dimensions,
            influence_dimensions=record.influence_dimensions,
            evidence_count=record.evidence_count,
            periods_observed=record.periods_observed,
            parent_source_id=record.parent_source_id,
            inheritance_status=record.inheritance_status,
            provisional=record.provisional,
            unrated=record.unrated,
            evidence_conflict=record.evidence_conflict,
            contradiction=record.contradiction,
            severe_evidence_types=record.severe_evidence_types,
            channel=record.channel,
            evidence_basis=record.evidence_basis,
            reliability_evidence_basis=record.reliability_evidence_basis,
            influence_evidence_basis=record.influence_evidence_basis,
            methodology_version=record.methodology_version,
            input_hash=record.input_hash,
            as_of=record.as_of,
            intervention_reasons=record.intervention_reasons + (audit,),
        )

    def _existing_final_path(self, preliminary: RatingSnapshot) -> Path | None:
        manifest = self._repository.read_latest_manifest()
        if manifest is None:
            return None
        if manifest.period != preliminary.period or manifest.methodology_version != preliminary.methodology_version:
            return None
        path = self._repository.root / manifest.artifact_path
        final = self._repository.read_snapshot(path)
        return path if (
            final.status == "final"
            and final.period == preliminary.period
            and final.input_hash == preliminary.input_hash
            and final.methodology_version == preliminary.methodology_version
            and final.run_id == preliminary.run_id
        ) else None

    def _published_path_from_state(self, publication: Mapping[str, Any], preliminary: RatingSnapshot) -> Path | None:
        raw_path = publication.get("artifact_path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            return None
        try:
            path = (self._repository.root / Path(raw_path)).resolve()
            path.relative_to(self._repository.root.resolve())
        except (OSError, ValueError):
            return None
        if not path.is_file():
            return None
        try:
            final = self._repository.read_snapshot(path)
        except Exception:
            return None
        if (
            final.status != "final"
            or final.period != preliminary.period
            or final.input_hash != preliminary.input_hash
            or final.methodology_version != preliminary.methodology_version
            or final.run_id != preliminary.run_id
        ):
            return None
        return path

    @staticmethod
    def _publication_reloaded_at(publication: Mapping[str, Any] | None) -> str | None:
        if not isinstance(publication, Mapping) or publication.get("status") != "complete":
            return None
        raw = publication.get("reloaded_at")
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            _parse_datetime(raw, "reloaded_at")
        except (TypeError, ValueError):
            return None
        return raw

    def _intervention_state_pending(self, period: str, snapshot: RatingSnapshot, artifact_path: Path, queue: Mapping[str, tuple[str, ...]]) -> dict[str, Any]:
        return {
            "period": period,
            "phase": "intervention_pending",
            "preliminary_run_id": snapshot.run_id,
            "preliminary_artifact_path": self._relative_path(artifact_path),
            "preliminary_input_hash": snapshot.input_hash,
            "preliminary_methodology_version": snapshot.methodology_version,
            "queue": {key: list(queue[key]) for key in sorted(queue)},
            "decisions": {},
            "complete": False,
            "publication": {"status": "not_published"},
        }

    def _intervention_state_complete(
        self,
        period: str,
        snapshot: RatingSnapshot,
        artifact_path: Path,
        queue: Mapping[str, tuple[str, ...]],
        result: InterventionResult,
    ) -> dict[str, Any]:
        return {
            "period": period,
            "phase": "intervention_complete",
            "preliminary_run_id": snapshot.run_id,
            "preliminary_artifact_path": self._relative_path(artifact_path),
            "preliminary_input_hash": snapshot.input_hash,
            "preliminary_methodology_version": snapshot.methodology_version,
            "queue": {key: list(queue[key]) for key in sorted(queue)},
            "decisions": {key: result.decisions[key].to_mapping() for key in sorted(result.decisions)},
            "result": result.to_mapping(),
            "provider": result.provider,
            "complete": True,
            "publication": {"status": "not_published"},
        }

    # ------------------------------------------------------------------
    # State/error helpers
    # ------------------------------------------------------------------
    def _record_with_as_of(self, record: RatingRecord, as_of: datetime) -> RatingRecord:
        return RatingRecord.from_mapping({**record.to_mapping(), "as_of": _iso(as_of)})

    def _record_with_input_hash(self, record: RatingRecord, input_hash: str) -> RatingRecord:
        return RatingRecord.from_mapping({**record.to_mapping(), "input_hash": input_hash})

    def _previous_final_records(self) -> Mapping[str, RatingRecord]:
        try:
            manifest = self._repository.read_latest_manifest()
            if manifest is not None:
                snapshot = self._repository.read_snapshot(self._repository.root / manifest.artifact_path)
                return snapshot.records
        except Exception:
            pass
        try:
            snapshot = self._registry.snapshot()
            if isinstance(snapshot, RatingSnapshot) and snapshot.status == "final":
                return snapshot.records
        except Exception:
            pass
        return {}

    def _relative_path(self, path: Path) -> str:
        try:
            return path.relative_to(self._repository.root).as_posix()
        except ValueError:
            return Path(path).as_posix()

    def _write_run_state(self, period: str, state: Mapping[str, Any]) -> None:
        # Success-path state writes are deliberately strict.  A failure here
        # must downgrade the phase result instead of reporting false success.
        self._repository.write_run_state(period, state)

    @classmethod
    def _profile_sync_mapping(cls, sync: ProfileSyncResult) -> dict[str, Any]:
        return {
            "complete": sync.complete,
            "failures": _canonical(cls._bounded_failures(sync.failures)),
            "metadata": _canonical(sync.metadata),
            "profile_count": sync.profile_count,
        }

    def _best_effort_write_run_state(self, period: str, state: Mapping[str, Any]) -> None:
        try:
            self._repository.write_run_state(period, state)
        except Exception:
            # Error reporting must never mask the original phase failure.
            pass

    def _lease_failed(
        self,
        period: str,
        phase: Literal["preliminary", "intervention", "publish"],
        run_id: str,
        exc: Exception,
    ) -> RunResult:
        message = f"lease_acquire_failed: {self._bound_text(exc)}"
        return RunResult(period, phase, "failed", run_id, None, message)

    def _release_result(
        self,
        result: RunResult,
        lease: Any,
        period: str,
        phase: Literal["preliminary", "intervention", "publish"],
    ) -> RunResult:
        if lease is None:
            return result
        try:
            lease.release()
        except Exception as exc:
            release_error = f"lease_release_failed: {self._bound_text(exc)}"
            prior_message = result.message
            combined = f"{prior_message}; {release_error}" if prior_message else release_error
            try:
                completed_at: str | None = _iso(self._clock())
            except Exception:
                completed_at = None
            self._best_effort_write_run_state(
                period,
                {
                    "phase": phase,
                    "status": "failed",
                    "period": period,
                    "run_id": result.run_id,
                    "methodology_version": self._config.methodology_version,
                    "artifact_path": self._relative_path(result.artifact_path) if result.artifact_path else None,
                    "prior_status": result.status,
                    "prior_message": prior_message,
                    "release_error": release_error,
                    "possible_lease_residue": True,
                    "release_recovery_required": True,
                    "recovery_required": True,
                    "message": combined,
                    "completed_at": completed_at,
                },
            )
            return RunResult(period, phase, "failed", result.run_id, result.artifact_path, combined)
        return result

    def _failed(
        self,
        period: str,
        phase: Literal["preliminary", "intervention", "publish"],
        message: str,
        exc: Exception | None,
        *,
        run_id: str = "",
        artifact_path: Path | None = None,
        failures: Sequence[Mapping[str, Any]] = (),
        profile_sync: Mapping[str, Any] | None = None,
        completed_at: datetime | None = None,
    ) -> RunResult:
        diagnostic = message if exc is None else f"{message}: {self._bound_text(exc)}"
        try:
            completed_at_value = _iso(completed_at if completed_at is not None else self._clock())
        except Exception:
            completed_at_value = None
        state = {
                "phase": phase,
                "status": "failed",
                "period": period,
                "run_id": run_id,
                "methodology_version": self._config.methodology_version,
                "provider_failures": _canonical(self._bounded_failures(failures)),
                "artifact_path": self._relative_path(artifact_path) if artifact_path else None,
                "recovery_required": artifact_path is not None,
                "message": diagnostic,
                "completed_at": completed_at_value,
            }
        if profile_sync is not None:
            state["profile_sync"] = _canonical(profile_sync)
        self._best_effort_write_run_state(period, state)
        return RunResult(period, phase, "failed", run_id, artifact_path, diagnostic)

    def _intervention_failed(
        self,
        period: str,
        run_id: str,
        artifact_path: Path | None,
        message: str,
        now: datetime,
        exc: Exception | None = None,
    ) -> RunResult:
        result = self._failed(
            period,
            "intervention",
            message,
            exc,
            run_id=run_id,
            artifact_path=artifact_path,
            completed_at=now,
        )
        try:
            state = self._repository.read_intervention_state(period) or {}
            failed_state = dict(state)
            failed_state.update({"phase": "intervention_failed", "complete": False, "failure": self._bound_text(exc or RuntimeError(message)), "failed_at": _iso(now)})
            self._repository.write_intervention_state(period, failed_state)
        except Exception:
            pass
        return result

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex}"

    @staticmethod
    def _bound_text(value: Exception | str) -> str:
        return str(value)[:_MAX_FAILURE_TEXT]

    @classmethod
    def _bounded_failures(cls, failures: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], ...]:
        bounded: list[Mapping[str, Any]] = []
        for failure in tuple(failures)[:_MAX_FAILURES]:
            if isinstance(failure, Mapping):
                bounded.append(
                    {
                        str(key): cls._bound_text(value) if not isinstance(value, (str, int, float, bool)) and value is not None else value
                        for key, value in sorted(failure.items(), key=lambda item: str(item[0]))
                    }
                )
            else:
                bounded.append({"error": cls._bound_text(str(failure))})
        return tuple(bounded)


__all__ = [
    "EvidenceRefreshResult",
    "InterventionProvider",
    "InterventionResult",
    "ProfileSyncResult",
    "RunResult",
    "SourceEvidenceProvider",
    "SourceInterventionDecision",
    "SourceProfileSynchronizer",
    "SourceRatingUpdater",
]
