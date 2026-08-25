from __future__ import annotations

import numpy as np
import pandas as pd

from pulsestock.fundamentals import FUNDAMENTAL_FEATURE_COLUMNS, enrich_with_fundamentals


BASE_FEATURE_COLUMNS = [
    "ret_1",
    "ret_2",
    "ret_3",
    "ret_5",
    "ret_10",
    "ret_20",
    "ret_60",
    "ret_120",
    "vol_5",
    "vol_10",
    "vol_20",
    "vol_60",
    "vol_ratio_5_20",
    "vol_ratio_20_60",
    "downside_vol_20",
    "close_to_ma_5",
    "close_to_ma_10",
    "close_to_ma_20",
    "close_to_ma_60",
    "close_to_ma_120",
    "ma_20_to_60",
    "ma_60_to_120",
    "atr_pct_14",
    "volume_ratio_5_20",
    "volume_change_5",
    "turnover_log_20",
    "rsi_14",
    "distance_high_20",
    "distance_high_60",
    "distance_low_20",
    "distance_low_60",
    "max_drawdown_60",
    "range_pct",
    "gap_pct",
    "market_ret_1",
    "market_ret_5",
    "market_ret_20",
    "market_ret_60",
    "market_vol_20",
    "relative_ret_1",
    "relative_ret_5",
    "relative_ret_20",
    "relative_ret_60",
    "beta_60",
    "idiosyncratic_momentum_20",
]

CROSS_SECTIONAL_SOURCES = [
    "ret_5",
    "ret_20",
    "ret_60",
    "vol_20",
    "close_to_ma_20",
    "atr_pct_14",
    "volume_ratio_5_20",
    "rsi_14",
    "distance_high_60",
    "relative_ret_20",
    "relative_ret_60",
    "beta_60",
    "fundamental_revenue_growth_yoy",
    "fundamental_net_margin",
    "fundamental_operating_cashflow_margin",
    "fundamental_free_cashflow_margin",
    "fundamental_cash_to_assets",
    "fundamental_return_on_assets",
]

CROSS_SECTIONAL_FEATURE_COLUMNS = [
    f"cs_rank_{column}" for column in CROSS_SECTIONAL_SOURCES
]

FEATURE_COLUMNS = BASE_FEATURE_COLUMNS + CROSS_SECTIONAL_FEATURE_COLUMNS + FUNDAMENTAL_FEATURE_COLUMNS


def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).rolling(period, min_periods=period).mean()
    loss = (-delta.clip(upper=0)).rolling(period, min_periods=period).mean()
    rs = gain / loss.replace(0, np.nan)
    result = 100 - (100 / (1 + rs))
    return result.fillna(50.0)


def _symbol_features(group: pd.DataFrame) -> pd.DataFrame:
    result = group.sort_values("Date").copy()
    close = result["AdjClose"].where(result["AdjClose"] > 0, result["Close"])
    high = result["High"]
    low = result["Low"]
    previous_close = close.shift(1)

    for period in (1, 2, 3, 5, 10, 20, 60, 120):
        result[f"ret_{period}"] = close.pct_change(period, fill_method=None)
    for period in (5, 10, 20, 60):
        result[f"vol_{period}"] = result["ret_1"].rolling(period).std()
    result["vol_ratio_5_20"] = result["vol_5"] / result["vol_20"].replace(0, np.nan)
    result["vol_ratio_20_60"] = result["vol_20"] / result["vol_60"].replace(0, np.nan)
    result["downside_vol_20"] = (
        result["ret_1"].clip(upper=0).pow(2).rolling(20).mean().pow(0.5)
    )

    moving_averages: dict[int, pd.Series] = {}
    for period in (5, 10, 20, 60, 120):
        moving_averages[period] = close.rolling(period).mean()
        result[f"close_to_ma_{period}"] = close / moving_averages[period] - 1
    result["ma_20_to_60"] = moving_averages[20] / moving_averages[60] - 1
    result["ma_60_to_120"] = moving_averages[60] / moving_averages[120] - 1

    true_range = pd.concat(
        [
            high - low,
            (high - previous_close).abs(),
            (low - previous_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    result["atr_pct_14"] = true_range.rolling(14).mean() / close
    volume_ma_5 = result["Volume"].rolling(5).mean()
    volume_ma_20 = result["Volume"].rolling(20).mean()
    result["volume_ratio_5_20"] = volume_ma_5 / volume_ma_20.replace(0, np.nan)
    result["volume_change_5"] = result["Volume"].pct_change(5, fill_method=None)
    result["turnover_log_20"] = np.log1p((close * result["Volume"]).rolling(20).mean())
    result["rsi_14"] = _rsi(close) / 100.0

    for period in (20, 60):
        rolling_high = high.rolling(period).max()
        rolling_low = low.rolling(period).min()
        result[f"distance_high_{period}"] = close / rolling_high - 1
        result[f"distance_low_{period}"] = close / rolling_low - 1
    result["rolling_high_20"] = high.rolling(20).max()
    result["rolling_low_20"] = low.rolling(20).min()
    result["max_drawdown_60"] = close / close.rolling(60).max() - 1
    result["range_pct"] = (high - low) / previous_close.replace(0, np.nan)
    result["gap_pct"] = result["Open"] / previous_close.replace(0, np.nan) - 1
    result["feature_close"] = close
    return result


def _add_relative_features(frame: pd.DataFrame) -> pd.DataFrame:
    parts: list[pd.DataFrame] = []
    for _, group in frame.groupby("Symbol", observed=True, sort=False):
        result = group.sort_values("Date").copy()
        market_variance = result["market_ret_1"].rolling(60).var()
        result["beta_60"] = (
            result["ret_1"].rolling(60).cov(result["market_ret_1"])
            / market_variance.replace(0, np.nan)
        )
        result["idiosyncratic_momentum_20"] = (
            result["ret_20"] - result["beta_60"] * result["market_ret_20"]
        )
        parts.append(result)
    return pd.concat(parts, ignore_index=True)


def _cross_sectional_rank(
    frame: pd.DataFrame,
    source_column: str,
) -> pd.Series:
    return frame.groupby("Date", observed=True)[source_column].rank(
        method="average",
        pct=True,
    )


def build_feature_frame(
    prices: pd.DataFrame,
    benchmark: str,
    horizon_days: int,
    include_labels: bool = True,
    target_top_quantile: float = 0.80,
    fundamental_events: pd.DataFrame | None = None,
) -> pd.DataFrame:
    if horizon_days < 1:
        raise ValueError("horizon_days must be at least 1")
    if not 0.5 < target_top_quantile < 1.0:
        raise ValueError("target_top_quantile must be between 0.5 and 1.0")

    symbol_frames: list[pd.DataFrame] = []
    for symbol, group in prices.groupby("Symbol", observed=True, sort=False):
        enriched = _symbol_features(group.drop(columns=["Symbol"]))
        enriched["Symbol"] = str(symbol)
        symbol_frames.append(enriched)
    if not symbol_frames:
        raise ValueError("the price dataset is empty")
    frame = pd.concat(symbol_frames, ignore_index=True)

    benchmark_symbol = benchmark.upper()
    benchmark_rows = frame.loc[
        frame["Symbol"] == benchmark_symbol,
        ["Date", "ret_1", "ret_5", "ret_20", "ret_60", "vol_20"],
    ].rename(
        columns={
            "ret_1": "market_ret_1",
            "ret_5": "market_ret_5",
            "ret_20": "market_ret_20",
            "ret_60": "market_ret_60",
            "vol_20": "market_vol_20",
        }
    )
    frame = frame.merge(benchmark_rows, on="Date", how="left")
    for period in (1, 5, 20, 60):
        frame[f"relative_ret_{period}"] = (
            frame[f"ret_{period}"] - frame[f"market_ret_{period}"]
        )
    frame = _add_relative_features(frame)
    frame = enrich_with_fundamentals(frame, fundamental_events)

    for column in CROSS_SECTIONAL_SOURCES:
        frame[f"cs_rank_{column}"] = _cross_sectional_rank(frame, column)

    if include_labels:
        frame["forward_return"] = frame.groupby("Symbol", observed=True)[
            "feature_close"
        ].transform(lambda values: values.shift(-horizon_days) / values - 1)
        benchmark_forward = frame.loc[
            frame["Symbol"] == benchmark_symbol,
            ["Date", "forward_return"],
        ].rename(columns={"forward_return": "benchmark_forward_return"})
        frame = frame.merge(benchmark_forward, on="Date", how="left")
        frame["target_excess_return"] = (
            frame["forward_return"] - frame["benchmark_forward_return"]
        )
        frame["target_rank"] = frame.groupby("Date", observed=True)[
            "target_excess_return"
        ].rank(method="average", pct=True)
        frame["target_outperform"] = (
            frame["target_rank"] >= target_top_quantile
        ).astype(float)

    numeric_columns = FEATURE_COLUMNS + [
        "feature_close",
        "rolling_high_20",
        "rolling_low_20",
    ]
    frame[numeric_columns] = frame[numeric_columns].replace([np.inf, -np.inf], np.nan)
    return frame


def training_rows(feature_frame: pd.DataFrame, benchmark: str) -> pd.DataFrame:
    required = FEATURE_COLUMNS + [
        "target_rank",
        "target_excess_return",
        "target_outperform",
    ]
    result = feature_frame.loc[
        feature_frame["Symbol"] != benchmark.upper()
    ].dropna(subset=required)
    if result.empty:
        raise ValueError("no complete training rows were produced")
    return result.sort_values(["Date", "Symbol"]).reset_index(drop=True)


def latest_feature_rows(feature_frame: pd.DataFrame, benchmark: str) -> pd.DataFrame:
    complete = feature_frame.dropna(subset=FEATURE_COLUMNS)
    if complete.empty:
        raise ValueError("no complete feature rows were produced")
    latest_date = complete["Date"].max()
    result = complete.loc[
        (complete["Date"] == latest_date)
        & (complete["Symbol"] != benchmark.upper())
    ].copy()
    if result.empty:
        raise ValueError("no symbols are available on the latest common date")
    return result.sort_values("Symbol").reset_index(drop=True)
