from __future__ import annotations

import argparse
from copy import deepcopy
from dataclasses import asdict, is_dataclass
from datetime import date
from enum import Enum
import importlib.util
import hashlib
import json
import math
from numbers import Real
import os
import platform
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pulsestock.binance_stocks import (
    BinanceStocksClient,
    BinanceStocksError,
    load_binance_product_history,
    refresh_binance_stock_pool,
    summarize_binance_product_history,
)
from pulsestock.automation import AutomatedExecutionEngine
from pulsestock.config import Settings, ensure_project_directories, load_settings
from pulsestock.config import model_config_for_horizon
from pulsestock.data import download_yahoo_prices, import_price_file
from pulsestock.forward_validation import (
    aggregate_status,
    evaluate_snapshot,
    file_sha256,
    prepare_snapshot,
    qualifying_cohort_evidence,
)
from pulsestock.historical_evaluation import (
    resolve_historical_evaluation_window,
    slice_execution_prices,
    validate_score_coverage,
)
from pulsestock.metrics import ranking_report
from pulsestock.model import load_model, train_model
from pulsestock.model_promotion import evaluate_paper_gate, evaluate_research_gate
from pulsestock.pipeline import (
    build_historical_ranking,
    build_latest_ranking,
    build_training_dataset,
    load_validated_prices,
)
from pulsestock.portfolio_backtest import PortfolioConfig, run_portfolio_backtest
from pulsestock.portfolio_metrics import cost_stress_report, portfolio_report
from pulsestock.research_manifest import (
    ResearchManifest,
    build_research_manifest,
    verify_research_manifest,
)
from pulsestock.reporting import write_json, write_ranking, write_review
from pulsestock.review import read_selected_symbols, review_candidates
from pulsestock.research_archive import ResearchArchiveCollector
from pulsestock.safety import assert_execution_disabled
from pulsestock.stock_catalog_runtime import load_active_stock_catalog
from pulsestock.universe import (
    build_active_model_universe,
    download_symbols,
    load_universe,
    refresh_universe,
)
from pulsestock.news.source_rating_cli import (
    command_source_ratings_compare_intervention,
    command_source_ratings_intervene,
    command_source_ratings_publish,
    command_source_ratings_prepare_intervention,
    command_source_ratings_status,
    command_source_ratings_update,
)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, float) and not pd.notna(value):
        return None
    if hasattr(value, "item"):
        return _json_safe(value.item())
    return value


_RESEARCH_ARTIFACT_NAMES = (
    "trades.csv",
    "positions.csv",
    "nav.csv",
    "portfolio_report.json",
    "cost_stress.json",
    "promotion_decision.json",
    "research_manifest.json",
)
_RESEARCH_CSV_SCHEMAS = {
    "trades.csv": (
        "trade_date",
        "signal_date",
        "cohort_id",
        "Symbol",
        "Sector",
        "event",
        "intended_notional",
        "filled_notional",
        "quantity",
        "price",
        "cost",
        "participation",
        "holding_sessions",
        "rejection_reason",
    ),
    "positions.csv": (
        "date",
        "cohort_id",
        "signal_date",
        "Symbol",
        "Sector",
        "quantity",
        "entry_price",
        "mark_price",
        "market_value",
        "weight",
        "unrealized_pnl",
    ),
    "nav.csv": (
        "date",
        "cash",
        "market_value",
        "nav",
        "gross_exposure",
        "net_exposure",
        "daily_return",
    ),
}
_RESEARCH_JSON_NAMES = (
    "portfolio_report.json",
    "cost_stress.json",
    "promotion_decision.json",
    "research_manifest.json",
)
_MANIFEST_FIXED_ROLES = (
    "active_catalog_manifest",
    "canonical_catalog_artifact",
    "ivv_membership_file",
    "model_artifact",
)
_PAPER_STATES = {"paper_validating", "paper_qualified"}
_HISTORICAL_EVALUATION_MODE = "historical_out_of_sample"
_HISTORICAL_ENTRY_CONVENTION = "next_session_open"
_HISTORICAL_UNIVERSE_METHOD = "fixed_current_ivv_intersect_canonical_catalog"


def _research_json_value(value: Any) -> Any:
    """Convert research evidence to deterministic, portable strict JSON values."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("research JSON cannot contain NaN or infinity")
        return 0.0 if value == 0.0 else value
    if isinstance(value, (pd.Timestamp, datetime, date)):
        if pd.isna(value):
            return None
        return value.isoformat()
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, Enum):
        return _research_json_value(value.value)
    if is_dataclass(value):
        return _research_json_value(asdict(value))
    if isinstance(value, dict):
        return {
            str(key): _research_json_value(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_research_json_value(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [
            _research_json_value(item)
            for item in sorted(value, key=lambda item: repr(item))
        ]
    if hasattr(value, "item"):
        return _research_json_value(value.item())
    try:
        if bool(pd.isna(value)):
            return None
    except (TypeError, ValueError):
        pass
    raise ValueError(f"research JSON contains unsupported value type {type(value).__name__}")


def _strict_json_bytes(value: Any) -> bytes:
    return json.dumps(
        _research_json_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def _write_csv_artifact(path: Path, frame: pd.DataFrame) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        frame.to_csv(handle, index=False, lineterminator="\n")
        handle.flush()
        os.fsync(handle.fileno())


def _write_json_artifact(path: Path, value: Any) -> None:
    encoded = _strict_json_bytes(value)
    with path.open("wb") as handle:
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())


def _validate_research_csv(name: str, frame: Any) -> None:
    if not isinstance(frame, pd.DataFrame):
        raise ValueError(f"{name} must be a DataFrame")
    expected = list(_RESEARCH_CSV_SCHEMAS[name])
    if list(frame.columns) != expected:
        raise ValueError(f"{name} schema does not match the portfolio output contract")


def _nonempty_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    result = value.strip()
    return result or None


def _strict_finite_number(value: object) -> float | None:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _valid_sha256(value: object) -> bool:
    return bool(
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _require_mapping(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _require_date(value: object, label: str) -> pd.Timestamp:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an ISO date")
    parsed = pd.to_datetime(value, errors="coerce", utc=True)
    if pd.isna(parsed):
        raise ValueError(f"{label} must be an ISO date")
    normalized = pd.Timestamp(parsed).tz_localize(None).normalize()
    if normalized.date().isoformat() != value:
        raise ValueError(f"{label} must be an ISO date")
    return normalized


def _historical_positive_int(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive integer")
    return value


def _historical_nonnegative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{label} must be a nonnegative integer")
    return value


def _historical_costs(value: object, label: str) -> list[float]:
    if not isinstance(value, list):
        raise ValueError(f"{label} must be a list")
    costs = [_strict_finite_number(item) for item in value]
    if any(item is None or item < 0 for item in costs):
        raise ValueError(f"{label} must contain finite nonnegative costs")
    normalized = [float(item) for item in costs if item is not None]
    if len(normalized) != 3 or set(normalized) != {20.0, 40.0, 70.0}:
        raise ValueError(f"{label} must contain exactly 20, 40, and 70 bps once")
    return normalized


def _historical_execution_evidence(trades: object) -> dict[str, int | bool]:
    """Count literal historical fills and require matched entry/exit keys."""
    template: dict[str, int | bool] = {
        "filled_entry_count": 0,
        "filled_exit_count": 0,
        "rejected_order_count": 0,
        "settled_cohort_count": 0,
        "unmatched_entry_count": 0,
        "unmatched_exit_count": 0,
        "publishable": False,
    }
    if not isinstance(trades, pd.DataFrame):
        return template
    required = {"cohort_id", "Symbol", "event"}
    if required.difference(trades.columns):
        return template
    try:
        frame = trades.loc[:, ["cohort_id", "Symbol", "event"]].copy(deep=True)
        if frame.isna().any().any():
            return template
        for column in frame:
            frame[column] = frame[column].astype(str).str.strip()
        if (frame["cohort_id"].eq("") | frame["Symbol"].eq("")).any():
            return template
        entries = frame.loc[frame["event"].eq("entry")]
        exits = frame.loc[frame["event"].eq("exit")]
        rejected = frame.loc[frame["event"].eq("rejected")]
        entry_keys = set(zip(entries["cohort_id"], entries["Symbol"], strict=True))
        exit_keys = set(zip(exits["cohort_id"], exits["Symbol"], strict=True))
        unmatched_entries = entry_keys.difference(exit_keys)
        unmatched_exits = exit_keys.difference(entry_keys)
        entered_by_cohort: dict[str, set[tuple[str, str]]] = {}
        for key in entry_keys:
            entered_by_cohort.setdefault(key[0], set()).add(key)
        settled_cohort_count = sum(
            1
            for keys in entered_by_cohort.values()
            if keys and keys.issubset(exit_keys)
        )
        evidence: dict[str, int | bool] = {
            "filled_entry_count": int(len(entries)),
            "filled_exit_count": int(len(exits)),
            "rejected_order_count": int(len(rejected)),
            "settled_cohort_count": int(settled_cohort_count),
            "unmatched_entry_count": int(len(unmatched_entries)),
            "unmatched_exit_count": int(len(unmatched_exits)),
            "publishable": bool(
                len(entries) > 0
                and len(exits) > 0
                and settled_cohort_count > 0
                and not unmatched_entries
                and not unmatched_exits
            ),
        }
        return evidence
    except Exception:
        return template


def _require_historical_realized_labels(scores: object) -> None:
    if not isinstance(scores, pd.DataFrame):
        raise ValueError("historical scores must be a DataFrame")
    required = ("target_rank", "target_excess_return", "target_outperform")
    missing = [column for column in required if column not in scores]
    if missing:
        raise ValueError(
            "historical scores missing realized labels: " + ", ".join(missing)
        )
    for column in required:
        values = pd.to_numeric(scores[column], errors="coerce").to_numpy(dtype=float)
        if not np.isfinite(values).all():
            raise ValueError(f"historical scores contain non-finite {column}")


def _historical_manifest_identity(manifest: dict[str, Any]) -> str:
    """Recompute the immutable manifest identity from its portable payload."""
    payload = {
        "schema": manifest["identity_schema_version"],
        "artifacts": [
            {
                "role": artifact["role"],
                "identity_name": artifact["identity_name"],
                "sha256": artifact["sha256"],
            }
            for artifact in manifest["tracked_artifacts"]
        ],
        "canonical_catalog_release": manifest["canonical_catalog_release"],
        "feature_columns": manifest["feature_columns"],
        "research_config": manifest["normalized_config"],
        "evaluation_start": manifest["evaluation_start"],
        "evaluation_end": manifest["evaluation_end"],
    }
    return hashlib.sha256(
        json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    ).hexdigest()


def _historical_execution_dates(
    frame: pd.DataFrame,
    column: str,
    label: str,
) -> pd.Series:
    if frame.empty:
        return pd.Series(dtype="datetime64[ns]")
    try:
        values = pd.to_datetime(frame[column], errors="raise", utc=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} contain invalid dates") from exc
    normalized = values.dt.tz_localize(None).dt.normalize()
    if normalized.isna().any():
        raise ValueError(f"{label} contain invalid dates")
    return normalized


def _validate_historical_package_consistency(
    artifacts: dict[str, Any],
    manifest: dict[str, Any],
    *,
    trades: pd.DataFrame,
    positions: pd.DataFrame,
    nav: pd.DataFrame,
) -> None:
    """Apply additional immutable checks only to historical OOS packages."""
    report = _require_mapping(artifacts["portfolio_report.json"], "portfolio_report.json")
    normalized_config = _require_mapping(
        manifest["normalized_config"], "research_manifest.json.normalized_config"
    )
    report_mode = report.get("evaluation_mode")
    manifest_mode = normalized_config.get("evaluation_mode")
    if (
        report_mode != _HISTORICAL_EVALUATION_MODE
        and manifest_mode != _HISTORICAL_EVALUATION_MODE
    ):
        return
    if (
        report_mode != _HISTORICAL_EVALUATION_MODE
        or manifest_mode != _HISTORICAL_EVALUATION_MODE
    ):
        raise ValueError("historical evaluation mode must agree across report and manifest")

    required_report = {
        "evaluation_start",
        "evaluation_end",
        "settlement_end",
        "production_train_end",
        "effective_top_k",
        "signal_session_count",
        "minimum_scored_names",
        "maximum_scored_names",
        "filled_entry_count",
        "filled_exit_count",
        "rejected_order_count",
        "settled_cohort_count",
        "ranking_report",
        "backtest_diagnostics",
    }
    missing_report = sorted(required_report.difference(report))
    if missing_report:
        raise ValueError(
            "historical portfolio_report.json missing required fields: "
            + ", ".join(missing_report)
        )
    start = _require_date(report["evaluation_start"], "portfolio_report.json.evaluation_start")
    end = _require_date(report["evaluation_end"], "portfolio_report.json.evaluation_end")
    settlement = _require_date(report["settlement_end"], "portfolio_report.json.settlement_end")
    train_end = _require_date(
        report["production_train_end"], "portfolio_report.json.production_train_end"
    )
    if not (train_end < start <= end <= settlement):
        raise ValueError("historical portfolio_report.json dates are inconsistent")
    if (
        manifest["evaluation_start"] != start.date().isoformat()
        or manifest["evaluation_end"] != end.date().isoformat()
    ):
        raise ValueError("historical report dates do not match the manifest")

    effective_top_k = _historical_positive_int(
        report["effective_top_k"], "portfolio_report.json.effective_top_k"
    )
    signal_session_count = _historical_positive_int(
        report["signal_session_count"], "portfolio_report.json.signal_session_count"
    )
    minimum_scored_names = _historical_positive_int(
        report["minimum_scored_names"], "portfolio_report.json.minimum_scored_names"
    )
    maximum_scored_names = _historical_positive_int(
        report["maximum_scored_names"], "portfolio_report.json.maximum_scored_names"
    )
    if minimum_scored_names > maximum_scored_names or effective_top_k > minimum_scored_names:
        raise ValueError("historical score coverage fields are inconsistent")
    counts = {
        name: _historical_nonnegative_int(report[name], f"portfolio_report.json.{name}")
        for name in (
            "filled_entry_count",
            "filled_exit_count",
            "rejected_order_count",
            "settled_cohort_count",
        )
    }

    required_config = {
        "horizon_days",
        "portfolio_backtest",
        "cost_scenarios_bps",
        "entry_convention",
        "universe_method",
        "production_train_end",
        "model",
        "live_execution_authorized",
    }
    missing_config = sorted(required_config.difference(normalized_config))
    if missing_config:
        raise ValueError(
            "historical manifest normalized_config missing required fields: "
            + ", ".join(missing_config)
        )
    if normalized_config["horizon_days"] != 18:
        raise ValueError("historical manifest horizon must be 18")
    portfolio_config = _require_mapping(
        normalized_config["portfolio_backtest"],
        "research_manifest.json.normalized_config.portfolio_backtest",
    )
    if _historical_positive_int(
        portfolio_config.get("effective_top_k"),
        "historical manifest effective_top_k",
    ) != effective_top_k:
        raise ValueError("historical Top-K does not match the manifest")
    configured_primary_cost = _strict_finite_number(
        portfolio_config.get("round_trip_cost_bps")
    )
    if configured_primary_cost is None or not math.isclose(
        configured_primary_cost, 40.0, rel_tol=0.0, abs_tol=1e-12
    ):
        raise ValueError("historical primary cost must be 40 bps")
    configured_costs = _historical_costs(
        normalized_config["cost_scenarios_bps"],
        "historical manifest cost_scenarios_bps",
    )
    manifest_costs = _historical_costs(
        manifest["cost_scenarios_bps"], "research_manifest.json cost_scenarios_bps"
    )
    if len(configured_costs) != len(manifest_costs) or any(
        not math.isclose(left, right, rel_tol=0.0, abs_tol=1e-12)
        for left, right in zip(configured_costs, manifest_costs, strict=True)
    ):
        raise ValueError("historical manifest cost fields disagree")
    if (
        normalized_config["entry_convention"] != _HISTORICAL_ENTRY_CONVENTION
        or normalized_config["universe_method"] != _HISTORICAL_UNIVERSE_METHOD
        or normalized_config["live_execution_authorized"] is not False
        or not isinstance(normalized_config["model"], dict)
    ):
        raise ValueError("historical manifest methodology is invalid")
    if _require_date(
        normalized_config["production_train_end"],
        "research_manifest.json.normalized_config.production_train_end",
    ) != train_end:
        raise ValueError("historical production_train_end does not match the manifest")
    if report["universe_method"] != normalized_config["universe_method"]:
        raise ValueError("historical universe method does not match the manifest")
    if report["catalog_release_id"] != manifest["catalog_release_id"]:
        raise ValueError("historical catalog release does not match the manifest")

    diagnostics = _require_mapping(
        report["backtest_diagnostics"], "portfolio_report.json.backtest_diagnostics"
    )
    if _historical_positive_int(
        diagnostics.get("top_k"), "portfolio_report.json.backtest_diagnostics.top_k"
    ) != effective_top_k or diagnostics.get("horizon_days") != 18:
        raise ValueError("historical backtest diagnostics do not match report Top-K/horizon")
    observed_cost = _strict_finite_number(diagnostics.get("round_trip_cost_bps"))
    if observed_cost is None or not math.isclose(
        observed_cost, configured_primary_cost, rel_tol=0.0, abs_tol=1e-12
    ):
        raise ValueError("historical primary cost does not match backtest diagnostics")
    ranking = _require_mapping(report["ranking_report"], "portfolio_report.json.ranking_report")
    if (
        ranking.get("metric_scope") != "predictive_cross_section"
        or _nonempty_text(ranking.get("metric_scope_warning")) is None
    ):
        raise ValueError("historical ranking report predictive scope is invalid")
    ranking_top_k = _strict_finite_number(ranking.get("top_k"))
    if ranking_top_k is None or not math.isclose(
        ranking_top_k, float(effective_top_k), rel_tol=0.0, abs_tol=1e-12
    ):
        raise ValueError("historical ranking report Top-K is inconsistent")
    forward = _require_mapping(report["forward_validation"], "portfolio_report.json.forward_validation")
    if forward.get("snapshots") != []:
        raise ValueError("historical package must not contain prospective snapshots")
    if forward.get("snapshot_status") != {}:
        raise ValueError("historical package must have an empty snapshot status")
    decision = _require_mapping(
        artifacts["promotion_decision.json"], "promotion_decision.json"
    )
    paper = _require_mapping(decision["paper_gate"], "promotion_decision.json.paper_gate")
    if paper.get("state") != "paper_validating" or paper.get("passed") is not False:
        raise ValueError("historical package cannot qualify the paper gate")

    stress = _require_mapping(artifacts["cost_stress.json"], "cost_stress.json")
    observed_stress: list[float] = []
    for scenario in stress["scenarios"]:
        record = _require_mapping(scenario, "cost_stress.json scenario")
        value = _strict_finite_number(record.get("round_trip_cost_bps"))
        if value is None or value < 0:
            raise ValueError("historical cost stress scenario is invalid")
        observed_stress.append(value)
    if len(observed_stress) != len(configured_costs) or any(
        not math.isclose(left, right, rel_tol=0.0, abs_tol=1e-12)
        for left, right in zip(observed_stress, configured_costs, strict=True)
    ):
        raise ValueError("historical cost stress scenarios do not match the manifest")

    execution = _historical_execution_evidence(trades)
    if execution["publishable"] is not True:
        raise ValueError("historical execution evidence is incomplete")
    for name, observed in counts.items():
        if observed != execution[name]:
            raise ValueError("historical execution counts do not match trades.csv")
    reconciliation = _reconciliation_evidence(trades=trades, positions=positions, nav=nav)
    if not all(reconciliation.values()):
        raise ValueError("historical package reconciliation evidence is invalid")
    nav_dates = _historical_execution_dates(nav, "date", "historical NAV")
    if nav_dates.min() != start or nav_dates.max() != settlement:
        raise ValueError("historical NAV bounds are inconsistent")
    for frame, column, label in (
        (trades, "trade_date", "historical trades"),
        (positions, "date", "historical positions"),
    ):
        dates = _historical_execution_dates(frame, column, label)
        if not dates.empty and (dates.min() < start or dates.max() > settlement):
            raise ValueError(f"{label} fall outside historical execution bounds")
    if _historical_manifest_identity(manifest) != manifest["experiment_id"]:
        raise ValueError("historical manifest identity is invalid")


def _validate_portfolio_report_payload(value: object) -> None:
    report = _require_mapping(value, "portfolio_report.json")
    required = {
        "metric_scope",
        "universe_method",
        "point_in_time_membership",
        "survivorship_bias_warning",
        "catalog_release_id",
        "forward_validation",
        "live_execution_authorized",
    }
    missing = sorted(required.difference(report))
    if missing:
        raise ValueError("portfolio_report.json missing required fields: " + ", ".join(missing))
    if report["metric_scope"] != "realized_portfolio_path":
        raise ValueError("portfolio_report.json metric_scope is invalid")
    if _nonempty_text(report["universe_method"]) is None:
        raise ValueError("portfolio_report.json universe_method is invalid")
    if _nonempty_text(report["catalog_release_id"]) is None:
        raise ValueError("portfolio_report.json catalog_release_id is invalid")
    if report["point_in_time_membership"] is not False or report["survivorship_bias_warning"] is not True:
        raise ValueError("portfolio_report.json fixed-universe disclosure is invalid")
    forward = _require_mapping(report["forward_validation"], "portfolio_report.json.forward_validation")
    if not isinstance(forward.get("snapshot_status"), dict) or not isinstance(
        forward.get("snapshots"), list
    ):
        raise ValueError("portfolio_report.json forward validation evidence is invalid")
    if report["live_execution_authorized"] is not False:
        raise ValueError("portfolio_report.json must forbid live execution")


def _validate_cost_stress_payload(value: object) -> None:
    report = _require_mapping(value, "cost_stress.json")
    required = {"metric_scope", "scenarios", "cost_monotonicity_passed"}
    missing = sorted(required.difference(report))
    if missing:
        raise ValueError("cost_stress.json missing required fields: " + ", ".join(missing))
    if report["metric_scope"] != "realized_portfolio_path_cost_stress":
        raise ValueError("cost_stress.json metric_scope is invalid")
    if not isinstance(report["scenarios"], list) or not isinstance(
        report["cost_monotonicity_passed"], (bool, np.bool_)
    ):
        raise ValueError("cost_stress.json schema is invalid")


def _validate_decision_payload(value: object, label: str, *, allowed_states: set[str]) -> None:
    decision = _require_mapping(value, label)
    if decision.get("state") not in allowed_states:
        raise ValueError(f"{label}.state is invalid")
    if not isinstance(decision.get("passed"), (bool, np.bool_)):
        raise ValueError(f"{label}.passed is invalid")
    failed_checks = decision.get("failed_checks")
    if not isinstance(failed_checks, list) or any(
        _nonempty_text(item) is None for item in failed_checks
    ):
        raise ValueError(f"{label}.failed_checks is invalid")


def _validate_promotion_decision_payload(value: object) -> None:
    payload = _require_mapping(value, "promotion_decision.json")
    required = {"research_gate", "paper_gate", "live_execution_authorized", "research_only"}
    missing = sorted(required.difference(payload))
    if missing:
        raise ValueError("promotion_decision.json missing required fields: " + ", ".join(missing))
    _validate_decision_payload(
        payload["research_gate"],
        "promotion_decision.json.research_gate",
        allowed_states={"research_candidate"},
    )
    _validate_decision_payload(
        payload["paper_gate"],
        "promotion_decision.json.paper_gate",
        allowed_states=_PAPER_STATES,
    )
    paper = _require_mapping(payload["paper_gate"], "promotion_decision.json.paper_gate")
    if bool(paper["passed"]) != (paper["state"] == "paper_qualified"):
        raise ValueError("promotion_decision.json paper state and pass flag disagree")
    if payload["live_execution_authorized"] is not False or payload["research_only"] is not True:
        raise ValueError("promotion_decision.json must be research-only")


def _validate_manifest_payload(
    value: object,
    experiment_id: str,
    *,
    require_package_hashes: bool,
) -> dict[str, Any]:
    manifest = _require_mapping(value, "research_manifest.json")
    required = {
        "experiment_id",
        "identity_schema_version",
        "canonical_catalog_release",
        "catalog_release_id",
        "feature_columns",
        "normalized_config",
        "evaluation_start",
        "evaluation_end",
        "excluded_config_fields",
        "tracked_artifacts",
        "manifest_verification",
        "cost_scenarios_bps",
        "fixed_universe_disclosure",
        "live_execution_authorized",
    }
    missing = sorted(required.difference(manifest))
    if missing:
        raise ValueError("research_manifest.json missing required fields: " + ", ".join(missing))
    if manifest["experiment_id"] != experiment_id:
        raise ValueError("research manifest experiment_id does not match publication id")
    if any(
        _nonempty_text(manifest[field]) is None
        for field in ("identity_schema_version", "canonical_catalog_release", "catalog_release_id")
    ):
        raise ValueError("research_manifest.json identity fields are invalid")
    if manifest["canonical_catalog_release"] != manifest["catalog_release_id"]:
        raise ValueError("research_manifest.json catalog release fields disagree")
    features = manifest["feature_columns"]
    if not isinstance(features, list) or not features or any(
        _nonempty_text(item) is None for item in features
    ) or len(set(features)) != len(features):
        raise ValueError("research_manifest.json feature order is invalid")
    if not isinstance(manifest["normalized_config"], dict):
        raise ValueError("research_manifest.json normalized_config is invalid")
    start = _require_date(manifest["evaluation_start"], "research_manifest.json.evaluation_start")
    end = _require_date(manifest["evaluation_end"], "research_manifest.json.evaluation_end")
    if end < start:
        raise ValueError("research_manifest.json evaluation bounds are invalid")
    excluded = manifest["excluded_config_fields"]
    if not isinstance(excluded, list) or any(_nonempty_text(item) is None for item in excluded):
        raise ValueError("research_manifest.json excluded_config_fields are invalid")
    artifacts = manifest["tracked_artifacts"]
    if not isinstance(artifacts, list) or len(artifacts) <= len(_MANIFEST_FIXED_ROLES):
        raise ValueError("research_manifest.json tracked_artifacts are incomplete")
    expected_roles = [
        *_MANIFEST_FIXED_ROLES,
        *(f"price_input:{index}" for index in range(len(artifacts) - len(_MANIFEST_FIXED_ROLES))),
    ]
    roles: list[str] = []
    identity_names: list[str] = []
    for artifact in artifacts:
        record = _require_mapping(artifact, "research_manifest.json tracked artifact")
        role = _nonempty_text(record.get("role"))
        identity_name = _nonempty_text(record.get("identity_name"))
        if role is None or identity_name is None or Path(identity_name).name != identity_name:
            raise ValueError("research_manifest.json tracked artifact identity is invalid")
        if not _valid_sha256(record.get("sha256")):
            raise ValueError("research_manifest.json tracked artifact hash is invalid")
        roles.append(role)
        identity_names.append(identity_name)
    if roles != expected_roles or len(set(identity_names)) != len(identity_names):
        raise ValueError("research_manifest.json tracked artifact roles are invalid")
    verification = _require_mapping(manifest["manifest_verification"], "research_manifest.json.manifest_verification")
    required_verification = {
        "structure",
        "artifact_hashes",
        "experiment_id",
        "verified",
        *(f"artifact:{role}" for role in roles),
    }
    if not required_verification.issubset(verification) or not all(
        verification.get(key) is True for key in required_verification
    ) or any(not isinstance(item, (bool, np.bool_)) for item in verification.values()):
        raise ValueError("research_manifest.json verification evidence is invalid")
    costs = manifest["cost_scenarios_bps"]
    normalized_costs = (
        [_strict_finite_number(item) for item in costs]
        if isinstance(costs, list)
        else []
    )
    if not normalized_costs or any(item is None or item < 0 for item in normalized_costs):
        raise ValueError("research_manifest.json cost scenarios are invalid")
    if any(
        not any(math.isclose(float(item), required, rel_tol=0.0, abs_tol=1e-12) for item in normalized_costs)
        for required in (20.0, 40.0, 70.0)
    ):
        raise ValueError("research_manifest.json cost scenarios are incomplete")
    disclosure = _require_mapping(
        manifest["fixed_universe_disclosure"],
        "research_manifest.json.fixed_universe_disclosure",
    )
    if (
        _nonempty_text(disclosure.get("universe_method")) is None
        or disclosure.get("point_in_time_membership") is not False
        or disclosure.get("survivorship_bias_warning") is not True
    ):
        raise ValueError("research_manifest.json fixed-universe disclosure is invalid")
    if manifest["live_execution_authorized"] is not False:
        raise ValueError("research_manifest.json must forbid live execution")
    hashes = manifest.get("package_artifact_sha256")
    expected_hash_names = set(_RESEARCH_ARTIFACT_NAMES) - {"research_manifest.json"}
    if require_package_hashes:
        if not isinstance(hashes, dict) or set(hashes) != expected_hash_names:
            raise ValueError("research manifest package hashes are incomplete")
        if not all(_valid_sha256(hashes[name]) for name in expected_hash_names):
            raise ValueError("research manifest package hashes are invalid")
    elif hashes is not None and (
        not isinstance(hashes, dict)
        or set(hashes) != expected_hash_names
        or not all(_valid_sha256(hashes[name]) for name in expected_hash_names)
    ):
        raise ValueError("research manifest package hashes are invalid")
    return manifest


def _validate_research_json_payloads(
    artifacts: dict[str, Any],
    experiment_id: str,
    *,
    require_package_hashes: bool,
) -> dict[str, Any]:
    _validate_portfolio_report_payload(artifacts["portfolio_report.json"])
    _validate_cost_stress_payload(artifacts["cost_stress.json"])
    _validate_promotion_decision_payload(artifacts["promotion_decision.json"])
    return _validate_manifest_payload(
        artifacts["research_manifest.json"],
        experiment_id,
        require_package_hashes=require_package_hashes,
    )


def _read_strict_json(path: Path) -> Any:
    def reject_constant(value: str) -> None:
        raise ValueError(f"JSON constant {value} is not permitted")

    def reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key: {key}")
            result[key] = value
        return result

    try:
        return json.loads(
            path.read_text(encoding="utf-8"),
            parse_constant=reject_constant,
            object_pairs_hook=reject_duplicate_keys,
        )
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f"invalid JSON artifact: {path.name}") from exc


def _validate_experiment_id(experiment_id: object) -> str:
    if not isinstance(experiment_id, str) or not experiment_id.strip():
        raise ValueError("experiment_id must be a nonempty string")
    result = experiment_id.strip()
    if Path(result).name != result or result in {".", ".."}:
        raise ValueError("experiment_id must be a single directory name")
    return result


def _valid_date_column(frame: pd.DataFrame, column: str) -> bool:
    if column not in frame:
        return False
    try:
        values = pd.to_datetime(frame[column], errors="coerce", utc=True)
        return bool(not values.isna().any())
    except (TypeError, ValueError):
        return False


def _valid_text_column(frame: pd.DataFrame, column: str) -> bool:
    return bool(column in frame and frame[column].map(_nonempty_text).notna().all())


def _finite_numeric_column(
    frame: pd.DataFrame,
    column: str,
    *,
    minimum: float | None = None,
    positive: bool = False,
    integer: bool = False,
) -> tuple[bool, np.ndarray]:
    if column not in frame:
        return False, np.array([], dtype=float)
    raw = frame[column]
    if raw.map(lambda value: isinstance(value, (bool, np.bool_))).any():
        return False, np.array([], dtype=float)
    values = pd.to_numeric(raw, errors="coerce").to_numpy(dtype=float)
    if not np.isfinite(values).all():
        return False, values
    if positive and not (values > 0).all():
        return False, values
    if minimum is not None and not (values >= minimum).all():
        return False, values
    if integer and not np.equal(values, np.floor(values)).all():
        return False, values
    return True, values


def _trades_semantically_valid(trades: pd.DataFrame) -> bool:
    if not isinstance(trades, pd.DataFrame) or list(trades.columns) != list(
        _RESEARCH_CSV_SCHEMAS["trades.csv"]
    ):
        return False
    if trades.empty:
        return True
    if not all(
        _valid_date_column(trades, column)
        for column in ("trade_date", "signal_date")
    ) or not all(
        _valid_text_column(trades, column)
        for column in ("cohort_id", "Symbol", "Sector", "event")
    ):
        return False
    events = trades["event"]
    if not events.isin({"entry", "exit", "rejected"}).all():
        return False
    numeric: dict[str, np.ndarray] = {}
    for column, kwargs in {
        "intended_notional": {"minimum": 0.0},
        "filled_notional": {"minimum": 0.0},
        "quantity": {"minimum": 0.0},
        "cost": {"minimum": 0.0},
        "participation": {"minimum": 0.0},
        "holding_sessions": {"minimum": 0.0, "integer": True},
    }.items():
        valid, values = _finite_numeric_column(trades, column, **kwargs)
        if not valid:
            return False
        numeric[column] = values
    prices = pd.to_numeric(trades["price"], errors="coerce").to_numpy(dtype=float)
    executable = events.isin({"entry", "exit"}).to_numpy(dtype=bool)
    if executable.any() and (
        not np.isfinite(prices[executable]).all() or not (prices[executable] > 0).all()
    ):
        return False
    if executable.any() and (
        not (numeric["filled_notional"][executable] > 0).all()
        or not (numeric["quantity"][executable] > 0).all()
    ):
        return False
    rejected = events.eq("rejected").to_numpy(dtype=bool)
    if rejected.any() and not trades.loc[rejected, "rejection_reason"].map(
        _nonempty_text
    ).notna().all():
        return False
    return True


def _positions_semantically_valid(positions: pd.DataFrame) -> bool:
    if not isinstance(positions, pd.DataFrame) or list(positions.columns) != list(
        _RESEARCH_CSV_SCHEMAS["positions.csv"]
    ):
        return False
    if positions.empty:
        return True
    if not all(
        _valid_date_column(positions, column)
        for column in ("date", "signal_date")
    ) or not all(
        _valid_text_column(positions, column)
        for column in ("cohort_id", "Symbol", "Sector")
    ):
        return False
    numeric: dict[str, np.ndarray] = {}
    for column, kwargs in {
        "quantity": {"minimum": 0.0},
        "entry_price": {"positive": True},
        "mark_price": {"positive": True},
        "market_value": {"minimum": 0.0},
        "weight": {"minimum": 0.0},
        "unrealized_pnl": {},
    }.items():
        valid, values = _finite_numeric_column(positions, column, **kwargs)
        if not valid:
            return False
        numeric[column] = values
    return bool(
        np.allclose(
            numeric["quantity"] * numeric["mark_price"],
            numeric["market_value"],
            rtol=0.0,
            atol=1e-8,
        )
    )


def _nav_semantically_valid(nav: pd.DataFrame) -> tuple[bool, pd.DataFrame]:
    if not isinstance(nav, pd.DataFrame) or list(nav.columns) != list(
        _RESEARCH_CSV_SCHEMAS["nav.csv"]
    ) or nav.empty or not _valid_date_column(nav, "date"):
        return False, pd.DataFrame()
    normalized = nav.copy()
    normalized["date"] = pd.to_datetime(normalized["date"], utc=True).dt.tz_localize(None).dt.normalize()
    if normalized["date"].duplicated().any() or not normalized["date"].is_monotonic_increasing:
        return False, normalized
    numeric: dict[str, np.ndarray] = {}
    for column, kwargs in {
        "cash": {"minimum": -1e-8},
        "market_value": {"minimum": 0.0},
        "nav": {"positive": True},
        "gross_exposure": {"minimum": 0.0},
        "net_exposure": {"minimum": 0.0},
        "daily_return": {},
    }.items():
        valid, values = _finite_numeric_column(normalized, column, **kwargs)
        if not valid:
            return False, normalized
        numeric[column] = values
    valid = bool(
        np.allclose(
            numeric["cash"] + numeric["market_value"],
            numeric["nav"],
            rtol=0.0,
            atol=1e-8,
        )
        and np.allclose(
            numeric["gross_exposure"],
            numeric["market_value"] / numeric["nav"],
            rtol=0.0,
            atol=1e-8,
        )
        and np.allclose(
            numeric["net_exposure"],
            numeric["gross_exposure"],
            rtol=0.0,
            atol=1e-8,
        )
        and (numeric["gross_exposure"] <= 1.0 + 1e-8).all()
    )
    return valid, normalized


def _reconciliation_evidence(
    result: Any | None = None,
    *,
    trades: pd.DataFrame | None = None,
    positions: pd.DataFrame | None = None,
    nav: pd.DataFrame | None = None,
) -> dict[str, bool]:
    try:
        if result is not None:
            trades = result.trades
            positions = result.positions
            nav = result.nav
        nav_valid, normalized_nav = _nav_semantically_valid(nav)
        trades_valid = _trades_semantically_valid(trades)
        positions_valid = _positions_semantically_valid(positions)
        position_matches_nav = True
        if positions_valid and nav_valid and positions is not None:
            normalized_positions = positions.copy()
            if not normalized_positions.empty:
                normalized_positions["date"] = pd.to_datetime(
                    normalized_positions["date"], utc=True
                ).dt.tz_localize(None).dt.normalize()
            values = (
                normalized_positions.groupby("date", sort=True, observed=True)["market_value"].sum()
                if not normalized_positions.empty
                else pd.Series(dtype=float)
            )
            expected = values.reindex(normalized_nav["date"], fill_value=0.0).to_numpy(dtype=float)
            position_matches_nav = bool(
                set(values.index).issubset(set(normalized_nav["date"]))
                and np.allclose(
                    expected,
                    pd.to_numeric(normalized_nav["market_value"], errors="coerce").to_numpy(dtype=float),
                    rtol=0.0,
                    atol=1e-8,
                )
            )
        return {
            "cash": nav_valid,
            "trades": trades_valid,
            "positions": positions_valid and position_matches_nav,
            "nav": nav_valid,
        }
    except Exception:
        return {"cash": False, "trades": False, "positions": False, "nav": False}


def _verify_research_package(directory: Path, experiment_id: str) -> dict[str, Any]:
    if not directory.is_dir():
        raise ValueError("research package directory is missing")
    names = {item.name for item in directory.iterdir()}
    expected_names = set(_RESEARCH_ARTIFACT_NAMES)
    if names != expected_names:
        raise ValueError("research package must contain exactly seven primary artifacts")
    frames: dict[str, pd.DataFrame] = {}
    for name in _RESEARCH_CSV_SCHEMAS:
        try:
            frame = pd.read_csv(directory / name)
        except Exception as exc:
            raise ValueError(f"unable to read CSV artifact: {name}") from exc
        _validate_research_csv(name, frame)
        frames[name] = frame
    json_artifacts = {name: _read_strict_json(directory / name) for name in _RESEARCH_JSON_NAMES}
    manifest = _validate_research_json_payloads(
        json_artifacts,
        experiment_id,
        require_package_hashes=True,
    )
    _validate_historical_package_consistency(
        json_artifacts,
        manifest,
        trades=frames["trades.csv"],
        positions=frames["positions.csv"],
        nav=frames["nav.csv"],
    )
    tracked_hashes = manifest["package_artifact_sha256"]
    expected_hash_names = expected_names - {"research_manifest.json"}
    for name in sorted(expected_hash_names):
        expected_hash = tracked_hashes[name]
        if file_sha256(directory / name) != expected_hash:
            raise ValueError(f"research package hash mismatch for {name}")
    reconciliation = _reconciliation_evidence(
        trades=frames["trades.csv"],
        positions=frames["positions.csv"],
        nav=frames["nav.csv"],
    )
    if not all(reconciliation.values()):
        raise ValueError("research package reconciliation evidence is invalid")
    return manifest


def _write_failure_diagnostic(output_root: Path, experiment_id: str, error: Exception) -> None:
    digest = hashlib.sha256(experiment_id.encode("utf-8")).hexdigest()[:12]
    destination = output_root / f".{digest}.failure.json"
    try:
        output_root.mkdir(parents=True, exist_ok=True)
        # Do not reuse the normal artifact writer: a failure in that path must
        # not suppress the one diagnostic allowed outside the final directory.
        with destination.open("wb") as handle:
            handle.write(
                _strict_json_bytes(
                    {
                        "experiment_id": experiment_id,
                        "status": "publication_failed",
                        "error": str(error),
                    }
                )
            )
            handle.flush()
            os.fsync(handle.fileno())
    except Exception:
        # Failure diagnostics must never replace the original fail-closed error.
        pass


def _remove_temporary_package(temporary: Path | None, output_root: Path) -> None:
    if temporary is None or not temporary.exists():
        return
    try:
        resolved_root = output_root.resolve()
        resolved_temporary = temporary.resolve()
        if (
            resolved_temporary.parent != resolved_root
            or not resolved_temporary.name.startswith(".")
            or not resolved_temporary.name.endswith(".tmp")
        ):
            raise ValueError("refusing to remove a package temporary outside output root")
        shutil.rmtree(resolved_temporary)
    except (OSError, ValueError):
        pass


def _verified_packages_match(
    temporary: Path,
    final_directory: Path,
    experiment_id: str,
) -> None:
    """Verify both packages and prove every published byte is identical."""
    _verify_research_package(temporary, experiment_id)
    _verify_research_package(final_directory, experiment_id)
    for name in _RESEARCH_ARTIFACT_NAMES:
        temporary_file = temporary / name
        final_file = final_directory / name
        if (
            file_sha256(temporary_file) != file_sha256(final_file)
            or temporary_file.read_bytes() != final_file.read_bytes()
        ):
            raise ValueError(
                "existing final research package does not match the pending package"
            )


def _rename_package_without_overwrite(temporary: Path, final_directory: Path) -> bool:
    """Return False only when a competing publisher created the final directory."""
    try:
        # Unlike Path.replace(), os.rename refuses an existing destination on
        # Windows, where this research CLI is supported and tested.
        os.rename(temporary, final_directory)
        return True
    except (FileExistsError, PermissionError):
        if final_directory.exists():
            return False
        raise


def _publish_research_package(
    output_root: str | Path,
    experiment_id: str,
    artifacts: dict[str, Any],
) -> Path:
    """Publish a verified research-only package by same-directory rename."""
    frozen_id = _validate_experiment_id(experiment_id)
    root = Path(output_root).resolve()
    temporary: Path | None = None
    try:
        root.mkdir(parents=True, exist_ok=True)
        final_directory = root / frozen_id
        if set(artifacts) != set(_RESEARCH_ARTIFACT_NAMES):
            raise ValueError("research package artifacts must be exactly the required seven names")
        for name in _RESEARCH_CSV_SCHEMAS:
            _validate_research_csv(name, artifacts[name])
        manifest_value = _validate_research_json_payloads(
            artifacts,
            frozen_id,
            require_package_hashes=False,
        )
        _validate_historical_package_consistency(
            artifacts,
            manifest_value,
            trades=artifacts["trades.csv"],
            positions=artifacts["positions.csv"],
            nav=artifacts["nav.csv"],
        )

        temporary = Path(
            tempfile.mkdtemp(
                prefix=f".{frozen_id}.",
                suffix=".tmp",
                dir=root,
            )
        )
        for name in _RESEARCH_CSV_SCHEMAS:
            _write_csv_artifact(temporary / name, artifacts[name])
        for name in (
            "portfolio_report.json",
            "cost_stress.json",
            "promotion_decision.json",
        ):
            _write_json_artifact(temporary / name, artifacts[name])
        manifest = deepcopy(manifest_value)
        manifest["package_artifact_sha256"] = {
            name: file_sha256(temporary / name)
            for name in _RESEARCH_ARTIFACT_NAMES
            if name != "research_manifest.json"
        }
        _write_json_artifact(temporary / "research_manifest.json", manifest)
        _verify_research_package(temporary, frozen_id)
        if final_directory.exists():
            _verified_packages_match(temporary, final_directory, frozen_id)
            _remove_temporary_package(temporary, root)
            temporary = None
            return final_directory
        if not _rename_package_without_overwrite(temporary, final_directory):
            _verified_packages_match(temporary, final_directory, frozen_id)
            _remove_temporary_package(temporary, root)
            temporary = None
            return final_directory
        temporary = None
        return final_directory
    except Exception as exc:
        _remove_temporary_package(temporary, root)
        _write_failure_diagnostic(root, frozen_id, exc)
        raise


def _settings(args: argparse.Namespace):
    settings = load_settings(args.config)
    ensure_project_directories(settings)
    assert_execution_disabled(
        bool(settings.section("project").get("execution_enabled", False))
    )
    return settings


def command_preflight(args: argparse.Namespace) -> int:
    settings = _settings(args)
    modules = {
        name: importlib.util.find_spec(name) is not None
        for name in ("numpy", "pandas", "lightgbm", "sklearn", "yfinance", "chronos")
    }
    report = {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "platform": platform.platform(),
        "cpu_count": os.cpu_count(),
        "memory_note": "16 GB host memory detected during deployment",
        "modules": modules,
        "chronos_optional": True,
        "execution_enabled": False,
        "binance_api_key_configured": bool(os.environ.get("BINANCE_API_KEY")),
        "binance_api_secret_configured": bool(os.environ.get("BINANCE_API_SECRET")),
        "config": str(Path(args.config).resolve()),
        "project_root": str(settings.root),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if sys.version_info < (3, 10) or sys.version_info >= (3, 13):
        print("ERROR: use Python 3.10-3.12", file=sys.stderr)
        return 2
    required = ("numpy", "pandas", "lightgbm", "sklearn", "yfinance")
    return 0 if all(modules[name] for name in required) else 1


def command_download(args: argparse.Namespace) -> int:
    settings = _settings(args)
    config = settings.section("data")
    destination = settings.path(str(config["raw_path"]))
    universe = refresh_universe(settings)
    frame = download_yahoo_prices(
        symbols=download_symbols(settings),
        start=str(config["start"]),
        end=config.get("end"),
        output_path=destination,
    )
    print(
        f"Downloaded {len(frame):,} rows for {frame['Symbol'].nunique()} symbols "
        f"through {frame['Date'].max().date()} -> {destination}"
    )
    print(f"Research universe refreshed -> {len(universe)} candidate equities")
    print("Research data only; verify live prices with the execution venue before trading.")
    return 0


def command_train(args: argparse.Namespace) -> int:
    settings = _settings(args)
    prices, validation = load_validated_prices(settings)
    horizons = [1, 18] if str(args.horizon) == "both" else [int(args.horizon)]
    for horizon in horizons:
        model_config = model_config_for_horizon(settings, horizon)
        training = build_training_dataset(settings, prices, horizon_days=horizon)
        artifact_path = settings.path(str(model_config["artifact_path"]))
        report = train_model(
            frame=training,
            artifact_path=artifact_path,
            seed=int(model_config["random_seed"]),
            minimum_train_dates=int(model_config["minimum_train_dates"]),
            horizon_days=horizon,
            embargo_days=int(model_config.get("embargo_days", horizon)),
            regression_weight=float(model_config["regression_weight"]),
            probability_weight=float(model_config["probability_weight"]),
            transaction_cost_bps=float(
                model_config.get("transaction_cost_bps", 20.0)
            ),
            walk_forward_folds=int(model_config.get("walk_forward_folds", 3)),
            primary_top_k=int(model_config["top_primary"]),
        )
        report["data_validation"] = validation
        report_path = settings.root / "outputs" / f"training_report_h{horizon}.json"
        write_json(_json_safe(report), report_path)
        print(f"{horizon}-day model saved -> {artifact_path}")
        print(f"Training report -> {report_path}")
        print(json.dumps(_json_safe(report["test_ranking"]), ensure_ascii=False, indent=2))
    return 0


def command_import_data(args: argparse.Namespace) -> int:
    settings = _settings(args)
    destination = settings.path(str(settings.section("data")["raw_path"]))
    frame = import_price_file(args.input, destination)
    print(
        f"Imported {len(frame):,} rows for {frame['Symbol'].nunique()} symbols "
        f"through {frame['Date'].max().date()} -> {destination}"
    )
    return 0


def _run_ranking(
    settings,
    with_chronos: bool,
    horizon_days: int,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    prices, _ = load_validated_prices(settings)
    ranking = build_latest_ranking(
        settings,
        prices,
        with_chronos=with_chronos,
        horizon_days=horizon_days,
    )
    return prices, ranking


def command_rank(args: argparse.Namespace) -> int:
    settings = _settings(args)
    horizons = [1, 18] if str(args.horizon) == "both" else [int(args.horizon)]
    for horizon in horizons:
        _, ranking = _run_ranking(
            settings,
            with_chronos=args.with_chronos,
            horizon_days=horizon,
        )
        model_config = model_config_for_horizon(settings, horizon)
        top_n = args.top or int(model_config["top_primary"])
        date_text = pd.Timestamp(ranking["Date"].max()).date().isoformat()
        dated_path = (
            settings.root
            / "outputs"
            / f"top_{top_n}_h{horizon}_{date_text}.csv"
        )
        latest_path = settings.root / "outputs" / f"latest_top50_h{horizon}.csv"
        write_ranking(ranking, dated_path, top_n)
        write_ranking(ranking, latest_path, top_n)
        display_columns = [
            "model_rank",
            "Symbol",
            "中文名称",
            "产业",
            "decision_score",
            "outperform_probability",
            "news_score",
            "global_market_regime",
            "BinanceTradability",
            "trade_allowed",
        ]
        display = ranking.head(min(10, top_n))[
            [column for column in display_columns if column in ranking]
        ].copy()
        print(f"\n{horizon}-day ranking")
        print(display.to_string(index=False, float_format=lambda value: f"{value:.4f}"))
        print(f"Ranking -> {latest_path}")
    if not args.with_chronos:
        print("Chronos was not used. Add --with-chronos after installing optional dependencies.")
    return 0


def command_review(args: argparse.Namespace) -> int:
    settings = _settings(args)
    horizon = int(args.horizon)
    prices, ranking = _run_ranking(
        settings,
        with_chronos=args.with_chronos,
        horizon_days=horizon,
    )
    symbols = read_selected_symbols(args.selection)
    risk_config = dict(settings.section("risk"))
    if args.account_equity is not None:
        risk_config["account_equity"] = args.account_equity
    top_n = args.top or int(model_config_for_horizon(settings, horizon)["top_final"])
    quotes = {}
    if os.environ.get("BINANCE_API_KEY"):
        client = BinanceStocksClient.from_settings(settings)
        for symbol in symbols:
            try:
                quotes[symbol] = client.latest_quote(symbol)
            except BinanceStocksError as exc:
                print(f"WARNING: quote unavailable for {symbol}: {exc}", file=sys.stderr)
    reranked, plans = review_candidates(
        ranking=ranking,
        selected_symbols=symbols,
        prices=prices,
        risk_config=risk_config,
        top_n=top_n,
        quotes=quotes,
    )
    review_path, plan_path = write_review(
        reranked,
        plans,
        settings.root / "outputs",
    )
    print(
        plans[
            [
                "rank",
                "symbol",
                "outperform_probability",
                "entry_reference",
                "stop_loss",
                "take_profit",
                "suggested_quantity",
                "flags",
            ]
        ].to_string(index=False)
    )
    print(f"Reviewed candidates -> {review_path}")
    print(f"Research trade plans -> {plan_path}")
    print(
        "No order was placed. When BINANCE_API_KEY is configured, entry references use "
        "the current Binance Stocks quote; otherwise they fall back to the last completed bar."
    )
    return 0


def command_binance_pool(args: argparse.Namespace) -> int:
    settings = _settings(args)
    pool = refresh_binance_stock_pool(settings)
    destination = settings.path(
        str(
            settings.section("binance_stocks").get(
                "universe_path", "data/binance/stocks_universe.csv"
            )
        )
    )
    print(
        f"Binance Stocks pool -> {len(pool)} symbols, "
        f"{int(pool['CanBuy'].sum())} currently buyable -> {destination}"
    )
    return 0


def command_auto_cycle(args: argparse.Namespace) -> int:
    """Run one scheduler-friendly paper decision cycle."""
    settings = _settings(args)
    if str(settings.section("execution").get("mode", "paper")).lower() != "paper":
        raise RuntimeError(
            "the CLI auto-cycle is paper-only; live execution requires a separately "
            "authorized runner and all live safety gates"
        )
    horizon = int(args.horizon)
    prices, ranking = _run_ranking(
        settings,
        with_chronos=args.with_chronos,
        horizon_days=horizon,
    )
    eligible = ranking.loc[
        ranking.get("trade_allowed", False).astype(bool)
        & ranking.get("BinanceCanBuy", False).astype(bool)
    ].head(15)
    if len(eligible) < 5:
        print(
            "NO_TRADE: fewer than five validated, news-cleared, globally-cleared, "
            "Binance-buyable candidates are available."
        )
        return 0

    client = BinanceStocksClient.from_settings(settings)
    quotes = {}
    for symbol in eligible["Symbol"]:
        try:
            quotes[str(symbol)] = client.latest_quote(str(symbol))
        except BinanceStocksError as exc:
            print(f"WARNING: quote unavailable for {symbol}: {exc}", file=sys.stderr)
    risk_config = dict(settings.section("risk"))
    top_n = int(settings.section("execution").get("max_positions", 3))
    reranked, plans = review_candidates(
        ranking=ranking,
        selected_symbols=eligible["Symbol"].tolist(),
        prices=prices,
        risk_config=risk_config,
        top_n=top_n,
        quotes=quotes,
    )
    engine = AutomatedExecutionEngine(settings, client=client)
    submitted = 0
    for plan in plans.to_dict("records"):
        try:
            engine.submit(
                plan,
                horizon,
                current_positions=submitted,
                account_equity=float(risk_config["account_equity"]),
            )
            submitted += 1
        except (ValueError, RuntimeError) as exc:
            print(f"BLOCKED {plan['symbol']}: {exc}", file=sys.stderr)
    print(f"PAPER_CYCLE: {submitted} simulated order intent(s) recorded.")
    return 0


def command_daily(args: argparse.Namespace) -> int:
    settings = _settings(args)
    command_download(argparse.Namespace(config=args.config))
    if os.environ.get("BINANCE_API_KEY"):
        try:
            command_binance_pool(argparse.Namespace(config=args.config))
        except BinanceStocksError as exc:
            print(f"WARNING: Binance Stocks pool refresh failed: {exc}", file=sys.stderr)
    horizons = [1, 18] if str(args.horizon) == "both" else [int(args.horizon)]
    for horizon in horizons:
        artifact = settings.path(
            str(model_config_for_horizon(settings, horizon)["artifact_path"])
        )
        if args.retrain or not artifact.exists():
            command_train(
                argparse.Namespace(config=args.config, horizon=str(horizon))
            )
    return command_rank(
        argparse.Namespace(
            config=args.config,
            with_chronos=args.with_chronos,
            top=args.top,
            horizon=args.horizon,
        )
    )


def command_collect_research(args: argparse.Namespace) -> int:
    settings = _settings(args)
    collector = ResearchArchiveCollector(settings)
    symbols = None
    if args.symbols:
        symbols = [
            item.strip().upper()
            for item in args.symbols.split(",")
            if item.strip()
        ]
    manifest = collector.collect(
        symbols=symbols,
        limit=args.limit,
        workers=args.workers,
        collect_sec=not args.without_sec,
        collect_news=not args.without_news,
        collect_intraday=not args.without_intraday,
    )
    print(
        f"资料采集完成：{manifest['company_count']} 家公司，"
        f"成功 {manifest['success_count']}，"
        f"部分成功 {manifest['partial_count']}，"
        f"失败 {manifest['failure_count']}。"
    )
    print(
        "采集清单 -> "
        f"{settings.path(str(settings.section('research_archive').get('root', 'data/research'))) / 'public' / 'manifests' / 'latest.json'}"
    )
    return 0 if manifest["failure_count"] == 0 else 1


def _settings_for_research_model(
    settings: Settings,
    model_path: Path,
    horizon_days: int,
) -> Settings:
    """Use an explicit model path without mutating the on-disk configuration."""
    values = deepcopy(settings.values)
    model = values.get("model")
    if not isinstance(model, dict):
        raise ValueError("configuration section 'model' must be a mapping")
    model["artifact_path"] = str(model_path)
    horizons = model.get("horizons", {})
    if horizons is None:
        horizons = {}
    if not isinstance(horizons, dict):
        raise ValueError("model.horizons must be a mapping")
    existing = horizons.get(str(horizon_days), horizons.get(horizon_days, {}))
    if existing is None:
        existing = {}
    if not isinstance(existing, dict):
        raise ValueError(f"model.horizons.{horizon_days} must be a mapping")
    horizons[str(horizon_days)] = {**existing, "artifact_path": str(model_path)}
    model["horizons"] = horizons
    return Settings(root=settings.root, values=values)


def _positive_builtin_int(value: Any, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError(f"{label} must be a positive built-in integer")
    return value


def _portfolio_configs_for_validation(
    settings: Settings,
    horizon_days: int,
    *,
    top_k: int | None = None,
) -> tuple[list[PortfolioConfig], PortfolioConfig]:
    source = settings.section("portfolio_backtest")
    configured_horizon = int(source.get("horizon_days", horizon_days))
    if configured_horizon != horizon_days:
        raise ValueError("portfolio_backtest.horizon_days must match the model horizon")
    raw_costs = source.get("cost_scenarios_bps", (20.0, 40.0, 70.0))
    if isinstance(raw_costs, (str, bytes)) or not isinstance(raw_costs, (list, tuple)):
        raise ValueError("portfolio_backtest.cost_scenarios_bps must be a list")
    costs = [float(value) for value in raw_costs]
    if not costs or not all(math.isfinite(value) and value >= 0 for value in costs):
        raise ValueError("portfolio_backtest.cost_scenarios_bps must be finite and nonnegative")
    required_costs = (20.0, 40.0, 70.0)
    if any(
        not any(math.isclose(value, required, rel_tol=0.0, abs_tol=1e-12) for value in costs)
        for required in required_costs
    ):
        raise ValueError("portfolio_backtest.cost_scenarios_bps must include 20, 40, and 70 bps")
    effective_top_k = (
        int(source.get("primary_top_k", 50))
        if top_k is None
        else _positive_builtin_int(top_k, "top_k")
    )
    base = {
        "initial_cash": float(source.get("initial_cash", 1_000_000.0)),
        "horizon_days": horizon_days,
        "top_k": effective_top_k,
        "slippage_bps": float(source.get("slippage_bps", 0.0)),
        "max_sector_weight": float(source.get("max_sector_weight", 0.40)),
        "max_adv_participation": float(source.get("max_adv_participation", 0.01)),
        "score_column": "model_score",
    }
    configs = [
        PortfolioConfig(round_trip_cost_bps=cost, **base)
        for cost in costs
    ]
    primary = next(
        config
        for config in configs
        if math.isclose(config.round_trip_cost_bps, 40.0, rel_tol=0.0, abs_tol=1e-12)
    )
    return configs, primary


def _price_bounds(prices: pd.DataFrame) -> tuple[str, str]:
    if not isinstance(prices, pd.DataFrame) or prices.empty or "Date" not in prices:
        raise ValueError("validated prices must contain at least one Date")
    dates = pd.to_datetime(prices["Date"], errors="coerce", utc=True)
    dates = dates.dt.tz_localize(None).dt.normalize().dropna()
    if dates.empty:
        raise ValueError("validated prices contain no valid dates")
    return dates.min().date().isoformat(), dates.max().date().isoformat()


def _null_nonfinite(value: Any) -> Any:
    """Represent unavailable quantitative evidence as JSON null, never NaN."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _null_nonfinite(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_null_nonfinite(item) for item in value]
    if hasattr(value, "item"):
        return _null_nonfinite(value.item())
    return value


def _decision_payload(decision: Any) -> dict[str, Any]:
    state = getattr(decision, "state", None)
    return {
        "state": state.value if isinstance(state, Enum) else str(state),
        "passed": bool(getattr(decision, "passed", False)),
        "failed_checks": list(getattr(decision, "failed_checks", ())),
    }


def _portable_manifest_payload(
    manifest: ResearchManifest,
    manifest_status: dict[str, bool],
    *,
    cost_scenarios_bps: list[float],
    catalog_release_id: str,
) -> dict[str, Any]:
    return {
        "experiment_id": manifest.experiment_id,
        "identity_schema_version": manifest.identity_schema_version,
        "canonical_catalog_release": manifest.canonical_catalog_release,
        "catalog_release_id": catalog_release_id,
        "feature_columns": list(manifest.feature_columns),
        "normalized_config": _null_nonfinite(manifest.normalized_config),
        "evaluation_start": manifest.evaluation_start,
        "evaluation_end": manifest.evaluation_end,
        "excluded_config_fields": list(manifest.excluded_config_fields),
        "tracked_artifacts": [
            {
                "role": artifact.role,
                "identity_name": artifact.identity_name,
                "sha256": artifact.sha256,
            }
            for artifact in manifest.artifacts
        ],
        "manifest_verification": dict(manifest_status),
        "cost_scenarios_bps": list(cost_scenarios_bps),
        "fixed_universe_disclosure": {
            "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
            "point_in_time_membership": False,
            "survivorship_bias_warning": True,
        },
        "live_execution_authorized": False,
    }


def command_portfolio_validate(args: argparse.Namespace) -> int:
    """Create a frozen, research-only forward-validation fact package."""
    settings = _settings(args)
    horizon_days = int(args.horizon)
    if horizon_days != 18:
        raise ValueError("portfolio-validate supports only the 18-session research model")
    configured_model = model_config_for_horizon(settings, horizon_days)
    effective_top_k = _positive_builtin_int(
        args.top if args.top is not None else configured_model.get("top_primary", 50),
        "top_k",
    )
    model_path = settings.path(str(args.model)).resolve()
    if not model_path.is_file():
        raise FileNotFoundError(f"model artifact not found: {model_path}")
    data_config = settings.section("data")
    raw_price_path = settings.path(str(data_config["raw_path"])).resolve()
    ivv_path = settings.path(str(data_config["universe_path"])).resolve()
    if not raw_price_path.is_file():
        raise FileNotFoundError(f"price input not found: {raw_price_path}")
    if not ivv_path.is_file():
        raise FileNotFoundError(f"IVV membership input not found: {ivv_path}")

    research_settings = _settings_for_research_model(settings, model_path, horizon_days)
    model_config = model_config_for_horizon(research_settings, horizon_days)
    model_artifact = load_model(model_path)
    catalog = load_active_stock_catalog(settings)
    prices, price_validation = load_validated_prices(settings)
    evaluation_start, evaluation_end = _price_bounds(prices)
    active_universe, universe_diagnostics = build_active_model_universe(
        load_universe(settings),
        catalog,
    )
    universe_diagnostics = {
        **universe_diagnostics,
        "universe_method": "ivv_intersect_canonical_catalog",
    }
    stress_configs, primary_config = _portfolio_configs_for_validation(
        settings,
        horizon_days,
        top_k=effective_top_k,
    )
    manifest = build_research_manifest(
        active_catalog_manifest=catalog.manifest_path,
        canonical_catalog_release=catalog.release_id,
        canonical_catalog_artifact=catalog.artifact_path,
        ivv_membership_file=ivv_path,
        price_input_artifacts=[raw_price_path],
        model_artifact=model_path,
        feature_columns=model_artifact.feature_columns,
        research_config={
            "model": model_config,
            "portfolio_backtest": {
                **settings.section("portfolio_backtest"),
                "effective_top_k": effective_top_k,
            },
            "cost_scenarios_bps": [config.round_trip_cost_bps for config in stress_configs],
            "entry_convention": "next_session_open",
            "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
            "live_execution_authorized": False,
        },
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
    )
    manifest_status = verify_research_manifest(manifest)
    if not all(value is True for value in manifest_status.values()):
        raise ValueError("research manifest verification failed before publication")

    ranking = build_latest_ranking(
        research_settings,
        prices,
        with_chronos=False,
        horizon_days=horizon_days,
        with_overlays=False,
    )
    snapshot = prepare_snapshot(
        ranking,
        prices,
        top_n=effective_top_k,
        model_sha256=file_sha256(model_path),
        model_horizon_days=horizon_days,
        regression_weight=float(model_config.get("regression_weight", 0.0)),
        probability_weight=float(model_config.get("probability_weight", 1.0)),
        experiment_id=manifest.experiment_id,
        catalog_release_id=catalog.release_id,
        cohort_id=pd.Timestamp(ranking["Date"].max()).date().isoformat(),
        transaction_cost_bps=float(primary_config.round_trip_cost_bps),
        benchmark=str(data_config.get("benchmark", "SPY")),
    ).copy()
    # The frozen manifest is authoritative even when a caller provides a
    # preconstructed ranking/snapshot in a test harness.
    snapshot["experiment_id"] = manifest.experiment_id
    snapshot["catalog_release_id"] = catalog.release_id
    snapshot["cohort_id"] = pd.Timestamp(ranking["Date"].max()).date().isoformat()
    snapshot["horizon_days"] = horizon_days
    snapshot["transaction_cost_bps"] = float(primary_config.round_trip_cost_bps)
    _outcomes, forward_summary = evaluate_snapshot(
        snapshot,
        prices,
        benchmark=str(data_config.get("benchmark", "SPY")),
        horizons=(horizon_days,),
        transaction_cost_bps=float(primary_config.round_trip_cost_bps),
    )
    forward_status = aggregate_status(forward_summary)
    paper_snapshots = qualifying_cohort_evidence(forward_summary)

    result = run_portfolio_backtest(ranking, prices, active_universe, primary_config)
    benchmark = prices.loc[
        prices["Symbol"].astype(str).str.strip().str.upper().eq(
            str(data_config.get("benchmark", "SPY")).strip().upper()
        ),
        ["Date", "Close"],
    ].copy()
    realized_report = portfolio_report(
        result,
        benchmark,
        {
            "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
            **universe_diagnostics,
        },
    )
    cost_stress = cost_stress_report(ranking, prices, active_universe, stress_configs)
    reconciliation = _reconciliation_evidence(result)
    if not all(reconciliation.values()):
        error = ValueError("portfolio reconciliation failed before publication")
        _write_failure_diagnostic(
            settings.path(str(args.output)).resolve(),
            manifest.experiment_id,
            error,
        )
        raise error
    ranking_evidence = dict(getattr(model_artifact, "metadata", {}).get("test_ranking", {}))
    ranking_evidence.setdefault("metric_scope", "predictive_cross_section")
    ranking_evidence.setdefault(
        "metric_scope_warning",
        "Predictive ranking diagnostics are not realized portfolio returns.",
    )
    gate_report = {
        "ranking_report": _null_nonfinite(ranking_evidence),
        "portfolio_report": _null_nonfinite(realized_report),
        "model_universe_diagnostics": universe_diagnostics,
        "execution_evidence": {
            "entry_price_source": "next_session_open",
            "round_trip_cost_bps": float(primary_config.round_trip_cost_bps),
            "reconciliation": reconciliation,
        },
        "report_values_reproducible": True,
    }
    research_decision = evaluate_research_gate(
        gate_report,
        manifest_status,
        {
            "expected_model_universe_size": int(universe_diagnostics["intersection_count"]),
            "required_round_trip_cost_bps": 40.0,
        },
    )
    history_diagnostics = summarize_binance_product_history(
        load_binance_product_history(settings)
    )
    forward_report = {
        "as_of_date": evaluation_end,
        "metric_scope": "realized_portfolio_path",
        "snapshots": _null_nonfinite(paper_snapshots.to_dict("records")),
        "portfolio_excess_return_after_realized_costs": _null_nonfinite(
            realized_report.get("benchmark_annualized_excess_return")
        ),
        "sharpe_ratio": _null_nonfinite(realized_report.get("sharpe_ratio")),
        "maximum_drawdown": _null_nonfinite(realized_report.get("maximum_drawdown")),
        "unresolved_alerts": {
            "catalog_hash": manifest_status.get("verified") is not True,
            "price_integrity": False,
            "reconciliation": not all(reconciliation.values()),
            "drift": False,
            "slippage": cost_stress.get("cost_monotonicity_passed") is not True,
        },
    }
    paper_decision = evaluate_paper_gate(forward_report, {})
    portfolio_payload = {
        **_null_nonfinite(realized_report),
        "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
        "catalog_release_id": catalog.release_id,
        "price_validation": _null_nonfinite(price_validation),
        "prospective_binance_product_history": _null_nonfinite(history_diagnostics),
        "forward_validation": {
            "snapshot_status": _null_nonfinite(forward_status),
            "snapshots": _null_nonfinite(forward_summary.to_dict("records")),
        },
        "live_execution_authorized": False,
    }
    artifacts = {
        "trades.csv": result.trades,
        "positions.csv": result.positions,
        "nav.csv": result.nav,
        "portfolio_report.json": portfolio_payload,
        "cost_stress.json": _null_nonfinite(cost_stress),
        "promotion_decision.json": {
            "research_gate": _decision_payload(research_decision),
            "paper_gate": _decision_payload(paper_decision),
            "live_execution_authorized": False,
            "research_only": True,
        },
        "research_manifest.json": _portable_manifest_payload(
            manifest,
            manifest_status,
            cost_scenarios_bps=[config.round_trip_cost_bps for config in stress_configs],
            catalog_release_id=catalog.release_id,
        ),
    }
    destination = _publish_research_package(
        settings.path(str(args.output)),
        manifest.experiment_id,
        artifacts,
    )
    print(f"Research-only portfolio validation -> {destination}")
    print(f"Research gate: {_decision_payload(research_decision)['state']}")
    print(f"Paper gate: {_decision_payload(paper_decision)['state']}")
    return 0


def command_portfolio_evaluate_history(args: argparse.Namespace) -> int:
    """Publish a frozen, research-only post-training historical OOS package."""
    settings = _settings(args)
    horizon_days = int(args.horizon)
    if horizon_days != 18:
        raise ValueError(
            "portfolio-evaluate-history supports only the 18-session research model"
        )
    effective_top_k = _positive_builtin_int(args.top, "top_k")
    model_path = settings.path(str(args.model)).resolve()
    if not model_path.is_file():
        raise FileNotFoundError(f"model artifact not found: {model_path}")
    data_config = settings.section("data")
    raw_price_path = settings.path(str(data_config["raw_path"])).resolve()
    ivv_path = settings.path(str(data_config["universe_path"])).resolve()
    if not raw_price_path.is_file():
        raise FileNotFoundError(f"price input not found: {raw_price_path}")
    if not ivv_path.is_file():
        raise FileNotFoundError(f"IVV membership input not found: {ivv_path}")

    research_settings = _settings_for_research_model(settings, model_path, horizon_days)
    model_config = model_config_for_horizon(research_settings, horizon_days)
    model_artifact = load_model(model_path)
    catalog = load_active_stock_catalog(settings)
    prices, price_validation = load_validated_prices(settings)
    active_universe, universe_diagnostics = build_active_model_universe(
        load_universe(settings), catalog
    )
    universe_diagnostics = {
        **universe_diagnostics,
        "universe_method": "ivv_intersect_canonical_catalog",
    }
    benchmark_symbol = str(data_config.get("benchmark", "SPY"))
    window = resolve_historical_evaluation_window(
        prices,
        benchmark=benchmark_symbol,
        artifact_metadata=getattr(model_artifact, "metadata", {}),
        evaluation_start=args.evaluation_start,
        evaluation_end=args.evaluation_end,
        horizon_days=horizon_days,
    )

    ranking = build_historical_ranking(
        research_settings,
        prices,
        evaluation_start=window.evaluation_start.date().isoformat(),
        evaluation_end=window.evaluation_end.date().isoformat(),
        horizon_days=horizon_days,
    )
    score_coverage = validate_score_coverage(
        ranking,
        window,
        top_k=effective_top_k,
        score_column="model_score",
    )
    _require_historical_realized_labels(ranking)
    execution_prices = slice_execution_prices(prices, window)
    eligible_execution_symbols = {
        benchmark_symbol.strip().upper(),
        *active_universe["Symbol"].astype(str).str.strip().str.upper(),
    }
    execution_prices = execution_prices.loc[
        execution_prices["Symbol"].isin(eligible_execution_symbols)
    ].copy(deep=True)
    _historical_costs(
        settings.section("portfolio_backtest").get(
            "cost_scenarios_bps", [20.0, 40.0, 70.0]
        ),
        "portfolio_backtest.cost_scenarios_bps",
    )
    stress_configs, primary_config = _portfolio_configs_for_validation(
        settings,
        horizon_days,
        top_k=effective_top_k,
    )
    interval_ranking_report = ranking_report(
        ranking,
        "model_score",
        top_k=effective_top_k,
        transaction_cost_bps=40.0,
    )
    result = run_portfolio_backtest(
        ranking,
        execution_prices,
        active_universe,
        primary_config,
    )
    benchmark = execution_prices.loc[
        execution_prices["Symbol"].astype(str).str.strip().str.upper().eq(
            benchmark_symbol.strip().upper()
        ),
        ["Date", "Close"],
    ].copy()
    realized_report = portfolio_report(
        result,
        benchmark,
        {
            "universe_method": _HISTORICAL_UNIVERSE_METHOD,
            **universe_diagnostics,
        },
    )
    cost_stress = cost_stress_report(
        ranking,
        execution_prices,
        active_universe,
        stress_configs,
    )
    reconciliation = _reconciliation_evidence(result)
    execution_evidence = _historical_execution_evidence(result.trades)
    if not all(reconciliation.values()) or execution_evidence["publishable"] is not True:
        raise ValueError("historical portfolio execution/reconciliation failed before publication")

    manifest = build_research_manifest(
        active_catalog_manifest=catalog.manifest_path,
        canonical_catalog_release=catalog.release_id,
        canonical_catalog_artifact=catalog.artifact_path,
        ivv_membership_file=ivv_path,
        price_input_artifacts=[raw_price_path],
        model_artifact=model_path,
        feature_columns=model_artifact.feature_columns,
        research_config={
            "evaluation_mode": _HISTORICAL_EVALUATION_MODE,
            "model": model_config,
            "portfolio_backtest": {
                **settings.section("portfolio_backtest"),
                "effective_top_k": effective_top_k,
                "round_trip_cost_bps": float(primary_config.round_trip_cost_bps),
            },
            "horizon_days": horizon_days,
            "cost_scenarios_bps": [
                float(config.round_trip_cost_bps) for config in stress_configs
            ],
            "entry_convention": _HISTORICAL_ENTRY_CONVENTION,
            "universe_method": _HISTORICAL_UNIVERSE_METHOD,
            "production_train_end": window.production_train_end.date().isoformat(),
            "live_execution_authorized": False,
        },
        evaluation_start=window.evaluation_start.date().isoformat(),
        evaluation_end=window.evaluation_end.date().isoformat(),
    )
    manifest_status = verify_research_manifest(manifest)
    if not all(value is True for value in manifest_status.values()):
        raise ValueError("research manifest verification failed before publication")

    gate_report = {
        "ranking_report": _null_nonfinite(interval_ranking_report),
        "portfolio_report": _null_nonfinite(realized_report),
        "model_universe_diagnostics": universe_diagnostics,
        "execution_evidence": {
            "entry_price_source": _HISTORICAL_ENTRY_CONVENTION,
            "round_trip_cost_bps": float(primary_config.round_trip_cost_bps),
            "reconciliation": reconciliation,
            **execution_evidence,
        },
        "report_values_reproducible": True,
    }
    research_decision = evaluate_research_gate(
        gate_report,
        manifest_status,
        {
            "expected_model_universe_size": int(universe_diagnostics["intersection_count"]),
            "required_round_trip_cost_bps": 40.0,
        },
    )
    forward_report = {
        "as_of_date": window.settlement_end.date().isoformat(),
        "metric_scope": "prospective_validation_unavailable",
        "snapshots": [],
        "portfolio_excess_return_after_realized_costs": None,
        "sharpe_ratio": None,
        "maximum_drawdown": None,
        "unresolved_alerts": {
            "catalog_hash": manifest_status.get("verified") is not True,
            "price_integrity": False,
            "reconciliation": not all(reconciliation.values()),
            "drift": False,
            "slippage": cost_stress.get("cost_monotonicity_passed") is not True,
        },
    }
    paper_decision = evaluate_paper_gate(forward_report, {})
    portfolio_payload = {
        **_null_nonfinite(realized_report),
        "evaluation_mode": _HISTORICAL_EVALUATION_MODE,
        "evaluation_start": window.evaluation_start.date().isoformat(),
        "evaluation_end": window.evaluation_end.date().isoformat(),
        "settlement_end": window.settlement_end.date().isoformat(),
        "production_train_end": window.production_train_end.date().isoformat(),
        "effective_top_k": effective_top_k,
        "signal_session_count": score_coverage["signal_date_count"],
        "minimum_scored_names": score_coverage["minimum_scored_names"],
        "maximum_scored_names": score_coverage["maximum_scored_names"],
        "filled_entry_count": execution_evidence["filled_entry_count"],
        "filled_exit_count": execution_evidence["filled_exit_count"],
        "rejected_order_count": execution_evidence["rejected_order_count"],
        "settled_cohort_count": execution_evidence["settled_cohort_count"],
        "ranking_report": _null_nonfinite(interval_ranking_report),
        "universe_method": _HISTORICAL_UNIVERSE_METHOD,
        "catalog_release_id": catalog.release_id,
        "price_validation": _null_nonfinite(price_validation),
        "forward_validation": {"snapshot_status": {}, "snapshots": []},
        "live_execution_authorized": False,
    }
    artifacts = {
        "trades.csv": result.trades,
        "positions.csv": result.positions,
        "nav.csv": result.nav,
        "portfolio_report.json": portfolio_payload,
        "cost_stress.json": _null_nonfinite(cost_stress),
        "promotion_decision.json": {
            "research_gate": _decision_payload(research_decision),
            "paper_gate": _decision_payload(paper_decision),
            "live_execution_authorized": False,
            "research_only": True,
        },
        "research_manifest.json": _portable_manifest_payload(
            manifest,
            manifest_status,
            cost_scenarios_bps=[
                float(config.round_trip_cost_bps) for config in stress_configs
            ],
            catalog_release_id=catalog.release_id,
        ),
    }
    destination = _publish_research_package(
        settings.path(str(args.output)), manifest.experiment_id, artifacts
    )
    _verify_research_package(destination, manifest.experiment_id)
    print(f"Research-only historical portfolio evaluation -> {destination}")
    print(f"Research gate: {_decision_payload(research_decision)['state']}")
    print(f"Paper gate: {_decision_payload(paper_decision)['state']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pulsestock",
        description="Local US-equity ranking and risk-planning workflow",
    )
    parser.add_argument("--config", default="config.yaml", help="configuration path")
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight = subparsers.add_parser("preflight", help="check the local environment")
    preflight.set_defaults(handler=command_preflight)

    download = subparsers.add_parser("download", help="download research price history")
    download.set_defaults(handler=command_download)

    import_data = subparsers.add_parser(
        "import-data", help="import a licensed CSV or Parquet OHLCV dataset"
    )
    import_data.add_argument("--input", required=True)
    import_data.set_defaults(handler=command_import_data)

    train = subparsers.add_parser("train", help="train local LightGBM models")
    train.add_argument("--horizon", choices=("1", "18", "both"), default="both")
    train.set_defaults(handler=command_train)

    rank = subparsers.add_parser("rank", help="generate the primary Top-N ranking")
    rank.add_argument("--top", type=int, default=None)
    rank.add_argument("--with-chronos", action="store_true")
    rank.add_argument("--horizon", choices=("1", "18", "both"), default="both")
    rank.set_defaults(handler=command_rank)

    review = subparsers.add_parser("review", help="rerank a human-selected list")
    review.add_argument("--selection", required=True, help="CSV containing a symbol column")
    review.add_argument("--top", type=int, default=None)
    review.add_argument("--account-equity", type=float, default=None)
    review.add_argument("--with-chronos", action="store_true")
    review.add_argument("--horizon", choices=("1", "18"), default="1")
    review.set_defaults(handler=command_review)

    daily = subparsers.add_parser("daily", help="download, optionally train, and rank")
    daily.add_argument("--top", type=int, default=None)
    daily.add_argument("--retrain", action="store_true")
    daily.add_argument("--with-chronos", action="store_true")
    daily.add_argument("--horizon", choices=("1", "18", "both"), default="both")
    daily.set_defaults(handler=command_daily)

    binance_pool = subparsers.add_parser(
        "binance-pool",
        help="refresh the official Binance Stocks tradable-symbol cache",
    )
    binance_pool.set_defaults(handler=command_binance_pool)

    auto_cycle = subparsers.add_parser(
        "auto-cycle",
        help="run one paper-only scheduled decision and execution cycle",
    )
    auto_cycle.add_argument("--horizon", choices=("1", "18"), default="1")
    auto_cycle.add_argument("--with-chronos", action="store_true")
    auto_cycle.set_defaults(handler=command_auto_cycle)

    collect_research = subparsers.add_parser(
        "collect-research",
        help="按公司增量采集财报、基本面、新闻和盘中行情",
    )
    collect_research.add_argument(
        "--symbols",
        default=None,
        help="逗号分隔的股票代码；默认采集全部候选公司",
    )
    collect_research.add_argument("--limit", type=int, default=None)
    collect_research.add_argument("--workers", type=int, default=4)
    collect_research.add_argument("--without-sec", action="store_true")
    collect_research.add_argument("--without-news", action="store_true")
    collect_research.add_argument("--without-intraday", action="store_true")
    collect_research.set_defaults(handler=command_collect_research)

    portfolio_validate = subparsers.add_parser(
        "portfolio-validate",
        help="write a frozen, research-only 18-session portfolio validation package",
    )
    portfolio_validate.add_argument("--model", required=True, help="frozen model artifact")
    portfolio_validate.add_argument(
        "--output",
        required=True,
        help="parent directory for the immutable experiment package",
    )
    portfolio_validate.add_argument("--top", type=int, default=None)
    portfolio_validate.add_argument("--horizon", choices=("18",), default="18")
    portfolio_validate.set_defaults(handler=command_portfolio_validate)

    portfolio_evaluate_history = subparsers.add_parser(
        "portfolio-evaluate-history",
        help="write a frozen, research-only historical 18-session OOS package",
    )
    portfolio_evaluate_history.add_argument(
        "--model", required=True, help="frozen model artifact"
    )
    portfolio_evaluate_history.add_argument(
        "--output",
        required=True,
        help="parent directory for the immutable experiment package",
    )
    portfolio_evaluate_history.add_argument(
        "--evaluation-start", required=True, help="first observed signal session YYYY-MM-DD"
    )
    portfolio_evaluate_history.add_argument(
        "--evaluation-end", required=True, help="last observed signal session YYYY-MM-DD"
    )
    portfolio_evaluate_history.add_argument("--top", required=True, type=int)
    portfolio_evaluate_history.add_argument("--horizon", choices=("18",), default="18")
    portfolio_evaluate_history.set_defaults(handler=command_portfolio_evaluate_history)

    source_ratings = subparsers.add_parser(
        "source-ratings",
        help="inspect and update monthly news-source ratings",
    )
    source_ratings_subparsers = source_ratings.add_subparsers(
        dest="source_ratings_command",
        required=True,
    )

    source_update = source_ratings_subparsers.add_parser(
        "update", help="refresh a preliminary source-rating snapshot"
    )
    source_update.add_argument("--period", default=None, help="period in YYYY-MM form")
    source_update.add_argument("--force", action="store_true")
    source_update.set_defaults(handler=command_source_ratings_update)

    source_status = source_ratings_subparsers.add_parser(
        "status", help="show source-rating publication and phase state"
    )
    source_status.add_argument("--period", default=None, help="period in YYYY-MM form")
    source_status.set_defaults(handler=command_source_ratings_status)

    source_intervene = source_ratings_subparsers.add_parser(
        "intervene", help="persist an external intervention result"
    )
    source_intervene.add_argument("--period", required=True, help="period in YYYY-MM form")
    source_intervene.add_argument("--input", required=True, help="UTF-8 JSON intervention result")
    source_intervene.set_defaults(handler=command_source_ratings_intervene)

    source_prepare = source_ratings_subparsers.add_parser(
        "prepare-intervention", help="prepare a deterministic intervention review packet"
    )
    source_prepare.add_argument("--period", required=True, help="period in YYYY-MM form")
    source_prepare.add_argument("--output", required=True, help="directory for packet/template JSON")
    source_prepare.set_defaults(handler=command_source_ratings_prepare_intervention)

    source_compare = source_ratings_subparsers.add_parser(
        "compare-intervention", help="validate and compare an intervention result"
    )
    source_compare.add_argument("--period", required=True, help="period in YYYY-MM form")
    source_compare.add_argument("--input", required=True, help="UTF-8 JSON intervention result")
    source_compare.add_argument("--output", required=True, help="comparison JSON output path")
    source_compare.set_defaults(handler=command_source_ratings_compare_intervention)

    source_publish = source_ratings_subparsers.add_parser(
        "publish", help="publish a validated intervention result"
    )
    source_publish.add_argument("--period", required=True, help="period in YYYY-MM form")
    source_publish.add_argument("--input", required=True, help="UTF-8 JSON intervention result")
    source_publish.set_defaults(handler=command_source_ratings_publish)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.handler(args))
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        if os.environ.get("PULSESTOCK_DEBUG") == "1":
            raise
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
