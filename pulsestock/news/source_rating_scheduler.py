"""Calendar-driven orchestration for monthly source-rating phases.

The scheduler deliberately contains no rating or manifest persistence logic.
It only decides which period is due and delegates phase work to the injected
updater.  All calendar boundaries are New York local calendar boundaries;
the updater/repository remain the owners of durable run state and artifacts.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import calendar
import threading
from typing import Any
from zoneinfo import ZoneInfo


_NEW_YORK = ZoneInfo("America/New_York")
_UTC = timezone.utc
_VALID_COORDINATORS = frozenset({"external_codex_terra", "in_process_provider"})
_DEFAULT_RETRY_MINUTES = 15
_MAX_WAIT_SECONDS = 7 * 24 * 60 * 60


def _mapping_value(value: Any, key: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(key, default)
    return getattr(value, key, default)


def _aware(value: datetime, *, name: str = "datetime") -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _period_from_local(value: datetime) -> str:
    return f"{value.year:04d}-{value.month:02d}"


def _next_period(period: str) -> str:
    year, month = (int(part) for part in period.split("-", 1))
    if month == 12:
        year, month = year + 1, 1
    else:
        month += 1
    return f"{year:04d}-{month:02d}"


def _local_boundary(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    # Midnight and 23:00 are not in a DST gap or overlap in New York.  Keeping
    # the zone object on the result allows callers to compare the instant in
    # UTC while preserving the local boundary for display/debugging.
    return datetime(year, month, day, hour, minute, tzinfo=_NEW_YORK)


def _last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]


@dataclass(frozen=True)
class SchedulerResult:
    """The outcome of one scheduler decision."""

    period: str | None
    phase: str
    status: str
    next_check_at: datetime
    message: str = ""

    def __post_init__(self) -> None:
        if self.period is not None:
            object.__setattr__(self, "period", str(self.period))
        object.__setattr__(self, "phase", str(self.phase))
        object.__setattr__(self, "status", str(self.status))
        object.__setattr__(self, "message", str(self.message))
        _aware(self.next_check_at, name="next_check_at")


class MonthlyRatingScheduler:
    """Coordinate monthly preliminary/intervention/publication phases.

    ``external_codex_terra`` leaves intervention and publication to the
    external automation.  ``in_process_provider`` uses the updater's injected
    provider, intervening at 00:00 local and publishing at/after 00:30 local.
    """

    def __init__(
        self,
        config: Any,
        repository: Any,
        updater: Any,
        *,
        intervention_coordinator: str = "external_codex_terra",
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if intervention_coordinator not in _VALID_COORDINATORS:
            raise ValueError(
                "intervention_coordinator must be 'external_codex_terra' or 'in_process_provider'"
            )
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable")
        self._config = config
        self._repository = repository
        self._updater = updater
        self._intervention_coordinator = intervention_coordinator
        self._clock = clock or (lambda: datetime.now(_UTC))
        self._retry_minutes = self._read_retry_minutes(config)

        # These sets are only short-lived safeguards for narrow repository
        # test doubles or a result whose updater state is being flushed.  The
        # repository/updater remain authoritative across process restarts.
        self._preliminary_seen: set[str] = set()
        self._intervention_seen: set[str] = set()
        self._final_seen: set[str] = set()
        # One lock covers the complete check -> delegate -> state-mark cycle.
        # This prevents a manual tick and the worker tick from both starting
        # the same phase while still allowing the internal helper calls to
        # record their result safely.
        self._tick_lock = threading.RLock()
        self._worker_lock = threading.RLock()
        self._worker: threading.Thread | None = None
        self._last_result: SchedulerResult | None = None

    @property
    def last_result(self) -> SchedulerResult | None:
        """Most recent result observed by :meth:`tick` or ``run_forever``."""

        with self._tick_lock:
            return self._last_result

    @property
    def intervention_coordinator(self) -> str:
        return self._intervention_coordinator

    @staticmethod
    def _read_retry_minutes(config: Any) -> int:
        value = _mapping_value(config, "retry_interval_minutes", None)
        if value is None:
            value = _mapping_value(config, "retry_minutes", None)
        if value is None:
            value = _mapping_value(config, "scheduler_retry_minutes", None)
        if value is None and isinstance(config, Mapping):
            intervention = config.get("intervention", {})
            if isinstance(intervention, Mapping):
                value = intervention.get("retry_interval_minutes")
        try:
            minutes = int(value if value is not None else _DEFAULT_RETRY_MINUTES)
        except (TypeError, ValueError):
            minutes = _DEFAULT_RETRY_MINUTES
        return max(1, min(minutes, 24 * 60))

    def _now(self, now: datetime | None) -> datetime:
        selected = self._clock() if now is None else now
        return _aware(selected, name="now")

    @staticmethod
    def _status(value: Any) -> str:
        status = _mapping_value(value, "status", "")
        return str(status)

    @staticmethod
    def _phase(value: Any) -> str:
        phase = _mapping_value(value, "phase", "")
        return str(phase)

    @staticmethod
    def _message(value: Any) -> str:
        return str(_mapping_value(value, "message", ""))

    @staticmethod
    def _period(value: Any) -> str | None:
        period = _mapping_value(value, "period", None)
        return None if period is None else str(period)

    def _manifest(self) -> Any:
        reader = getattr(self._repository, "read_latest_manifest", None)
        if reader is None:
            return None
        return reader()

    def _manifest_matches(self, manifest: Any, period: str) -> bool:
        if manifest is None:
            return False
        method = _mapping_value(self._config, "methodology_version", "v1")
        return self._period(manifest) == period and str(_mapping_value(manifest, "methodology_version", "")) == str(method)

    def _read_state(self, method_name: str, period: str) -> Any:
        reader = getattr(self._repository, method_name, None)
        if reader is None:
            return None
        return reader(period)

    def _expected_methodology(self) -> str:
        return str(_mapping_value(self._config, "methodology_version", "v1"))

    @staticmethod
    def _missing_artifact(exc: BaseException) -> bool:
        if isinstance(exc, (FileNotFoundError, KeyError)):
            return True
        message = str(exc).lower()
        return "not found" in message or "missing" in message

    def _read_preliminary_artifact(self, period: str, run_id: str | None = None) -> Any:
        reader = getattr(self._repository, "read_preliminary", None)
        if reader is None:
            return None
        try:
            if run_id:
                try:
                    return reader(period, run_id=run_id)
                except TypeError:
                    # Narrow test doubles may expose only read_preliminary(period).
                    return reader(period)
            return reader(period)
        except Exception as exc:
            if self._missing_artifact(exc):
                return None
            raise

    def _valid_preliminary_artifact(
        self,
        period: str,
        *,
        run_id: str | None = None,
        input_hash: str | None = None,
        methodology_version: str | None = None,
    ) -> bool:
        artifact = self._read_preliminary_artifact(period, run_id)
        if artifact is None:
            return False
        expected_methodology = self._expected_methodology()
        if methodology_version is not None and str(methodology_version) != expected_methodology:
            return False
        actual_period = self._period(artifact)
        actual_methodology = _mapping_value(artifact, "methodology_version", None)
        actual_status = _mapping_value(artifact, "status", None)
        actual_run_id = _mapping_value(artifact, "run_id", None)
        actual_input_hash = _mapping_value(artifact, "input_hash", None)
        if (
            actual_period != period
            or str(actual_methodology) != expected_methodology
            or str(actual_status) != "preliminary"
            or not str(actual_run_id or "")
            or not str(actual_input_hash or "")
        ):
            return False
        if run_id is not None and str(actual_run_id) != str(run_id):
            return False
        if input_hash is not None and str(actual_input_hash) != str(input_hash):
            return False
        return True

    def _state_binding(self, state: Any, period: str, *, run_state: bool = False) -> tuple[str, str, str] | None:
        if not isinstance(state, Mapping) and state is None:
            return None
        if self._period(state) != period:
            return None
        expected_methodology = self._expected_methodology()
        if run_state:
            methodology = _mapping_value(state, "methodology_version", None)
            run_id = _mapping_value(state, "run_id", None)
            input_hash = _mapping_value(state, "input_hash", None)
            artifact_path = _mapping_value(state, "artifact_path", None)
        else:
            methodology = _mapping_value(state, "preliminary_methodology_version", None)
            run_id = _mapping_value(state, "preliminary_run_id", None)
            input_hash = _mapping_value(state, "preliminary_input_hash", None)
            artifact_path = _mapping_value(state, "preliminary_artifact_path", None)
        if (
            str(methodology or "") != expected_methodology
            or not str(run_id or "")
            or not str(input_hash or "")
            or not str(artifact_path or "")
        ):
            return None
        return str(run_id), str(input_hash), str(methodology)

    def _preliminary_exists(self, period: str) -> bool:
        if period in self._preliminary_seen:
            return True
        intervention_state = self._read_state("read_intervention_state", period)
        intervention_phase = self._phase(intervention_state)
        if intervention_phase in {
            "intervention_pending",
            "intervention_complete",
            "intervention",
            "publish",
            "final",
        }:
            binding = self._state_binding(intervention_state, period)
            if binding is not None and self._valid_preliminary_artifact(
                period,
                run_id=binding[0],
                input_hash=binding[1],
                methodology_version=binding[2],
            ):
                self._preliminary_seen.add(period)
                return True
            # A present but stale/corrupt intervention binding must not be
            # rescued by a separately stale run-state record.
            return False
        run_state = self._read_state("read_run_state", period)
        if self._phase(run_state) in {"preliminary", "intervention", "publish", "final"} and self._status(run_state) in {
            "success",
            "complete",
            "idempotent",
        }:
            binding = self._state_binding(run_state, period, run_state=True)
            if binding is not None and self._valid_preliminary_artifact(
                period,
                run_id=binding[0],
                input_hash=binding[1],
                methodology_version=binding[2],
            ):
                self._preliminary_seen.add(period)
                return True
            return False

        # A real repository may have a durable artifact while a state file was
        # lost.  The artifact itself still has to carry a complete preliminary
        # binding before it can suppress a refresh.
        if self._valid_preliminary_artifact(period):
            self._preliminary_seen.add(period)
            return True
        return False

    def _intervention_exists(self, period: str) -> bool:
        if period in self._intervention_seen:
            return True
        state = self._read_state("read_intervention_state", period)
        if self._phase(state) in {"intervention_complete", "complete", "publish", "final"}:
            self._intervention_seen.add(period)
            return True
        run_state = self._read_state("read_run_state", period)
        if self._phase(run_state) in {"intervention", "publish", "final"} and self._status(run_state) in {
            "success",
            "complete",
            "idempotent",
        }:
            self._intervention_seen.add(period)
            return True
        return False

    def _is_success(self, result: Any, phase: str) -> bool:
        status = self._status(result)
        result_phase = self._phase(result)
        if status not in {"success", "complete", "idempotent", "noop"}:
            return False
        return not result_phase or result_phase == phase

    def _retry_result(self, period: str | None, phase: str, now: datetime, message: str) -> SchedulerResult:
        return SchedulerResult(period, phase, "failed", now + timedelta(minutes=self._retry_minutes), message)

    def _pending_result(self, period: str, local: datetime, *, message: str = "") -> SchedulerResult:
        return SchedulerResult(period, "intervention", "intervention_pending", self._next_boundary(local), message)

    def _ensure_preliminary(self, period: str, now: datetime) -> SchedulerResult | None:
        if self._preliminary_exists(period):
            return None
        try:
            result = self._updater.refresh_preliminary(period, now=now)
        except Exception as exc:
            return self._retry_result(period, "preliminary", now, f"preliminary phase failed: {exc}")
        if not self._is_success(result, "preliminary"):
            message = self._message(result) or "preliminary phase did not complete"
            return self._retry_result(period, "preliminary", now, message)
        self._preliminary_seen.add(period)
        return None

    def _next_boundary(self, local: datetime) -> datetime:
        last = _last_day(local.year, local.month)
        if local.day == last and local.hour < 23:
            return _local_boundary(local.year, local.month, last, 23)
        if local.day == last and local.hour >= 23:
            next_period = _next_period(_period_from_local(local))
            year, month = (int(part) for part in next_period.split("-", 1))
            return _local_boundary(year, month, 1, 0)
        if local.day == 1 and local.hour == 0 and local.minute < 30:
            return _local_boundary(local.year, local.month, 1, 0, 30)
        return _local_boundary(local.year, local.month, last, 23)

    def _record(self, result: SchedulerResult) -> SchedulerResult:
        self._last_result = result
        return result

    def tick(self, *, now: datetime | None = None) -> SchedulerResult:
        """Perform one deterministic, non-blocking scheduler decision.

        Repository/state read failures are contained as a bounded failed
        result.  Input validation (notably a naive ``now``) remains an API
        error and is intentionally not converted into a retry result.
        """

        with self._tick_lock:
            current = self._now(now)
            local = current.astimezone(_NEW_YORK)
            current_period = _period_from_local(local)
            last = _last_day(local.year, local.month)
            due_period = _next_period(current_period) if local.day == last and local.hour >= 23 else current_period
            try:
                return self._tick_unlocked(now=current)
            except Exception as exc:
                return self._record(
                    self._retry_result(
                        due_period,
                        "scheduler",
                        current,
                        f"scheduler state read failed: {exc}",
                    )
                )

    def _tick_unlocked(self, *, now: datetime | None = None) -> SchedulerResult:
        """Run one tick while ``_tick_lock`` is held by the caller."""

        current = self._now(now)
        local = current.astimezone(_NEW_YORK)
        current_period = _period_from_local(local)
        last = _last_day(local.year, local.month)
        period = _next_period(current_period) if local.day == last and local.hour >= 23 else current_period
        manifest = self._manifest()

        # A matching publication is a no-op for the period that is actually
        # due.  On the last day at 23:00 the due period is the *next* month,
        # so a healthy current-month final must not suppress its preliminary
        # evaluation.
        if self._manifest_matches(manifest, period):
            self._final_seen.add(period)
            return self._record(
                SchedulerResult(period, "publish", "noop", self._next_boundary(local), "final already published")
            )

        if local.day == last and local.hour < 23:
            return self._record(SchedulerResult(None, "idle", "not_due", self._next_boundary(local)))

        preliminary_failure = self._ensure_preliminary(period, current)
        if preliminary_failure is not None:
            return self._record(preliminary_failure)

        # A concurrent external caller may have finished publication while
        # preliminary work was running.  Re-read the manifest before entering
        # an in-process phase.
        manifest = self._manifest()
        if self._manifest_matches(manifest, period):
            self._final_seen.add(period)
            return self._record(
                SchedulerResult(period, "publish", "noop", self._next_boundary(local), "final already published")
            )

        # The 23:00 boundary only prepares the upcoming period.  Intervention
        # starts at local midnight, so never run it on the preceding day.
        if period != current_period:
            return self._record(SchedulerResult(period, "preliminary", "success", self._next_boundary(local)))

        if self._intervention_coordinator == "external_codex_terra":
            return self._record(self._pending_result(period, local))

        # In-process intervention begins at local midnight.  Publication is a
        # separate 00:30 boundary so the external contract remains auditable.
        if not self._intervention_exists(period):
            try:
                result = self._updater.intervene(period, now=current)
            except Exception as exc:
                return self._record(self._retry_result(period, "intervention", current, f"intervention phase failed: {exc}"))
            if not self._is_success(result, "intervention"):
                message = self._message(result) or "intervention phase did not complete"
                return self._record(self._retry_result(period, "intervention", current, message))
            self._intervention_seen.add(period)
            if local.hour == 0 and local.minute < 30:
                return self._record(
                    SchedulerResult(period, "intervention", "success", self._next_boundary(local), self._message(result))
                )

        if local.hour == 0 and local.minute < 30:
            return self._record(SchedulerResult(period, "intervention", "success", self._next_boundary(local)))

        if period in self._final_seen or self._manifest_matches(self._manifest(), period):
            self._final_seen.add(period)
            return self._record(
                SchedulerResult(period, "publish", "noop", self._next_boundary(local), "final already published")
            )
        try:
            result = self._updater.publish_final(period, now=current)
        except Exception as exc:
            return self._record(self._retry_result(period, "publish", current, f"publish phase failed: {exc}"))
        if not self._is_success(result, "publish"):
            message = self._message(result) or "publish phase did not complete"
            return self._record(self._retry_result(period, "publish", current, message))
        self._final_seen.add(period)
        return self._record(SchedulerResult(period, "publish", "success", self._next_boundary(local), self._message(result)))

    @staticmethod
    def _wait_seconds(result: SchedulerResult, now: datetime) -> float:
        try:
            seconds = (result.next_check_at - now).total_seconds()
        except Exception:
            seconds = 1.0
        if seconds <= 0:
            seconds = 0.001
        return min(float(seconds), float(_MAX_WAIT_SECONDS))

    def run_forever(self, stop_event: threading.Event, *, clock: Callable[[], datetime] | None = None) -> None:
        """Run immediate ticks until ``stop_event`` is set.

        Waiting is exclusively delegated to ``Event.wait`` so callers can
        interrupt a long boundary wait without a polling sleep.
        """

        if not hasattr(stop_event, "wait") or not hasattr(stop_event, "is_set"):
            raise TypeError("stop_event must provide wait() and is_set()")
        selected_clock = self._clock if clock is None else clock
        if not callable(selected_clock):
            raise TypeError("clock must be callable")
        while not stop_event.is_set():
            try:
                current = _aware(selected_clock(), name="clock() result")
                result = self.tick(now=current)
            except Exception as exc:
                try:
                    current = _aware(selected_clock(), name="clock() result")
                except Exception:
                    current = datetime.now(_UTC)
                result = self._retry_result(None, "worker", current, f"scheduler tick failed: {exc}")
                with self._tick_lock:
                    self._last_result = result
            if stop_event.is_set():
                break
            stop_event.wait(self._wait_seconds(result, current))


def _construct_scheduler(settings: Any, updater: Any) -> MonthlyRatingScheduler:
    config = _mapping_value(settings, "config", None)
    repository = _mapping_value(settings, "repository", None)
    coordinator = _mapping_value(settings, "intervention_coordinator", "external_codex_terra")
    if config is None and settings is not None and not isinstance(settings, Mapping):
        # A RatingConfig is accepted directly as ``settings``.
        if _mapping_value(settings, "methodology_version", None) is not None:
            config = settings
    if repository is None:
        repository = _mapping_value(settings, "rating_repository", None)
    if config is None or repository is None:
        raise TypeError("settings must provide config and repository when scheduler is omitted")
    return MonthlyRatingScheduler(config, repository, updater, intervention_coordinator=coordinator)


def start_source_rating_worker(
    settings: Any,
    stop_event: threading.Event,
    *,
    registry: Any,
    service: Any,
    updater: Any,
    scheduler: MonthlyRatingScheduler | None = None,
    clock: Callable[[], datetime] | None = None,
) -> threading.Thread:
    """Start one explicitly requested, dormant worker thread.

    ``registry`` and ``service`` are accepted as stable construction-context
    arguments; the worker itself does not touch them.  Duplicate protection is
    stored on the scheduler instance, never in module-global state.
    """

    del registry, service
    selected = scheduler or _construct_scheduler(settings, updater)
    lock = getattr(selected, "_worker_lock", None)
    if lock is None:
        lock = threading.RLock()
        setattr(selected, "_worker_lock", lock)
    with lock:
        existing = getattr(selected, "_worker", None)
        if existing is not None and existing.is_alive():
            raise RuntimeError("source rating worker already running")

        def run() -> None:
            try:
                if clock is None:
                    selected.run_forever(stop_event)
                else:
                    selected.run_forever(stop_event, clock=clock)
            finally:
                with lock:
                    if getattr(selected, "_worker", None) is threading.current_thread():
                        setattr(selected, "_worker", None)

        thread = threading.Thread(target=run, name="news-source-ratings", daemon=True)
        setattr(selected, "_worker", thread)
        thread.start()
        return thread


__all__ = ["MonthlyRatingScheduler", "SchedulerResult", "start_source_rating_worker"]
