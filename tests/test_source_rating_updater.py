from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event, Thread

import pytest

import pulsestock.news.source_rating_updater as updater_module
from pulsestock.news.source_rating_models import (
    EvidenceRecord,
    RatingConfig,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
)
from pulsestock.news.source_rating_repository import RepositoryError, SourceRatingRepository
from pulsestock.news.source_rating_service import SourceRatingRegistry
from pulsestock.news.source_rating_updater import (
    EvidenceRefreshResult,
    InterventionResult,
    ProfileSyncResult,
    RunResult,
    SourceInterventionDecision,
    SourceRatingUpdater,
)


UTC = timezone.utc
NOW = datetime(2026, 8, 18, 12, tzinfo=UTC)
REL = (
    "historical_factual_accuracy",
    "corrections_transparency",
    "sourcing_quality",
    "editorial_standards",
    "ownership_funding_disclosure",
    "editorial_independence",
    "timeliness_update_quality",
)
INF = (
    "audience_reach",
    "distribution_breadth",
    "citation_syndication",
    "agenda_setting_pickup",
    "availability_continuity",
    "public_engagement",
)


def _config(tmp_path: Path, **kwargs: object) -> RatingConfig:
    return RatingConfig(root=tmp_path / "ratings", project_root=tmp_path, **kwargs)


def _profile(source_id: str, *, parent: str | None = None, channel: str | None = None) -> SourceProfile:
    return SourceProfile(source_id=source_id, name=source_id, parent_source_id=parent, channel=channel)


def _evidence(source_id: str, evidence_id: str, period: str = "2026-08") -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=evidence_id,
        source_id=source_id,
        period=period,
        dimensions={name: Decimal("80") for name in REL} | {name: Decimal("40") for name in INF},
        reference=f"ref:{evidence_id}",
        observed_at=NOW,
    )


def _archive_evidence(
    source_id: str,
    evidence_id: str,
    *,
    value: str = "80",
    reference: str | None = None,
    period: str = "2026-08",
) -> EvidenceRecord:
    score = Decimal(value)
    return EvidenceRecord(
        evidence_id=evidence_id,
        source_id=source_id,
        period=period,
        dimensions={name: score for name in REL} | {name: score for name in INF},
        evidence_type="archive_distribution_proxy",
        metadata={"provider": "research_archive"},
        reference=reference or f"archive://{evidence_id}",
        observed_at=NOW,
    )


def _record(source_id: str, period: str = "2026-08", *, unrated: bool = False) -> RatingRecord:
    return RatingRecord(
        source_id=source_id,
        period=period,
        reliability_score=None if unrated else Decimal("80"),
        influence_score=None if unrated else Decimal("40"),
        reliability_dimensions={name: None if unrated else Decimal("80") for name in REL},
        influence_dimensions={name: None if unrated else Decimal("40") for name in INF},
        confidence=Decimal("0.80"),
        coverage=Decimal("0.80"),
        tier=None if unrated else "B",
        evidence_count=1,
        periods_observed=1,
        unrated=unrated,
        as_of=NOW,
    )


class FakeEvidenceProvider:
    def __init__(self, result: EvidenceRefreshResult, calls: list[str]) -> None:
        self.result = result
        self.calls = calls

    def refresh_public_evidence(self, period, source_profiles, *, deadline, timeout, rate_limit, cache_policy):
        self.calls.append("evidence")
        return self.result


class FakeInterventionProvider:
    def __init__(self, result: InterventionResult, calls: list[str]) -> None:
        self.result = result
        self.calls = calls

    def intervene(self, period, snapshot, queue, *, deadline):
        self.calls.append("intervention")
        return self.result


class FakeSynchronizer:
    def __init__(self, callback):
        self.callback = callback

    def sync_profiles(self, period, *, deadline):
        self.callback()
        return ProfileSyncResult(complete=True, profile_count=1)


class FailedSynchronizer:
    def sync_profiles(self, period, *, deadline):
        raise RuntimeError("profile synchronization failed")


class RecordingRepository(SourceRatingRepository):
    def __init__(self, root: Path, calls: list[str]) -> None:
        super().__init__(root)
        self.calls = calls

    def load_profiles(self):
        self.calls.append("profiles")
        return super().load_profiles()

    def load_evidence(self, period):
        self.calls.append("load_evidence")
        return super().load_evidence(period)

    def append_evidence(self, records):
        self.calls.append("append_evidence")
        return super().append_evidence(records)

    def write_preliminary(self, snapshot):
        self.calls.append("write_preliminary")
        return super().write_preliminary(snapshot)


def _updater(tmp_path: Path, profiles: tuple[SourceProfile, ...], evidence_result: EvidenceRefreshResult | None = None, *, calls: list[str] | None = None, intervention_provider=None, profile_synchronizer=None) -> SourceRatingUpdater:
    calls = [] if calls is None else calls
    config = _config(tmp_path)
    repository = RecordingRepository(config.root, calls)
    repository.ensure_layout()
    for index, profile in enumerate(profiles):
        (repository.profiles_dir / f"{index}.json").write_text(json.dumps(profile.to_mapping()), encoding="utf-8")
    evidence_provider = FakeEvidenceProvider(evidence_result or EvidenceRefreshResult(records=(_evidence("a", "e1"),)), calls)
    registry = SourceRatingRegistry(repository)
    return SourceRatingUpdater(config, repository, registry, evidence_provider, intervention_provider, clock=lambda: NOW, owner="test-owner", profile_synchronizer=profile_synchronizer)


def _archive_updater(
    tmp_path: Path,
    *,
    persisted: tuple[EvidenceRecord, ...],
    refreshed: tuple[EvidenceRecord, ...],
) -> tuple[SourceRatingUpdater, SourceRatingRepository]:
    config = _config(tmp_path)
    repository = SourceRatingRepository(config.root)
    repository.ensure_layout()
    profile = _profile("source-a")
    (repository.profiles_dir / "0.json").write_text(json.dumps(profile.to_mapping()), encoding="utf-8")
    repository.append_evidence(persisted)

    class ArchiveProvider:
        provider = "research_archive"

        def refresh_public_evidence(self, period, source_profiles, **kwargs):
            return EvidenceRefreshResult(records=refreshed)

    registry = SourceRatingRegistry(repository)
    updater = SourceRatingUpdater(
        config,
        repository,
        registry,
        ArchiveProvider(),
        clock=lambda: NOW,
        owner="test-owner",
    )
    return updater, repository


def _mutable_archive_updater(
    tmp_path: Path,
) -> tuple[SourceRatingUpdater, SourceRatingRepository, object]:
    config = _config(tmp_path)
    repository = SourceRatingRepository(config.root)
    repository.ensure_layout()
    profile = _profile("source-a")
    (repository.profiles_dir / "0.json").write_text(json.dumps(profile.to_mapping()), encoding="utf-8")

    class MutableArchiveProvider:
        provider = "research_archive"

        def __init__(self) -> None:
            self.corpus = "corpus-a"

        def set_corpus(self, corpus: str) -> None:
            self.corpus = corpus

        def refresh_public_evidence(self, period, source_profiles, **kwargs):
            return EvidenceRefreshResult(
                records=(
                    _archive_evidence(
                        "source-a",
                        f"archive-{self.corpus}",
                        reference=f"archive://{self.corpus}",
                    ),
                )
            )

    provider = MutableArchiveProvider()
    registry = SourceRatingRegistry(repository)
    updater = SourceRatingUpdater(
        config,
        repository,
        registry,
        provider,
        clock=lambda: NOW,
        owner="test-owner",
    )
    return updater, repository, provider


def _snapshot_references(repository: SourceRatingRepository, snapshot: RatingSnapshot) -> set[str]:
    latest: dict[str, EvidenceRecord] = {}
    for evidence in repository.load_evidence(snapshot.period):
        if evidence.source_id in snapshot.records and evidence.evidence_id:
            latest[evidence.evidence_id] = evidence
    return {evidence.reference for evidence in latest.values() if evidence.reference}


def test_profile_synchronizer_runs_under_lease_before_profiles_are_loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[str] = []
    synchronizer = FakeSynchronizer(lambda: events.append("sync"))
    updater = _updater(tmp_path, profiles=(), profile_synchronizer=synchronizer)
    monkeypatch.setattr(updater._repository, "load_profiles", lambda: events.append("load") or (_profile("a"),))
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "success"
    assert events[:2] == ["sync", "load"]


def test_profile_synchronizer_failure_writes_failed_state_and_releases_lease(tmp_path: Path) -> None:
    updater = _updater(tmp_path, profiles=(), profile_synchronizer=FailedSynchronizer())
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "failed"
    assert updater._repository.read_run_state("2026-08")["phase"] == "preliminary"
    assert updater._repository.acquire_period_lease("2026-08", "next", ttl_seconds=60)


def test_result_mappings_are_deterministic_and_frozen(tmp_path: Path) -> None:
    result = EvidenceRefreshResult(records=(_evidence("a", "e1"),), failures=({"code": "timeout"},), cached_count=1)
    restored = EvidenceRefreshResult.from_mapping(result.to_mapping())
    assert restored.to_mapping() == result.to_mapping()
    with pytest.raises((AttributeError, TypeError)):
        result.cached_count = 2


def test_preliminary_refresh_calls_provider_before_scoring_and_persists_queue(tmp_path: Path) -> None:
    calls: list[str] = []
    updater = _updater(
        tmp_path,
        (_profile("parent"), _profile("child", parent="parent", channel="wire")),
        EvidenceRefreshResult(records=(_evidence("parent", "e1"), _evidence("child", "e2")), failures=({"source_id": "child", "error": "partial"},)),
        calls=calls,
    )
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "success"
    assert calls.index("evidence") < calls.index("write_preliminary")
    assert (updater._repository.root / "state/intervention/2026-08.json").exists()
    assert updater._repository.read_latest_manifest() is None
    state = updater._repository.read_intervention_state("2026-08")
    assert state and state["phase"] == "intervention_pending"
    assert set(state["queue"]) == {"child", "parent"}


def test_preliminary_failure_is_all_or_nothing_and_releases_lease(tmp_path: Path) -> None:
    calls: list[str] = []
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(), failures=()), calls=calls)
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "failed"
    assert not list(updater._repository.preliminary_dir.glob("*.json"))
    assert not list(updater._repository.locks_dir.glob("*.lock"))


def test_preliminary_same_input_is_idempotent_unless_forced(tmp_path: Path) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    first = updater.refresh_preliminary("2026-08", now=NOW)
    second = updater.refresh_preliminary("2026-08", now=NOW)
    forced = updater.refresh_preliminary("2026-08", now=NOW, force=True)
    assert first.status == second.status == forced.status == "success"
    assert second.idempotent is True
    assert forced.idempotent is False


def test_idempotent_preliminary_run_state_preserves_profile_sync_details(tmp_path: Path) -> None:
    sync_result = ProfileSyncResult(
        complete=True,
        profile_count=1,
        failures=({"source_id": "b", "error": "partial"},),
        metadata={"catalog": "archive", "scanned": 3},
    )

    class FixedSynchronizer:
        def sync_profiles(self, period, *, deadline):
            return sync_result

    updater = _updater(
        tmp_path,
        (_profile("a"),),
        EvidenceRefreshResult(records=(_evidence("a", "e1"),)),
        profile_synchronizer=FixedSynchronizer(),
    )
    first = updater.refresh_preliminary("2026-08", now=NOW)
    assert first.status == "success"
    second = updater.refresh_preliminary("2026-08", now=NOW)
    assert second.status == "success" and second.idempotent is True
    state = updater._repository.read_run_state("2026-08")
    assert state and state["profile_sync"]["failures"] == [{"error": "partial", "source_id": "b"}]
    assert state["profile_sync"]["metadata"] == {"catalog": "archive", "scanned": 3}


def test_archive_stale_refresh_never_returns_idempotent_success(tmp_path: Path) -> None:
    class ArchiveProvider:
        provider = "research_archive"

        def __init__(self) -> None:
            self.stale = False

        def refresh_public_evidence(self, period, source_profiles, **kwargs):
            if self.stale:
                raise RuntimeError("stale archive corpus")
            return EvidenceRefreshResult(records=(_evidence("a", "archive-current"),))

    provider = ArchiveProvider()
    updater = _updater(tmp_path, (_profile("a"),))
    updater._evidence_provider = provider
    assert updater.refresh_preliminary("2026-08", now=NOW).status == "success"
    provider.stale = True
    for force in (False, True):
        result = updater.refresh_preliminary("2026-08", now=NOW, force=force)
        assert result.status == "failed"
        assert "stale" in result.message


def test_archive_changed_batch_supersedes_historic_values(tmp_path: Path) -> None:
    class BatchProvider:
        provider = "research_archive"

        def __init__(self) -> None:
            self.batch = 0

        def refresh_public_evidence(self, period, source_profiles, **kwargs):
            self.batch += 1
            value = Decimal("10") if self.batch == 1 else Decimal("90")
            dimensions = {name: value for name in REL} | {name: value for name in INF}
            return EvidenceRefreshResult(records=(replace(_evidence("a", f"archive-{self.batch}"), dimensions=dimensions, evidence_type="archive_distribution_proxy", metadata={"provider": "research_archive"}),))

    provider = BatchProvider()
    updater = _updater(tmp_path, (_profile("a"),))
    updater._evidence_provider = provider
    assert updater.refresh_preliminary("2026-08", now=NOW).status == "success"
    second = updater.refresh_preliminary("2026-08", now=NOW, force=True)
    assert second.status == "success"
    snapshot = updater._repository.read_preliminary("2026-08", second.run_id)
    assert snapshot.records["a"].reliability_score == Decimal("90")


def test_archive_refresh_uses_returned_same_id_record_not_persisted_object(tmp_path: Path) -> None:
    old = _archive_evidence("source-a", "archive-prior-stable", value="55", reference="archive://old")
    new = _archive_evidence("source-a", "archive-prior-stable", value="82", reference="archive://new")
    updater, repository = _archive_updater(tmp_path, persisted=(old,), refreshed=(new,))
    result = updater.refresh_preliminary("2026-08", force=True)
    snapshot = repository.read_preliminary("2026-08", result.run_id)
    assert snapshot.records["source-a"].reliability_score_raw != Decimal("55.00")
    assert "archive://new" in _snapshot_references(repository, snapshot)
    assert "archive://old" not in _snapshot_references(repository, snapshot)


def test_archive_changed_corpus_then_unchanged_refresh_is_idempotent(tmp_path: Path) -> None:
    updater, repository, provider = _mutable_archive_updater(tmp_path)
    first = updater.refresh_preliminary("2026-08", force=True)
    provider.set_corpus("corpus-b")
    second = updater.refresh_preliminary("2026-08", force=True)
    third = updater.refresh_preliminary("2026-08")
    assert first.run_id != second.run_id
    assert third.status == "success"
    assert third.idempotent is True
    assert third.run_id == second.run_id
    assert len(tuple(repository.preliminary_dir.glob("2026-08-*.json"))) == 2


def _intervention_result(period: str, snapshot: RatingSnapshot, *, source_id: str = "a", reliability: str = "3", influence: str = "-2", **kwargs) -> InterventionResult:
    decision = SourceInterventionDecision(
        source_id=source_id,
        reliability_adjustment=Decimal(reliability),
        influence_adjustment=Decimal(influence),
        reason="review",
        evidence_references=("ref:e1",),
        decided_at=NOW,
        executor="human",
        provider="fake",
        method_version="m1",
        **kwargs,
    )
    return InterventionResult(
        period=period,
        decisions={source_id: decision},
        completed_at=NOW,
        provider="fake",
        complete=True,
        preliminary_run_id=snapshot.run_id,
        preliminary_input_hash=snapshot.input_hash,
        methodology_version=snapshot.methodology_version,
    )


def _bound_intervention_result(
    snapshot: RatingSnapshot,
    decisions: dict[str, SourceInterventionDecision],
    *,
    period: str = "2026-08",
    provider: str = "fake",
    complete: bool = True,
    completed_at: datetime = NOW,
    preliminary_run_id: str | None = None,
    preliminary_input_hash: str | None = None,
    methodology_version: str | None = None,
) -> InterventionResult:
    return InterventionResult(
        period=period,
        decisions=decisions,
        completed_at=completed_at,
        provider=provider,
        complete=complete,
        preliminary_run_id=snapshot.run_id if preliminary_run_id is None else preliminary_run_id,
        preliminary_input_hash=snapshot.input_hash if preliminary_input_hash is None else preliminary_input_hash,
        methodology_version=snapshot.methodology_version if methodology_version is None else methodology_version,
    )


def test_intervention_requires_exact_queued_decisions_and_preserves_preliminary(tmp_path: Path) -> None:
    calls: list[str] = []
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)), calls=calls)
    preliminary = updater.refresh_preliminary("2026-08", now=NOW)
    snapshot = updater._repository.read_preliminary("2026-08", preliminary.run_id)
    provider = FakeInterventionProvider(_intervention_result("2026-08", snapshot), calls)
    updater._intervention_provider = provider
    result = updater.intervene("2026-08", now=NOW)
    assert result.status == "success"
    assert calls[-1] == "intervention"
    assert updater._repository.read_preliminary("2026-08", preliminary.run_id).to_mapping() == snapshot.to_mapping()


def test_final_publish_applies_adjustments_recomputes_tier_and_preserves_raw(tmp_path: Path) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    preliminary = updater.refresh_preliminary("2026-08", now=NOW)
    snapshot = updater._repository.read_preliminary("2026-08", preliminary.run_id)
    intervention = _intervention_result("2026-08", snapshot, reliability="10", influence="-10")
    published = updater.publish_final("2026-08", now=NOW, intervention_result=intervention)
    assert published.status == "success"
    manifest = updater._repository.read_latest_manifest()
    final = updater._repository.read_snapshot(updater._repository.root / manifest.artifact_path)
    record = final.records["a"]
    assert record.reliability_score_raw == snapshot.records["a"].reliability_score_raw
    assert record.reliability_score == Decimal("90.00")
    assert record.influence_score == Decimal("30.00")
    assert record.tier == "A"
    assert record.intervention_reasons


def test_unrated_axes_accept_only_zero_adjustment(tmp_path: Path) -> None:
    updater = _updater(
        tmp_path,
        (_profile("a"),),
        EvidenceRefreshResult(
            records=(
                EvidenceRecord(
                    evidence_id="e1",
                    source_id="a",
                    period="2026-08",
                    observation_basis="unrated",
                    dimensions={},
                    observed_at=NOW,
                ),
            )
        ),
    )
    preliminary = updater.refresh_preliminary("2026-08", now=NOW)
    snapshot = updater._repository.read_preliminary("2026-08", preliminary.run_id)
    bad = _intervention_result("2026-08", snapshot, reliability="1", influence="0")
    assert updater.publish_final("2026-08", now=NOW, intervention_result=bad).status == "failed"


def test_publish_rejects_unrated_final_when_config_disallows_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, preliminary, snapshot = _prepared_intervention(tmp_path)
    updater._config = _config(tmp_path, allow_unrated_final=False)
    unrated = RatingRecord(
        source_id="a",
        period=snapshot.period,
        reliability_score=None,
        influence_score=None,
        reliability_dimensions={name: None for name in REL},
        influence_dimensions={name: None for name in INF},
        confidence=Decimal("0.30"),
        coverage=Decimal("0"),
        evidence_count=0,
        periods_observed=0,
        unrated=True,
        as_of=NOW,
    )
    unrated_snapshot = RatingSnapshot(
        period=snapshot.period,
        status="preliminary",
        generation=snapshot.generation,
        methodology_version=snapshot.methodology_version,
        run_id=snapshot.run_id,
        evaluated_at=snapshot.evaluated_at,
        input_hash=snapshot.input_hash,
        records={"a": unrated},
        metadata=snapshot.metadata,
    )
    monkeypatch.setattr(
        updater,
        "_load_preliminary_from_state",
        lambda period, state: (unrated_snapshot, preliminary.artifact_path),
    )
    intervention = _intervention_result("2026-08", unrated_snapshot, reliability="0", influence="0")
    result = updater.publish_final("2026-08", now=NOW, intervention_result=intervention)
    assert result.status == "failed"
    assert updater._repository.read_latest_manifest() is None


def test_repository_intervention_state_round_trip_and_strict_json(tmp_path: Path) -> None:
    repository = SourceRatingRepository(tmp_path / "ratings")
    state = {"phase": "intervention_pending", "queue": {"a": ["reason"]}}
    repository.write_intervention_state("2026-08", state)
    assert repository.read_intervention_state("2026-08") == state
    with pytest.raises(RepositoryError):
        repository.write_intervention_state("2026-08", {"bad": object()})


def test_preliminary_provider_failures_are_recorded_for_legal_profiles(tmp_path: Path) -> None:
    updater = _updater(
        tmp_path,
        (_profile("a"),),
        EvidenceRefreshResult(records=(_evidence("a", "e1"),), failures=({"source_id": "b", "error": "timeout"},)),
    )
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "success"
    state = updater._repository.read_run_state("2026-08")
    assert state and state["provider_failures"] == [{"error": "timeout", "source_id": "b"}]


def test_preliminary_scoring_computes_parent_before_child(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = _updater(
        tmp_path,
        (_profile("parent"), _profile("child", parent="parent", channel="wire")),
        EvidenceRefreshResult(records=(_evidence("parent", "e1"), _evidence("child", "e2"))),
    )
    order: list[str] = []
    original = updater_module.compute_source_rating

    def recording(profile, evidence, config, *, parent_rating=None):
        order.append(profile.source_id)
        return original(profile, evidence, config, parent_rating=parent_rating)

    monkeypatch.setattr(updater_module, "compute_source_rating", recording)
    assert updater.refresh_preliminary("2026-08", now=NOW).status == "success"
    assert order == ["parent", "child"]


@pytest.mark.parametrize("failure_stage", ["provider", "append", "compute"])
def test_preliminary_exception_paths_release_period_lease(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_stage: str) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    if failure_stage == "provider":
        def raise_provider(*args, **kwargs):
            raise RuntimeError("provider exploded")
        monkeypatch.setattr(updater._evidence_provider, "refresh_public_evidence", raise_provider)
    elif failure_stage == "append":
        def raise_append(records):
            raise RepositoryError("append exploded")
        monkeypatch.setattr(updater._repository, "append_evidence", raise_append)
    else:
        def raise_compute(*args, **kwargs):
            raise ValueError("compute exploded")
        monkeypatch.setattr(updater_module, "compute_source_rating", raise_compute)
    result = updater.refresh_preliminary("2026-08", now=NOW)
    assert result.status == "failed"
    assert not list(updater._repository.locks_dir.glob("*.lock"))


def test_force_refresh_creates_new_run_and_keeps_old_preliminary_immutable(tmp_path: Path) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    first = updater.refresh_preliminary("2026-08", now=NOW)
    old_path = first.artifact_path
    old_bytes = old_path.read_bytes()
    forced = updater.refresh_preliminary("2026-08", now=NOW, force=True)
    assert forced.status == "success" and forced.run_id != first.run_id
    assert old_path.read_bytes() == old_bytes
    assert old_path != forced.artifact_path
    assert len(list(updater._repository.preliminary_dir.glob("*.json"))) == 2


def _prepared_intervention(tmp_path: Path) -> tuple[SourceRatingUpdater, RunResult, RatingSnapshot]:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    preliminary = updater.refresh_preliminary("2026-08", now=NOW)
    snapshot = updater._repository.read_preliminary("2026-08", preliminary.run_id)
    return updater, preliminary, snapshot


@pytest.mark.parametrize("kind", ["missing", "extra", "period", "provider", "incomplete"])
def test_intervention_rejects_non_exact_provider_results(tmp_path: Path, kind: str) -> None:
    updater, preliminary, snapshot = _prepared_intervention(tmp_path)
    valid = _intervention_result("2026-08", snapshot)
    if kind == "missing":
        result = _bound_intervention_result(snapshot, {}, provider="fake")
    elif kind == "extra":
        extra = SourceInterventionDecision("extra", Decimal("0"), Decimal("0"), "review", ("ref:e1",), NOW, "human", "fake", "m1")
        result = _bound_intervention_result(snapshot, {"a": valid.decisions["a"], "extra": extra}, provider="fake")
    elif kind == "period":
        result = _bound_intervention_result(snapshot, dict(valid.decisions), period="2026-07", provider="fake")
    elif kind == "provider":
        mismatch = SourceInterventionDecision("a", Decimal("3"), Decimal("-2"), "review", ("ref:e1",), NOW, "human", "other", "m1")
        result = _bound_intervention_result(snapshot, {"a": mismatch}, provider="other")
    else:
        result = _bound_intervention_result(snapshot, dict(valid.decisions), provider="fake", complete=False)
    provider = FakeInterventionProvider(result, [])
    provider.provider = "fake"
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "failed"
    assert updater._repository.read_preliminary("2026-08", preliminary.run_id).to_mapping() == snapshot.to_mapping()


def test_intervention_rejects_naive_completion_and_decision_timestamps(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    result = _intervention_result("2026-08", snapshot)
    object.__setattr__(result, "completed_at", datetime(2026, 8, 18, 12))
    object.__setattr__(result.decisions["a"], "decided_at", datetime(2026, 8, 18, 12))
    assert updater.intervene("2026-08", provider=FakeInterventionProvider(result, []), now=NOW).status == "failed"


@pytest.mark.parametrize("field", ["reason", "evidence", "executor", "method"])
def test_intervention_rejects_missing_audit_fields(tmp_path: Path, field: str) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    values = {"reason": "review", "evidence": ("ref:e1",), "executor": "human", "method": "m1"}
    values[field] = "" if field != "evidence" else ()
    decision = SourceInterventionDecision("a", Decimal("3"), Decimal("-2"), values["reason"], values["evidence"], NOW, values["executor"], "fake", values["method"])
    result = _bound_intervention_result(snapshot, {"a": decision})
    provider = FakeInterventionProvider(result, [])
    provider.provider = "fake"
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "failed"


def test_intervention_limits_boundary_and_override_are_audited(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    boundary = _intervention_result("2026-08", snapshot, reliability="10", influence="-10")
    provider = FakeInterventionProvider(boundary, [])
    provider.provider = "fake"
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "success"

    updater2, _, snapshot2 = _prepared_intervention(tmp_path / "over")
    over = _intervention_result("2026-08", snapshot2, reliability="11", influence="0")
    provider2 = FakeInterventionProvider(over, [])
    provider2.provider = "fake"
    assert updater2.intervene("2026-08", provider=provider2, now=NOW).status == "failed"

    updater3, _, snapshot3 = _prepared_intervention(tmp_path / "override")
    allowed = _intervention_result("2026-08", snapshot3, reliability="11", influence="0", override_limit=True)
    provider3 = FakeInterventionProvider(allowed, [])
    provider3.provider = "fake"
    assert updater3.intervene("2026-08", provider=provider3, now=NOW).status == "success"
    persisted = updater3._repository.read_intervention_state("2026-08")
    assert persisted and persisted["decisions"]["a"]["override_limit"] is True


@pytest.mark.parametrize("source_state", ["frozen", "isolated"])
def test_frozen_and_isolated_states_are_explicit_audit_metadata(tmp_path: Path, source_state: str) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    intervention = _intervention_result("2026-08", snapshot, source_state=source_state)
    provider = FakeInterventionProvider(intervention, [])
    provider.provider = "fake"
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "success"
    assert updater.publish_final("2026-08", now=NOW).status == "success"
    manifest = updater._repository.read_latest_manifest()
    final = updater._repository.read_snapshot(updater._repository.root / manifest.artifact_path)
    details = final.records["a"].intervention_reasons[-1].details
    assert details["source_state"] == source_state


def test_intervention_absent_provider_and_raising_provider_fail_without_mutation(tmp_path: Path) -> None:
    updater, preliminary, snapshot = _prepared_intervention(tmp_path)
    previous = RatingSnapshot(
        period="2026-07", status="final", generation="old", methodology_version="v1",
        run_id="old-run", evaluated_at=NOW, published_at=NOW, input_hash="d" * 64,
        records={"a": _record("a", "2026-07")},
    )
    previous_manifest = updater._repository.publish_final(previous)
    absent = updater.intervene("2026-08", now=NOW)
    assert absent.status == "failed" and "provider_not_configured" in absent.message
    assert updater._repository.read_preliminary("2026-08", preliminary.run_id).to_mapping() == snapshot.to_mapping()
    assert updater._repository.read_latest_manifest() == previous_manifest

    updater2, preliminary2, snapshot2 = _prepared_intervention(tmp_path / "raise")
    previous2 = RatingSnapshot(
        period="2026-07", status="final", generation="old", methodology_version="v1",
        run_id="old-run", evaluated_at=NOW, published_at=NOW, input_hash="e" * 64,
        records={"a": _record("a", "2026-07")},
    )
    previous_manifest2 = updater2._repository.publish_final(previous2)
    class RaisingProvider:
        provider = "raise"
        def intervene(self, *args, **kwargs):
            raise RuntimeError("intervention exploded")
    raised = updater2.intervene("2026-08", provider=RaisingProvider(), now=NOW)
    assert raised.status == "failed"
    assert updater2._repository.read_preliminary("2026-08", preliminary2.run_id).to_mapping() == snapshot2.to_mapping()
    assert updater2._repository.read_latest_manifest() == previous_manifest2


def test_matching_completed_intervention_is_idempotent(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    provider = FakeInterventionProvider(_intervention_result("2026-08", snapshot), [])
    provider.provider = "fake"
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "success"
    class RaisingProvider:
        provider = "fake"
        def intervene(self, *args, **kwargs):
            raise AssertionError("idempotent intervention must not call provider")
    second = updater.intervene("2026-08", provider=RaisingProvider(), now=NOW)
    assert second.status == "success" and second.idempotent is True


def test_publish_rejects_source_set_and_preliminary_state_mismatches(tmp_path: Path) -> None:
    updater, preliminary, snapshot = _prepared_intervention(tmp_path)
    extra = SourceInterventionDecision("extra", Decimal("0"), Decimal("0"), "review", ("ref:e1",), NOW, "human", "fake", "m1")
    mismatch = _bound_intervention_result(snapshot, {"a": _intervention_result("2026-08", snapshot).decisions["a"], "extra": extra})
    assert updater.publish_final("2026-08", now=NOW, intervention_result=mismatch).status == "failed"

    state = dict(updater._repository.read_intervention_state("2026-08"))
    state["preliminary_input_hash"] = "b" * 64
    updater._repository.write_intervention_state("2026-08", state)
    assert updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot)).status == "failed"

    state["preliminary_input_hash"] = snapshot.input_hash
    state["preliminary_run_id"] = "wrong-run"
    updater._repository.write_intervention_state("2026-08", state)
    assert updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot)).status == "failed"


def test_publish_rejects_stale_methodology(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    result = _intervention_result("2026-08", snapshot)
    other_config = _config(tmp_path, methodology_version="v2")
    other = SourceRatingUpdater(other_config, updater._repository, updater._registry, updater._evidence_provider, clock=lambda: NOW, owner="other")
    assert other.publish_final("2026-08", now=NOW, intervention_result=result).status == "failed"


def test_publish_preserves_dimensions_confidence_and_basis_and_stores_full_audit(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    source = snapshot.records["a"]
    result = _intervention_result("2026-08", snapshot, reliability="3", influence="-2", source_state="frozen")
    assert updater.publish_final("2026-08", now=NOW, intervention_result=result).status == "success"
    manifest = updater._repository.read_latest_manifest()
    final = updater._repository.read_snapshot(updater._repository.root / manifest.artifact_path)
    record = final.records["a"]
    assert record.reliability_dimensions == source.reliability_dimensions
    assert record.influence_dimensions == source.influence_dimensions
    assert record.confidence == source.confidence
    assert record.coverage == source.coverage
    assert record.evidence_basis == source.evidence_basis
    assert record.input_hash == snapshot.input_hash
    details = record.intervention_reasons[-1].details
    assert {"decided_at", "evidence_references", "executor", "provider", "method_version", "override_limit", "source_state"} <= set(details)


def test_publish_same_completed_final_is_idempotent(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    result = _intervention_result("2026-08", snapshot)
    first = updater.publish_final("2026-08", now=NOW, intervention_result=result)
    second = updater.publish_final("2026-08", now=NOW, intervention_result=result)
    assert first.status == second.status == "success"
    assert second.idempotent is True
    assert first.artifact_path == second.artifact_path


def test_publish_repository_failure_returns_failed_and_preserves_previous_latest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    previous = RatingSnapshot(
        period="2026-07",
        status="final",
        generation="old",
        methodology_version="v1",
        run_id="old-run",
        evaluated_at=NOW,
        published_at=NOW,
        input_hash="c" * 64,
        records={"a": _record("a", "2026-07")},
    )
    updater._repository.publish_final(previous)
    monkeypatch.setattr(updater._repository, "publish_final", lambda snapshot: (_ for _ in ()).throw(RepositoryError("publish exploded")))
    result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert result.status == "failed"
    assert updater._repository.read_latest_manifest().period == "2026-07"


def test_registry_reload_failure_reports_published_but_reload_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    monkeypatch.setattr(updater._registry, "reload_if_changed", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("reload exploded")))
    result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert result.status == "failed"
    assert updater._repository.read_latest_manifest().period == "2026-08"
    state = updater._repository.read_run_state("2026-08")
    assert state and state["phase"] == "published_but_reload_failed"
    intervention_state = updater._repository.read_intervention_state("2026-08")
    assert intervention_state and intervention_state["phase"] == "intervention_complete"
    assert intervention_state["publication"]["status"] == "reload_incomplete"


def test_intervention_result_binding_round_trip_is_strict(tmp_path: Path) -> None:
    _, _, snapshot = _prepared_intervention(tmp_path)
    result = _intervention_result("2026-08", snapshot)
    mapping = result.to_mapping()
    assert mapping["preliminary_run_id"] == snapshot.run_id
    assert mapping["preliminary_input_hash"] == snapshot.input_hash
    assert mapping["methodology_version"] == snapshot.methodology_version
    assert InterventionResult.from_mapping(mapping).to_mapping() == mapping
    for field in ("preliminary_run_id", "preliminary_input_hash", "methodology_version"):
        missing = dict(mapping)
        missing.pop(field)
        with pytest.raises((TypeError, ValueError), match=field):
            InterventionResult.from_mapping(missing)


@pytest.mark.parametrize("value", ["false", 0, None])
def test_strict_boolean_fields_reject_string_false_and_non_bool(value: object) -> None:
    with pytest.raises((TypeError, ValueError), match="override_limit"):
        SourceInterventionDecision("a", Decimal("0"), Decimal("0"), "r", ("ref",), NOW, "e", "p", "m", override_limit=value)  # type: ignore[arg-type]
    with pytest.raises((TypeError, ValueError), match="complete"):
        InterventionResult("2026-08", {}, NOW, "fake", value, "run", "a" * 64, "v1")  # type: ignore[arg-type]


@pytest.mark.parametrize("field", ["reason", "executor", "provider", "method_version"])
def test_decision_fields_reject_none_and_non_strings(field: str) -> None:
    kwargs = {"reason": "r", "executor": "e", "provider": "p", "method_version": "m"}
    kwargs[field] = None
    with pytest.raises((TypeError, ValueError), match=field):
        SourceInterventionDecision("a", Decimal("0"), Decimal("0"), kwargs["reason"], ("ref",), NOW, kwargs["executor"], kwargs["provider"], kwargs["method_version"])  # type: ignore[arg-type]


def test_evidence_refresh_failures_are_deeply_immutable_and_deterministic() -> None:
    with pytest.raises(TypeError, match="sets are unsupported"):
        EvidenceRefreshResult(records=(), failures=({"z": {3, 1, 2}},))
    result = EvidenceRefreshResult(records=(), failures=({"nested": {"ok": [1, {"x": 2}]}},))
    with pytest.raises((TypeError, AttributeError)):
        result.failures[0]["nested"]["ok"] += (3,)  # type: ignore[index]


def test_publish_uses_raw_score_not_current_score_for_adjustment(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    original = snapshot.records["a"]
    # Build a legal preliminary where the current displayed score differs from
    # the preserved raw score, exercising the anti-double-application path.
    altered = RatingRecord(
        source_id=original.source_id,
        period=original.period,
        reliability_score=Decimal("70"),
        influence_score=original.influence_score,
        reliability_score_raw_value=Decimal("80"),
        influence_score_raw_value=original.influence_score_raw,
        confidence=original.confidence,
        coverage=original.coverage,
        tier="C",
        reliability_dimensions=original.reliability_dimensions,
        influence_dimensions=original.influence_dimensions,
        evidence_count=original.evidence_count,
        periods_observed=original.periods_observed,
        parent_source_id=original.parent_source_id,
        evidence_basis=original.evidence_basis,
        reliability_evidence_basis=original.reliability_evidence_basis,
        influence_evidence_basis=original.influence_evidence_basis,
        methodology_version=original.methodology_version,
        input_hash=original.input_hash,
        as_of=original.as_of,
    )
    altered_snapshot = RatingSnapshot(
        period=snapshot.period,
        status="preliminary",
        generation=snapshot.generation + "-altered",
        methodology_version=snapshot.methodology_version,
        run_id=snapshot.run_id + "-altered",
        evaluated_at=snapshot.evaluated_at,
        input_hash=snapshot.input_hash,
        records={"a": altered},
    )
    path = updater._repository.write_preliminary(altered_snapshot)
    state = dict(updater._repository.read_intervention_state("2026-08"))
    state.update({"preliminary_run_id": altered_snapshot.run_id, "preliminary_artifact_path": path.relative_to(updater._repository.root).as_posix(), "preliminary_input_hash": altered_snapshot.input_hash, "queue": {"a": []}})
    updater._repository.write_intervention_state("2026-08", state)
    result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", altered_snapshot, reliability="3", influence="0"))
    assert result.status == "success"
    manifest = updater._repository.read_latest_manifest()
    final = updater._repository.read_snapshot(updater._repository.root / manifest.artifact_path)
    assert final.records["a"].reliability_score == Decimal("83.00")


def test_publish_retry_recovers_reload_incomplete_without_explicit_result(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    calls = {"count": 0}
    original_reload = updater._registry.reload_if_changed

    def fail_once(*, force=False):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("reload once")
        return original_reload(force=force)

    monkeypatch.setattr(updater._registry, "reload_if_changed", fail_once)
    first = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert first.status == "failed"
    state = updater._repository.read_intervention_state("2026-08")
    assert state and state["phase"] == "intervention_complete" and state["publication"]["status"] == "reload_incomplete"
    second = updater.publish_final("2026-08", now=NOW)
    assert second.status == "success" and second.idempotent is True
    state2 = updater._repository.read_intervention_state("2026-08")
    assert state2 and state2["publication"]["status"] == "complete"


def test_lease_acquisition_failure_does_not_overwrite_force_run_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    first = updater.refresh_preliminary("2026-08", now=NOW)
    before = updater._repository.read_run_state("2026-08")

    def reject_lease(*args, **kwargs):
        raise RepositoryError("period lease is active")

    monkeypatch.setattr(updater._repository, "acquire_period_lease", reject_lease)
    blocked = updater.refresh_preliminary("2026-08", now=NOW, force=True)
    assert blocked.status == "failed" and "lease_acquire_failed" in blocked.message
    assert updater._repository.read_run_state("2026-08") == before
    assert updater._repository.read_intervention_state("2026-08")["preliminary_run_id"] == first.run_id


def test_concurrent_force_refresh_cannot_overwrite_state_while_old_lease_runs(tmp_path: Path) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    first = updater.refresh_preliminary("2026-08", now=NOW)
    started = Event()
    release = Event()
    result_holder: dict[str, RunResult] = {}

    class BlockingProvider(FakeEvidenceProvider):
        def refresh_public_evidence(self, period, source_profiles, *, deadline, timeout, rate_limit, cache_policy):
            started.set()
            assert release.wait(5)
            return super().refresh_public_evidence(
                period,
                source_profiles,
                deadline=deadline,
                timeout=timeout,
                rate_limit=rate_limit,
                cache_policy=cache_policy,
            )

    updater._evidence_provider = BlockingProvider(EvidenceRefreshResult(records=(_evidence("a", "e1"),)), [])
    thread = Thread(target=lambda: result_holder.setdefault("value", updater.refresh_preliminary("2026-08", now=NOW, force=True)))
    thread.start()
    assert started.wait(5)
    blocked = updater.refresh_preliminary("2026-08", now=NOW, force=True)
    assert blocked.status == "failed" and "lease_acquire_failed" in blocked.message
    assert updater._repository.read_intervention_state("2026-08")["preliminary_run_id"] == first.run_id
    release.set()
    thread.join(5)
    assert not thread.is_alive()
    assert result_holder["value"].status == "success"


@pytest.mark.parametrize("phase", ["preliminary", "intervention", "publish"])
def test_success_run_state_write_failure_downgrades_all_phases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    if phase == "preliminary":
        updater = _updater(tmp_path / phase, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
        snapshot = None
    else:
        updater, _, snapshot = _prepared_intervention(tmp_path / phase)
    original_write = updater._repository.write_run_state

    def fail_success(period, state):
        if state.get("status") == "success":
            raise RepositoryError("run state write failed")
        return original_write(period, state)

    monkeypatch.setattr(updater._repository, "write_run_state", fail_success)
    if phase == "preliminary":
        result = updater.refresh_preliminary("2026-08", now=NOW)
    elif phase == "intervention":
        assert snapshot is not None
        result = updater.intervene("2026-08", provider=FakeInterventionProvider(_intervention_result("2026-08", snapshot), []), now=NOW)
    else:
        assert snapshot is not None
        result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert result.status == "failed"
    assert "run state write failed" in result.message


class _ReleaseFailLease:
    def release(self) -> None:
        raise RepositoryError("lease release failed")


@pytest.mark.parametrize("phase", ["preliminary", "intervention", "publish"])
def test_lease_release_failure_never_returns_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path / phase)
    monkeypatch.setattr(updater._repository, "acquire_period_lease", lambda *args, **kwargs: _ReleaseFailLease())
    if phase == "preliminary":
        updater = _updater(tmp_path / "fresh", (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
        monkeypatch.setattr(updater._repository, "acquire_period_lease", lambda *args, **kwargs: _ReleaseFailLease())
        result = updater.refresh_preliminary("2026-08", now=NOW)
    elif phase == "intervention":
        result = updater.intervene("2026-08", provider=FakeInterventionProvider(_intervention_result("2026-08", snapshot), []), now=NOW)
    else:
        result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert result.status == "failed" and "lease_release_failed" in result.message
    state = updater._repository.read_run_state("2026-08")
    assert state and state["status"] == "failed" and state["possible_lease_residue"] is True


@pytest.mark.parametrize("kind", ["before_preliminary", "after_completion", "future_deadline", "future_within_deadline"])
def test_intervention_audit_timestamps_are_ordered_and_bounded(tmp_path: Path, kind: str) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path / kind)
    if kind == "before_preliminary":
        decided_at = snapshot.evaluated_at - timedelta(seconds=1)
        completed_at = NOW
    elif kind == "after_completion":
        decided_at = NOW + timedelta(seconds=1)
        completed_at = NOW
    elif kind == "future_deadline":
        decided_at = NOW + timedelta(days=1)
        completed_at = NOW + timedelta(days=1)
    else:
        decided_at = NOW + timedelta(minutes=1)
        completed_at = NOW + timedelta(minutes=1)
    decision = SourceInterventionDecision(
        source_id="a",
        reliability_adjustment=Decimal("3"),
        influence_adjustment=Decimal("-2"),
        reason="review",
        evidence_references=("ref:e1",),
        decided_at=decided_at,
        executor="human",
        provider="fake",
        method_version="m1",
    )
    result = _bound_intervention_result(snapshot, {"a": decision}, completed_at=completed_at)
    assert updater.intervene("2026-08", provider=FakeInterventionProvider(result, []), now=NOW).status == "failed"


def test_legacy_intervention_result_signature_is_constructible_but_not_publishable(tmp_path: Path) -> None:
    legacy = InterventionResult("2026-08", {}, NOW, "fake", True)
    updater, _, snapshot = _prepared_intervention(tmp_path)
    provider = FakeInterventionProvider(legacy, [])
    assert updater.intervene("2026-08", provider=provider, now=NOW).status == "failed"
    assert updater.publish_final("2026-08", now=NOW, intervention_result=legacy).status == "failed"
    assert _intervention_result("2026-08", snapshot).preliminary_run_id == snapshot.run_id


def test_intervention_samples_post_provider_clock_only_when_now_is_implicit(tmp_path: Path) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path / "implicit")
    clock_value = [NOW]

    def advancing_clock() -> datetime:
        return clock_value[0]

    updater._clock = advancing_clock
    completed_at = NOW + timedelta(seconds=20)
    decision = SourceInterventionDecision(
        source_id="a",
        reliability_adjustment=Decimal("3"),
        influence_adjustment=Decimal("-2"),
        reason="review",
        evidence_references=("ref:e1",),
        decided_at=completed_at,
        executor="human",
        provider="fake",
        method_version="m1",
    )
    result = _bound_intervention_result(snapshot, {"a": decision}, completed_at=completed_at)

    class AdvancingProvider:
        provider = "fake"

        def intervene(self, *args, **kwargs):
            clock_value[0] = NOW + timedelta(seconds=30)
            return result

    succeeded = updater.intervene("2026-08", provider=AdvancingProvider())
    assert succeeded.status == "success"
    run_state = updater._repository.read_run_state("2026-08")
    assert run_state and run_state["completed_at"] == completed_at.isoformat()
    assert run_state["validation_ended_at"] == (NOW + timedelta(seconds=30)).isoformat()

    explicit_updater, _, explicit_snapshot = _prepared_intervention(tmp_path / "explicit")
    explicit_result = _bound_intervention_result(
        explicit_snapshot,
        {"a": decision},
        completed_at=completed_at,
    )

    class ExplicitProvider:
        provider = "fake"

        def intervene(self, *args, **kwargs):
            return explicit_result

    assert explicit_updater.intervene("2026-08", provider=ExplicitProvider(), now=NOW).status == "failed"


def test_preliminary_idempotent_state_repair_requires_success_run_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater = _updater(tmp_path, (_profile("a"),), EvidenceRefreshResult(records=(_evidence("a", "e1"),)))
    first = updater.refresh_preliminary("2026-08", now=NOW)
    original_write = updater._repository.write_run_state
    failed_once = {"value": False}

    def fail_first_idempotent(period, state):
        if state.get("phase") == "preliminary" and state.get("status") == "success" and state.get("idempotent") and not failed_once["value"]:
            failed_once["value"] = True
            raise RepositoryError("idempotent run state write failed")
        return original_write(period, state)

    monkeypatch.setattr(updater._repository, "write_run_state", fail_first_idempotent)
    failed = updater.refresh_preliminary("2026-08", now=NOW)
    assert failed.status == "failed"
    assert updater._repository.read_run_state("2026-08")["status"] == "failed"
    repaired = updater.refresh_preliminary("2026-08", now=NOW)
    assert repaired.status == "success" and repaired.idempotent is True
    state = updater._repository.read_run_state("2026-08")
    assert state and state["status"] == "success" and state["run_id"] == first.run_id
    assert state["artifact_path"] == first.artifact_path.relative_to(updater._repository.root).as_posix()


def test_intervention_idempotent_state_repair_requires_success_run_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    intervention = _intervention_result("2026-08", snapshot)
    assert updater.intervene("2026-08", provider=FakeInterventionProvider(intervention, []), now=NOW).status == "success"
    original_write = updater._repository.write_run_state
    failed_once = {"value": False}

    def fail_first_idempotent(period, state):
        if state.get("phase") == "intervention" and state.get("status") == "success" and state.get("idempotent") and not failed_once["value"]:
            failed_once["value"] = True
            raise RepositoryError("idempotent intervention state write failed")
        return original_write(period, state)

    monkeypatch.setattr(updater._repository, "write_run_state", fail_first_idempotent)

    class NoCallProvider:
        provider = "fake"

        def intervene(self, *args, **kwargs):
            raise AssertionError("idempotent intervention must not call provider")

    failed = updater.intervene("2026-08", provider=NoCallProvider(), now=NOW)
    assert failed.status == "failed"
    assert updater._repository.read_intervention_state("2026-08")["phase"] == "intervention_complete"
    repaired = updater.intervene("2026-08", provider=NoCallProvider(), now=NOW)
    assert repaired.status == "success" and repaired.idempotent is True
    state = updater._repository.read_run_state("2026-08")
    assert state and state["status"] == "success" and state["run_id"] == snapshot.run_id


def test_existing_final_unknown_publication_status_forces_reload_and_rewrites_timestamp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    intervention = _intervention_result("2026-08", snapshot)
    first = updater.publish_final("2026-08", now=NOW, intervention_result=intervention)
    assert first.status == "success"
    state = dict(updater._repository.read_intervention_state("2026-08"))
    publication = dict(state["publication"])
    original_timestamp = publication["reloaded_at"]
    publication["status"] = "published"
    state["publication"] = publication
    updater._repository.write_intervention_state("2026-08", state)
    calls: list[bool] = []
    original_reload = updater._registry.reload_if_changed

    def record_reload(*, force=False):
        calls.append(force)
        return original_reload(force=force)

    monkeypatch.setattr(updater._registry, "reload_if_changed", record_reload)
    second = updater.publish_final("2026-08", now=NOW + timedelta(minutes=1), intervention_result=intervention)
    assert second.status == "success" and second.idempotent is True
    assert calls == [True]
    repaired = updater._repository.read_intervention_state("2026-08")
    assert repaired and repaired["publication"]["status"] == "complete"
    assert repaired["publication"]["reloaded_at"] != original_timestamp


def test_existing_final_complete_publication_preserves_reload_timestamp_without_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    intervention = _intervention_result("2026-08", snapshot)
    first = updater.publish_final("2026-08", now=NOW, intervention_result=intervention)
    assert first.status == "success"
    original_timestamp = updater._repository.read_intervention_state("2026-08")["publication"]["reloaded_at"]
    monkeypatch.setattr(updater._registry, "reload_if_changed", lambda **kwargs: (_ for _ in ()).throw(AssertionError("complete publication must not reload")))
    second = updater.publish_final("2026-08", now=NOW + timedelta(minutes=1), intervention_result=intervention)
    assert second.status == "success" and second.idempotent is True
    state = updater._repository.read_intervention_state("2026-08")
    assert state and state["publication"]["reloaded_at"] == original_timestamp


def test_existing_final_reload_failure_and_state_write_failure_recover_on_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    updater, _, snapshot = _prepared_intervention(tmp_path)
    intervention = _intervention_result("2026-08", snapshot)
    original_reload = updater._registry.reload_if_changed
    reload_calls = {"count": 0}

    def fail_once(*, force=False):
        reload_calls["count"] += 1
        if reload_calls["count"] == 1:
            raise RuntimeError("reload once")
        return original_reload(force=force)

    original_write_state = updater._repository.write_intervention_state
    state_write_failed = {"value": False}

    def fail_reload_state_write(period, state):
        publication = state.get("publication") if isinstance(state, dict) else None
        if isinstance(publication, dict) and publication.get("status") == "reload_incomplete" and not state_write_failed["value"]:
            state_write_failed["value"] = True
            raise RepositoryError("reload-incomplete state write failed")
        return original_write_state(period, state)

    monkeypatch.setattr(updater._registry, "reload_if_changed", fail_once)
    monkeypatch.setattr(updater._repository, "write_intervention_state", fail_reload_state_write)
    first = updater.publish_final("2026-08", now=NOW, intervention_result=intervention)
    assert first.status == "failed"
    assert state_write_failed["value"] is True
    # The final artifact exists even though the recovery marker could not be
    # written; retry must infer the existing-final path and force reload.
    second = updater.publish_final("2026-08", now=NOW + timedelta(minutes=1))
    assert second.status == "success" and second.idempotent is True
    state = updater._repository.read_intervention_state("2026-08")
    assert state and state["publication"]["status"] == "complete"


@pytest.mark.parametrize("phase", ["preliminary", "intervention", "publish"])
def test_release_failure_preserves_prior_phase_error_in_durable_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    if phase == "preliminary":
        updater = _updater(tmp_path / phase, (_profile("a"),), EvidenceRefreshResult(records=()))
        snapshot = None
    else:
        updater, _, snapshot = _prepared_intervention(tmp_path / phase)

    class ReleaseFailLease:
        def release(self):
            raise RepositoryError("lease release failed")

    monkeypatch.setattr(updater._repository, "acquire_period_lease", lambda *args, **kwargs: ReleaseFailLease())
    if phase == "preliminary":
        result = updater.refresh_preliminary("2026-08", now=NOW)
    elif phase == "intervention":
        class RaisingProvider:
            provider = "raise"

            def intervene(self, *args, **kwargs):
                raise RuntimeError("provider exploded")

        result = updater.intervene("2026-08", provider=RaisingProvider(), now=NOW)
    else:
        assert snapshot is not None
        monkeypatch.setattr(updater._repository, "publish_final", lambda snapshot: (_ for _ in ()).throw(RepositoryError("publish exploded")))
        result = updater.publish_final("2026-08", now=NOW, intervention_result=_intervention_result("2026-08", snapshot))
    assert result.status == "failed" and "lease_release_failed" in result.message
    state = updater._repository.read_run_state("2026-08")
    assert state and "lease_release_failed" in state["message"]
    assert state["prior_message"] and state["prior_message"] in state["message"]
    assert state["release_error"] == "lease_release_failed: lease release failed"
