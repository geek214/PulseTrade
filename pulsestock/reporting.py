from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd


RANKING_COLUMNS = [
    "model_rank",
    "base_model_rank",
    "decision_rank",
    "Symbol",
    "BinanceProduct",
    "BinanceTradability",
    "BinanceCanBuy",
    "binance_verified_for_trade",
    "BinanceUrl",
    "Name",
    "NameCN",
    "中文名称",
    "Sector",
    "IndustryCN",
    "产业",
    "model_horizon_days",
    "model_validated_for_trade",
    "validation_rank_ic",
    "validation_net_excess_return",
    "raw_model_rank",
    "sector_cap_applied",
    "model_score",
    "decision_score",
    "execution_score",
    "trade_allowed",
    "news_score",
    "news_veto",
    "news_article_count",
    "news_event_tags",
    "news_latest_headlines",
    "global_market_score",
    "global_market_regime",
    "global_market_breadth",
    "global_market_detail",
    "outperform_probability",
    "predicted_rank",
    "feature_close",
    "atr_pct_14",
    "ret_1",
    "ret_5",
    "ret_20",
    "relative_ret_5",
    "volume_ratio_5_20",
    "rsi_14",
    "fundamental_revenue_growth_yoy",
    "fundamental_net_margin",
    "fundamental_free_cashflow_margin",
    "fundamental_debt_to_equity",
    "chronos_q10_return",
    "chronos_median_return",
    "chronos_q90_return",
    "chronos_uncertainty",
]


def write_json(data: dict[str, Any], path: str | Path) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2, allow_nan=False)
    return destination


def write_ranking(frame: pd.DataFrame, path: str | Path, top_n: int) -> Path:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = frame.head(top_n).copy()
    columns = [column for column in RANKING_COLUMNS if column in result.columns]
    result[columns].to_csv(destination, index=False, encoding="utf-8-sig")
    return destination


def write_review(
    reranked: pd.DataFrame,
    plans: pd.DataFrame,
    output_directory: str | Path,
) -> tuple[Path, Path]:
    directory = Path(output_directory)
    directory.mkdir(parents=True, exist_ok=True)
    review_path = directory / "reviewed_top5.csv"
    plan_path = directory / "trade_plans.csv"
    review_columns = [
        "review_rank",
        "Symbol",
        "NameCN",
        "中文名称",
        "IndustryCN",
        "产业",
        "review_score",
        "model_score",
        "outperform_probability",
        "predicted_rank",
        "max_selected_correlation",
        "feature_close",
        "atr_pct_14",
    ]
    reranked[[column for column in review_columns if column in reranked]].to_csv(
        review_path, index=False, encoding="utf-8-sig"
    )
    plans.to_csv(plan_path, index=False, encoding="utf-8-sig")
    return review_path, plan_path
