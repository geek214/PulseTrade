from __future__ import annotations

import copy
from dataclasses import dataclass
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
import yaml

from pulsestock.cli import build_parser
from pulsestock.config import Settings, ensure_project_directories
from pulsestock.news.source_rating_models import RatingConfig, SourceProfile
from pulsestock.news.source_rating_cli import (
    command_source_ratings_compare_intervention,
    _read_intervention_file,
    NotConfiguredEvidenceProvider,
    NotConfiguredInterventionProvider,
    build_source_rating_runtime,
    command_source_ratings_intervene,
    command_source_ratings_publish,
    command_source_ratings_prepare_intervention,
    command_source_ratings_status,
    command_source_ratings_update,
)
from pulsestock.news.source_rating_updater import EvidenceRefreshResult
from pulsestock.news.source_rating_updater import InterventionResult, RunResult


def _settings(tmp_path: Path, *, enabled: bool = True) -> Settings:
    return Settings(
        root=tmp_path,
        values={
            "project": {"execution_enabled": False},
            "news_source_ratings": {
                "enabled": enabled,
                "root": "data/news/source_ratings",
                "timezone": "America/New_York",
                "methodology_version": "v1",
                "reliability_weights": {
                    "historical_factual_accuracy": 0.30,
                    "corrections_transparency": 0.15,
                    "sourcing_quality": 0.15,
                    "editorial_standards": 0.15,
                    "ownership_funding_disclosure": 0.10,
                    "editorial_independence": 0.10,
                    "timeliness_update_quality": 0.05,
                },
                "influence_weights": {
                    "audience_reach": 0.30,
                    "distribution_breadth": 0.15,
                    "citation_syndication": 0.20,
                    "agenda_setting_pickup": 0.20,
                    "availability_continuity": 0.10,
                    "public_engagement": 0.05,
                },
                "evidence_provider": {
                    "request_timeout_seconds": 10,
                    "cache_ttl_hours": 168,
                    "max_staleness_days": 31,
                    "per_host_requests_per_minute": 30,
                    "max_retries": 2,
                    "retry_backoff_seconds": [1, 4],
                },
                "allow_unrated_final": True,
                "evidence_targets": {"default": 3},
                "intervention_coordinator": "external_codex_terra",
                "intervention": {
                    "default_max_adjustment": 10,
                    "low_confidence_threshold": 0.60,
                    "evidence_coverage_threshold": 0.50,
                    "provisional_always_queue": True,
                    "unrated_always_queue": True,
                    "new_source_periods": 2,
                    "inherited_channel_always_queue": True,
                    "reliability_delta_threshold": 5,
                    "influence_delta_threshold": 15,
                    "axis_conflict_gap": 50,
                    "evidence_conflict_gap": 30,
                    "retry_interval_minutes": 15,
                },
                "budgets": {"preliminary_minutes": 60, "intervention_minutes": 30},
                "registry_reload_ttl_seconds": 30,
            },
        },
    )


def _archive_settings(tmp_path: Path) -> Settings:
    settings = _settings(tmp_path)
    ratings = settings.values["news_source_ratings"]
    ratings["evidence_provider"]["kind"] = "research_archive"
    settings.values["news_source_rating_archive"] = {
        "archive_root": "data/research/companies",
        "generated_profile_filename": "archive_publishers.generated.json",
        "progress_root": "data/news/source_ratings/state/bootstrap",
        "malformed_failure_ratio": 0.05,
        "source_limit": None,
        "aliases": {"barron's": "Barrons.com", "the motley fool": "Motley Fool", "simply wall st": "Simply Wall St."},
        "category_publishers": {
            "editorial_major": ["Bloomberg", "Yahoo Finance", "Barrons.com", "MarketWatch", "The Wall Street Journal", "Financial Times", "CNBC", "BBC"],
            "news_wire": ["MT Newswires", "Reuters", "Associated Press"],
            "press_release_distribution": ["PR Newswire", "Business Wire", "GlobeNewswire"],
            "financial_analysis": ["Zacks", "Simply Wall St.", "Motley Fool", "Trefis", "24/7 Wall St.", "StockStory", "GuruFocus.com", "Barchart", "Investor's Business Daily", "Insider Monkey", "MarketBeat", "Investing.com", "TheStreet", "Benzinga"],
            "community_social": ["Stocktwits"],
            "financial_analysis_unverified": [],
        },
        "category_priors": {
            "editorial_major": [82, 78, 82, 82, 75, 78, 82],
            "news_wire": [85, 80, 86, 84, 72, 80, 88],
            "press_release_distribution": [68, 55, 58, 55, 72, 35, 88],
            "financial_analysis": [65, 52, 62, 60, 58, 52, 72],
            "community_social": [45, 35, 40, 35, 45, 42, 68],
            "financial_analysis_unverified": [55, 45, 52, 48, 50, 48, 65],
        },
        "engagement_priors": {
            "editorial_major": 70,
            "news_wire": 65,
            "press_release_distribution": 55,
            "financial_analysis": 58,
            "community_social": 65,
            "financial_analysis_unverified": 50,
        },
    }
    return settings


def test_source_ratings_parser_shapes_and_required_arguments() -> None:
    parser = build_parser()
    status = parser.parse_args(["source-ratings", "status"])
    assert status.source_ratings_command == "status"
    update = parser.parse_args(["source-ratings", "update", "--period", "2026-08", "--force"])
    assert update.period == "2026-08"
    assert update.force is True
    intervene = parser.parse_args(
        ["source-ratings", "intervene", "--period", "2026-08", "--input", "result.json"]
    )
    assert intervene.input == "result.json"
    publish = parser.parse_args(
        ["source-ratings", "publish", "--period", "2026-08", "--input", "result.json"]
    )
    assert publish.input == "result.json"
    prepare = parser.parse_args(
        ["source-ratings", "prepare-intervention", "--period", "2026-08", "--output", "review"]
    )
    assert prepare.period == "2026-08"
    assert prepare.output == "review"
    compare = parser.parse_args(
        [
            "source-ratings",
            "compare-intervention",
            "--period",
            "2026-08",
            "--input",
            "result.json",
            "--output",
            "comparison.json",
        ]
    )
    assert compare.input == "result.json"
    assert compare.output == "comparison.json"
    with pytest.raises(SystemExit):
        parser.parse_args(["source-ratings", "intervene", "--period", "2026-08"])
    with pytest.raises(SystemExit):
        parser.parse_args(["source-ratings", "publish", "--period", "2026-08"])


def test_prepare_and_compare_handlers_are_inert(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    settings = _settings(tmp_path)
    repository = SimpleNamespace(
        read_preliminary=lambda period, run_id=None: SimpleNamespace(period=period, run_id=run_id),
        state={"phase": "intervention_pending"},
    )
    runtime = SimpleNamespace(repository=repository)
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.build_source_rating_runtime",
        lambda settings: runtime,
    )
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.build_intervention_review_packet",
        lambda repository, period: {
            "period": period,
            "preliminary_run_id": "run-a",
            "preliminary_input_hash": "a" * 64,
            "methodology_version": "v1",
            "queue": {"source-a": ["low_confidence"]},
            "items": {"source-a": {"evidence_references": ["archive://source-a"]}},
        },
    )
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.build_zero_adjustment_template",
        lambda packet, completed_at: {"period": packet["period"], "decisions": {}},
    )
    output_dir = tmp_path / "review"
    args = SimpleNamespace(_settings=settings, period="2026-08", output=str(output_dir))
    assert command_source_ratings_prepare_intervention(args) == 0
    assert (output_dir / "review-packet.json").is_file()
    assert (output_dir / "intervention-template.json").is_file()
    input_path = tmp_path / "result.json"
    input_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli._read_intervention_file",
        lambda path: SimpleNamespace(
            period="2026-08",
            preliminary_run_id="run-a",
            preliminary_input_hash="a" * 64,
            methodology_version="v1",
        ),
    )
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.compare_intervention",
        lambda preliminary, result: {"changed": [], "unchanged_count": 1},
    )
    comparison_path = tmp_path / "comparison.json"
    compare_args = SimpleNamespace(
        _settings=settings,
        period="2026-08",
        input=str(input_path),
        output=str(comparison_path),
    )
    assert command_source_ratings_compare_intervention(compare_args) == 0
    assert comparison_path.is_file()
    assert repository.state["phase"] == "intervention_pending"


def test_ensure_project_directories_creates_rating_layout_without_evidence(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    ensure_project_directories(settings)
    root = tmp_path / "data/news/source_ratings"
    assert (root / "profiles").is_dir()
    assert (root / "evidence").is_dir()
    assert (root / "preliminary").is_dir()
    assert (root / "final").is_dir()
    assert (root / "state/bootstrap").is_dir()
    assert (root / "logs").is_dir()
    assert not (root / "evidence/evidence.jsonl").exists()


def test_runtime_factory_is_inert_and_injects_stable_not_configured_providers(tmp_path: Path) -> None:
    runtime = build_source_rating_runtime(_settings(tmp_path))
    assert runtime.config.root == tmp_path / "data/news/source_ratings"
    assert runtime.repository is runtime.registry._repository
    assert runtime.updater._repository is runtime.repository
    assert runtime.updater._registry is runtime.registry
    assert isinstance(runtime.updater._evidence_provider, NotConfiguredEvidenceProvider)
    assert isinstance(runtime.updater._intervention_provider, NotConfiguredInterventionProvider)
    assert not (runtime.repository.root / "evidence/evidence.jsonl").exists()


def test_archive_runtime_injects_same_catalog_into_sync_and_provider(tmp_path: Path) -> None:
    runtime = build_source_rating_runtime(_archive_settings(tmp_path))
    assert runtime.config.evidence_provider_kind == "research_archive"
    assert runtime.archive_catalog is not None
    assert runtime.updater._profile_synchronizer is runtime.archive_catalog
    assert runtime.updater._evidence_provider._catalog is runtime.archive_catalog
    assert runtime.bootstrap_progress is runtime.archive_catalog.progress
    assert runtime.evidence_provider_configured is True


def test_rating_config_rejects_unknown_provider_kind(tmp_path: Path) -> None:
    settings = _archive_settings(tmp_path)
    settings.values["news_source_ratings"]["evidence_provider"]["kind"] = "web"
    with pytest.raises(ValueError, match="evidence_provider.kind"):
        build_source_rating_runtime(settings)


def test_rating_config_rejects_conflicting_legacy_provider_kind(tmp_path: Path) -> None:
    settings = _archive_settings(tmp_path)
    settings.values["news_source_ratings"]["evidence_provider_kind"] = "not_configured"
    with pytest.raises(ValueError, match="conflicts"):
        build_source_rating_runtime(settings)
    settings = _archive_settings(tmp_path)
    settings.values["news_source_ratings"]["kind"] = "not_configured"
    with pytest.raises(ValueError, match="conflicts"):
        build_source_rating_runtime(settings)


def test_archive_runtime_rejects_unsafe_archive_and_progress_paths(tmp_path: Path) -> None:
    settings = _archive_settings(tmp_path)
    settings.values["news_source_rating_archive"]["archive_root"] = "../outside"
    with pytest.raises(ValueError, match="archive_root.*inside"):
        build_source_rating_runtime(settings)
    settings = _archive_settings(tmp_path)
    settings.values["news_source_rating_archive"]["progress_root"] = str(tmp_path.parent / "outside-progress")
    with pytest.raises(ValueError, match="progress_root.*inside"):
        build_source_rating_runtime(settings)


def test_archive_factory_does_not_scan_or_call_provider(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args, **kwargs):
        raise AssertionError("archive phase called during factory construction")

    monkeypatch.setattr("pulsestock.news.source_rating_archive_catalog.ArchivePublisherCatalog.sync_profiles", fail)
    monkeypatch.setattr("pulsestock.news.source_rating_archive_provider.ArchiveSourceEvidenceProvider.refresh_public_evidence", fail)
    runtime = build_source_rating_runtime(_archive_settings(tmp_path))
    assert runtime.archive_catalog is not None
    assert not list(tmp_path.rglob("archive_publishers.generated.json"))
    assert not list(tmp_path.rglob("*.jsonl"))


def test_archive_update_success_progress_binds_readable_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    settings = _archive_settings(tmp_path)
    ensure_project_directories(settings)
    archive = tmp_path / "data/research/companies/sample/news"
    archive.mkdir(parents=True)
    (archive / "articles.jsonl").write_text(
        json.dumps({
            "publisher": "Reuters",
            "id": "article-1",
            "symbol": "ABC",
            "published_at_utc": "2026-08-01T00:00:00+00:00",
        }) + "\n",
        encoding="utf-8",
    )
    args = SimpleNamespace(_settings=settings, period="2026-08", force=True)
    assert command_source_ratings_update(args) == 0
    capsys.readouterr()
    progress_path = tmp_path / "data/news/source_ratings/state/bootstrap/2026-08.json"
    progress = json.loads(progress_path.read_text(encoding="utf-8"))
    assert progress["state"] == "preliminary_written"
    assert progress["period"] == "2026-08"
    assert progress["files_scanned"] == 1
    assert progress["rows_read"] == 1
    assert progress["source_count"] == 1
    assert progress["evidence_count"] == 2
    artifact = Path(progress["artifact_path"])
    assert artifact.is_file()
    snapshot = build_source_rating_runtime(settings).repository.read_preliminary(
        "2026-08", progress["run_id"]
    )
    assert snapshot.period == progress["period"]
    assert snapshot.run_id == progress["run_id"]
    assert snapshot.input_hash == progress["input_hash"]


def test_production_yaml_selects_archive_without_source_limit() -> None:
    values = yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
    assert values["news_source_ratings"]["evidence_provider"]["kind"] == "research_archive"
    assert "source_limit" not in values["news_source_rating_archive"]


def test_archive_runtime_explicit_pair_injection_wins_and_half_pair_is_rejected(tmp_path: Path) -> None:
    settings = _archive_settings(tmp_path)

    class Provider:
        provider = "explicit"

        def refresh_public_evidence(self, *args, **kwargs):
            return EvidenceRefreshResult(records=())

    class Synchronizer:
        def sync_profiles(self, *args, **kwargs):
            from pulsestock.news.source_rating_updater import ProfileSyncResult

            return ProfileSyncResult(complete=True, profile_count=0)

    provider = Provider()
    synchronizer = Synchronizer()
    runtime = build_source_rating_runtime(
        settings,
        evidence_provider=provider,
        profile_synchronizer=synchronizer,
    )
    assert runtime.updater._evidence_provider is provider
    assert runtime.updater._profile_synchronizer is synchronizer
    with pytest.raises(ValueError, match="archive provider/synchronizer"):
        build_source_rating_runtime(settings, evidence_provider=provider)


def test_archive_update_progress_writes_starting_and_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    states: list[tuple[str, dict[str, object]]] = []

    class Progress:
        def write(self, state: str, **fields: object) -> None:
            states.append((state, fields))

    class Updater:
        def refresh_preliminary(self, period: str, *, force: bool = False):
            return RunResult(period, "preliminary", "failed", "", message="archive scan failed")

    runtime = SimpleNamespace(
        config=SimpleNamespace(evidence_provider_kind="research_archive"),
        bootstrap_progress=Progress(),
        updater=Updater(),
        evidence_provider_configured=True,
    )
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.build_source_rating_runtime",
        lambda settings: runtime,
    )
    args = SimpleNamespace(_settings=_archive_settings(tmp_path), period="2026-08", force=False)
    assert command_source_ratings_update(args) == 1
    assert [state for state, _ in states] == ["starting", "failed"]
    assert states[-1][1]["message"] == "archive scan failed"


def test_inert_providers_fail_stably() -> None:
    with pytest.raises(RuntimeError, match="not configured"):
        NotConfiguredEvidenceProvider().refresh_public_evidence(
            "2026-08", (), deadline=None, timeout=1, rate_limit=1, cache_policy={}
        )
    with pytest.raises(RuntimeError, match="not configured"):
        NotConfiguredInterventionProvider().intervene(
            "2026-08", None, {}, deadline=None
        )


def test_runtime_rejects_invalid_rating_config(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.values["news_source_ratings"]["timezone"] = "Not/AZone"
    with pytest.raises(ValueError, match="timezone"):
        build_source_rating_runtime(settings)


def test_rating_config_provider_fields_round_trip_and_validate(tmp_path: Path) -> None:
    mapping = copy.deepcopy(_settings(tmp_path).section("news_source_ratings"))
    config = RatingConfig.from_mapping(mapping, project_root=tmp_path)
    assert config.request_timeout_seconds == 10
    assert config.cache_ttl_hours == 168
    assert config.max_staleness_days == 31
    assert config.per_host_requests_per_minute == 30
    assert config.max_retries == 2
    assert config.retry_backoff_seconds == (1, 4)
    assert config.retry_interval_minutes == 15
    assert config.allow_unrated_final is True
    assert config.provisional_always_queue is True
    assert config.unrated_always_queue is True
    assert config.inherited_channel_always_queue is True
    serialized = config.to_mapping()
    assert set(serialized["evidence_provider"]) == {
        "kind",
        "request_timeout_seconds",
        "cache_ttl_hours",
        "max_staleness_days",
        "per_host_requests_per_minute",
        "max_retries",
        "retry_backoff_seconds",
    }
    assert not {
        "default_max_adjustment",
        "low_confidence_threshold",
        "evidence_coverage_threshold",
        "new_source_periods",
        "reliability_delta_threshold",
        "influence_delta_threshold",
        "axis_conflict_gap",
        "evidence_conflict_gap",
        "request_timeout_seconds",
        "cache_ttl_hours",
        "max_staleness_days",
        "per_host_requests_per_minute",
        "max_retries",
        "retry_backoff_seconds",
        "retry_interval_minutes",
        "provisional_always_queue",
        "unrated_always_queue",
        "inherited_channel_always_queue",
    } & serialized.keys()
    assert set(serialized["intervention"]) == {
        "default_max_adjustment",
        "low_confidence_threshold",
        "evidence_coverage_threshold",
        "new_source_periods",
        "reliability_delta_threshold",
        "influence_delta_threshold",
        "axis_conflict_gap",
        "evidence_conflict_gap",
        "retry_interval_minutes",
        "provisional_always_queue",
        "unrated_always_queue",
        "inherited_channel_always_queue",
    }
    restored = RatingConfig.from_mapping(serialized, project_root=tmp_path)
    assert restored.to_mapping() == serialized

    nested_edit = copy.deepcopy(serialized)
    nested_edit["evidence_provider"]["request_timeout_seconds"] = 11
    nested_edit["intervention"]["retry_interval_minutes"] = 7
    nested_edit["intervention"]["provisional_always_queue"] = False
    nested_restored = RatingConfig.from_mapping(nested_edit, project_root=tmp_path)
    assert nested_restored.request_timeout_seconds == 11
    assert nested_restored.retry_interval_minutes == 7
    assert nested_restored.provisional_always_queue is False

    legacy = copy.deepcopy(mapping)
    for field in (
        "request_timeout_seconds",
        "cache_ttl_hours",
        "max_staleness_days",
        "per_host_requests_per_minute",
        "max_retries",
        "retry_backoff_seconds",
    ):
        legacy[field] = legacy["evidence_provider"].pop(field)
    for field in (
        "default_max_adjustment",
        "low_confidence_threshold",
        "evidence_coverage_threshold",
        "new_source_periods",
        "reliability_delta_threshold",
        "influence_delta_threshold",
        "axis_conflict_gap",
        "evidence_conflict_gap",
        "retry_interval_minutes",
        "provisional_always_queue",
        "unrated_always_queue",
        "inherited_channel_always_queue",
    ):
        legacy[field] = legacy["intervention"].pop(field)
    legacy_restored = RatingConfig.from_mapping(legacy, project_root=tmp_path)
    assert legacy_restored.to_mapping() == serialized

    provider_conflict = copy.deepcopy(mapping)
    provider_conflict["request_timeout_seconds"] = 11
    with pytest.raises(ValueError, match="evidence_provider.request_timeout_seconds"):
        RatingConfig.from_mapping(provider_conflict, project_root=tmp_path)
    intervention_conflict = copy.deepcopy(mapping)
    intervention_conflict["retry_interval_minutes"] = 7
    with pytest.raises(ValueError, match="intervention.retry_interval_minutes"):
        RatingConfig.from_mapping(intervention_conflict, project_root=tmp_path)

    unknown_provider = copy.deepcopy(mapping)
    unknown_provider["evidence_provider"]["unexpected"] = True
    with pytest.raises(ValueError, match="evidence_provider.*unknown"):
        RatingConfig.from_mapping(unknown_provider, project_root=tmp_path)
    unknown_intervention = copy.deepcopy(mapping)
    unknown_intervention["intervention"]["unexpected"] = True
    with pytest.raises(ValueError, match="intervention.*unknown"):
        RatingConfig.from_mapping(unknown_intervention, project_root=tmp_path)

    for field, value in (
        ("request_timeout_seconds", 0),
        ("cache_ttl_hours", 0),
        ("max_staleness_days", 0),
        ("per_host_requests_per_minute", 0),
        ("max_retries", -1),
        ("retry_interval_minutes", 0),
    ):
        invalid = copy.deepcopy(mapping)
        if field == "retry_interval_minutes":
            invalid["intervention"][field] = value
        else:
            invalid["evidence_provider"][field] = value
        with pytest.raises((TypeError, ValueError), match=field):
            RatingConfig.from_mapping(invalid, project_root=tmp_path)
    invalid_backoff = copy.deepcopy(mapping)
    invalid_backoff["evidence_provider"]["retry_backoff_seconds"] = [1, True]
    with pytest.raises((TypeError, ValueError), match="retry_backoff_seconds"):
        RatingConfig.from_mapping(invalid_backoff, project_root=tmp_path)
    invalid_bool = copy.deepcopy(mapping)
    invalid_bool["allow_unrated_final"] = "true"
    with pytest.raises((TypeError, ValueError), match="allow_unrated_final"):
        RatingConfig.from_mapping(invalid_bool, project_root=tmp_path)


def test_updater_reads_provider_bounds_from_rating_config(tmp_path: Path) -> None:
    calls = []

    class Probe:
        def refresh_public_evidence(self, period, profiles, **kwargs):
            calls.append(kwargs)
            return EvidenceRefreshResult(records=())

    settings = _settings(tmp_path)
    runtime = build_source_rating_runtime(settings, evidence_provider=Probe())
    result = runtime.updater._call_evidence_provider(
        "2026-08", (), datetime(2026, 8, 1, tzinfo=timezone.utc)
    )
    assert result.records == ()
    assert len(calls) == 1
    assert calls[0]["deadline"].astimezone(timezone.utc) == datetime(
        2026, 8, 1, 1, 0, tzinfo=timezone.utc
    )
    assert calls[0]["timeout"] == 10.0
    assert calls[0]["rate_limit"] == 30
    assert calls[0]["cache_policy"] == {
        "ttl_hours": 168,
        "max_staleness_days": 31,
        "max_retries": 2,
        "retry_backoff_seconds": [1, 4],
        "policy": "refresh",
    }


def test_factory_wires_rating_retry_interval_to_scheduler(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.values["news_source_ratings"]["intervention"]["retry_interval_minutes"] = 7
    runtime = build_source_rating_runtime(settings)
    assert runtime.config.retry_interval_minutes == 7
    assert runtime.scheduler._retry_minutes == 7


@pytest.mark.parametrize("root", ["../outside", None])
def test_ensure_project_directories_validates_rating_root_before_news_side_effect(
    tmp_path: Path, root: str | None
) -> None:
    settings = _settings(tmp_path)
    settings.values["news_source_ratings"]["root"] = root
    before = sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    )
    with pytest.raises((TypeError, ValueError), match="root"):
        ensure_project_directories(settings)
    after = sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    )
    assert after == before
    assert not (tmp_path / "data/news/source_ratings").exists()
    if root is not None:
        assert not (tmp_path.parent / "outside").exists()


def test_ensure_project_directories_rejects_absolute_root_outside_project(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    outside = tmp_path.parent / "absolute-outside"
    settings.values["news_source_ratings"]["root"] = str(outside)
    before = sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    )
    with pytest.raises(ValueError, match="inside project root"):
        ensure_project_directories(settings)
    after = sorted(
        path.relative_to(tmp_path).as_posix() for path in tmp_path.rglob("*")
    )
    assert after == before
    assert not outside.exists()


def test_status_handler_returns_json_without_snapshot_artifact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _settings(tmp_path)
    ensure_project_directories(settings)
    args = build_parser().parse_args(["source-ratings", "status", "--period", "2026-08"])
    args._settings = settings
    assert command_source_ratings_status(args) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["enabled"] is True
    assert payload["requested_period"] == "2026-08"
    assert payload["latest_manifest"] is None
    assert payload["run_state"] is None
    assert payload["intervention_state"] is None
    assert not list((tmp_path / "data/news/source_ratings/preliminary").glob("*"))


def _write_prior_profile(settings: Settings) -> None:
    root = settings.path("data/news/source_ratings")
    (root / "profiles").mkdir(parents=True, exist_ok=True)
    reliability = {
        key: 50
        for key in (
            "historical_factual_accuracy",
            "corrections_transparency",
            "sourcing_quality",
            "editorial_standards",
            "ownership_funding_disclosure",
            "editorial_independence",
            "timeliness_update_quality",
        )
    }
    influence = {
        key: 50
        for key in (
            "audience_reach",
            "distribution_breadth",
            "citation_syndication",
            "agenda_setting_pickup",
            "availability_continuity",
            "public_engagement",
        )
    }
    basis = {
        **{key: "provisional_category_prior" for key in reliability},
        **{key: "provisional_category_prior" for key in influence},
    }
    profile = SourceProfile(
        source_id="prior",
        name="Prior",
        reliability_dimensions=reliability,
        influence_dimensions=influence,
        observation_basis=basis,
    )
    (root / "profiles/prior.json").write_text(
        json.dumps(profile.to_mapping()), encoding="utf-8"
    )


def test_update_without_provider_fails_before_updater_and_never_networks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    ensure_project_directories(settings)
    _write_prior_profile(settings)
    calls = {"network": 0}
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *args, **kwargs: calls.__setitem__("network", calls["network"] + 1),
    )
    args = SimpleNamespace(_settings=settings, period="2026-08", force=False)
    assert command_source_ratings_update(args) == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "failed"
    assert "not configured" in payload["message"].lower()
    assert calls["network"] == 0


def test_intervene_rejects_malformed_or_unbound_input(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    malformed = tmp_path / "malformed.json"
    malformed.write_text("{}", encoding="utf-8")
    args = SimpleNamespace(_settings=settings, period="2026-08", input=str(malformed))
    with pytest.raises((TypeError, ValueError), match="InterventionResult|missing"):
        command_source_ratings_intervene(args)
    with pytest.raises((TypeError, ValueError), match="InterventionResult|missing"):
        _read_intervention_file(malformed)

    wrong_period = tmp_path / "wrong-period.json"
    wrong_period.write_text(
        json.dumps(
            InterventionResult(
                period="2026-07",
                decisions={},
                completed_at=datetime(2026, 7, 31, tzinfo=timezone.utc),
                provider="file",
                complete=False,
                preliminary_run_id="run",
                preliminary_input_hash="a" * 64,
                methodology_version="v1",
            ).to_mapping()
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="period"):
        command_source_ratings_intervene(
            SimpleNamespace(_settings=settings, period="2026-08", input=str(wrong_period))
        )


@dataclass
class _FakeUpdater:
    intervened: int = 0
    published: int = 0

    def intervene(self, *args, **kwargs):
        self.intervened += 1
        return SimpleNamespace(
            status="success",
            to_mapping=lambda: {"phase": "intervention", "status": "success"},
        )

    def publish_final(self, *args, **kwargs):
        self.published += 1
        return SimpleNamespace(
            status="success",
            to_mapping=lambda: {"phase": "publish", "status": "success"},
        )


def test_publish_does_not_intervene_and_intervene_does_not_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path)
    updater = _FakeUpdater()
    runtime = SimpleNamespace(updater=updater)
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli.build_source_rating_runtime",
        lambda settings: runtime,
    )
    monkeypatch.setattr(
        "pulsestock.news.source_rating_cli._read_intervention_file",
        lambda path: SimpleNamespace(period="2026-08"),
    )
    publish_args = SimpleNamespace(_settings=settings, period="2026-08", input="result.json")
    intervene_args = SimpleNamespace(_settings=settings, period="2026-08", input="result.json")
    assert command_source_ratings_publish(publish_args) == 0
    assert updater.published == 1 and updater.intervened == 0
    assert command_source_ratings_intervene(intervene_args) == 0
    assert updater.intervened == 1 and updater.published == 1


def test_runtime_factory_does_not_call_phase_methods(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pulsestock.news.source_rating_repository import SourceRatingRepository
    from pulsestock.news.source_rating_scheduler import MonthlyRatingScheduler
    from pulsestock.news.source_rating_service import SourceRatingRegistry

    def fail(*args, **kwargs):
        raise AssertionError("phase method called during construction")

    monkeypatch.setattr(SourceRatingRepository, "ensure_layout", fail)
    monkeypatch.setattr(SourceRatingRepository, "read_latest_manifest", fail)
    monkeypatch.setattr(SourceRatingRegistry, "reload_if_changed", fail)
    monkeypatch.setattr(MonthlyRatingScheduler, "tick", fail)
    runtime = build_source_rating_runtime(_settings(tmp_path))
    assert runtime.scheduler._updater is runtime.updater


def test_import_keeps_threads_and_network_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    import urllib.request
    import pulsestock.news as news

    before = list(threading.enumerate())
    network_calls = []
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *args, **kwargs: network_calls.append(args),
    )
    importlib.reload(news)
    after = list(threading.enumerate())
    assert [thread.ident for thread in after] == [thread.ident for thread in before]
    assert network_calls == []
