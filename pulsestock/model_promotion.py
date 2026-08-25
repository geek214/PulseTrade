from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
import math
from numbers import Integral, Real
from typing import Any, Mapping, Sequence


class PromotionState(str, Enum):
    RESEARCH_CANDIDATE = "research_candidate"
    PAPER_VALIDATING = "paper_validating"
    PAPER_QUALIFIED = "paper_qualified"


@dataclass(frozen=True)
class PromotionDecision:
    state: PromotionState
    passed: bool
    failed_checks: tuple[str, ...]


_RECONCILIATION_KEYS = ("cash", "trades", "positions", "nav")
_ALERT_KEYS = (
    "catalog_hash",
    "price_integrity",
    "reconciliation",
    "drift",
    "slippage",
)
_MANIFEST_FIXED_ROLE_KEYS = {
    "artifact:active_catalog_manifest",
    "artifact:canonical_catalog_artifact",
    "artifact:ivv_membership_file",
    "artifact:model_artifact",
}
_MANIFEST_AGGREGATE_KEYS = {
    "structure",
    "artifact_hashes",
    "experiment_id",
    "verified",
}


def _mapping(value: object) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _finite_number(value: object) -> float | None:
    if isinstance(value, Real) and type(value) is not bool:
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _strict_true(value: object) -> bool:
    return type(value) is bool and value is True


def _strict_false(value: object) -> bool:
    return type(value) is bool and value is False


def _config_number(
    config: Mapping[str, Any],
    key: str,
    default: float,
    *,
    stricter: str,
) -> float | None:
    supplied = _finite_number(config.get(key, default))
    if supplied is None:
        return None
    return max(default, supplied) if stricter == "higher" else min(default, supplied)


def _model_universe_size(config: Mapping[str, Any]) -> int | None:
    value = config.get("expected_model_universe_size", 397)
    if isinstance(value, Integral) and type(value) is not bool and int(value) > 0:
        return int(value)
    return None


def _manifest_status_valid(value: object) -> bool:
    try:
        status = _mapping(value)
        if not status:
            return False
        if any(type(key) is not str for key in status):
            return False
        if not all(_strict_true(item) for item in status.values()):
            return False

        keys = set(status)
        required = _MANIFEST_AGGREGATE_KEYS | _MANIFEST_FIXED_ROLE_KEYS
        price_prefix = "artifact:price_input:"
        price_keys = keys.difference(required)
        if not price_keys:
            return False

        indices: list[int] = []
        for key in price_keys:
            if not key.startswith(price_prefix):
                return False
            suffix = key[len(price_prefix) :]
            if not suffix or not suffix.isascii() or not suffix.isdecimal():
                return False
            index = int(suffix)
            if suffix != str(index):
                return False
            indices.append(index)

        return (
            keys == required | price_keys
            and sorted(indices) == list(range(len(indices)))
        )
    except Exception:
        return False


def evaluate_research_gate(
    report: object,
    manifest_status: object,
    config: object,
) -> PromotionDecision:
    """Evaluate separated predictive, realized-path, and governance evidence.

    Required report mappings are ``ranking_report``, ``portfolio_report``,
    ``model_universe_diagnostics``, and ``execution_evidence``.  Predictive
    Rank IC is read only from ``ranking_report``; all realized values are read
    only from ``portfolio_report``.
    """
    failed: list[str] = []
    report_map = _mapping(report) or {}
    config_is_mapping = isinstance(config, Mapping)
    config_map = config if config_is_mapping else {}

    if not _manifest_status_valid(manifest_status):
        failed.append("manifest_verification_failed")

    ranking = _mapping(report_map.get("ranking_report"))
    portfolio = _mapping(report_map.get("portfolio_report"))
    if ranking is None:
        failed.append("ranking_report_missing")
        ranking = {}
    if portfolio is None:
        failed.append("portfolio_report_missing")
        portfolio = {}

    expected_size = _model_universe_size(config_map)
    minimum_rank_ic = _config_number(
        config_map, "minimum_blind_rank_ic", 0.03, stricter="higher"
    )
    required_cost = _config_number(
        config_map, "required_round_trip_cost_bps", 40.0, stricter="higher"
    )
    minimum_sharpe = _config_number(
        config_map,
        "minimum_annualized_after_cost_sharpe",
        0.80,
        stricter="higher",
    )
    minimum_drawdown = _config_number(
        config_map, "minimum_maximum_drawdown", -0.20, stricter="higher"
    )
    maximum_sector = _config_number(
        config_map, "maximum_sector_weight", 0.40, stricter="lower"
    )
    if not config_is_mapping or any(
        value is None
        for value in (
            expected_size,
            minimum_rank_ic,
            required_cost,
            minimum_sharpe,
            minimum_drawdown,
            maximum_sector,
        )
    ):
        failed.append("promotion_config_invalid")

    universe = _mapping(report_map.get("model_universe_diagnostics")) or {}
    if universe.get("universe_method") != "ivv_intersect_canonical_catalog":
        failed.append("model_universe_method_invalid")
    intersection_count = universe.get("intersection_count")
    if not (
        expected_size is not None
        and isinstance(intersection_count, Integral)
        and type(intersection_count) is not bool
        and int(intersection_count) == expected_size
    ):
        failed.append("model_universe_size_mismatch")

    execution = _mapping(report_map.get("execution_evidence")) or {}
    if execution.get("entry_price_source") != "next_session_open":
        failed.append("entry_price_not_next_session_open")
    observed_cost = _finite_number(execution.get("round_trip_cost_bps"))
    if not (
        observed_cost is not None
        and required_cost is not None
        and math.isclose(observed_cost, required_cost, rel_tol=0.0, abs_tol=1e-12)
    ):
        failed.append("required_cost_scenario_missing")
    reconciliation = _mapping(execution.get("reconciliation")) or {}
    if not all(_strict_true(reconciliation.get(key)) for key in _RECONCILIATION_KEYS):
        failed.append("portfolio_reconciliation_failed")

    if ranking.get("metric_scope") != "predictive_cross_section":
        failed.append("ranking_metric_scope_invalid")
    rank_ic = _finite_number(ranking.get("rank_ic_mean"))
    if not (
        rank_ic is not None
        and minimum_rank_ic is not None
        and rank_ic >= minimum_rank_ic
    ):
        failed.append("blind_rank_ic_below_threshold")

    if portfolio.get("metric_scope") != "realized_portfolio_path":
        failed.append("portfolio_metric_scope_invalid")
    excess = _finite_number(portfolio.get("benchmark_annualized_excess_return"))
    if excess is None or excess <= 0.0:
        failed.append("portfolio_excess_return_not_positive")
    sharpe = _finite_number(portfolio.get("sharpe_ratio"))
    if not (
        sharpe is not None
        and minimum_sharpe is not None
        and sharpe >= minimum_sharpe
    ):
        failed.append("after_cost_sharpe_below_threshold")
    drawdown = _finite_number(portfolio.get("maximum_drawdown"))
    if not (
        drawdown is not None
        and minimum_drawdown is not None
        and drawdown >= minimum_drawdown
    ):
        failed.append("maximum_drawdown_too_low")
    sector_weight = _finite_number(portfolio.get("sector_concentration"))
    if not (
        sector_weight is not None
        and maximum_sector is not None
        and sector_weight <= maximum_sector
    ):
        failed.append("sector_weight_above_limit")
    if not _strict_false(portfolio.get("point_in_time_membership")):
        failed.append("point_in_time_membership_invalid")
    if not _strict_true(portfolio.get("survivorship_bias_warning")):
        failed.append("survivorship_bias_warning_missing")
    if not _strict_true(report_map.get("report_values_reproducible")):
        failed.append("report_values_not_reproducible")

    ordered = tuple(dict.fromkeys(failed))
    return PromotionDecision(
        state=PromotionState.RESEARCH_CANDIDATE,
        passed=bool(not ordered),
        failed_checks=ordered,
    )


def _iso_date(value: object) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            return None
    return None


def _add_calendar_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _positive_config_int(
    config: Mapping[str, Any], key: str, minimum: int
) -> int | None:
    value = config.get(key, minimum)
    if isinstance(value, Integral) and type(value) is not bool and int(value) > 0:
        return max(minimum, int(value))
    return None


def _paper_horizon(config: Mapping[str, Any]) -> int | None:
    value = config.get("required_horizon_sessions", 18)
    if isinstance(value, Integral) and type(value) is not bool and int(value) == 18:
        return 18
    return None


def _qualifying_snapshots(
    snapshots: object,
    as_of: date | None,
    required_horizon: int,
) -> tuple[list[date], int, bool]:
    if not isinstance(snapshots, Sequence) or isinstance(snapshots, (str, bytes)):
        return [], 0, False
    observations: list[date] = []
    identities: set[tuple[str, str, str]] = set()
    experiment_ids: set[str] = set()
    invalid_experiment_id = False
    for raw in snapshots:
        snapshot = _mapping(raw)
        if snapshot is None:
            continue
        horizon = snapshot.get("horizon_days")
        entry = _iso_date(snapshot.get("entry_date"))
        due = _iso_date(snapshot.get("due_date"))
        signal = _iso_date(snapshot.get("signal_date"))
        base_qualifying = (
            _strict_true(snapshot.get("settled"))
            and isinstance(horizon, Integral)
            and type(horizon) is not bool
            and int(horizon) == required_horizon
            and snapshot.get("entry_convention") == "next_session_open"
            and _strict_true(snapshot.get("qualifying_entry_convention"))
            and entry is not None
            and due is not None
            and signal is not None
            and entry > signal
            and due > entry
            and as_of is not None
            and entry <= as_of
            and due <= as_of
        )
        if not base_qualifying:
            continue
        experiment_id = snapshot.get("experiment_id")
        if not (
            isinstance(experiment_id, str)
            and experiment_id.strip()
            and experiment_id == experiment_id.strip()
        ):
            invalid_experiment_id = True
            continue
        experiment_ids.add(experiment_id)
        identity = (experiment_id, entry.isoformat(), due.isoformat())
        if identity in identities:
            continue
        identities.add(identity)
        observations.append(entry)
    experiment_valid = not invalid_experiment_id and len(experiment_ids) == 1
    return observations, len(identities), experiment_valid


def _alerts_clear(value: object) -> bool:
    if isinstance(value, Mapping):
        return all(key in value for key in _ALERT_KEYS) and all(
            _strict_false(value[key]) for key in _ALERT_KEYS
        )
    if isinstance(value, (list, tuple, set, frozenset)):
        return len(value) == 0
    return False


def evaluate_paper_gate(forward_report: object, config: object) -> PromotionDecision:
    """Qualify only settled 18-session next-open prospective observations."""
    failed: list[str] = []
    report = _mapping(forward_report) or {}
    config_is_mapping = isinstance(config, Mapping)
    config_map = config if config_is_mapping else {}

    months = _positive_config_int(config_map, "minimum_prospective_months", 6)
    snapshot_minimum = _positive_config_int(config_map, "minimum_settled_snapshots", 90)
    required_horizon = _paper_horizon(config_map)
    minimum_sharpe = _config_number(
        config_map, "minimum_forward_sharpe", 0.50, stricter="higher"
    )
    minimum_drawdown = _config_number(
        config_map, "minimum_maximum_drawdown", -0.20, stricter="higher"
    )
    if not config_is_mapping or any(
        value is None
        for value in (
            months,
            snapshot_minimum,
            required_horizon,
            minimum_sharpe,
            minimum_drawdown,
        )
    ):
        failed.append("promotion_config_invalid")

    as_of = _iso_date(report.get("as_of_date"))
    if as_of is None:
        failed.append("as_of_date_invalid")
    observations, count, experiment_valid = _qualifying_snapshots(
        report.get("snapshots"),
        as_of,
        18,
    )
    if not experiment_valid:
        failed.append("snapshot_experiment_id_invalid")
    duration_valid = bool(
        observations
        and as_of is not None
        and months is not None
        and as_of >= _add_calendar_months(min(observations), months)
    )
    if not duration_valid:
        failed.append("prospective_duration_below_six_months")
    if snapshot_minimum is None or count < snapshot_minimum:
        failed.append("settled_snapshot_count_below_minimum")

    if report.get("metric_scope") != "realized_portfolio_path":
        failed.append("forward_metric_scope_invalid")
    excess = _finite_number(
        report.get("portfolio_excess_return_after_realized_costs")
    )
    if excess is None or excess <= 0.0:
        failed.append("forward_excess_return_not_positive")
    sharpe = _finite_number(report.get("sharpe_ratio"))
    if not (
        sharpe is not None
        and minimum_sharpe is not None
        and sharpe >= minimum_sharpe
    ):
        failed.append("forward_sharpe_below_threshold")
    drawdown = _finite_number(report.get("maximum_drawdown"))
    if not (
        drawdown is not None
        and minimum_drawdown is not None
        and drawdown >= minimum_drawdown
    ):
        failed.append("forward_drawdown_too_low")
    if not _alerts_clear(report.get("unresolved_alerts")):
        failed.append("unresolved_forward_alerts")

    ordered = tuple(dict.fromkeys(failed))
    return PromotionDecision(
        state=(
            PromotionState.PAPER_QUALIFIED
            if not ordered
            else PromotionState.PAPER_VALIDATING
        ),
        passed=bool(not ordered),
        failed_checks=ordered,
    )
