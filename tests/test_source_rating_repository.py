from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from concurrent.futures import ThreadPoolExecutor
import multiprocessing as mp
import os
from pathlib import Path
from threading import Barrier

import pytest

import pulsestock.news.source_rating_repository as repository_module
from pulsestock.news.source_rating_models import (
    EvidenceRecord,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
)
from pulsestock.news.source_rating_repository import (
    Manifest,
    PeriodLease,
    RepositoryError,
    SourceRatingRepository,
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


def _repo(tmp_path: Path) -> SourceRatingRepository:
    repo = SourceRatingRepository(tmp_path / "ratings")
    repo.ensure_layout()
    return repo


def _profile(source_id: str = "source-a") -> SourceProfile:
    return SourceProfile(source_id=source_id, name=source_id.title())


def _evidence(
    evidence_id: str = "e1",
    *,
    period: str = "",
    observed_at: datetime | None = NOW,
    source_id: str = "source-a",
) -> EvidenceRecord:
    return EvidenceRecord(
        evidence_id=evidence_id,
        source_id=source_id,
        period=period,
        observed_at=observed_at,
        dimensions={"historical_factual_accuracy": 80},
    )


def _record(source_id: str = "source-a", period: str = "2026-08") -> RatingRecord:
    return RatingRecord(
        source_id=source_id,
        period=period,
        reliability_score=Decimal("80"),
        influence_score=Decimal("40"),
        reliability_dimensions={key: Decimal("80") for key in REL_DIMENSIONS},
        influence_dimensions={key: Decimal("40") for key in INF_DIMENSIONS},
        confidence=Decimal("0.90"),
        coverage=Decimal("0.80"),
        tier="A",
        evidence_count=2,
        periods_observed=1,
        as_of=NOW,
    )


def _snapshot(
    *,
    status: str = "preliminary",
    period: str = "2026-08",
    methodology_version: str = "v1",
    generation: str = "g1",
    run_id: str = "run-1",
    published_at: datetime | None = NOW,
    source_id: str = "source-a",
) -> RatingSnapshot:
    return RatingSnapshot(
        period=period,
        status=status,
        generation=generation,
        methodology_version=methodology_version,
        run_id=run_id,
        evaluated_at=NOW,
        published_at=published_at,
        input_hash="a" * 64,
        records={source_id: _record(source_id, period)},
        metadata={"fixture": "synthetic"},
    )


def _spawn_lease_worker(root: str, worker_id: str, start_event, ready_queue, result_queue, release_event) -> None:
    """Spawn-picklable lease worker; no module-level state is shared."""

    pid = os.getpid()
    ready_queue.put(("ready", worker_id, pid))
    repo = SourceRatingRepository(Path(root))
    repo._now = lambda: NOW  # type: ignore[method-assign]
    try:
        start_event.wait()
        lease = repo.acquire_period_lease("2026-08", worker_id, ttl_seconds=60)
        result_queue.put(("acquired", worker_id, pid, lease.token))
        release_event.wait(timeout=15)
        lease.release()
        result_queue.put(("released", worker_id, pid))
    except RepositoryError as exc:
        result_queue.put(("blocked", worker_id, pid, type(exc).__name__, str(exc)))
    except BaseException as exc:  # pragma: no cover - diagnostic path
        result_queue.put(("worker-error", worker_id, pid, type(exc).__name__, str(exc)))


def _spawn_publication_worker(root: str, payload: dict[str, object], start_event, ready_queue, result_queue) -> None:
    """Spawn-picklable publication worker built from a plain JSON mapping."""

    pid = os.getpid()
    worker_id = str(payload["generation"])
    ready_queue.put(("ready", worker_id, pid))
    repo = SourceRatingRepository(Path(root))
    try:
        start_event.wait()
        # The payload crosses the spawn boundary as ordinary dict/list/scalar
        # values; from_mapping reconstructs immutable Task 1 models locally.
        snapshot = RatingSnapshot.from_mapping(payload)
        manifest = repo.publish_final(snapshot)
        result_queue.put(("published", worker_id, pid, manifest.period, manifest.generation))
    except RepositoryError as exc:
        result_queue.put(("publication-error", worker_id, pid, type(exc).__name__, str(exc)))
    except BaseException as exc:  # pragma: no cover - diagnostic path
        result_queue.put(("worker-error", worker_id, pid, type(exc).__name__, str(exc)))


def _spawn_plain_snapshot_mapping(period: str, generation: str) -> dict[str, object]:
    """Return only JSON-compatible values for a spawn worker."""

    return dict(_snapshot(status="final", period=period, generation=generation).to_json_mapping())


def test_ensure_layout_creates_required_directories_and_evidence_file(tmp_path: Path) -> None:
    repo = SourceRatingRepository(tmp_path / "ratings")

    assert not repo.root.exists()
    repo.ensure_layout()

    for name in (
        "profiles",
        "evidence",
        "preliminary",
        "final",
        "state/run",
        "state/intervention",
        "locks",
    ):
        assert (repo.root / name).is_dir()
    assert (repo.root / "evidence/evidence.jsonl").is_file()
    assert not (repo.root / "latest.json").exists()


def test_profiles_and_evidence_round_trip_and_duplicate_profiles_are_rejected(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    (repo.root / "profiles" / "one.json").write_text(
        json.dumps(_profile("source-a").to_json_mapping(), ensure_ascii=False),
        encoding="utf-8",
    )
    (repo.root / "profiles" / "two.json").write_text(
        json.dumps([_profile("source-b").to_json_mapping()], ensure_ascii=False),
        encoding="utf-8",
    )

    profiles = repo.load_profiles()
    assert tuple(item.source_id for item in profiles) == ("source-a", "source-b")

    repo.append_evidence([_evidence("e1"), _evidence("e2", source_id="source-b")])
    assert tuple(item.evidence_id for item in repo.load_evidence("2026-08")) == ("e1", "e2")

    (repo.root / "profiles" / "duplicate.json").write_text(
        json.dumps(_profile("source-a").to_json_mapping(), ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(RepositoryError, match="duplicate"):
        repo.load_profiles()


def test_load_evidence_uses_explicit_period_or_new_york_observed_month(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    repo.append_evidence(
        [
            _evidence("explicit-aug", period="2026-08", observed_at=datetime(2026, 7, 31, 20, tzinfo=UTC)),
            _evidence("explicit-jul", period="2026-07", observed_at=datetime(2026, 8, 1, 5, tzinfo=UTC)),
            _evidence("observed-aug", observed_at=datetime(2026, 8, 1, 4, tzinfo=UTC)),
            _evidence("observed-jul", observed_at=datetime(2026, 8, 1, 3, tzinfo=UTC)),
        ]
    )

    observed = repo.load_evidence("2026-08")
    assert tuple(item.evidence_id for item in observed) == ("explicit-aug", "observed-aug")


def test_preliminary_is_immutable_idempotent_and_does_not_change_latest(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    snapshot = _snapshot()

    path = repo.write_preliminary(snapshot)
    assert path == repo.root / "preliminary/2026-08-v1-run-1.json"
    assert repo.read_latest_manifest() is None
    assert repo.read_snapshot(path).to_json_mapping() == snapshot.to_json_mapping()
    original_bytes = path.read_bytes()

    assert repo.write_preliminary(snapshot) == path
    assert path.read_bytes() == original_bytes

    changed = _snapshot()
    changed = RatingSnapshot(
        period=changed.period,
        status=changed.status,
        generation=changed.generation,
        methodology_version=changed.methodology_version,
        run_id=changed.run_id,
        evaluated_at=changed.evaluated_at,
        published_at=changed.published_at,
        input_hash=changed.input_hash,
        records=changed.records,
        metadata={"fixture": "changed"},
    )
    with pytest.raises(RepositoryError, match="immutable"):
        repo.write_preliminary(changed)
    assert path.read_bytes() == original_bytes


def test_publish_final_writes_artifact_then_latest_manifest_and_is_idempotent(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    snapshot = _snapshot(status="final")

    manifest = repo.publish_final(snapshot)
    assert isinstance(manifest, Manifest)
    assert manifest.artifact_path == Path("final/2026-08-v1-g1.json")
    artifact = repo.root / manifest.artifact_path
    assert artifact.exists()
    assert manifest.artifact_hash == hashlib.sha256(artifact.read_bytes().rstrip(b"\n")).hexdigest()
    assert repo.read_latest_manifest() == manifest
    assert repo.publish_final(snapshot) == manifest


def test_final_manifest_regression_is_rejected_and_same_period_new_generation_is_allowed(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    first = repo.publish_final(_snapshot(status="final", period="2026-08", generation="g1"))
    second = repo.publish_final(_snapshot(status="final", period="2026-08", generation="g2"))
    assert second.generation == "g2"
    assert repo.read_latest_manifest() == second

    with pytest.raises(RepositoryError, match="older period"):
        repo.publish_final(_snapshot(status="final", period="2026-07", generation="g3"))
    assert repo.read_latest_manifest() == second
    assert first.period == second.period


def test_previous_manifest_survives_artifact_or_latest_replace_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    previous = repo.publish_final(_snapshot(status="final", generation="g1"))
    target_latest = repo.root / "latest.json"
    original_replace = repository_module.os.replace

    def fail_latest(source: str | bytes | Path, destination: str | bytes | Path) -> None:
        if Path(destination) == target_latest:
            raise OSError("injected latest replace failure")
        original_replace(source, destination)

    monkeypatch.setattr(repository_module.os, "replace", fail_latest)
    with pytest.raises(RepositoryError):
        repo.publish_final(_snapshot(status="final", generation="g2"))
    assert repo.read_latest_manifest() == previous


def test_corrupt_or_path_traversal_latest_manifest_is_rejected_without_mutation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    latest = repo.root / "latest.json"
    payload = {
        "period": "2026-08",
        "methodology_version": "v1",
        "generation": "g1",
        "artifact_path": "../outside.json",
        "artifact_hash": "0" * 64,
        "published_at": NOW.isoformat(),
    }
    latest.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(RepositoryError, match="path"):
        repo.read_latest_manifest()
    assert json.loads(latest.read_text(encoding="utf-8")) == payload


def test_run_state_round_trip_rejects_non_json_values(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    state = {"status": "running", "attempt": 2, "nested": {"ok": True}}

    repo.write_run_state("2026-08", state)
    assert repo.read_run_state("2026-08") == state
    with pytest.raises(RepositoryError, match="JSON"):
        repo.write_run_state("2026-08", {"bad": object()})
    with pytest.raises(RepositoryError, match="JSON"):
        repo.write_run_state("2026-08", {"bad": {1, 2}})
    assert repo.read_run_state("2026-08") == state


def test_intervention_state_round_trip_rejects_non_json_values_atomically(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    state = {"phase": "intervention_pending", "queue": {"source-a": ["low_confidence"]}}

    repo.write_intervention_state("2026-08", state)
    assert repo.read_intervention_state("2026-08") == state

    with pytest.raises(RepositoryError, match="JSON"):
        repo.write_intervention_state("2026-08", {"bad": object()})
    assert repo.read_intervention_state("2026-08") == state

    state_path = repo.root / "state" / "intervention" / "2026-08.json"
    state_path.write_text("[]", encoding="utf-8")
    with pytest.raises(RepositoryError, match="mapping"):
        repo.read_intervention_state("2026-08")

def test_period_lease_is_exclusive_and_release_is_token_checked(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    repo._now = lambda: NOW  # type: ignore[method-assign]
    lease = repo.acquire_period_lease("2026-08", "worker-a", ttl_seconds=60)
    assert isinstance(lease, PeriodLease)
    with pytest.raises(RepositoryError, match="active"):
        repo.acquire_period_lease("2026-08", "worker-b", ttl_seconds=60)

    lock_path = repo.root / "locks/2026-08.lock"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["token"] = "other-token"
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    with pytest.raises(RepositoryError, match="token"):
        lease.release()
    assert lock_path.exists()

    lock["token"] = lease.token
    lock_path.write_text(json.dumps(lock), encoding="utf-8")
    lease.release()
    lease.release()
    assert not lock_path.exists()


def test_stale_period_lease_is_recovered_without_sleep(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    repo._now = lambda: NOW  # type: ignore[method-assign]
    lock_path = repo.root / "locks/2026-08.lock"
    stale = {
        "period": "2026-08",
        "owner": "old-worker",
        "token": "old-token",
        "acquired": "2026-08-18T10:00:00+00:00",
        "expires": "2026-08-18T10:01:00+00:00",
    }
    lock_path.write_text(json.dumps(stale), encoding="utf-8")

    lease = repo.acquire_period_lease("2026-08", "new-worker", ttl_seconds=60)
    assert lease.owner == "new-worker"
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == lease.token
    lease.release()


def test_read_snapshot_rejects_path_outside_repository(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")

    with pytest.raises(RepositoryError, match="path"):
        repo.read_snapshot(outside)


def test_read_snapshot_requires_complete_schema_and_aware_timestamps(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    artifact = repo.root / "preliminary" / "bad.json"
    payload = _snapshot().to_json_mapping()

    missing = dict(payload)
    missing.pop("sources")
    artifact.write_text(json.dumps(missing), encoding="utf-8")
    with pytest.raises(RepositoryError, match="missing fields"):
        repo.read_snapshot(artifact)

    naive = dict(payload)
    naive["evaluated_at"] = "2026-08-18T12:00:00"
    artifact.write_text(json.dumps(naive), encoding="utf-8")
    with pytest.raises(RepositoryError, match="timestamp|timezone"):
        repo.read_snapshot(artifact)

    malformed_records = dict(payload)
    malformed_records["records"] = []
    artifact.write_text(json.dumps(malformed_records), encoding="utf-8")
    with pytest.raises(RepositoryError, match="same source IDs"):
        repo.read_snapshot(artifact)


def test_layout_rejects_symlinked_directory_before_creating_external_children(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "ratings"
    root.mkdir()
    try:
        os.symlink(outside, root / "profiles", target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")

    repo = SourceRatingRepository(root)
    with pytest.raises(RepositoryError, match="symlink|reparse"):
        repo.ensure_layout()
    assert not (outside / "evidence").exists()


def test_concurrent_stale_lease_has_one_winner_and_active_lock_is_not_overwritten(tmp_path: Path) -> None:
    root = tmp_path / "ratings"
    repo_a = SourceRatingRepository(root)
    repo_b = SourceRatingRepository(root)
    repo_a.ensure_layout()
    repo_b.ensure_layout()
    repo_a._now = lambda: NOW  # type: ignore[method-assign]
    repo_b._now = lambda: NOW  # type: ignore[method-assign]
    lock_path = root / "locks/2026-08.lock"
    lock_path.write_text(
        json.dumps(
            {
                "period": "2026-08",
                "owner": "old-worker",
                "token": "old-token",
                "acquired": "2026-08-18T10:00:00+00:00",
                "expires": "2026-08-18T10:01:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    barrier = Barrier(2)

    def acquire(repo: SourceRatingRepository):
        barrier.wait()
        try:
            return repo.acquire_period_lease("2026-08", "worker", ttl_seconds=60)
        except RepositoryError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(acquire, (repo_a, repo_b)))
    winners = [result for result in results if isinstance(result, PeriodLease)]
    errors = [result for result in results if isinstance(result, RepositoryError)]
    assert len(winners) == 1
    assert len(errors) == 1
    assert "active" in str(errors[0])
    assert json.loads(lock_path.read_text(encoding="utf-8"))["token"] == winners[0].token
    winners[0].release()


def test_spawn_processes_stale_lease_have_one_winner_and_release_cross_process(tmp_path: Path) -> None:
    """Exercise the OS advisory guard with two independent spawn processes."""

    root = tmp_path / "ratings"
    parent_repo = SourceRatingRepository(root)
    parent_repo.ensure_layout()
    parent_repo._now = lambda: NOW  # type: ignore[method-assign]
    (root / "locks/2026-08.lock").write_text(
        json.dumps(
            {
                "period": "2026-08",
                "owner": "old-worker",
                "token": "old-token",
                "acquired": "2026-08-18T10:00:00+00:00",
                "expires": "2026-08-18T10:01:00+00:00",
            }
        ),
        encoding="utf-8",
    )
    ctx = mp.get_context("spawn")
    start_event = ctx.Event()
    release_event = ctx.Event()
    ready_queue = ctx.Queue()
    result_queue = ctx.Queue()
    processes = [
        ctx.Process(
            target=_spawn_lease_worker,
            args=(str(root), "spawn-a", start_event, ready_queue, result_queue, release_event),
        ),
        ctx.Process(
            target=_spawn_lease_worker,
            args=(str(root), "spawn-b", start_event, ready_queue, result_queue, release_event),
        ),
    ]
    try:
        for process in processes:
            process.start()
        ready = [ready_queue.get(timeout=15) for _ in processes]
        assert {item[0] for item in ready} == {"ready"}
        assert len({item[2] for item in ready}) == 2
        start_event.set()
        outcomes = [result_queue.get(timeout=15) for _ in processes]
        acquired = [item for item in outcomes if item[0] == "acquired"]
        blocked = [item for item in outcomes if item[0] == "blocked"]
        assert len(acquired) == 1
        assert len(blocked) == 1
        assert "active" in blocked[0][4]
        assert acquired[0][2] in {item[2] for item in ready}
        release_event.set()
        assert result_queue.get(timeout=15)[0] == "released"
        for process in processes:
            process.join(timeout=15)
        stuck = [process.pid for process in processes if process.is_alive()]
        if stuck:
            pytest.fail(f"spawn lease workers did not exit: {stuck}")
        assert all(process.exitcode == 0 for process in processes)

        # The winner released its token; the parent can acquire again.
        lease = parent_repo.acquire_period_lease("2026-08", "parent", ttl_seconds=60)
        lease.release()
    finally:
        release_event.set()
        for process in processes:
            if process.is_alive():
                process.terminate()
        for process in processes:
            process.join(timeout=10)
        ready_queue.close()
        result_queue.close()


def test_spawn_processes_publication_guard_prevents_latest_regression(tmp_path: Path) -> None:
    """Exercise publication latest serialization across independent PIDs."""

    root = tmp_path / "ratings"
    parent_repo = _repo(tmp_path)
    parent_repo.publish_final(_snapshot(status="final", period="2026-08", generation="g08"))
    payloads = (
        _spawn_plain_snapshot_mapping("2026-09", "g09"),
        _spawn_plain_snapshot_mapping("2026-10", "g10"),
    )
    assert all(isinstance(payload["records"], dict) for payload in payloads)
    ctx = mp.get_context("spawn")
    start_event = ctx.Event()
    ready_queue = ctx.Queue()
    result_queue = ctx.Queue()
    processes = [
        ctx.Process(target=_spawn_publication_worker, args=(str(root), payload, start_event, ready_queue, result_queue))
        for payload in payloads
    ]
    try:
        for process in processes:
            process.start()
        ready = [ready_queue.get(timeout=15) for _ in processes]
        assert {item[0] for item in ready} == {"ready"}
        assert len({item[2] for item in ready}) == 2
        start_event.set()
        outcomes = [result_queue.get(timeout=15) for _ in processes]
        assert all(item[0] in {"published", "publication-error"} for item in outcomes)
        by_generation = {item[1]: item for item in outcomes}
        assert set(by_generation) == {"g09", "g10"}
        assert by_generation["g10"][0] == "published"
        if by_generation["g09"][0] == "publication-error":
            assert "older period" in by_generation["g09"][4]
        else:
            assert by_generation["g09"][0] == "published"
        for process in processes:
            process.join(timeout=15)
        stuck = [process.pid for process in processes if process.is_alive()]
        if stuck:
            pytest.fail(f"spawn publication workers did not exit: {stuck}")
        assert all(process.exitcode == 0 for process in processes)
        manifest = parent_repo.read_latest_manifest()
        assert manifest is not None
        assert manifest.period == "2026-10"
        before_regression_attempt = manifest
        with pytest.raises(RepositoryError, match="older period"):
            parent_repo.publish_final(_snapshot(status="final", period="2026-09", generation="parent-g09"))
        after_regression_attempt = parent_repo.read_latest_manifest()
        assert after_regression_attempt is not None
        assert after_regression_attempt.period == "2026-10"
        assert after_regression_attempt.generation == before_regression_attempt.generation
        assert after_regression_attempt.artifact_hash == before_regression_attempt.artifact_hash
        assert after_regression_attempt == before_regression_attempt
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
        for process in processes:
            process.join(timeout=10)
        ready_queue.close()
        result_queue.close()


def test_concurrent_different_bytes_same_preliminary_artifact_has_one_immutable_error(tmp_path: Path) -> None:
    root = tmp_path / "ratings"
    repo_a = SourceRatingRepository(root)
    repo_b = SourceRatingRepository(root)
    repo_a.ensure_layout()
    repo_b.ensure_layout()
    snapshots = []
    for label in ("a", "b"):
        base = _snapshot()
        snapshots.append(
            RatingSnapshot(
                period=base.period,
                status=base.status,
                generation=base.generation,
                methodology_version=base.methodology_version,
                run_id=base.run_id,
                evaluated_at=base.evaluated_at,
                published_at=base.published_at,
                input_hash=base.input_hash,
                records=base.records,
                metadata={"writer": label},
            )
        )
    barrier = Barrier(2)

    def write(args):
        repo, snapshot = args
        barrier.wait()
        try:
            return repo.write_preliminary(snapshot)
        except RepositoryError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ((repo_a, snapshots[0]), (repo_b, snapshots[1]))))
    paths = [result for result in results if isinstance(result, Path)]
    errors = [result for result in results if isinstance(result, RepositoryError)]
    assert len(paths) == 1
    assert len(errors) == 1
    assert "immutable" in str(errors[0])
    assert repo_a.read_snapshot(paths[0]).metadata in ({"writer": "a"}, {"writer": "b"})


def test_publication_guard_prevents_period_regression_under_concurrency(tmp_path: Path) -> None:
    root = tmp_path / "ratings"
    repo_a = SourceRatingRepository(root)
    repo_b = SourceRatingRepository(root)
    repo_a.ensure_layout()
    repo_b.ensure_layout()
    snapshots = (
        _snapshot(status="final", period="2026-10", generation="g10"),
        _snapshot(status="final", period="2026-09", generation="g09"),
    )
    barrier = Barrier(2)

    def publish(args):
        repo, snapshot = args
        barrier.wait()
        try:
            return repo.publish_final(snapshot)
        except RepositoryError as exc:
            return exc

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(publish, ((repo_a, snapshots[0]), (repo_b, snapshots[1]))))
    manifest = repo_a.read_latest_manifest()
    assert manifest is not None
    assert manifest.period == "2026-10"


def test_final_artifact_hash_validation_and_write_failures_preserve_previous_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path)
    previous = repo.publish_final(_snapshot(status="final", generation="g1"))

    def fail_artifact(path: Path, data: bytes) -> None:
        raise RepositoryError("injected artifact write failure")

    monkeypatch.setattr(repo, "_write_immutable_artifact", fail_artifact)
    with pytest.raises(RepositoryError, match="artifact write"):
        repo.publish_final(_snapshot(status="final", generation="g2"))
    assert repo.read_latest_manifest() == previous
    monkeypatch.undo()

    def fail_hash(data: bytes) -> str:
        raise RepositoryError("injected hash failure")

    monkeypatch.setattr(repo, "_content_hash", fail_hash)
    with pytest.raises(RepositoryError, match="hash failure"):
        repo.publish_final(_snapshot(status="final", generation="g2"))
    monkeypatch.undo()
    assert repo.read_latest_manifest() == previous

    def write_bad_artifact(path: Path, data: bytes) -> None:
        path.write_bytes(b"{}")

    monkeypatch.setattr(repo, "_write_immutable_artifact", write_bad_artifact)
    with pytest.raises(RepositoryError, match="missing fields"):
        repo.publish_final(_snapshot(status="final", generation="g2"))
    monkeypatch.undo()
    assert repo.read_latest_manifest() == previous
