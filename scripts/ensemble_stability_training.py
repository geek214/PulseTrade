"""Evaluate a five-seed ensemble for the fixed 10-day sector-capped strategy."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.metrics import ranking_report
from pulsestock.model import _fit_evaluation_models, _score_evaluation_rows
from pulsestock.pipeline import load_validated_prices
from pulsestock.universe import load_universe


ROOT = Path(__file__).resolve().parents[1]
LOG = ROOT / "outputs" / "ensemble_stability_log.jsonl"
SUMMARY = ROOT / "outputs" / "ensemble_stability_summary.json"
SEEDS = [11, 42, 73, 101, 137]


def log(event: dict[str, object]) -> None:
    entry = {"time_utc": datetime.now(timezone.utc).isoformat(), **event}
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def make_fold(frame: pd.DataFrame, fold: int, embargo: int):
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    train_end = int(len(dates) * (0.45 + fold * 0.10))
    early_end = int(len(dates) * (0.50 + fold * 0.10))
    test_end = int(len(dates) * (0.60 + fold * 0.10))
    return (
        frame[frame["Date"].isin(set(dates[: train_end - embargo]))].copy(),
        frame[frame["Date"].isin(set(dates[train_end : early_end - embargo]))].copy(),
        frame[frame["Date"].isin(set(dates[early_end:test_end]))].copy(),
    )


def report(scored: pd.DataFrame) -> dict[str, float]:
    return ranking_report(
        scored,
        "model_score",
        top_k=50,
        transaction_cost_bps=20.0,
        max_sector_weight=0.40,
    )


def ensemble_score(base: pd.DataFrame, predictions: list[pd.DataFrame]) -> pd.DataFrame:
    result = base.copy()
    result["predicted_rank"] = np.mean(
        [item["predicted_rank"].to_numpy() for item in predictions], axis=0
    )
    result["outperform_probability"] = np.mean(
        [item["outperform_probability"].to_numpy() for item in predictions], axis=0
    )
    result["model_score"] = (
        result.groupby("Date", observed=True)["predicted_rank"].rank(pct=True) * 0.40
        + result.groupby("Date", observed=True)["outperform_probability"].rank(pct=True)
        * 0.60
    )
    return result


def main() -> None:
    settings = load_settings(ROOT / "config.yaml")
    prices, _ = load_validated_prices(settings)
    benchmark = str(settings.section("data")["benchmark"])
    universe = load_universe(settings)[["Symbol", "Sector"]].drop_duplicates("Symbol")
    features = build_feature_frame(
        prices,
        benchmark=benchmark,
        horizon_days=10,
        include_labels=True,
        target_top_quantile=0.75,
    )
    frame = training_rows(features, benchmark=benchmark)
    folds: list[dict[str, object]] = []
    log({"event": "queue_started", "folds": 3, "seeds": SEEDS})

    for fold in range(3):
        train, early_stop, test = make_fold(frame, fold, embargo=10)
        individual_reports: list[dict[str, object]] = []
        predictions: list[pd.DataFrame] = []
        for seed in SEEDS:
            log({"event": "seed_started", "fold": fold + 1, "seed": seed})
            regressor, classifier = _fit_evaluation_models(train, early_stop, seed)
            scored = _score_evaluation_rows(test, regressor, classifier, 0.40, 0.60)
            scored = scored.merge(universe, on="Symbol", how="left")
            predictions.append(scored)
            current = report(scored)
            individual_reports.append({"seed": seed, **current})
            log({"event": "seed_completed", "fold": fold + 1, "seed": seed, **current})

        ensemble = ensemble_score(predictions[0], predictions)
        ensemble_report = report(ensemble)
        folds.append(
            {
                "fold": fold + 1,
                "test_start": pd.Timestamp(test["Date"].min()).date().isoformat(),
                "test_end": pd.Timestamp(test["Date"].max()).date().isoformat(),
                "individual": individual_reports,
                "ensemble": ensemble_report,
            }
        )
        log({"event": "fold_completed", "fold": fold + 1, "ensemble": ensemble_report})

    metric_keys = [
        "top_k_net_excess_return_after_cost",
        "top_k_target_precision",
        "rank_ic_mean",
        "average_largest_sector_share",
    ]
    summary = {
        key: float(np.mean([fold["ensemble"][key] for fold in folds]))
        for key in metric_keys
    }
    individual_net = [
        item["top_k_net_excess_return_after_cost"]
        for fold in folds
        for item in fold["individual"]
    ]
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "strategy": "h10_q75, 40% regression / 60% probability, 40% sector cap",
        "seeds": SEEDS,
        "ensemble_summary": summary,
        "individual_top50_net_mean": float(np.mean(individual_net)),
        "individual_top50_net_std": float(np.std(individual_net, ddof=1)),
        "folds": folds,
    }
    SUMMARY.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    log({"event": "queue_completed", "ensemble_summary": summary})
    print(json.dumps(payload["ensemble_summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
