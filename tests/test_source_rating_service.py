from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Barrier, BrokenBarrierError, Event, Lock, Thread
from typing import Any

import pytest

from pulsestock.news.source_rating_models import RatingRecord, RatingSnapshot
from pulsestock.news.source_rating_service import (
    RatingNotAvailableError,
    RatingRegistryError,
    SourceRatingRegistry,
    SourceRatingService,
)


UTC = timezone.utc
NOW = datetime(2026, 8, 18, 12, 0, tzinfo=UTC)
REL_DIMENSIONS = (
    "historical_factual_accuracy",
    "corrections_transparency",
    "sourcing_quality",
    "editorial_standards",
    "ownership_funding_disclosure",
    "editorial_independence",
    "timeliness_update_quality",
)
INF_DIMENSIONS = (
    "audience_reach",
    "distribution_breadth",
    "citation_syndication",
    "agenda_setting_pickup",
    "availability_continuity",
    "public_engagement",
)


@dataclass(frozen=True)
class FakeManifest:
    period: str
    methodology_version: str
    generation: str
    artifact_path: Path
    artifact_hash: str
    published_at: datetime = NOW


class FakeRepository:
    def __init__(self, manifest: FakeManifest | None = None, snapshots: dict[Path, RatingSnapshot] | None = None) -> None:
        self.manifest = manifest
        self.snapshots = dict(snapshots or {})
        self.read_manifest_calls = 0
        self.read_snapshot_calls = 0
        self._lock = Lock()
        self.before_snapshot_read: Any = None

    def read_latest_manifest(self) -> FakeManifest | None:
        with self._lock:
            self.read_manifest_calls += 1
            return self.manifest

    def read_snapshot(self, path: Path) -> RatingSnapshot:
        with self._lock:
            self.read_snapshot_calls += 1
        callback = self.before_snapshot_read
        if callback is not None:
            callback()
        result = self.snapshots[path]
        if isinstance(result, BaseException):
            raise result
        return result


def _record(source_id: str, period: str, value: str = "80") -> RatingRecord:
    return RatingRecord(
        source_id=source_id,
        period=period,
        reliability_score=value,
        influence_score="40",
        reliability_dimensions={key: value for key in REL_DIMENSIONS},
        influence_dimensions={key: "40" for key in INF_DIMENSIONS},
        confidence="0.90",
        coverage="0.80",
        tier="A",
        evidence_count=2,
        periods_observed=1,
        as_of=NOW,
    )


def _snapshot(
    generation: str = "g1",
    *,
    status: str = "final",
    source_ids: tuple[str, ...] = ("source-a", "source-b"),
    value: str = "80",
) -> RatingSnapshot:
    return RatingSnapshot(
        period="2026-08",
        status=status,
        generation=generation,
        methodology_version="v1",
        run_id=f"run-{generation}",
        evaluated_at=NOW,
        published_at=NOW,
        input_hash=(generation + "0" * 64)[:64],
        records={source_id: _record(source_id, "2026-08", value) for source_id in source_ids},
    )


def _manifest(snapshot: RatingSnapshot, *, artifact_hash: str | None = None, path: str | None = None) -> FakeManifest:
    artifact_path = Path(path or f"final/{snapshot.period}-{snapshot.methodology_version}-{snapshot.generation}.json")
    return FakeManifest(
        period=snapshot.period,
        methodology_version=snapshot.methodology_version,
        generation=snapshot.generation,
        artifact_path=artifact_path,
        artifact_hash=artifact_hash or (snapshot.generation + "a" * 64)[:64],
    )


def _repo_for(snapshot: RatingSnapshot) -> FakeRepository:
    manifest = _manifest(snapshot)
    return FakeRepository(manifest, {manifest.artifact_path: snapshot})


def test_snapshot_without_manifest_raises_stable_not_available_error() -> None:
    repository = FakeRepository()
    registry = SourceRatingRegistry(repository)

    with pytest.raises(RatingNotAvailableError, match="source rating snapshot is not available") as exc_info:
        registry.snapshot()

    assert str(exc_info.value) == "source rating snapshot is not available"
    assert repository.read_manifest_calls == 1


def test_first_snapshot_load_returns_final_immutable_snapshot_reference() -> None:
    expected = _snapshot()
    repository = _repo_for(expected)
    registry = SourceRatingRegistry(repository)

    loaded = registry.snapshot()

    assert loaded is expected
    assert loaded.status == "final"
    assert registry.snapshot() is expected
    assert repository.read_snapshot_calls == 1


def test_unchanged_manifest_token_does_not_reload_snapshot() -> None:
    expected = _snapshot()
    repository = _repo_for(expected)
    clock = [0.0]
    registry = SourceRatingRegistry(repository, reload_ttl_seconds=30, monotonic_clock=lambda: clock[0])

    assert registry.reload_if_changed(force=True) is True
    assert registry.reload_if_changed(force=True) is False
    assert repository.read_snapshot_calls == 1


def test_new_generation_reloads_and_returns_true() -> None:
    first = _snapshot("g1")
    second = _snapshot("g2", value="81")
    repository = _repo_for(first)
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is first

    second_manifest = _manifest(second)
    repository.manifest = second_manifest
    repository.snapshots[second_manifest.artifact_path] = second

    assert registry.reload_if_changed(force=True) is True
    assert registry.snapshot() is second


def test_ttl_skips_disk_check_and_force_bypasses_ttl() -> None:
    expected = _snapshot()
    repository = _repo_for(expected)
    clock = [100.0]
    registry = SourceRatingRegistry(repository, reload_ttl_seconds=30, monotonic_clock=lambda: clock[0])

    assert registry.reload_if_changed(force=True) is True
    assert repository.read_manifest_calls == 2
    clock[0] = 100.0
    assert registry.reload_if_changed() is False
    assert repository.read_manifest_calls == 2
    assert registry.reload_if_changed(force=True) is False
    assert repository.read_manifest_calls == 3


def test_negative_monotonic_clock_movement_forces_check() -> None:
    expected = _snapshot()
    repository = _repo_for(expected)
    clock = [100.0]
    registry = SourceRatingRegistry(repository, reload_ttl_seconds=30, monotonic_clock=lambda: clock[0])

    assert registry.reload_if_changed(force=True) is True
    clock[0] = 10.0
    assert registry.reload_if_changed() is False
    assert repository.read_manifest_calls == 3


def test_reload_ttl_must_be_positive() -> None:
    with pytest.raises(ValueError, match="reload_ttl_seconds"):
        SourceRatingRegistry(FakeRepository(), reload_ttl_seconds=0)
    with pytest.raises(ValueError, match="reload_ttl_seconds"):
        SourceRatingRegistry(FakeRepository(), reload_ttl_seconds=-1)


def test_no_manifest_after_previous_snapshot_preserves_reference() -> None:
    expected = _snapshot()
    repository = _repo_for(expected)
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is expected
    repository.manifest = None

    assert registry.reload_if_changed(force=True) is False
    assert registry.snapshot() is expected


def test_corrupt_new_final_preserves_old_snapshot_and_chains_registry_error() -> None:
    first = _snapshot("g1")
    second = _snapshot("g2")
    repository = _repo_for(first)
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is first
    second_manifest = _manifest(second)
    repository.manifest = second_manifest
    repository.snapshots[second_manifest.artifact_path] = RuntimeError("corrupt artifact")  # type: ignore[assignment]

    with pytest.raises(RatingRegistryError, match="could not load final source rating snapshot") as exc_info:
        registry.reload_if_changed(force=True)

    assert isinstance(exc_info.value.__cause__, RuntimeError)
    assert registry.snapshot() is first


def test_manifest_change_during_read_retries_without_mixing_tokens() -> None:
    first = _snapshot("g1")
    second = _snapshot("g2")
    third = _snapshot("g3")
    repository = _repo_for(first)
    second_manifest = _manifest(second)
    third_manifest = _manifest(third)
    repository.snapshots[second_manifest.artifact_path] = second
    repository.snapshots[third_manifest.artifact_path] = third
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is first
    repository.manifest = second_manifest
    switched = [False]

    def switch_manifest() -> None:
        if not switched[0]:
            switched[0] = True
            repository.manifest = third_manifest

    repository.before_snapshot_read = switch_manifest
    assert registry.reload_if_changed(force=True) is True
    assert registry.snapshot() is third
    assert repository.read_snapshot_calls == 3


def test_repeated_manifest_change_raises_after_bounded_attempts_and_preserves_old() -> None:
    first = _snapshot("g1")
    second = _snapshot("g2")
    third = _snapshot("g3")
    repository = _repo_for(first)
    second_manifest = _manifest(second)
    third_manifest = _manifest(third)
    repository.snapshots[second_manifest.artifact_path] = second
    repository.snapshots[third_manifest.artifact_path] = third
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is first
    repository.manifest = second_manifest
    toggles = [0]

    def keep_changing() -> None:
        toggles[0] += 1
        repository.manifest = third_manifest if toggles[0] % 2 else second_manifest

    repository.before_snapshot_read = keep_changing
    with pytest.raises(RatingRegistryError, match="changed during load"):
        registry.reload_if_changed(force=True)
    assert repository.read_snapshot_calls == 3
    assert registry.snapshot() is first


def test_concurrent_readers_overlap_blocked_reload_and_observe_only_complete_snapshots() -> None:
    first = _snapshot("g1")
    second = _snapshot("g2", value="81")
    second_manifest = _manifest(second)

    class BlockingRepository(FakeRepository):
        def __init__(self) -> None:
            super().__init__(_manifest(first), {_manifest(first).artifact_path: first})
            self.blocked_path = second_manifest.artifact_path
            self.snapshot_read_started = Event()
            self.snapshot_read_release = Event()

        def read_snapshot(self, path: Path) -> RatingSnapshot:
            if path == self.blocked_path:
                self.snapshot_read_started.set()
                if not self.snapshot_read_release.wait(timeout=5):
                    raise RuntimeError("timed out waiting to release blocked snapshot read")
            return super().read_snapshot(path)

    repository = BlockingRepository()
    registry = SourceRatingRegistry(repository)
    assert registry.snapshot() is first
    repository.manifest = second_manifest
    repository.snapshots[second_manifest.artifact_path] = second

    reader_count = 4
    old_barrier = Barrier(reader_count + 1)
    new_barrier = Barrier(reader_count + 1)
    reload_done = Event()
    reload_result: dict[str, object] = {}
    observations: list[tuple[str, int, str, tuple[tuple[str, object, str], ...]]] = []
    observation_lock = Lock()
    reader_errors: list[BaseException] = []

    def reload_worker() -> None:
        try:
            reload_result["changed"] = registry.reload_if_changed(force=True)
        except BaseException as exc:  # pragma: no cover - diagnostic path
            reload_result["error"] = exc
        finally:
            reload_done.set()

    def reader_worker(phase: str, barrier: Barrier) -> None:
        try:
            snapshot = registry.snapshot()
            records = tuple(
                (source_id, snapshot.records[source_id].reliability_score, snapshot.records[source_id].period)
                for source_id in ("source-a", "source-b")
            )
            with observation_lock:
                observations.append((phase, id(snapshot), snapshot.generation, records))
            barrier.wait(timeout=5)
        except BaseException as exc:  # pragma: no cover - diagnostic path
            with observation_lock:
                reader_errors.append(exc)

    reload_thread = Thread(target=reload_worker, name="source-rating-reload")
    old_threads = [Thread(target=reader_worker, args=("old", old_barrier), name=f"old-reader-{i}") for i in range(reader_count)]
    new_threads: list[Thread] = []
    all_threads = [reload_thread, *old_threads]
    try:
        reload_thread.start()
        assert repository.snapshot_read_started.wait(timeout=5), "reload did not overlap the blocked g2 read"
        for thread in old_threads:
            thread.start()
        try:
            old_barrier.wait(timeout=5)
        except BrokenBarrierError as exc:  # pragma: no cover - diagnostic path
            raise AssertionError("old readers did not all capture a snapshot") from exc
        assert not reload_done.is_set(), "reload completed before old readers overlapped it"
        for thread in old_threads:
            thread.join(timeout=5)
        assert all(not thread.is_alive() for thread in old_threads), "old reader thread did not finish"

        repository.snapshot_read_release.set()
        reload_thread.join(timeout=5)
        assert not reload_thread.is_alive(), "reload thread did not finish after release"
        assert reload_result == {"changed": True}
        assert registry.snapshot() is second

        new_threads = [Thread(target=reader_worker, args=("new", new_barrier), name=f"new-reader-{i}") for i in range(reader_count)]
        all_threads.extend(new_threads)
        for thread in new_threads:
            thread.start()
        try:
            new_barrier.wait(timeout=5)
        except BrokenBarrierError as exc:  # pragma: no cover - diagnostic path
            raise AssertionError("new readers did not all capture a snapshot") from exc
        for thread in new_threads:
            thread.join(timeout=5)
        assert all(not thread.is_alive() for thread in new_threads), "new reader thread did not finish"
    finally:
        repository.snapshot_read_release.set()
        for barrier in (old_barrier, new_barrier):
            barrier.abort()
        for thread in all_threads:
            thread.join(timeout=5)
        assert all(not thread.is_alive() for thread in all_threads), "reader/reload thread leaked"

    assert not reader_errors
    assert len(observations) == reader_count * 2
    old_observations = [item for item in observations if item[0] == "old"]
    new_observations = [item for item in observations if item[0] == "new"]
    assert len(old_observations) == reader_count
    assert len(new_observations) == reader_count

    expected_records = {
        "g1": tuple(
            (source_id, first.records[source_id].reliability_score, first.records[source_id].period)
            for source_id in ("source-a", "source-b")
        ),
        "g2": tuple(
            (source_id, second.records[source_id].reliability_score, second.records[source_id].period)
            for source_id in ("source-a", "source-b")
        ),
    }
    expected_snapshot_ids = {id(first), id(second)}
    for phase, snapshot_id, generation, records in observations:
        assert snapshot_id in expected_snapshot_ids
        assert generation in {"g1", "g2"}
        assert records == expected_records[generation]
        if phase == "old":
            assert snapshot_id == id(first)
            assert generation == "g1"
        else:
            assert snapshot_id == id(second)
            assert generation == "g2"


def test_service_get_uses_fixed_passed_snapshot_and_rejects_preliminary() -> None:
    final = _snapshot("g1")
    preliminary = _snapshot("gp", status="preliminary")
    repository = _repo_for(final)
    registry = SourceRatingRegistry(repository)
    service = SourceRatingService(registry)

    assert service.get("source-a", snapshot=final) is final.records["source-a"]
    assert repository.read_manifest_calls == 0
    with pytest.raises(ValueError, match="final"):
        service.get("source-a", snapshot=preliminary)


def test_service_get_captures_registry_snapshot_when_not_passed() -> None:
    final = _snapshot("g1")
    repository = _repo_for(final)
    registry = SourceRatingRegistry(repository)
    service = SourceRatingService(registry)

    assert service.get("source-a") is final.records["source-a"]
    assert repository.read_manifest_calls == 2


def test_service_get_many_captures_once_preserves_order_duplicates_and_omits_missing() -> None:
    final = _snapshot("g1", source_ids=("source-a", "source-b"))
    repository = _repo_for(final)
    registry = SourceRatingRegistry(repository)
    service = SourceRatingService(registry)

    result = service.get_many(iter(("source-b", "missing", "source-b", "source-a")))

    assert result == [final.records["source-b"], final.records["source-b"], final.records["source-a"]]
    assert repository.read_manifest_calls == 2
    assert repository.read_snapshot_calls == 1


def test_construction_and_import_do_not_read_repository() -> None:
    class NoReadRepository(FakeRepository):
        def read_latest_manifest(self) -> FakeManifest | None:  # pragma: no cover - assertion path
            raise AssertionError("construction must not read latest manifest")

        def read_snapshot(self, path: Path) -> RatingSnapshot:  # pragma: no cover - assertion path
            raise AssertionError("construction must not read snapshot")

    repository = NoReadRepository()
    registry = SourceRatingRegistry(repository)
    SourceRatingService(registry)
