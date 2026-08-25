from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import importlib
import threading
from threading import Event, Thread
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from pulsestock.news.source_rating_scheduler import (
    MonthlyRatingScheduler,
    SchedulerResult,
    start_source_rating_worker,
)


NY = ZoneInfo("America/New_York")
UTC = timezone.utc


@dataclass
class FakeManifest:
    period: str
    methodology_version: str = "v1"


@dataclass
class FakeRun:
    period: str
    phase: str
    status: str = "success"
    message: str = ""


@dataclass
class FakePreliminary:
    period: str
    methodology_version: str = "v1"
    run_id: str = "run-1"
    input_hash: str = "hash-1"
    status: str = "preliminary"


class FakeRepository:
    def __init__(self, *, manifest: FakeManifest | None = None) -> None:
        self.manifest = manifest
        self.run_states: dict[str, dict[str, object]] = {}
        self.intervention_states: dict[str, dict[str, object]] = {}
        self.preliminary_artifacts: dict[str, FakePreliminary] = {}
        self.read_manifest_calls = 0

    def read_latest_manifest(self):
        self.read_manifest_calls += 1
        return self.manifest

    def read_run_state(self, period: str):
        return self.run_states.get(period)

    def write_run_state(self, period: str, state):
        self.run_states[period] = dict(state)

    def read_intervention_state(self, period: str):
        return self.intervention_states.get(period)

    def write_intervention_state(self, period: str, state):
        self.intervention_states[period] = dict(state)

    def read_preliminary(self, period: str, run_id=None):
        artifact = self.preliminary_artifacts.get(period)
        if artifact is None:
            raise RuntimeError("preliminary artifact not found")
        if run_id is not None and run_id != artifact.run_id:
            raise RuntimeError("preliminary artifact not found")
        return artifact


class FakeUpdater:
    def __init__(self, repository: FakeRepository, *, fail_phase: str | None = None) -> None:
        self.repository = repository
        self.fail_phase = fail_phase
        self.calls: list[tuple[str, str]] = []

    def refresh_preliminary(self, period: str, *, now=None, force=False):
        self.calls.append(("preliminary", period))
        if self.fail_phase == "preliminary":
            return FakeRun(period, "preliminary", "failed", "refresh failed")
        self.repository.run_states[period] = {
            "phase": "preliminary",
            "status": "success",
            "period": period,
            "methodology_version": "v1",
            "run_id": "run-1",
            "input_hash": "hash-1",
            "artifact_path": f"preliminary/{period}-v1-run-1.json",
        }
        self.repository.intervention_states[period] = {
            "phase": "intervention_pending",
            "period": period,
            "preliminary_methodology_version": "v1",
            "preliminary_run_id": "run-1",
            "preliminary_input_hash": "hash-1",
            "preliminary_artifact_path": f"preliminary/{period}-v1-run-1.json",
        }
        self.repository.preliminary_artifacts[period] = FakePreliminary(period)
        return FakeRun(period, "preliminary")

    def intervene(self, period: str, *, now=None):
        self.calls.append(("intervention", period))
        if self.fail_phase == "intervention":
            return FakeRun(period, "intervention", "failed", "intervention failed")
        self.repository.intervention_states[period] = {
            "phase": "intervention_complete",
            "period": period,
        }
        return FakeRun(period, "intervention")

    def publish_final(self, period: str, *, now=None, intervention_result=None):
        self.calls.append(("publish", period))
        if self.fail_phase == "publish":
            return FakeRun(period, "publish", "failed", "publish failed")
        self.repository.manifest = FakeManifest(period)
        self.repository.run_states[period] = {
            "phase": "publish",
            "status": "success",
            "period": period,
        }
        return FakeRun(period, "publish")


def config(**kwargs):
    return SimpleNamespace(methodology_version="v1", retry_interval_minutes=15, **kwargs)


def make_scheduler(*, coordinator="external_codex_terra", manifest=None, updater=None):
    repository = FakeRepository(manifest=manifest)
    updater = updater or FakeUpdater(repository)
    return MonthlyRatingScheduler(config(), repository, updater, intervention_coordinator=coordinator), repository, updater


def _prepared_in_process_repository(*, phase: str = "intervention_pending") -> FakeRepository:
    period = "2026-09"
    repository = FakeRepository()
    repository.preliminary_artifacts[period] = FakePreliminary(period)
    repository.intervention_states[period] = {
        "phase": phase,
        "period": period,
        "preliminary_methodology_version": "v1",
        "preliminary_run_id": "run-1",
        "preliminary_input_hash": "hash-1",
        "preliminary_artifact_path": f"preliminary/{period}-v1-run-1.json",
    }
    return repository


def test_last_day_2259_is_not_due_and_2300_starts_next_period_preliminary():
    scheduler, _, updater = make_scheduler()
    before = datetime(2026, 8, 31, 22, 59, tzinfo=NY)
    result = scheduler.tick(now=before)
    assert result.status == "not_due"
    assert updater.calls == []
    result = scheduler.tick(now=datetime(2026, 8, 31, 23, 0, tzinfo=NY))
    assert result.period == "2026-09"
    assert result.phase == "preliminary"
    assert result.status == "success"
    assert updater.calls == [("preliminary", "2026-09")]


def test_midnight_external_marks_pending_without_intervention_or_publish():
    scheduler, _, updater = make_scheduler()
    result = scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY))
    assert result.period == "2026-09"
    assert result.status == "intervention_pending"
    assert result.next_check_at.astimezone(NY).hour == 0
    assert updater.calls == [("preliminary", "2026-09")]
    scheduler.tick(now=datetime(2026, 9, 1, 0, 30, tzinfo=NY))
    assert updater.calls == [("preliminary", "2026-09")]


def test_in_process_provider_intervenes_at_midnight_and_publishes_at_0030():
    scheduler, repository, updater = make_scheduler(coordinator="in_process_provider")
    first = scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY))
    assert first.status == "success"
    assert updater.calls == [("preliminary", "2026-09"), ("intervention", "2026-09")]
    second = scheduler.tick(now=datetime(2026, 9, 1, 0, 30, tzinfo=NY))
    assert second.phase == "publish"
    assert second.status == "success"
    assert updater.calls[-1] == ("publish", "2026-09")
    assert repository.manifest.period == "2026-09"


def test_catch_up_on_day_two_and_year_boundary():
    scheduler, _, updater = make_scheduler()
    result = scheduler.tick(now=datetime(2027, 1, 2, 12, 0, tzinfo=NY))
    assert result.period == "2027-01"
    assert updater.calls == [("preliminary", "2027-01")]


@pytest.mark.parametrize(
    ("instant", "expected_local"),
    [
        (datetime(2026, 7, 31, 3, 0, tzinfo=UTC), datetime(2026, 7, 31, 23, 0, tzinfo=NY)),
        (datetime(2026, 12, 1, 4, 0, tzinfo=UTC), datetime(2026, 12, 1, 0, 0, tzinfo=NY)),
    ],
)
def test_dst_and_winter_utc_mapping_use_new_york_zone(instant, expected_local):
    scheduler, _, updater = make_scheduler()
    result = scheduler.tick(now=instant)
    assert result.next_check_at.astimezone(NY) == expected_local
    assert updater.calls == [("preliminary", result.period)]


def test_weekend_is_a_normal_calendar_day():
    scheduler, _, updater = make_scheduler()
    result = scheduler.tick(now=datetime(2026, 5, 31, 23, 0, tzinfo=NY))
    assert result.period == "2026-06"
    assert updater.calls == [("preliminary", "2026-06")]


def test_current_final_matching_period_is_noop_and_duplicate_tick_is_idempotent():
    scheduler, repository, updater = make_scheduler(manifest=FakeManifest("2026-09"))
    now = datetime(2026, 9, 1, 0, 30, tzinfo=NY)
    first = scheduler.tick(now=now)
    second = scheduler.tick(now=now)
    assert first.status == second.status == "noop"
    assert updater.calls == []
    assert repository.read_manifest_calls == 2


def test_last_day_boundary_starts_next_period_even_when_current_final_exists():
    scheduler, _, updater = make_scheduler(manifest=FakeManifest("2026-08"))
    result = scheduler.tick(now=datetime(2026, 8, 31, 23, 0, tzinfo=NY))
    assert result.period == "2026-09"
    assert result.phase == "preliminary"
    assert updater.calls == [("preliminary", "2026-09")]


def test_failure_uses_configured_retry_interval():
    repository = FakeRepository()
    updater = FakeUpdater(repository, fail_phase="preliminary")
    scheduler = MonthlyRatingScheduler(config(), repository, updater)
    now = datetime(2026, 9, 1, 1, 0, tzinfo=NY)
    result = scheduler.tick(now=now)
    assert result.status == "failed"
    assert result.next_check_at == now + timedelta(minutes=15)


def test_worker_is_named_daemon_and_duplicate_live_start_is_rejected():
    scheduler, _, _ = make_scheduler()
    stop = Event()
    started = Event()

    def run_forever(event, *, clock=None):
        started.set()
        event.wait(1)

    scheduler.run_forever = run_forever
    thread = start_source_rating_worker({}, stop, registry=object(), service=object(), updater=object(), scheduler=scheduler)
    assert started.wait(1)
    assert thread.name == "news-source-ratings"
    assert thread.daemon
    with pytest.raises(RuntimeError, match="already running"):
        start_source_rating_worker({}, stop, registry=object(), service=object(), updater=object(), scheduler=scheduler)
    stop.set()
    thread.join(1)
    assert not thread.is_alive()


def test_run_forever_ticks_immediately_and_waits_via_stop_event():
    scheduler, _, updater = make_scheduler()
    stop = Event()
    waits: list[float] = []

    class FakeEvent:
        def is_set(self):
            return bool(waits)

        def wait(self, seconds):
            waits.append(seconds)
            stop.set()
            return True

    scheduler.run_forever(FakeEvent(), clock=lambda: datetime(2026, 8, 31, 22, 59, tzinfo=NY))
    assert waits and waits[0] > 0
    assert updater.calls == []


def test_scheduler_rejects_naive_clock_input():
    scheduler, _, _ = make_scheduler()
    with pytest.raises(ValueError, match="aware"):
        scheduler.tick(now=datetime(2026, 9, 1, 0, 0))


@pytest.mark.parametrize("failure", ["manifest", "intervention", "run"])
def test_tick_contains_repository_read_failures_as_bounded_failed_result(failure):
    repository = FakeRepository()
    updater = FakeUpdater(repository)
    if failure == "manifest":
        repository.read_latest_manifest = lambda: (_ for _ in ()).throw(RuntimeError("manifest read boom"))
    elif failure == "intervention":
        repository.read_intervention_state = lambda period: (_ for _ in ()).throw(RuntimeError("intervention read boom"))
    else:
        repository.read_run_state = lambda period: (_ for _ in ()).throw(RuntimeError("run read boom"))
    scheduler = MonthlyRatingScheduler(config(), repository, updater)
    now = datetime(2026, 9, 1, 1, 0, tzinfo=NY)
    result = scheduler.tick(now=now)
    assert result.status == "failed"
    assert result.next_check_at == now + timedelta(minutes=15)
    assert "boom" in result.message


@pytest.mark.parametrize("field", ["period", "methodology", "run", "input", "artifact"])
def test_stale_or_invalid_preliminary_binding_is_refreshed(field):
    repository = FakeRepository()
    period = "2026-09"
    repository.intervention_states[period] = {
        "phase": "intervention_pending",
        "period": period if field != "period" else "2026-08",
        "preliminary_methodology_version": "v1" if field != "methodology" else "old",
        "preliminary_run_id": "run-1" if field != "run" else "other-run",
        "preliminary_input_hash": "hash-1" if field != "input" else "other-hash",
        "preliminary_artifact_path": f"preliminary/{period}-v1-run-1.json" if field != "artifact" else "",
    }
    repository.preliminary_artifacts[period] = FakePreliminary(
        period=period,
        methodology_version="v1",
        run_id="run-1",
        input_hash="hash-1",
    )
    updater = FakeUpdater(repository)
    scheduler = MonthlyRatingScheduler(config(), repository, updater)
    result = scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY))
    assert result.status == "intervention_pending"
    assert updater.calls == [("preliminary", period)]


def test_preliminary_state_with_wrong_artifact_metadata_is_refreshed():
    repository = FakeRepository()
    repository.intervention_states["2026-09"] = {
        "phase": "intervention_pending",
        "period": "2026-09",
        "preliminary_methodology_version": "v1",
        "preliminary_run_id": "run-1",
        "preliminary_input_hash": "hash-1",
        "preliminary_artifact_path": "preliminary/2026-09-v1-run-1.json",
    }
    repository.preliminary_artifacts["2026-09"] = FakePreliminary(
        period="2026-09", methodology_version="old", run_id="run-1", input_hash="hash-1"
    )
    updater = FakeUpdater(repository)
    scheduler = MonthlyRatingScheduler(config(), repository, updater)
    scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY))
    assert updater.calls == [("preliminary", "2026-09")]


def test_worker_failure_does_not_overwrite_durable_updater_state():
    repository = FakeRepository()
    repository.run_states["2026-09"] = {
        "phase": "preliminary",
        "status": "success",
        "period": "2026-09",
        "methodology_version": "v1",
        "run_id": "run-1",
        "input_hash": "hash-1",
        "artifact_path": "preliminary/2026-09-v1-run-1.json",
    }
    updater = FakeUpdater(repository, fail_phase="intervention")
    repository.intervention_states["2026-09"] = {
        "phase": "intervention_pending",
        "period": "2026-09",
        "preliminary_methodology_version": "v1",
        "preliminary_run_id": "run-1",
        "preliminary_input_hash": "hash-1",
        "preliminary_artifact_path": "preliminary/2026-09-v1-run-1.json",
    }
    repository.preliminary_artifacts["2026-09"] = FakePreliminary("2026-09")
    before = dict(repository.run_states["2026-09"])
    scheduler = MonthlyRatingScheduler(config(), repository, updater, intervention_coordinator="in_process_provider")
    stop = Event()
    waits = 0

    def wait(seconds):
        nonlocal waits
        waits += 1
        stop.set()
        return True

    class OneWaitEvent:
        def is_set(self):
            return stop.is_set()

        def wait(self, seconds):
            return wait(seconds)

    scheduler.run_forever(OneWaitEvent(), clock=lambda: datetime(2026, 9, 1, 0, 0, tzinfo=NY))
    assert waits == 1
    assert repository.run_states["2026-09"] == before


def test_concurrent_ticks_are_serialized_and_execute_each_phase_once():
    repository = FakeRepository()
    entered = Event()
    release = Event()

    class SlowUpdater(FakeUpdater):
        def refresh_preliminary(self, period, *, now=None, force=False):
            entered.set()
            release.wait(timeout=2)
            return super().refresh_preliminary(period, now=now, force=force)

    updater = SlowUpdater(repository)
    scheduler = MonthlyRatingScheduler(config(), repository, updater)
    results: list[SchedulerResult] = []
    failures: list[BaseException] = []

    def run():
        try:
            results.append(scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY)))
        except BaseException as exc:  # pragma: no cover - diagnostic only
            failures.append(exc)

    first = Thread(target=run)
    second = Thread(target=run)
    first.start()
    assert entered.wait(2)
    # The second invocation must wait behind the scheduler lock; releasing the
    # updater gate lets the first complete and the second observe state.
    second.start()
    release.set()
    first.join(3)
    second.join(3)
    assert not failures
    assert not first.is_alive() and not second.is_alive()
    assert updater.calls == [("preliminary", "2026-09")]
    assert all(result.status == "intervention_pending" for result in results)


def test_concurrent_in_process_midnight_intervention_is_exactly_once():
    repository = _prepared_in_process_repository()

    class SlowInterventionUpdater(FakeUpdater):
        def __init__(self, repository):
            super().__init__(repository)
            self.started = Event()
            self.release = Event()
            self.duplicate = Event()

        def intervene(self, period, *, now=None):
            self.calls.append(("intervention", period))
            if self.calls.count(("intervention", period)) > 1:
                self.duplicate.set()
            self.started.set()
            self.release.wait(timeout=2)
            self.repository.intervention_states[period] = {
                "phase": "intervention_complete",
                "period": period,
                "preliminary_methodology_version": "v1",
                "preliminary_run_id": "run-1",
                "preliminary_input_hash": "hash-1",
                "preliminary_artifact_path": f"preliminary/{period}-v1-run-1.json",
            }
            return FakeRun(period, "intervention")

    updater = SlowInterventionUpdater(repository)
    scheduler = MonthlyRatingScheduler(config(), repository, updater, intervention_coordinator="in_process_provider")
    results: list[SchedulerResult] = []
    failures: list[BaseException] = []

    def run_tick():
        try:
            results.append(scheduler.tick(now=datetime(2026, 9, 1, 0, 0, tzinfo=NY)))
        except BaseException as exc:  # pragma: no cover - diagnostic only
            failures.append(exc)

    first = Thread(target=run_tick)
    second = Thread(target=run_tick)
    first.start()
    assert updater.started.wait(1)
    second.start()
    # A scheduler without the instance lock enters the updater a second time;
    # the lock-holding implementation keeps the second tick behind this gate.
    assert not updater.duplicate.wait(1.0)
    updater.release.set()
    first.join(3)
    second.join(3)
    assert not failures
    assert not first.is_alive() and not second.is_alive()
    assert updater.calls == [("intervention", "2026-09")]
    assert repository.intervention_states["2026-09"]["phase"] == "intervention_complete"
    assert len(results) == 2 and all(result.status == "success" for result in results)


def test_concurrent_in_process_publish_at_0030_is_exactly_once():
    repository = _prepared_in_process_repository(phase="intervention_complete")

    class SlowPublishUpdater(FakeUpdater):
        def __init__(self, repository):
            super().__init__(repository)
            self.started = Event()
            self.release = Event()
            self.duplicate = Event()

        def publish_final(self, period, *, now=None, intervention_result=None):
            self.calls.append(("publish", period))
            if self.calls.count(("publish", period)) > 1:
                self.duplicate.set()
            self.started.set()
            self.release.wait(timeout=2)
            self.repository.manifest = FakeManifest(period)
            self.repository.run_states[period] = {
                "phase": "publish",
                "status": "success",
                "period": period,
            }
            return FakeRun(period, "publish")

    updater = SlowPublishUpdater(repository)
    scheduler = MonthlyRatingScheduler(config(), repository, updater, intervention_coordinator="in_process_provider")
    results: list[SchedulerResult] = []
    failures: list[BaseException] = []

    def run_tick():
        try:
            results.append(scheduler.tick(now=datetime(2026, 9, 1, 0, 30, tzinfo=NY)))
        except BaseException as exc:  # pragma: no cover - diagnostic only
            failures.append(exc)

    first = Thread(target=run_tick)
    second = Thread(target=run_tick)
    first.start()
    assert updater.started.wait(1)
    second.start()
    assert not updater.duplicate.wait(1.0)
    updater.release.set()
    first.join(3)
    second.join(3)
    assert not failures
    assert not first.is_alive() and not second.is_alive()
    assert updater.calls == [("publish", "2026-09")]
    assert repository.manifest is not None and repository.manifest.period == "2026-09"
    assert len(results) == 2
    assert {result.status for result in results} == {"success", "noop"}


def test_december_last_day_rolls_to_january():
    scheduler, _, updater = make_scheduler()
    result = scheduler.tick(now=datetime(2026, 12, 31, 23, 0, tzinfo=NY))
    assert result.period == "2027-01"
    assert updater.calls == [("preliminary", "2027-01")]


def test_dst_boundaries_have_distinct_new_york_offsets():
    scheduler, _, _ = make_scheduler()
    summer = scheduler.tick(now=datetime(2026, 7, 31, 3, 0, tzinfo=UTC))
    winter = scheduler.tick(now=datetime(2026, 12, 1, 4, 0, tzinfo=UTC))
    assert summer.next_check_at.astimezone(NY).utcoffset() == timedelta(hours=-4)
    assert winter.next_check_at.astimezone(NY).utcoffset() == timedelta(hours=-5)
    assert summer.next_check_at.astimezone(UTC) == datetime(2026, 8, 1, 3, 0, tzinfo=UTC)
    assert winter.next_check_at.astimezone(UTC) == datetime(2026, 12, 1, 5, 0, tzinfo=UTC)


def test_importing_scheduler_has_no_thread_start_side_effect(monkeypatch):
    calls: list[object] = []
    original = threading.Thread

    class SpyThread(original):
        def __init__(self, *args, **kwargs):
            calls.append((args, kwargs))
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(threading, "Thread", SpyThread)
    import pulsestock.news.source_rating_scheduler as module

    importlib.reload(module)
    assert calls == []


def test_real_worker_thread_stops_and_can_restart_cleanly():
    scheduler, _, _ = make_scheduler()
    first_stop = Event()
    first = start_source_rating_worker({}, first_stop, registry=object(), service=object(), updater=object(), scheduler=scheduler)
    first_stop.set()
    first.join(2)
    assert not first.is_alive()

    second_stop = Event()
    second = start_source_rating_worker({}, second_stop, registry=object(), service=object(), updater=object(), scheduler=scheduler)
    second_stop.set()
    second.join(2)
    assert not second.is_alive()
