"""Dynamic, locally persisted research universe definitions."""

from __future__ import annotations

from io import StringIO
from typing import Any

import pandas as pd
import requests

from pulsestock.config import Settings
from pulsestock.stock_catalog_runtime import (
    ActiveStockCatalog,
    load_active_stock_catalog,
)


YAHOO_SYMBOL_ALIASES = {
    "BRKB": "BRK-B",
    "BFB": "BF-B",
}


def parse_ivv_holdings_csv(content: str, limit: int) -> pd.DataFrame:
    if limit < 1:
        raise ValueError("universe limit must be positive")
    holdings = pd.read_csv(StringIO(content), skiprows=8)
    required = {"Ticker", "Name", "Sector", "Asset Class", "Location", "Weight (%)"}
    missing = sorted(required - set(holdings.columns))
    if missing:
        raise ValueError(f"iShares holdings file is missing columns: {missing}")
    equities = holdings.loc[
        holdings["Asset Class"].eq("Equity")
        & holdings["Location"].eq("United States")
    ].copy()
    equities["Symbol"] = (
        equities["Ticker"]
        .astype(str)
        .str.strip()
        .str.upper()
        .replace(YAHOO_SYMBOL_ALIASES)
    )
    equities["Weight"] = pd.to_numeric(equities["Weight (%)"], errors="coerce")
    equities = (
        equities.dropna(subset=["Symbol", "Weight"])
        .drop_duplicates("Symbol", keep="first")
        .sort_values("Weight", ascending=False)
        .head(limit)
        .reset_index(drop=True)
    )
    if len(equities) < limit:
        raise RuntimeError(f"iShares returned only {len(equities)} eligible equities; {limit} required")
    equities.insert(0, "UniverseRank", range(1, len(equities) + 1))
    return equities[["UniverseRank", "Symbol", "Name", "Sector", "Weight"]]


def refresh_universe(settings: Settings) -> pd.DataFrame:
    config = settings.section("data")
    source_url = str(config["universe_url"])
    response = requests.get(
        source_url,
        headers={"User-Agent": "Mozilla/5.0 PulseStock/0.1"},
        timeout=(5, 30),
    )
    response.raise_for_status()
    universe = parse_ivv_holdings_csv(response.text, int(config["universe_size"]))
    destination = settings.path(str(config["universe_path"]))
    destination.parent.mkdir(parents=True, exist_ok=True)
    universe.to_csv(destination, index=False, encoding="utf-8-sig")
    return universe


def load_universe(settings: Settings) -> pd.DataFrame:
    config = settings.section("data")
    source = settings.path(str(config["universe_path"]))
    if source.exists():
        universe = pd.read_csv(source)
        if {"Symbol", "UniverseRank"}.issubset(universe.columns):
            return universe.sort_values("UniverseRank").reset_index(drop=True)
    fallback = list(dict.fromkeys(str(item).upper() for item in config.get("symbols", [])))
    excluded = {str(item).upper() for item in config.get("exclude_from_ranking", [])}
    fallback = [symbol for symbol in fallback if symbol not in excluded]
    return pd.DataFrame({"UniverseRank": range(1, len(fallback) + 1), "Symbol": fallback})


def build_active_model_universe(
    ivv: pd.DataFrame,
    catalog: ActiveStockCatalog,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Intersect the current IVV model universe with canonical membership."""
    ivv_frame = ivv.copy()
    ivv_frame["Symbol"] = ivv_frame["Symbol"].astype(str).str.strip().str.upper()
    canonical = catalog.stock_pool.copy()
    canonical["Symbol"] = (
        canonical["Symbol"].astype(str).str.strip().str.upper()
    )

    ivv_columns = [
        column
        for column in ("UniverseRank", "Symbol", "Name", "Sector", "Weight")
        if column in ivv_frame.columns
    ]
    canonical_columns = [
        column
        for column in (
            "Symbol",
            "IssuerId",
            "CIK",
            "IdentityStatus",
            "NasdaqSector",
            "NasdaqIndustry",
            "SecurityType",
            "CanBuy",
        )
        if column in canonical.columns
    ]
    active = ivv_frame[ivv_columns].merge(
        canonical[canonical_columns],
        on="Symbol",
        how="inner",
        validate="many_to_one",
    )
    if "UniverseRank" in active.columns:
        active = active.sort_values("UniverseRank", kind="stable")
    active = active.reset_index(drop=True)
    active_symbols = set(active["Symbol"])
    diagnostics: dict[str, Any] = {
        "ivv_count": len(ivv_frame),
        "canonical_count": len(canonical),
        "intersection_count": len(active),
        "excluded_ivv_symbols": sorted(
            set(ivv_frame["Symbol"]).difference(active_symbols)
        ),
        "canonical_release_id": catalog.release_id,
        "catalog_observed_at_utc": catalog.observed_at_utc.isoformat(),
    }
    return active, diagnostics


def research_symbols(settings: Settings) -> list[str]:
    universe, _ = build_active_model_universe(
        load_universe(settings),
        load_active_stock_catalog(settings),
    )
    return universe["Symbol"].tolist()


def download_symbols(settings: Settings) -> list[str]:
    config = settings.section("data")
    symbols = research_symbols(settings) + [
        str(item).upper() for item in config.get("comparison_symbols", [])
    ]
    return list(dict.fromkeys(symbols))
