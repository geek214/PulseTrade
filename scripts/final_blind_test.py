"""Compare the current strategy and optimized candidate on untouched dates.

This report is the one-time final blind test for the targeted 18-day search.
The final 20% of dates were excluded from continuous candidate selection.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss, roc_auc_score

from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.fundamentals import load_or_build_fundamental_events
from pulsestock.metrics import ranking_report
from pulsestock.model import _fit_evaluation_models, _score_evaluation_rows
from pulsestock.pipeline import load_validated_prices
from pulsestock.reporting import write_json
from pulsestock.selection import sector_capped_top_n


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "outputs" / "final_blind_test_optimized_h18.json"
MODELS = [
    {
        "name": "current_h10_q75",
        "horizon_days": 10,
        "target_top_quantile": 0.75,
        "regression_weight": 0.40,
        "probability_weight": 0.60,
        "seed": 42,
    },
    {
        "name": "candidate_h18_q75",
        "horizon_days": 18,
        "target_top_quantile": 0.75,
        "regression_weight": 0.20,
        "probability_weight": 0.80,
        "seed": 13218,
    },
]


def final_split(frame: pd.DataFrame, embargo_days: int):
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    train_end = int(len(dates) * 0.70)
    early_stop_end = int(len(dates) * 0.80)
    train_dates = set(dates[: train_end - embargo_days])
    early_stop_dates = set(dates[train_end : early_stop_end - embargo_days])
    blind_dates = set(dates[early_stop_end:])
    return (
        frame[frame["Date"].isin(train_dates)].copy(),
        frame[frame["Date"].isin(early_stop_dates)].copy(),
        frame[frame["Date"].isin(blind_dates)].copy(),
    )


def sector_report(scored: pd.DataFrame, universe: pd.DataFrame) -> dict[str, float]:
    if "Sector" in scored:
        joined = scored
    else:
        sector_map = universe[["Symbol", "Sector"]].drop_duplicates("Symbol")
        joined = scored.merge(sector_map, on="Symbol", how="left")
    max_shares: list[float] = []
    sector_counts: list[float] = []
    for _, group in joined.groupby("Date", observed=True):
        selected = sector_capped_top_n(
            group,
            top_n=min(50, len(group)),
            max_sector_weight=0.40,
        )
        shares = selected["Sector"].fillna("Unknown").value_counts(normalize=True)
        max_shares.append(float(shares.max()))
        sector_counts.append(float(len(shares)))
    return {
        "average_largest_sector_share": float(np.mean(max_shares)),
        "average_sector_count": float(np.mean(sector_counts)),
    }


def evaluate_period(scored: pd.DataFrame) -> dict[str, object]:
    top50 = ranking_report(
        scored,
        "model_score",
        top_k=50,
        transaction_cost_bps=20.0,
        max_sector_weight=0.40,
    )
    top5 = ranking_report(
        scored,
        "model_score",
        top_k=5,
        transaction_cost_bps=20.0,
        max_sector_weight=0.40,
    )
    return {"top50": top50, "top5": top5}


def evaluate_model(
    specification: dict[str, object],
    prices: pd.DataFrame,
    benchmark: str,
    universe: pd.DataFrame,
    fundamental_events: pd.DataFrame,
    excluded_symbols: set[str],
) -> dict[str, object]:
    horizon = int(specification["horizon_days"])
    features = build_feature_frame(
        prices,
        benchmark=benchmark,
        horizon_days=horizon,
        include_labels=True,
        target_top_quantile=float(specification["target_top_quantile"]),
        fundamental_events=fundamental_events,
    )
    frame = training_rows(features, benchmark=benchmark)
    frame = frame.loc[~frame["Symbol"].isin(excluded_symbols)].reset_index(drop=True)
    train, early_stop, blind = final_split(frame, embargo_days=horizon)
    seed = int(specification["seed"])
    regressor, classifier = _fit_evaluation_models(train, early_stop, seed)
    scored = _score_evaluation_rows(
        blind,
        regressor,
        classifier,
        float(specification["regression_weight"]),
        float(specification["probability_weight"]),
    )
    sector_map = universe[["Symbol", "Sector"]].drop_duplicates("Symbol")
    scored = scored.merge(sector_map, on="Symbol", how="left")
    blind_dates = np.array(sorted(pd.to_datetime(scored["Date"]).unique()))
    midpoint = len(blind_dates) // 2
    first_half = scored[scored["Date"].isin(set(blind_dates[:midpoint]))].copy()
    second_half = scored[scored["Date"].isin(set(blind_dates[midpoint:]))].copy()
    target = scored["target_outperform"].astype(int)
    probability = scored["outperform_probability"].clip(1e-6, 1 - 1e-6)
    return {
        **specification,
        "train_end": pd.Timestamp(train["Date"].max()).date().isoformat(),
        "early_stop_end": pd.Timestamp(early_stop["Date"].max()).date().isoformat(),
        "blind_start": pd.Timestamp(blind["Date"].min()).date().isoformat(),
        "blind_end": pd.Timestamp(blind["Date"].max()).date().isoformat(),
        "blind_dates": int(blind["Date"].nunique()),
        "auc": float(roc_auc_score(target, probability)),
        "brier": float(brier_score_loss(target, probability)),
        "full_period": evaluate_period(scored),
        "first_half": evaluate_period(first_half),
        "second_half": evaluate_period(second_half),
        "sector": sector_report(scored, universe),
    }


def decide(results: list[dict[str, object]]) -> dict[str, object]:
    current, candidate = results
    current_full = current["full_period"]
    candidate_full = candidate["full_period"]
    candidate_first = candidate["first_half"]
    candidate_second = candidate["second_half"]
    checks = {
        "top50_net_beats_current": candidate_full["top50"][
            "top_k_net_excess_return_after_cost"
        ] > current_full["top50"]["top_k_net_excess_return_after_cost"],
        "top5_net_beats_current": candidate_full["top5"][
            "top_k_net_excess_return_after_cost"
        ] > current_full["top5"]["top_k_net_excess_return_after_cost"],
        "first_half_top50_net_positive": candidate_first["top50"][
            "top_k_net_excess_return_after_cost"
        ] > 0,
        "second_half_top50_net_positive": candidate_second["top50"][
            "top_k_net_excess_return_after_cost"
        ] > 0,
        "rank_ic_not_materially_worse": candidate_full["top50"]["rank_ic_mean"]
        >= current_full["top50"]["rank_ic_mean"] - 0.01,
        "sector_concentration_not_materially_worse": candidate["sector"][
            "average_largest_sector_share"
        ] <= current["sector"]["average_largest_sector_share"] + 0.05,
    }
    return {
        "checks": checks,
        "passed": bool(all(checks.values())),
        "recommended_model": "candidate_h18_q75"
        if all(checks.values())
        else "current_h10_q75",
    }


def main() -> None:
    settings = load_settings(ROOT / "config.yaml")
    prices, validation = load_validated_prices(settings)
    fundamentals = load_or_build_fundamental_events(settings)
    universe = pd.read_csv(ROOT / "data" / "universe" / "ivv_top400.csv")
    benchmark = str(settings.section("data")["benchmark"])
    excluded = {
        str(item).upper()
        for item in settings.section("data").get("exclude_from_ranking", [])
    }
    results = [
        evaluate_model(
            specification,
            prices,
            benchmark,
            universe,
            fundamentals,
            excluded,
        )
        for specification in MODELS
    ]
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "selection_data_note": (
            "The final 20% blind period was excluded from continuous candidate "
            "selection and is evaluated once by this report."
        ),
        "data_validation": validation,
        "models": results,
        "decision": decide(results),
    }
    write_json(report, OUTPUT)
    print(json.dumps(report["decision"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
