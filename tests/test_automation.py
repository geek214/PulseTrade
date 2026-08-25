from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from pulsestock.automation import (
    AutomatedExecutionEngine,
    build_execution_intent,
    synthetic_exit_order,
)
from pulsestock.binance_stocks import StockQuote
from pulsestock.config import Settings


def paper_settings(tmp_path: Path) -> Settings:
    return Settings(
        root=tmp_path,
        values={
            "project": {"execution_enabled": False},
            "binance_stocks": {},
            "execution": {
                "mode": "paper",
                "live_enabled": False,
                "ledger_path": "outputs/ledger.jsonl",
                "max_positions": 3,
                "max_order_usdc": 500,
                "max_daily_loss_pct": 0.01,
            },
        },
    )


def valid_plan():
    return {
        "symbol": "AAPL",
        "suggested_quantity": 1.0,
        "ask_reference": 200.0,
        "quote_timestamp": "2026-07-30T14:00:00+00:00",
        "trade_allowed": True,
        "flags": "",
    }


def test_paper_engine_records_without_external_order(tmp_path):
    engine = AutomatedExecutionEngine(paper_settings(tmp_path))
    row = engine.submit(
        valid_plan(),
        18,
        account_equity=10_000,
    )
    assert row["mode"] == "paper"
    assert row["response"]["status"] == "SIMULATED"
    assert (tmp_path / "outputs/ledger.jsonl").exists()


def test_intent_rejects_blocking_flags(tmp_path):
    plan = valid_plan()
    plan["flags"] = "SPREAD_TOO_WIDE"
    with pytest.raises(ValueError, match="blocked"):
        build_execution_intent(
            plan,
            1,
            paper_settings(tmp_path).section("execution"),
        )


def test_synthetic_stop_uses_supported_order_for_session():
    plan = {
        "suggested_quantity": 1.0,
        "stop_loss": 190.0,
        "take_profit": 220.0,
    }
    quote = StockQuote(
        symbol="AAPL",
        bid=189.5,
        ask=189.7,
        bid_size=10,
        ask_size=10,
        timestamp=pd.Timestamp.now(tz="UTC"),
    )
    rth = synthetic_exit_order(plan, quote, "RTH")
    extended = synthetic_exit_order(plan, quote, "EXTENDED")
    assert rth["orderType"] == "MARKET"
    assert "tradingSession" not in rth
    assert extended["orderType"] == "LIMIT"
    assert extended["tradingSession"] == "EXTENDED"
