"""Point-in-time SEC fundamental features for the research model.

The raw SEC archive keeps every reported fact.  This module deliberately uses
the *filing date plus one business day* as the earliest usable date, which is
conservative for end-of-day research and prevents filing-date look-ahead.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from pulsestock.config import Settings


FUNDAMENTAL_FEATURE_COLUMNS = [
    "fundamental_available",
    "fundamental_age_days",
    "fundamental_revenue_growth_yoy",
    "fundamental_net_margin",
    "fundamental_operating_cashflow_margin",
    "fundamental_free_cashflow_margin",
    "fundamental_debt_to_equity",
    "fundamental_cash_to_assets",
    "fundamental_return_on_assets",
]

ANNUAL_FLOW_CONCEPTS = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "net_income": ["NetIncomeLoss"],
    "operating_cash_flow": ["NetCashProvidedByUsedInOperatingActivities"],
    "capital_expenditure": ["PaymentsToAcquirePropertyPlantAndEquipment"],
}

BALANCE_CONCEPTS = {
    "assets": ["Assets"],
    "liabilities": ["Liabilities", "LiabilitiesAndStockholdersEquity"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "cash": [
        "CashAndCashEquivalentsAtCarryingValue",
        "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents",
    ],
}


def _empty_events() -> pd.DataFrame:
    return pd.DataFrame(columns=["Symbol", "available_date", "fundamental_update_date"] + FUNDAMENTAL_FEATURE_COLUMNS)


def _fact_records(
    facts: pd.DataFrame,
    *,
    candidates: Iterable[str],
    field: str,
    annual_flow: bool,
) -> pd.DataFrame:
    required = {"concept", "value", "filed", "period_end", "form"}
    if not required.issubset(facts.columns):
        return pd.DataFrame()
    priority = {concept: rank for rank, concept in enumerate(candidates)}
    result = facts.loc[facts["concept"].isin(priority)].copy()
    if result.empty:
        return result
    result["filed"] = pd.to_datetime(result["filed"], errors="coerce")
    result["period_end"] = pd.to_datetime(result["period_end"], errors="coerce")
    result["period_start"] = pd.to_datetime(result.get("period_start"), errors="coerce")
    result["value"] = pd.to_numeric(result["value"], errors="coerce")
    result = result.dropna(subset=["filed", "period_end", "value"])
    result = result.loc[result["unit"].eq("USD")] if "unit" in result else result
    if annual_flow:
        duration = (result["period_end"] - result["period_start"]).dt.days
        result = result.loc[
            result["form"].eq("10-K")
            & duration.between(250, 430, inclusive="both")
        ]
    else:
        result = result.loc[result["form"].isin(["10-K", "10-Q"])]
    if result.empty:
        return result
    result["_priority"] = result["concept"].map(priority)
    result = result.sort_values(
        ["filed", "period_end", "_priority"],
        ascending=[True, False, True],
    ).drop_duplicates(["filed", "period_end"], keep="first")
    result["available_date"] = result["filed"] + pd.offsets.BDay(1)
    return result[["available_date", "period_end", "value"]].assign(field=field)


def build_fundamental_events(facts: pd.DataFrame, symbol: str) -> pd.DataFrame:
    """Build company events that are available only after SEC disclosure."""
    if facts.empty:
        return _empty_events()
    records: list[pd.DataFrame] = []
    revenue_records = pd.DataFrame()
    for field, candidates in ANNUAL_FLOW_CONCEPTS.items():
        current = _fact_records(
            facts, candidates=candidates, field=field, annual_flow=True
        )
        if not current.empty:
            records.append(current)
            if field == "revenue":
                revenue_records = current.copy()
    for field, candidates in BALANCE_CONCEPTS.items():
        current = _fact_records(
            facts, candidates=candidates, field=field, annual_flow=False
        )
        if not current.empty:
            records.append(current)
    if not records:
        return _empty_events()

    raw = pd.concat(records, ignore_index=True)
    values = (
        raw.sort_values(["available_date", "period_end"])
        .pivot_table(
            index="available_date",
            columns="field",
            values="value",
            aggfunc="last",
        )
        .sort_index()
        .ffill()
    )
    if not revenue_records.empty:
        annual_revenue = (
            revenue_records.sort_values("available_date")
            .drop_duplicates("available_date", keep="last")
            .set_index("available_date")["value"]
        )
        values["revenue_growth_yoy"] = annual_revenue.pct_change().reindex(values.index).ffill()

    revenue = values.get("revenue", pd.Series(np.nan, index=values.index))
    net_income = values.get("net_income", pd.Series(np.nan, index=values.index))
    operating_cash_flow = values.get("operating_cash_flow", pd.Series(np.nan, index=values.index))
    capital_expenditure = values.get("capital_expenditure", pd.Series(np.nan, index=values.index))
    assets = values.get("assets", pd.Series(np.nan, index=values.index))
    liabilities = values.get("liabilities", pd.Series(np.nan, index=values.index))
    equity = values.get("equity", pd.Series(np.nan, index=values.index))
    cash = values.get("cash", pd.Series(np.nan, index=values.index))

    result = pd.DataFrame(index=values.index)
    result["fundamental_available"] = 1.0
    result["fundamental_revenue_growth_yoy"] = values.get("revenue_growth_yoy")
    result["fundamental_net_margin"] = net_income / revenue.replace(0, np.nan)
    result["fundamental_operating_cashflow_margin"] = operating_cash_flow / revenue.replace(0, np.nan)
    result["fundamental_free_cashflow_margin"] = (
        operating_cash_flow - capital_expenditure.abs()
    ) / revenue.replace(0, np.nan)
    result["fundamental_debt_to_equity"] = (
        liabilities - cash
    ) / equity.replace(0, np.nan)
    result["fundamental_cash_to_assets"] = cash / assets.replace(0, np.nan)
    result["fundamental_return_on_assets"] = net_income / assets.replace(0, np.nan)
    result = result.reset_index().rename(columns={"index": "available_date"})
    result.insert(0, "Symbol", symbol)
    result["fundamental_update_date"] = result["available_date"]
    return result


def _source_files(root: Path) -> list[Path]:
    return sorted(root.glob("companies/*/sec/fundamentals.parquet"))


def load_or_build_fundamental_events(settings: Settings) -> pd.DataFrame:
    config = settings.section("research_features")
    archive_root = settings.path(str(settings.section("research_archive").get("root", "data/research")))
    cache_path = settings.path(str(config.get("cache_path", "data/research/derived/fundamental_events.parquet")))
    files = _source_files(archive_root)
    if not files:
        return _empty_events()
    newest_source = max(path.stat().st_mtime for path in files)
    if cache_path.exists() and cache_path.stat().st_mtime >= newest_source:
        return pd.read_parquet(cache_path)

    events: list[pd.DataFrame] = []
    for source in files:
        # .../companies/{SYMBOL}/sec/fundamentals.parquet
        symbol = source.parents[1].name.upper()
        current = build_fundamental_events(pd.read_parquet(source), symbol)
        if not current.empty:
            events.append(current)
    result = pd.concat(events, ignore_index=True) if events else _empty_events()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    result.to_parquet(cache_path, index=False)
    return result


def enrich_with_fundamentals(
    frame: pd.DataFrame,
    events: pd.DataFrame | None,
) -> pd.DataFrame:
    """As-of join events to price dates, with explicit conservative defaults."""
    result = frame.copy()
    for column in FUNDAMENTAL_FEATURE_COLUMNS:
        result[column] = np.nan
    if events is None or events.empty:
        result["fundamental_available"] = 0.0
        result["fundamental_age_days"] = 999.0
        for column in FUNDAMENTAL_FEATURE_COLUMNS[2:]:
            result[column] = 0.0
        return result

    usable = events.copy()
    usable["available_date"] = pd.to_datetime(usable["available_date"])
    parts: list[pd.DataFrame] = []
    event_columns = ["available_date", "fundamental_update_date"] + [
        column for column in FUNDAMENTAL_FEATURE_COLUMNS if column != "fundamental_age_days"
    ]
    for symbol, left in result.groupby("Symbol", observed=True, sort=False):
        left = left.sort_values("Date").drop(columns=FUNDAMENTAL_FEATURE_COLUMNS, errors="ignore")
        right = usable.loc[usable["Symbol"].eq(symbol), event_columns].sort_values("available_date")
        if right.empty:
            left["fundamental_update_date"] = pd.NaT
            for column in FUNDAMENTAL_FEATURE_COLUMNS:
                left[column] = np.nan
            parts.append(left)
            continue
        merged = pd.merge_asof(
            left,
            right,
            left_on="Date",
            right_on="available_date",
            direction="backward",
        ).drop(columns=["available_date"], errors="ignore")
        parts.append(merged)
    result = pd.concat(parts, ignore_index=True)
    update = pd.to_datetime(result["fundamental_update_date"], errors="coerce")
    result["fundamental_age_days"] = (pd.to_datetime(result["Date"]) - update).dt.days
    result["fundamental_available"] = result["fundamental_available"].fillna(0.0)
    result["fundamental_age_days"] = result["fundamental_age_days"].clip(0, 999).fillna(999.0)
    limits = {
        "fundamental_revenue_growth_yoy": (-2.0, 2.0),
        "fundamental_net_margin": (-1.0, 1.0),
        "fundamental_operating_cashflow_margin": (-1.0, 2.0),
        "fundamental_free_cashflow_margin": (-1.0, 2.0),
        "fundamental_debt_to_equity": (-20.0, 20.0),
        "fundamental_cash_to_assets": (0.0, 5.0),
        "fundamental_return_on_assets": (-2.0, 2.0),
    }
    for column, (lower, upper) in limits.items():
        result[column] = pd.to_numeric(result[column], errors="coerce").clip(lower, upper).fillna(0.0)
    return result.drop(columns=["fundamental_update_date"], errors="ignore")
