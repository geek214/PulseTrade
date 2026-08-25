from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from numbers import Integral, Number
import re
from typing import Any

import numpy as np
import pandas as pd


_REQUIRED_PRICE_COLUMNS = {"Date", "Symbol"}
_BOUND_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


@dataclass(frozen=True)
class HistoricalEvaluationWindow:
    evaluation_start: pd.Timestamp
    evaluation_end: pd.Timestamp
    settlement_end: pd.Timestamp
    production_train_end: pd.Timestamp
    signal_dates: tuple[pd.Timestamp, ...]
    benchmark_session_dates: tuple[pd.Timestamp, ...]


def _strict_iso_bound(value: object, label: str) -> pd.Timestamp:
    if not isinstance(value, str) or _BOUND_PATTERN.fullmatch(value) is None:
        raise ValueError(f"{label} must be a strict YYYY-MM-DD string")
    try:
        parsed = pd.to_datetime(value, format="%Y-%m-%d", errors="raise")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a valid YYYY-MM-DD date") from exc
    return pd.Timestamp(parsed).normalize()


def _market_dates(values: pd.Series, label: str) -> pd.Series:
    try:
        normalized = (
            pd.to_datetime(values, errors="raise", utc=True, format="mixed")
            .dt.tz_localize(None)
            .dt.normalize()
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} contain invalid dates") from exc
    if normalized.isna().any():
        raise ValueError(f"{label} contain missing dates")
    return normalized


def _symbols(values: pd.Series, label: str) -> pd.Series:
    if values.isna().any():
        raise ValueError(f"{label} contain missing symbols")
    normalized = values.astype(str).str.strip().str.upper()
    if normalized.eq("").any():
        raise ValueError(f"{label} contain empty symbols")
    return normalized


def _normalize_prices(prices: pd.DataFrame) -> pd.DataFrame:
    if not isinstance(prices, pd.DataFrame):
        raise ValueError("prices must be a DataFrame")
    missing_columns = _REQUIRED_PRICE_COLUMNS.difference(prices.columns)
    if missing_columns:
        raise ValueError(
            "prices missing required columns: " + ", ".join(sorted(missing_columns))
        )
    normalized = prices.copy(deep=True)
    normalized["Date"] = _market_dates(normalized["Date"], "prices")
    normalized["Symbol"] = _symbols(normalized["Symbol"], "prices")
    return normalized


def _artifact_train_end(artifact_metadata: Mapping[str, Any]) -> pd.Timestamp:
    if not isinstance(artifact_metadata, Mapping):
        raise ValueError("artifact_metadata must contain a valid production_train_end")
    value = artifact_metadata.get("production_train_end")
    if value is None or isinstance(value, Number):
        raise ValueError("artifact_metadata must contain a valid production_train_end")
    try:
        parsed = pd.to_datetime(value, errors="raise", utc=True)
        timestamp = pd.Timestamp(parsed)
    except (TypeError, ValueError) as exc:
        raise ValueError("artifact_metadata contains invalid production_train_end") from exc
    if pd.isna(timestamp):
        raise ValueError("artifact_metadata contains invalid production_train_end")
    return timestamp.tz_convert(None).normalize()


def resolve_historical_evaluation_window(
    prices: pd.DataFrame,
    *,
    benchmark: str,
    artifact_metadata: Mapping[str, Any],
    evaluation_start: str,
    evaluation_end: str,
    horizon_days: int,
) -> HistoricalEvaluationWindow:
    """Resolve an exact post-training evaluation and settlement window."""
    if isinstance(horizon_days, bool) or not isinstance(horizon_days, Integral):
        raise ValueError("horizon_days must be the integer 18")
    if horizon_days != 18:
        raise ValueError("horizon_days must equal 18")

    start = _strict_iso_bound(evaluation_start, "evaluation_start")
    end = _strict_iso_bound(evaluation_end, "evaluation_end")
    if start > end:
        raise ValueError("evaluation bounds must be ordered")

    train_end = _artifact_train_end(artifact_metadata)
    if start <= train_end:
        raise ValueError("evaluation_start overlaps model training")

    normalized_prices = _normalize_prices(prices)
    if not isinstance(benchmark, str) or not benchmark.strip():
        raise ValueError("benchmark must be a nonempty symbol")
    benchmark_symbol = benchmark.strip().upper()
    benchmark_rows = normalized_prices.loc[
        normalized_prices["Symbol"].eq(benchmark_symbol), ["Date"]
    ]
    if benchmark_rows.empty:
        raise ValueError("prices contain no rows for the benchmark")
    if benchmark_rows["Date"].duplicated().any():
        raise ValueError("prices contain a duplicate benchmark date")

    calendar = pd.DatetimeIndex(benchmark_rows["Date"]).sort_values()
    if start not in calendar:
        raise ValueError("evaluation_start must be an exact observed benchmark session")
    if end not in calendar:
        raise ValueError("evaluation_end must be an exact observed benchmark session")

    signal_dates = calendar[(calendar >= start) & (calendar <= end)]
    if signal_dates.empty:
        raise ValueError("evaluation bounds contain no signal sessions")
    final_signal_index = int(calendar.get_loc(signal_dates[-1]))
    settlement_index = final_signal_index + int(horizon_days)
    if settlement_index >= len(calendar):
        raise ValueError("insufficient benchmark sessions for 18-session settlement")

    return HistoricalEvaluationWindow(
        evaluation_start=start,
        evaluation_end=end,
        settlement_end=pd.Timestamp(calendar[settlement_index]),
        production_train_end=train_end,
        signal_dates=tuple(pd.Timestamp(date) for date in signal_dates),
        benchmark_session_dates=tuple(
            pd.Timestamp(date)
            for date in calendar[(calendar >= start) & (calendar <= calendar[settlement_index])]
        ),
    )


def validate_score_coverage(
    scores: pd.DataFrame,
    window: HistoricalEvaluationWindow,
    *,
    top_k: int,
    score_column: str = "model_score",
) -> dict[str, int]:
    """Validate exact score coverage for each signal date in ``window``."""
    if isinstance(top_k, bool) or not isinstance(top_k, Integral) or top_k <= 0:
        raise ValueError("top_k must be a positive non-Boolean integer")
    if not isinstance(score_column, str) or not score_column.strip():
        raise ValueError("score_column must be a nonempty string")
    if not isinstance(scores, pd.DataFrame):
        raise ValueError("scores must be a DataFrame")

    required_columns = {"Date", "Symbol", score_column}
    missing_columns = required_columns.difference(scores.columns)
    if missing_columns:
        raise ValueError(
            "scores missing required columns: " + ", ".join(sorted(missing_columns))
        )

    normalized = scores.copy(deep=True)
    normalized["Date"] = _market_dates(normalized["Date"], "scores")
    normalized["Symbol"] = _symbols(normalized["Symbol"], "scores")
    normalized[score_column] = pd.to_numeric(normalized[score_column], errors="coerce")
    if not np.isfinite(normalized[score_column].to_numpy(dtype=float)).all():
        raise ValueError(f"scores must contain finite {score_column} values")
    if normalized.duplicated(["Date", "Symbol"]).any():
        raise ValueError("scores contain duplicate (Date, Symbol) keys")

    expected_dates = set(window.signal_dates)
    actual_dates = set(pd.DatetimeIndex(normalized["Date"].unique()))
    if actual_dates.difference(expected_dates):
        raise ValueError("scores contain out-of-window score dates")
    if actual_dates != expected_dates:
        raise ValueError("scores must contain every signal date exactly once as a group")

    scored_names = normalized.groupby("Date", sort=False)["Symbol"].nunique()
    if (scored_names < int(top_k)).any():
        raise ValueError("every signal date must contain at least top_k scored names")

    return {
        "signal_date_count": int(len(expected_dates)),
        "minimum_scored_names": int(scored_names.min()),
        "maximum_scored_names": int(scored_names.max()),
    }


def slice_execution_prices(
    prices: pd.DataFrame,
    window: HistoricalEvaluationWindow,
) -> pd.DataFrame:
    """Copy prices from evaluation start through settlement end, inclusively."""
    normalized = _normalize_prices(prices)
    if normalized.empty:
        raise ValueError("execution price slice is empty")

    benchmark_session_dates = pd.DatetimeIndex(window.benchmark_session_dates)
    if benchmark_session_dates.empty or benchmark_session_dates.duplicated().any():
        raise ValueError("historical window benchmark sessions are invalid")
    sliced = normalized.loc[
        normalized["Date"].isin(benchmark_session_dates)
    ].copy(deep=True)
    if sliced.empty:
        raise ValueError("execution price slice is empty")
    observed_dates = set(pd.DatetimeIndex(sliced["Date"].unique()))
    if window.evaluation_start not in observed_dates:
        raise ValueError("execution prices are incomplete at evaluation_start")
    if window.settlement_end not in observed_dates:
        raise ValueError("execution prices are incomplete at settlement_end")
    if observed_dates != set(benchmark_session_dates):
        raise ValueError("execution prices are incomplete at a benchmark session")
    return sliced
