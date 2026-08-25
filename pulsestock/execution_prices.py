from __future__ import annotations

import numpy as np
import pandas as pd


_REQUIRED_PRICE_COLUMNS = {"Date", "Symbol", "Open"}


def _market_dates(values: pd.Series) -> pd.Series:
    return pd.to_datetime(values, errors="raise", utc=True).dt.tz_localize(None).dt.normalize()


def resolve_next_session_entries(
    signals: pd.DataFrame,
    prices: pd.DataFrame,
) -> pd.DataFrame:
    """Resolve every signal to the shared next observed session's raw open."""
    if "Symbol" not in signals:
        raise ValueError("signals must contain Symbol")
    date_columns = [column for column in ("signal_date", "Date") if column in signals]
    if not date_columns:
        raise ValueError("signals must contain signal_date or Date")
    missing_price_columns = _REQUIRED_PRICE_COLUMNS.difference(prices.columns)
    if missing_price_columns:
        raise ValueError(
            "prices missing required columns: " + ", ".join(sorted(missing_price_columns))
        )

    resolved = signals.copy(deep=True)
    signal_dates = _market_dates(resolved[date_columns[0]])
    if len(date_columns) == 2:
        alternate_dates = _market_dates(resolved[date_columns[1]])
        if not signal_dates.eq(alternate_dates).all():
            raise ValueError("signal_date and Date disagree")
    if resolved["Symbol"].isna().any():
        raise ValueError("signals contain missing Symbol")
    resolved["Symbol"] = resolved["Symbol"].astype(str).str.strip().str.upper()
    if resolved["Symbol"].eq("").any():
        raise ValueError("signals contain empty Symbol")

    normalized_prices = prices.loc[:, ["Date", "Symbol", "Open"]].copy(deep=True)
    normalized_prices["Date"] = _market_dates(normalized_prices["Date"])
    if normalized_prices["Symbol"].isna().any():
        raise ValueError("prices contain missing Symbol")
    normalized_prices["Symbol"] = (
        normalized_prices["Symbol"].astype(str).str.strip().str.upper()
    )
    if normalized_prices["Symbol"].eq("").any():
        raise ValueError("prices contain empty Symbol")
    if normalized_prices.duplicated(["Date", "Symbol"]).any():
        raise ValueError("prices contain duplicate (Date, Symbol) rows")

    observed_dates = pd.DatetimeIndex(normalized_prices["Date"].unique()).sort_values()
    next_dates: dict[pd.Timestamp, pd.Timestamp | None] = {}
    for signal_date in pd.DatetimeIndex(signal_dates.unique()):
        future_dates = observed_dates[observed_dates > signal_date]
        next_dates[signal_date] = (
            pd.Timestamp(future_dates[0]) if len(future_dates) else None
        )

    resolved["signal_date"] = signal_dates.dt.date.astype(str)
    entry_dates = pd.to_datetime(signal_dates.map(next_dates))
    resolved["entry_date"] = entry_dates.map(
        lambda value: value.date().isoformat() if pd.notna(value) else None
    )
    candidates = resolved.loc[:, ["Symbol"]].copy()
    candidates["_entry_date"] = entry_dates
    candidates = candidates.merge(
        normalized_prices.rename(columns={"Date": "_entry_date"}),
        on=["_entry_date", "Symbol"],
        how="left",
        sort=False,
    )
    executable_open = pd.Series(
        pd.to_numeric(candidates["Open"], errors="coerce").to_numpy(),
        index=resolved.index,
    )
    valid_open = executable_open.notna() & np.isfinite(executable_open) & executable_open.gt(0)
    has_session = entry_dates.notna()

    resolved["entry_price"] = executable_open.where(has_session & valid_open)
    resolved["entry_price_source"] = "next_session_open"
    resolved["entry_convention"] = "next_session_open"
    resolved["rejection_reason"] = None
    resolved.loc[~has_session, "rejection_reason"] = "missing_next_session"
    resolved.loc[has_session & ~valid_open, "rejection_reason"] = (
        "missing_next_session_open"
    )
    return resolved
