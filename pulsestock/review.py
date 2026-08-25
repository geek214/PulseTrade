from __future__ import annotations

from pathlib import Path

import pandas as pd

from pulsestock.binance_stocks import StockQuote
from pulsestock.risk import create_trade_plans, greedy_correlation_rerank


def read_selected_symbols(path: str | Path) -> list[str]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"selection file not found: {source}")
    frame = pd.read_csv(source)
    columns = {str(column).strip().lower(): column for column in frame.columns}
    if "symbol" not in columns:
        raise ValueError("selection file must contain a 'symbol' column")
    symbols = (
        frame[columns["symbol"]]
        .dropna()
        .astype(str)
        .str.strip()
        .str.upper()
        .drop_duplicates()
        .tolist()
    )
    if not 5 <= len(symbols) <= 15:
        raise ValueError("selection file must contain between 5 and 15 unique symbols")
    return symbols


def review_candidates(
    ranking: pd.DataFrame,
    selected_symbols: list[str],
    prices: pd.DataFrame,
    risk_config: dict[str, float],
    top_n: int,
    quotes: dict[str, StockQuote] | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    available = set(ranking["Symbol"])
    missing = sorted(set(selected_symbols) - available)
    if missing:
        raise ValueError(
            "selected symbols are absent from the latest ranking: " + ", ".join(missing)
        )
    candidates = ranking.loc[ranking["Symbol"].isin(selected_symbols)].copy()
    reranked = greedy_correlation_rerank(
        candidates=candidates,
        prices=prices,
        top_n=top_n,
        lookback_days=int(risk_config["correlation_lookback_days"]),
        penalty_weight=float(risk_config["correlation_penalty_weight"]),
    )
    plans = create_trade_plans(reranked, risk_config, quotes=quotes)
    return reranked, plans
