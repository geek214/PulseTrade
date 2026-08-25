from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from pulsestock.selection import sector_capped_top_n


def daily_rank_ic(frame: pd.DataFrame, score_column: str) -> pd.Series:
    values: dict[pd.Timestamp, float] = {}
    target_column = "target_rank" if "target_rank" in frame.columns else "target_excess_return"
    for current_date, group in frame.groupby("Date", observed=True):
        if group[score_column].nunique() < 2 or group[target_column].nunique() < 2:
            continue
        correlation = spearmanr(
            group[score_column],
            group[target_column],
            nan_policy="omit",
        ).statistic
        if np.isfinite(correlation):
            values[pd.Timestamp(current_date)] = float(correlation)
    return pd.Series(values, name="rank_ic", dtype=float)


def ranking_report(
    frame: pd.DataFrame,
    score_column: str,
    top_k: int = 50,
    transaction_cost_bps: float = 20.0,
    max_sector_weight: float | None = None,
    sector_column: str = "Sector",
) -> dict[str, float | str]:
    if top_k < 1:
        raise ValueError("top_k must be positive")
    if transaction_cost_bps < 0:
        raise ValueError("transaction_cost_bps cannot be negative")

    rank_ic = daily_rank_ic(frame, score_column)
    top_returns: list[float] = []
    top_hit_rates: list[float] = []
    top_label_precision: list[float] = []
    largest_sector_shares: list[float] = []
    for _, group in frame.groupby("Date", observed=True):
        if max_sector_weight is not None and sector_column in group:
            selected = sector_capped_top_n(
                group,
                top_n=min(top_k, len(group)),
                max_sector_weight=max_sector_weight,
                score_column=score_column,
                sector_column=sector_column,
            )
        else:
            selected = group.nlargest(min(top_k, len(group)), score_column)
        if selected.empty:
            continue
        top_returns.append(float(selected["target_excess_return"].mean()))
        top_hit_rates.append(float((selected["target_excess_return"] > 0).mean()))
        if "target_outperform" in selected:
            top_label_precision.append(float(selected["target_outperform"].mean()))
        if sector_column in selected:
            largest_sector_shares.append(
                float(
                    selected[sector_column]
                    .fillna("Unknown")
                    .value_counts(normalize=True)
                    .max()
                )
            )

    mean_excess = float(np.mean(top_returns)) if top_returns else float("nan")
    cost = transaction_cost_bps / 10_000.0
    return {
        "metric_scope": "predictive_cross_section",
        "metric_scope_warning": "Predictive ranking diagnostics are not realized portfolio returns.",
        "top_k": float(top_k),
        "rank_ic_mean": float(rank_ic.mean()) if not rank_ic.empty else float("nan"),
        "rank_ic_std": float(rank_ic.std()) if len(rank_ic) > 1 else float("nan"),
        "rank_ic_positive_rate": float((rank_ic > 0).mean())
        if not rank_ic.empty
        else float("nan"),
        "top_k_mean_excess_return": mean_excess,
        "top_k_net_excess_return_after_cost": mean_excess - cost
        if np.isfinite(mean_excess)
        else float("nan"),
        "top_k_outperform_rate": float(np.mean(top_hit_rates))
        if top_hit_rates
        else float("nan"),
        "top_k_target_precision": float(np.mean(top_label_precision))
        if top_label_precision
        else float("nan"),
        "average_largest_sector_share": float(np.mean(largest_sector_shares))
        if largest_sector_shares
        else float("nan"),
        "evaluation_dates": float(frame["Date"].nunique()),
    }
