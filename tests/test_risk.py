from __future__ import annotations

import pandas as pd
import pytest

from pulsestock.binance_stocks import StockQuote
from pulsestock.risk import build_trade_plan, greedy_correlation_rerank


def test_trade_plan_respects_risk_budget():
    row = pd.Series(
        {
            "Symbol": "AAPL",
            "feature_close": 200.0,
            "atr_pct_14": 0.02,
            "rolling_low_20": 190.0,
            "predicted_excess_return": 0.03,
            "outperform_probability": 0.64,
            "review_score": 0.81,
        }
    )
    plan = build_trade_plan(
        row=row,
        rank=1,
        account_equity=10_000,
        risk_per_trade_pct=0.005,
        atr_stop_multiplier=1.8,
        minimum_stop_pct=0.015,
        maximum_stop_pct=0.08,
        minimum_reward_risk=2.0,
        maximum_target_pct=0.20,
        quantity_step=0.01,
    )
    assert plan.stop_loss < plan.entry_reference < plan.take_profit
    assert plan.planned_max_loss <= 50.0 + 1e-6
    assert plan.reward_risk >= 2.0 - 1e-3


def test_trade_plan_uses_binance_ask_and_includes_fees():
    row = pd.Series(
        {
            "Symbol": "AAPL",
            "BinanceProduct": "EQ_AAPL",
            "BinanceCanBuy": True,
            "trade_allowed": True,
            "feature_close": 200.0,
            "atr_pct_14": 0.02,
            "rolling_low_20": 190.0,
            "predicted_excess_return": 0.05,
            "outperform_probability": 0.70,
            "review_score": 0.90,
            "MinNotional": 5.0,
            "QuantityStep": 0.01,
        }
    )
    quote = StockQuote(
        symbol="AAPL",
        bid=199.90,
        ask=200.10,
        bid_size=10,
        ask_size=10,
        timestamp=pd.Timestamp.now(tz="UTC"),
    )
    plan = build_trade_plan(
        row=row,
        rank=1,
        account_equity=10_000,
        risk_per_trade_pct=0.005,
        atr_stop_multiplier=1.8,
        minimum_stop_pct=0.015,
        maximum_stop_pct=0.08,
        minimum_reward_risk=2.0,
        maximum_target_pct=0.20,
        quantity_step=0.01,
        quote=quote,
    )
    assert plan.entry_reference == pytest.approx(quote.ask)
    assert plan.entry_source == "BINANCE_ASK"
    assert plan.estimated_entry_fee > 0
    assert plan.estimated_exit_fee > 0
    assert plan.planned_max_loss <= 50.0 + 1e-6
    assert plan.binance_product == "EQ_AAPL"


def test_correlation_rerank_returns_requested_count(synthetic_prices):
    candidates = pd.DataFrame(
        {
            "Symbol": ["AAA", "BBB", "CCC", "DDD", "EEE"],
            "model_score": [0.9, 0.8, 0.7, 0.6, 0.5],
        }
    )
    selected = greedy_correlation_rerank(
        candidates,
        synthetic_prices,
        top_n=3,
        lookback_days=60,
        penalty_weight=0.12,
    )
    assert len(selected) == 3
    assert list(selected["review_rank"]) == [1, 2, 3]
