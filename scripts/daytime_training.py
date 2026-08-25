"""Run a finite, leakage-aware daytime training queue without replacing production."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.metrics import ranking_report
from pulsestock.model import _fit_evaluation_models, _score_evaluation_rows
from pulsestock.pipeline import load_validated_prices


ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = ROOT / "outputs" / "daytime_training_log.jsonl"
SUMMARY_PATH = ROOT / "outputs" / "daytime_training_summary.json"
REGRESSION_WEIGHT = 0.40
PROBABILITY_WEIGHT = 0.60
TRANSACTION_COST_BPS = 20.0

CANDIDATES = [
    {"name": "h3_q75", "horizon_days": 3, "target_top_quantile": 0.75},
    {"name": "h3_q80", "horizon_days": 3, "target_top_quantile": 0.80},
    {"name": "h3_q85", "horizon_days": 3, "target_top_quantile": 0.85},
    {"name": "h5_q75", "horizon_days": 5, "target_top_quantile": 0.75},
    {"name": "h5_q80", "horizon_days": 5, "target_top_quantile": 0.80},
    {"name": "h5_q85", "horizon_days": 5, "target_top_quantile": 0.85},
    {"name": "h10_q75", "horizon_days": 10, "target_top_quantile": 0.75},
    {"name": "h10_q80", "horizon_days": 10, "target_top_quantile": 0.80},
    {"name": "h10_q85", "horizon_days": 10, "target_top_quantile": 0.85},
]


def write_log(event: dict[str, object]) -> None:
    payload = {"time_utc": datetime.now(timezone.utc).isoformat(), **event}
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def calibration_split(
    frame: pd.DataFrame,
    embargo_days: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Train/early-stop/calibration split ending before the final holdout period."""
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    train_end = int(len(dates) * 0.55)
    early_stop_end = int(len(dates) * 0.65)
    calibration_end = int(len(dates) * 0.80)
    train_dates = set(dates[: train_end - embargo_days])
    early_stop_dates = set(dates[train_end : early_stop_end - embargo_days])
    calibration_dates = set(dates[early_stop_end:calibration_end])
    train = frame[frame["Date"].isin(train_dates)].copy()
    early_stop = frame[frame["Date"].isin(early_stop_dates)].copy()
    calibration = frame[frame["Date"].isin(calibration_dates)].copy()
    if any(part.empty for part in (train, early_stop, calibration)):
        raise ValueError("calibration split produced an empty period")
    return train, early_stop, calibration


def run_candidate(
    candidate: dict[str, object],
    prices: pd.DataFrame,
    benchmark: str,
    seed: int,
) -> dict[str, object]:
    horizon_days = int(candidate["horizon_days"])
    top_quantile = float(candidate["target_top_quantile"])
    features = build_feature_frame(
        prices,
        benchmark=benchmark,
        horizon_days=horizon_days,
        include_labels=True,
        target_top_quantile=top_quantile,
    )
    frame = training_rows(features, benchmark=benchmark)
    train, early_stop, calibration = calibration_split(frame, horizon_days)
    regressor, classifier = _fit_evaluation_models(train, early_stop, seed)
    scored = _score_evaluation_rows(
        calibration,
        regressor,
        classifier,
        REGRESSION_WEIGHT,
        PROBABILITY_WEIGHT,
    )
    top50 = ranking_report(
        scored,
        "model_score",
        top_k=50,
        transaction_cost_bps=TRANSACTION_COST_BPS,
    )
    top5 = ranking_report(
        scored,
        "model_score",
        top_k=5,
        transaction_cost_bps=TRANSACTION_COST_BPS,
    )
    target = scored["target_outperform"].astype(int)
    auc = (
        float(roc_auc_score(target, scored["outperform_probability"]))
        if target.nunique() > 1
        else float("nan")
    )
    return {
        **candidate,
        "rows": int(len(frame)),
        "train_end": pd.Timestamp(train["Date"].max()).date().isoformat(),
        "calibration_start": pd.Timestamp(calibration["Date"].min()).date().isoformat(),
        "calibration_end": pd.Timestamp(calibration["Date"].max()).date().isoformat(),
        "calibration_auc": auc,
        "top50_net_excess_return": top50["top_k_net_excess_return_after_cost"],
        "top50_precision": top50["top_k_target_precision"],
        "top50_rank_ic": top50["rank_ic_mean"],
        "top5_net_excess_return": top5["top_k_net_excess_return_after_cost"],
        "top5_precision": top5["top_k_target_precision"],
    }


def main() -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    settings = load_settings(ROOT / "config.yaml")
    data_config = settings.section("data")
    model_config = settings.section("model")
    prices, _ = load_validated_prices(settings)
    benchmark = str(data_config["benchmark"])
    seed = int(model_config["random_seed"])
    write_log({"event": "queue_started", "candidate_count": len(CANDIDATES)})

    results: list[dict[str, object]] = []
    for round_number, candidate in enumerate(CANDIDATES, start=1):
        write_log({"event": "round_started", "round": round_number, **candidate})
        try:
            result = run_candidate(candidate, prices, benchmark, seed + round_number)
            results.append(result)
            write_log({"event": "round_completed", "round": round_number, **result})
        except Exception as exc:  # keep the queue moving and retain an audit trail
            write_log(
                {
                    "event": "round_failed",
                    "round": round_number,
                    **candidate,
                    "error": str(exc),
                }
            )

    results.sort(
        key=lambda item: (
            float(item["top50_net_excess_return"]),
            float(item["top50_rank_ic"]),
        ),
        reverse=True,
    )
    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "selection_rule": "highest calibration top50 net excess return, then rank IC",
        "final_holdout_note": "The final 20% of dates was not used by this queue.",
        "results": results,
    }
    SUMMARY_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_log(
        {
            "event": "queue_completed",
            "completed_rounds": len(results),
            "best_candidate": results[0] if results else None,
        }
    )


if __name__ == "__main__":
    main()
