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
OUTPUT = ROOT / "outputs" / "sector_cap_validation.json"


def make_fold(frame: pd.DataFrame, fold: int, embargo: int):
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    train_end = int(len(dates) * (0.45 + fold * 0.10))
    early_end = int(len(dates) * (0.50 + fold * 0.10))
    test_end = int(len(dates) * (0.60 + fold * 0.10))
    return (
        frame[frame["Date"].isin(set(dates[: train_end - embargo]))].copy(),
        frame[
            frame["Date"].isin(set(dates[train_end : early_end - embargo]))
        ].copy(),
        frame[frame["Date"].isin(set(dates[early_end:test_end]))].copy(),
    )


def report(scored: pd.DataFrame, capped: bool) -> dict[str, float]:
    return ranking_report(
        scored,
        "model_score",
        top_k=50,
        transaction_cost_bps=20.0,
        max_sector_weight=0.40 if capped else None,
    )


def main() -> None:
    settings = load_settings(ROOT / "config.yaml")
    prices, _ = load_validated_prices(settings)
    benchmark = str(settings.section("data")["benchmark"])
    seed = int(settings.section("model")["random_seed"])
    universe = load_universe(settings)
    sector_map = universe[["Symbol", "Sector"]].drop_duplicates("Symbol")
    features = build_feature_frame(
        prices,
        benchmark=benchmark,
        horizon_days=10,
        include_labels=True,
        target_top_quantile=0.75,
    )
    frame = training_rows(features, benchmark=benchmark)
    folds: list[dict[str, object]] = []
    for fold in range(3):
        train, early_stop, test = make_fold(frame, fold, embargo=10)
        regressor, classifier = _fit_evaluation_models(
            train,
            early_stop,
            seed + fold * 100,
        )
        scored = _score_evaluation_rows(
            test,
            regressor,
            classifier,
            0.40,
            0.60,
        ).merge(sector_map, on="Symbol", how="left")
        folds.append(
            {
                "fold": fold + 1,
                "test_start": pd.Timestamp(test["Date"].min()).date().isoformat(),
                "test_end": pd.Timestamp(test["Date"].max()).date().isoformat(),
                "raw": report(scored, capped=False),
                "sector_capped": report(scored, capped=True),
            }
        )

    keys = [
        "top_k_net_excess_return_after_cost",
        "top_k_outperform_rate",
        "top_k_target_precision",
        "rank_ic_mean",
        "average_largest_sector_share",
    ]
    summary = {
        mode: {
            key: float(np.nanmean([fold[mode][key] for fold in folds]))
            for key in keys
        }
        for mode in ("raw", "sector_capped")
    }
    payload = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": "h10_q75",
        "max_sector_weight": 0.40,
        "folds": folds,
        "summary": summary,
    }
    OUTPUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
