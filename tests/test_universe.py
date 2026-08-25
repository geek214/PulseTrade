from pathlib import Path

import pandas as pd

from pulsestock.config import Settings
from pulsestock.stock_catalog_runtime import ActiveStockCatalog
import pulsestock.universe as universe
from pulsestock.universe import parse_ivv_holdings_csv


def _catalog(pool: pd.DataFrame) -> ActiveStockCatalog:
    return ActiveStockCatalog(
        release_id="canonical-2026-08-23",
        observed_at_utc=pd.Timestamp("2026-08-23T12:34:56+00:00"),
        stock_pool=pool,
        artifact_path=Path("catalog.parquet"),
        artifact_sha256="0" * 64,
        manifest_path=Path("manifest.json"),
    )


def _canonical_pool(*symbols: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Symbol": list(symbols),
            "CanBuy": [True] * len(symbols),
            "IssuerId": [f"issuer-{symbol}" for symbol in symbols],
            "CIK": [f"cik-{symbol}" for symbol in symbols],
            "IdentityStatus": ["SEC_VERIFIED"] * len(symbols),
            "NasdaqSector": ["Canonical Technology"] * len(symbols),
            "NasdaqIndustry": ["Canonical Software"] * len(symbols),
            "SecurityType": ["COMMON_STOCK"] * len(symbols),
        }
    )


def test_parse_ivv_holdings_filters_and_maps_symbols():
    preamble = "\n".join(["metadata"] * 8)
    rows = """Ticker,Name,Sector,Asset Class,Market Value,Weight (%),Notional Value,Quantity,Price,Location,Exchange,Currency,FX Rate,Market Currency,Accrual Date
AAA,Alpha,Technology,Equity,100,3.0,100,1,100,United States,NASDAQ,USD,1,USD,-
BRKB,Berkshire,Financials,Equity,90,2.0,90,1,90,United States,NYSE,USD,1,USD,-
EUR,Cash,Cash,Cash,80,1.0,80,1,80,United States,-,USD,1,USD,-
ZZZ,Foreign,Technology,Equity,70,0.5,70,1,70,Canada,TSX,CAD,1,CAD,-
"""
    result = parse_ivv_holdings_csv(preamble + "\n" + rows, limit=2)
    assert result["Symbol"].tolist() == ["AAA", "BRK-B"]
    assert result["UniverseRank"].tolist() == [1, 2]


def test_build_active_model_universe_normalizes_intersects_and_reports_exclusions():
    """Fails if non-canonical IVV members can enter the model universe."""
    ivv = pd.DataFrame(
        {
            "UniverseRank": [2, 1, 3],
            "Symbol": ["aaa", "BBB", "RAW_ONLY"],
            "Name": ["IVV Alpha", "IVV Beta", "Raw only"],
            "Sector": ["Technology", "Health Care", "Energy"],
            "Weight": [2.0, 3.0, 1.0],
        }
    )

    result, diagnostics = universe.build_active_model_universe(
        ivv,
        _catalog(_canonical_pool("AAA", "bbb")),
    )

    assert result["Symbol"].tolist() == ["BBB", "AAA"]
    assert result["UniverseRank"].tolist() == [1, 2]
    assert result.loc[result["Symbol"] == "AAA", "Name"].item() == "IVV Alpha"
    assert result.loc[result["Symbol"] == "BBB", "IssuerId"].item() == "issuer-bbb"
    assert diagnostics == {
        "ivv_count": 3,
        "canonical_count": 2,
        "intersection_count": 2,
        "excluded_ivv_symbols": ["RAW_ONLY"],
        "canonical_release_id": "canonical-2026-08-23",
        "catalog_observed_at_utc": "2026-08-23T12:34:56+00:00",
    }


def test_research_symbols_excludes_raw_only_buyable_pool_members(monkeypatch, tmp_path):
    """Fails if the latest raw pool is allowed to establish research membership."""
    ivv = pd.DataFrame(
        {
            "UniverseRank": [1, 2],
            "Symbol": ["AAA", "RAW_ONLY"],
            "Name": ["Alpha", "Raw only"],
            "Sector": ["Technology", "Energy"],
            "Weight": [2.0, 1.0],
        }
    )
    settings = Settings(
        root=tmp_path,
        values={
            "data": {"comparison_symbols": []},
            "binance_stocks": {
                "enabled": True,
                "restrict_research_download_to_binance": True,
            },
        },
    )
    monkeypatch.setattr(universe, "load_universe", lambda _: ivv)
    monkeypatch.setattr(
        universe,
        "load_active_stock_catalog",
        lambda _: _catalog(_canonical_pool("AAA")),
        raising=False,
    )
    from pulsestock import binance_stocks

    monkeypatch.setattr(
        binance_stocks,
        "load_binance_stock_pool",
        lambda _: pd.DataFrame({"Symbol": ["AAA", "RAW_ONLY"], "CanBuy": [True, True]}),
    )

    assert universe.research_symbols(settings) == ["AAA"]
