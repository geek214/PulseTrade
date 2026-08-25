"""Tune the model-score blend for the strongest 15-day strategy.

This is a report-only research job. It uses purged walk-forward folds and
multiple seeds, writes diagnostics under outputs/targeted_optimization, and
does not touch the production artifact.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pulsestock.cli import _json_safe
from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.fundamentals import load_or_build_fundamental_events
from pulsestock.metrics import ranking_report
from pulsestock.model import (
    _fit_evaluation_models,
    _score_evaluation_rows,
    _walk_forward_splits,
)
from pulsestock.pipeline import load_validated_prices
from pulsestock.reporting import write_json
from pulsestock.universe import load_universe


ROOT = Path(__file__).resolve().parents[1]
RUN_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
OUTPUT_DIR = ROOT / "outputs" / "targeted_optimization" / RUN_ID
LOG_PATH = OUTPUT_DIR / "optimization_log.jsonl"
SUMMARY_PATH = OUTPUT_DIR / "summary.json"

HORIZON_DAYS = 15
TARGET_QUANTILE = 0.75
SEEDS = [11, 42, 73, 101, 137]
REGRESSION_WEIGHTS = [round(value, 1) for value in np.arange(0.0, 1.01, 0.1)]
MINIMUM_TOP5_RETENTION = 0.95


def log(payload: dict[str, Any]) -> None:
    entry = {"time_utc": datetime.now(timezone.utc).isoformat(), **payload}
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_json_safe(entry), ensure_ascii=False) + "\n")
        handle.flush()


def score_predictions(
    predictions: pd.DataFrame,
    regression_weight: float,
) -> pd.DataFrame:
    probability_weight = 1.0 - regression_weight
    scored = predictions.copy()
    scored["model_score"] = (
        scored.groupby("Date", observed=True)["predicted_rank"].rank(pct=True)
        * regression_weight
        + scored.groupby("Date", observed=True)["outperform_probability"].rank(pct=True)
        * probability_weight
    )
    return scored


def reports(
    scored: pd.DataFrame,
    *,
    transaction_cost_bps: float,
    max_sector_weight: float,
) -> dict[str, dict[str, float]]:
    common = {
        "score_column": "model_score",
        "transaction_cost_bps": transaction_cost_bps,
        "max_sector_weight": max_sector_weight,
    }
    return {
        "top50": ranking_report(scored, top_k=50, **common),
        "top5": ranking_report(scored, top_k=5, **common),
    }


def compact_report(report: dict[str, dict[str, float]]) -> dict[str, float]:
    return {
        "top50_net": report["top50"]["top_k_net_excess_return_after_cost"],
        "top5_net": report["top5"]["top_k_net_excess_return_after_cost"],
        "rank_ic": report["top50"]["rank_ic_mean"],
        "top50_precision": report["top50"]["top_k_target_precision"],
        "top50_outperform_rate": report["top50"]["top_k_outperform_rate"],
    }


def aggregate(rows: list[dict[str, float]]) -> dict[str, float]:
    top50 = np.array([row["top50_net"] for row in rows], dtype=float)
    top5 = np.array([row["top5_net"] for row in rows], dtype=float)
    rank_ic = np.array([row["rank_ic"] for row in rows], dtype=float)
    return {
        "observations": float(len(rows)),
        "top50_net_mean": float(np.mean(top50)),
        "top50_net_median": float(np.median(top50)),
        "top50_net_std": float(np.std(top50, ddof=1)),
        "top50_net_robust_score": float(
            np.mean(top50) - 0.25 * np.std(top50, ddof=1)
        ),
        "top5_net_mean": float(np.mean(top5)),
        "rank_ic_mean": float(np.mean(rank_ic)),
        "top50_precision_mean": float(
            np.mean([row["top50_precision"] for row in rows])
        ),
        "top50_outperform_rate_mean": float(
            np.mean([row["top50_outperform_rate"] for row in rows])
        ),
    }


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    settings = load_settings(ROOT / "config.yaml")
    data_config = settings.section("data")
    model_config = settings.section("model")
    prices, validation = load_validated_prices(settings)
    fundamentals = load_or_build_fundamental_events(settings)
    universe = load_universe(settings)[["Symbol", "Sector"]].drop_duplicates("Symbol")
    excluded = {
        str(item).upper() for item in data_config.get("exclude_from_ranking", [])
    }

    features = build_feature_frame(
        prices,
        benchmark=str(data_config["benchmark"]),
        horizon_days=HORIZON_DAYS,
        include_labels=True,
        target_top_quantile=TARGET_QUANTILE,
        fundamental_events=fundamentals,
    )
    frame = training_rows(features, benchmark=str(data_config["benchmark"]))
    frame = frame.loc[~frame["Symbol"].isin(excluded)].reset_index(drop=True)
    folds = _walk_forward_splits(
        frame,
        int(model_config["walk_forward_folds"]),
        HORIZON_DAYS,
    )
    by_weight: dict[float, list[dict[str, float]]] = defaultdict(list)
    fold_details: list[dict[str, Any]] = []
    log(
        {
            "event": "optimization_started",
            "horizon_days": HORIZON_DAYS,
            "target_quantile": TARGET_QUANTILE,
            "seeds": SEEDS,
            "regression_weights": REGRESSION_WEIGHTS,
            "folds": len(folds),
        }
    )

    for fold_number, (train, early_stop, test) in enumerate(folds, start=1):
        for seed in SEEDS:
            log({"event": "fit_started", "fold": fold_number, "seed": seed})
            regressor, classifier = _fit_evaluation_models(train, early_stop, seed)
            predictions = _score_evaluation_rows(
                test,
                regressor,
                classifier,
                regression_weight=1.0,
                probability_weight=0.0,
            ).merge(universe, on="Symbol", how="left")
            weight_results: dict[str, dict[str, float]] = {}
            for regression_weight in REGRESSION_WEIGHTS:
                scored = score_predictions(predictions, regression_weight)
                current = compact_report(
                    reports(
                        scored,
                        transaction_cost_bps=float(
                            model_config["transaction_cost_bps"]
                        ),
                        max_sector_weight=float(model_config["max_sector_weight"]),
                    )
                )
                by_weight[regression_weight].append(current)
                weight_results[f"{regression_weight:.1f}"] = current
            fold_details.append(
                {
                    "fold": fold_number,
                    "seed": seed,
                    "test_start": pd.Timestamp(test["Date"].min()).date().isoformat(),
                    "test_end": pd.Timestamp(test["Date"].max()).date().isoformat(),
                    "weights": weight_results,
                }
            )
            log({"event": "fit_completed", "fold": fold_number, "seed": seed})

    weight_summary = {
        f"{weight:.1f}": aggregate(rows)
        for weight, rows in sorted(by_weight.items())
    }
    configured_weight = float(model_config["regression_weight"])
    configured = weight_summary[f"{configured_weight:.1f}"]
    eligible_weights = {
        weight: metrics
        for weight, metrics in weight_summary.items()
        if metrics["top5_net_mean"]
        >= configured["top5_net_mean"] * MINIMUM_TOP5_RETENTION
    }
    selected_weight, selected = max(
        eligible_weights.items(),
        key=lambda item: (
            item[1]["top50_net_robust_score"],
            item[1]["top5_net_mean"],
            item[1]["rank_ic_mean"],
        ),
    )
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "purpose": "report-only targeted optimization; production artifact unchanged",
        "data_validation": validation,
        "strategy": {
            "horizon_days": HORIZON_DAYS,
            "target_quantile": TARGET_QUANTILE,
            "seeds": SEEDS,
            "folds": len(folds),
            "transaction_cost_bps": float(model_config["transaction_cost_bps"]),
            "max_sector_weight": float(model_config["max_sector_weight"]),
        },
        "selection_rule": (
            "retain at least 95% of configured mean Top5 net, then maximize "
            "mean Top50 net minus 0.25 standard deviations; "
            "tie-break by mean Top5 net and mean Rank IC"
        ),
        "configured_regression_weight": configured_weight,
        "configured_metrics": configured,
        "selected_regression_weight": float(selected_weight),
        "selected_probability_weight": 1.0 - float(selected_weight),
        "selected_metrics": selected,
        "weight_summary": weight_summary,
        "fold_details": fold_details,
    }
    write_json(_json_safe(payload), SUMMARY_PATH)
    log(
        {
            "event": "optimization_completed",
            "selected_regression_weight": float(selected_weight),
            "selected_probability_weight": 1.0 - float(selected_weight),
            "selected_metrics": selected,
        }
    )
    print(
        json.dumps(
            {
                "summary_path": str(SUMMARY_PATH),
                "configured_regression_weight": configured_weight,
                "configured_metrics": configured,
                "selected_regression_weight": float(selected_weight),
                "selected_probability_weight": 1.0 - float(selected_weight),
                "selected_metrics": selected,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
