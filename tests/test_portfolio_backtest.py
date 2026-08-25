from dataclasses import FrozenInstanceError, replace
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

from pulsestock.portfolio_backtest import (
    PortfolioBacktestResult,
    PortfolioConfig,
    run_portfolio_backtest,
)


TRADE_COLUMNS = [
    "trade_date",
    "signal_date",
    "cohort_id",
    "Symbol",
    "Sector",
    "event",
    "intended_notional",
    "filled_notional",
    "quantity",
    "price",
    "cost",
    "participation",
    "holding_sessions",
    "rejection_reason",
]
POSITION_COLUMNS = [
    "date",
    "cohort_id",
    "signal_date",
    "Symbol",
    "Sector",
    "quantity",
    "entry_price",
    "mark_price",
    "market_value",
    "weight",
    "unrealized_pnl",
]
NAV_COLUMNS = [
    "date",
    "cash",
    "market_value",
    "nav",
    "gross_exposure",
    "net_exposure",
    "daily_return",
]
DIAGNOSTIC_KEYS = {
    "initial_cash",
    "final_nav",
    "cohort_count",
    "filled_entry_count",
    "exit_count",
    "rejected_order_count",
    "total_cost",
    "maximum_gross_exposure",
    "price_basis",
    "horizon_days",
    "top_k",
    "round_trip_cost_bps",
    "slippage_bps",
    "universe_symbol_count",
}


def _dates(periods: int, start: str = "2026-01-02") -> pd.DatetimeIndex:
    return pd.bdate_range(start, periods=periods)


def _prices(symbols, dates, *, open_price=100.0, close_price=100.0, volume=1_000_000.0):
    return pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": open_price,
                "Close": close_price,
                "Volume": volume,
            }
            for date in dates
            for symbol in symbols
        ]
    )


def _universe(*symbols, sectors=None):
    assigned = sectors or ["Technology"] * len(symbols)
    return pd.DataFrame({"Symbol": list(symbols), "Sector": assigned})


@pytest.mark.parametrize(
    "changes",
    [
        {"initial_cash": 0.0},
        {"initial_cash": np.inf},
        {"horizon_days": 0},
        {"horizon_days": 1.5},
        {"top_k": 0},
        {"top_k": True},
        {"round_trip_cost_bps": -1.0},
        {"round_trip_cost_bps": np.nan},
        {"slippage_bps": -1.0},
        {"slippage_bps": np.inf},
        {"max_sector_weight": 0.0},
        {"max_sector_weight": 1.01},
        {"max_adv_participation": 0.0},
        {"max_adv_participation": 1.01},
        {"score_column": "  "},
    ],
)
def test_config_rejects_values_that_break_cash_risk_or_ranking_invariants(changes):
    with pytest.raises(ValueError):
        replace(PortfolioConfig(), **changes)


def test_config_is_frozen_and_has_the_binding_defaults():
    config = PortfolioConfig()

    assert config == PortfolioConfig(
        initial_cash=1_000_000.0,
        horizon_days=18,
        top_k=50,
        round_trip_cost_bps=40.0,
        slippage_bps=0.0,
        max_sector_weight=0.40,
        max_adv_participation=0.01,
        score_column="model_score",
    )
    with pytest.raises(FrozenInstanceError):
        config.initial_cash = 1.0


def test_one_session_horizon_is_rejected_before_it_can_leave_an_open_position():
    with pytest.raises(ValueError, match="horizon_days"):
        PortfolioConfig(horizon_days=1)


@pytest.mark.parametrize("slippage_bps", [10_000.0, 20_000.0])
def test_slippage_rejects_zero_or_negative_exit_execution_prices(slippage_bps):
    with pytest.raises(ValueError, match="slippage_bps"):
        PortfolioConfig(slippage_bps=slippage_bps)


def test_project_config_exposes_only_the_requested_portfolio_backtest_settings():
    project_config = yaml.safe_load(
        (Path(__file__).parents[1] / "config.yaml").read_text(encoding="utf-8")
    )

    assert project_config["portfolio_backtest"] == {
        "initial_cash": 1_000_000.0,
        "horizon_days": 18,
        "primary_top_k": 50,
        "diagnostic_top_k": 5,
        "max_sector_weight": 0.40,
        "max_adv_participation": 0.01,
        "cost_scenarios_bps": [20.0, 40.0, 70.0],
        "slippage_bps": 0.0,
        "entry_price": "next_session_open",
    }


def test_inputs_require_contract_columns_unique_keys_and_finite_scores():
    dates = _dates(4)
    scores = pd.DataFrame(
        {"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}
    )
    prices = _prices(["AAA"], dates)
    universe = _universe("AAA")
    config = PortfolioConfig(horizon_days=3, top_k=1)

    invalid_cases = [
        (scores.drop(columns="model_score"), prices, universe, "score"),
        (scores, prices.drop(columns="Volume"), universe, "Volume"),
        (scores, prices, universe.drop(columns="Sector"), "sector"),
        (pd.concat([scores, scores], ignore_index=True), prices, universe, "duplicate"),
        (scores, pd.concat([prices, prices.iloc[[0]]], ignore_index=True), universe, "duplicate"),
        (scores, prices, pd.DataFrame({"Symbol": ["aaa", "AAA"], "Sector": ["A", "B"]}), "duplicate"),
        (scores.assign(model_score=np.nan), prices, universe, "finite"),
        (scores.assign(model_score=np.inf), prices, universe, "finite"),
    ]

    for bad_scores, bad_prices, bad_universe, message in invalid_cases:
        with pytest.raises(ValueError, match=message):
            run_portfolio_backtest(bad_scores, bad_prices, bad_universe, config)


def test_non_universe_scores_are_excluded_and_ties_rank_by_uppercase_symbol():
    dates = _dates(5)
    scores = pd.DataFrame(
        {
            "Symbol": ["zzz", "bbb", "aaa", "ccc"],
            "Date": [dates[0]] * 4,
            "model_score": [99.0, 10.0, 10.0, 9.0],
            "Sector": ["Wrong"] * 4,
        }
    )
    universe = _universe("AAA", "BBB", "CCC", sectors=["A", "B", "C"])
    result = run_portfolio_backtest(
        scores,
        _prices(["AAA", "BBB", "CCC"], dates),
        universe,
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=2,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    entries = result.trades.query("event == 'entry'")
    assert entries["Symbol"].tolist() == ["AAA", "BBB"]
    assert entries["Sector"].tolist() == ["A", "B"]
    assert entries["intended_notional"].tolist() == pytest.approx([15.0, 15.0])
    assert "ZZZ" not in result.trades["Symbol"].tolist()
    assert "CCC" not in result.trades["Symbol"].tolist()


def test_one_eighteenth_budget_keeps_unassigned_top_k_slots_in_cash():
    dates = _dates(20)
    scores = pd.DataFrame(
        {"Symbol": ["AAA", "BBB"], "signal_date": [dates[0]] * 2, "model_score": [2.0, 1.0]}
    )
    result = run_portfolio_backtest(
        scores,
        _prices(["AAA", "BBB"], dates),
        _universe("AAA", "BBB", sectors=["A", "B"]),
        PortfolioConfig(
            initial_cash=1_800.0,
            horizon_days=18,
            top_k=5,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    entries = result.trades.query("event == 'entry'")
    entry_nav = result.nav.loc[result.nav["date"].eq(dates[1].date().isoformat())].iloc[0]
    assert entries["intended_notional"].tolist() == pytest.approx([20.0, 20.0])
    assert entries["filled_notional"].sum() == pytest.approx(40.0)
    assert entry_nav["cash"] == pytest.approx(1_760.0)
    assert entry_nav["market_value"] == pytest.approx(40.0)
    assert entry_nav["nav"] == pytest.approx(1_800.0)


def test_every_nav_row_reconciles_and_the_long_only_path_never_leverages():
    dates = _dates(38)
    symbols = [f"S{i:02d}" for i in range(18)]
    scores = pd.DataFrame(
        {
            "Symbol": symbols,
            "signal_date": dates[:18],
            "model_score": np.arange(18.0, 0.0, -1.0),
        }
    )
    result = run_portfolio_backtest(
        scores,
        _prices(symbols, dates),
        _universe(*symbols, sectors=[f"Sector{i:02d}" for i in range(18)]),
        PortfolioConfig(
            initial_cash=180.0,
            horizon_days=18,
            top_k=1,
            round_trip_cost_bps=40.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    np.testing.assert_allclose(
        result.nav["cash"] + result.nav["market_value"], result.nav["nav"], rtol=0, atol=1e-9
    )
    assert (result.nav["cash"] >= -1e-9).all()
    assert (result.nav["gross_exposure"] >= -1e-12).all()
    assert (result.nav["gross_exposure"] <= 1.0 + 1e-12).all()
    assert (result.nav["net_exposure"] == result.nav["gross_exposure"]).all()
    joined = result.positions.merge(result.nav[["date", "nav"]], on="date")
    np.testing.assert_allclose(joined["weight"], joined["market_value"] / joined["nav"])


def test_exits_fund_same_date_entries_before_the_entry_cash_cap_is_applied():
    dates = _dates(6)
    scores = pd.DataFrame(
        {
            "Symbol": ["AAA", "BBB", "CCC"],
            "signal_date": dates[:3],
            "model_score": [3.0, 2.0, 1.0],
        }
    )
    result = run_portfolio_backtest(
        scores,
        _prices(["AAA", "BBB", "CCC"], dates),
        _universe("AAA", "BBB", "CCC", sectors=["A", "B", "C"]),
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=1,
            round_trip_cost_bps=40.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    same_day = result.trades.loc[result.trades["trade_date"].eq(dates[3].date().isoformat())]
    assert same_day["event"].tolist() == ["exit", "entry"]
    ccc_entry = same_day.loc[same_day["event"].eq("entry")].iloc[0]
    assert ccc_entry["Symbol"] == "CCC"
    assert ccc_entry["filled_notional"] == pytest.approx(30.0)


def test_entry_and_exit_costs_are_both_charged_with_known_arithmetic():
    dates = _dates(20)
    prices = _prices(["AAA"], dates)
    prices.loc[prices["Date"].eq(dates[18]), "Close"] = 110.0
    result = run_portfolio_backtest(
        pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
        prices,
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=1_800.0,
            horizon_days=18,
            top_k=1,
            round_trip_cost_bps=40.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    entry = result.trades.query("event == 'entry'").iloc[0]
    exit_trade = result.trades.query("event == 'exit'").iloc[0]
    assert entry["filled_notional"] == pytest.approx(100.0)
    assert entry["quantity"] == pytest.approx(1.0)
    assert entry["cost"] == pytest.approx(0.20)
    assert exit_trade["filled_notional"] == pytest.approx(110.0)
    assert exit_trade["cost"] == pytest.approx(0.22)
    assert result.diagnostics["total_cost"] == pytest.approx(0.42)
    assert result.diagnostics["final_nav"] == pytest.approx(1_809.58)


def test_adverse_slippage_raises_entry_price_and_lowers_exit_price():
    dates = _dates(20)
    prices = _prices(["AAA"], dates)
    prices.loc[prices["Date"].eq(dates[18]), "Close"] = 110.0
    result = run_portfolio_backtest(
        pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
        prices,
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=1_800.0,
            horizon_days=18,
            top_k=1,
            round_trip_cost_bps=0.0,
            slippage_bps=100.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    entry = result.trades.query("event == 'entry'").iloc[0]
    exit_trade = result.trades.query("event == 'exit'").iloc[0]
    assert entry["price"] == pytest.approx(101.0)
    assert entry["quantity"] == pytest.approx(100.0 / 101.0)
    assert exit_trade["price"] == pytest.approx(108.9)
    assert exit_trade["filled_notional"] == pytest.approx((100.0 / 101.0) * 108.9)


def test_entry_session_counts_as_one_and_exit_is_on_the_eighteenth_observed_session():
    dates = _dates(20)
    result = run_portfolio_backtest(
        pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
        _prices(["AAA"], dates),
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=1_800.0,
            horizon_days=18,
            top_k=1,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    entry = result.trades.query("event == 'entry'").iloc[0]
    exit_trade = result.trades.query("event == 'exit'").iloc[0]
    assert entry["trade_date"] == dates[1].date().isoformat()
    assert exit_trade["trade_date"] == dates[18].date().isoformat()
    assert exit_trade["holding_sessions"] == 18
    position_dates = result.positions["date"].tolist()
    assert position_dates[0] == dates[1].date().isoformat()
    assert position_dates[-1] == dates[17].date().isoformat()
    assert len(position_dates) == 17


def test_same_symbol_is_held_as_independent_overlapping_cohorts():
    dates = _dates(6)
    result = run_portfolio_backtest(
        pd.DataFrame(
            {"Symbol": ["AAA", "AAA"], "signal_date": dates[:2], "model_score": [2.0, 1.0]}
        ),
        _prices(["AAA"], dates),
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=1,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    overlap = result.positions.loc[result.positions["date"].eq(dates[2].date().isoformat())]
    assert overlap["Symbol"].tolist() == ["AAA", "AAA"]
    assert overlap["cohort_id"].tolist() == [
        dates[0].date().isoformat(),
        dates[1].date().isoformat(),
    ]
    assert overlap["quantity"].tolist() == pytest.approx([0.3, 0.3])


def test_sector_cap_skips_the_target_without_redistributing_it():
    dates = _dates(5)
    result = run_portfolio_backtest(
        pd.DataFrame(
            {
                "Symbol": ["AAA", "BBB", "CCC"],
                "signal_date": [dates[0]] * 3,
                "model_score": [3.0, 2.0, 1.0],
            }
        ),
        _prices(["AAA", "BBB", "CCC"], dates),
        _universe("AAA", "BBB", "CCC", sectors=["Tech", "Tech", "Health"]),
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=3,
            round_trip_cost_bps=0.0,
            max_sector_weight=0.50,
            max_adv_participation=1.0,
        ),
    )

    entries = result.trades.query("event == 'entry'")
    rejected = result.trades.query("event == 'rejected'")
    entry_nav = result.nav.loc[result.nav["date"].eq(dates[1].date().isoformat())].iloc[0]
    assert entries["Symbol"].tolist() == ["AAA", "CCC"]
    assert entries["filled_notional"].tolist() == pytest.approx([10.0, 10.0])
    assert rejected[["Symbol", "rejection_reason"]].values.tolist() == [["BBB", "sector_cap"]]
    assert entry_nav["cash"] == pytest.approx(70.0)


def test_adv_caps_filled_notional_and_reports_raw_dollar_participation():
    dates = _dates(20)
    result = run_portfolio_backtest(
        pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
        _prices(["AAA"], dates, open_price=10.0, close_price=10.0, volume=500.0),
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=1_800.0,
            horizon_days=18,
            top_k=1,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=0.01,
        ),
    )

    entry = result.trades.query("event == 'entry'").iloc[0]
    assert entry["intended_notional"] == pytest.approx(100.0)
    assert entry["filled_notional"] == pytest.approx(50.0)
    assert entry["quantity"] == pytest.approx(5.0)
    assert entry["participation"] == pytest.approx(0.01)


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("invalid_open", "missing_next_session_open"),
        ("invalid_volume", "invalid_volume"),
        ("insufficient_future", "insufficient_future_sessions"),
        ("invalid_exit_close", "invalid_exit_close"),
    ],
)
def test_incomplete_or_non_executable_orders_are_rejected_before_opening(case, expected_reason):
    dates = _dates(5)
    prices = _prices(["AAA"], dates)
    if case == "invalid_open":
        prices.loc[prices["Date"].eq(dates[1]), "Open"] = np.nan
    elif case == "invalid_volume":
        prices.loc[prices["Date"].eq(dates[1]), "Volume"] = 0.0
    elif case == "insufficient_future":
        prices = prices.loc[prices["Date"].le(dates[2])].copy()
    else:
        prices.loc[prices["Date"].eq(dates[3]), "Close"] = 0.0

    result = run_portfolio_backtest(
        pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
        prices,
        _universe("AAA"),
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=1,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    assert result.trades["event"].tolist() == ["rejected"]
    assert result.trades.iloc[0]["rejection_reason"] == expected_reason
    assert result.positions.empty
    assert result.nav["cash"].eq(90.0).all()


@pytest.mark.parametrize("missing_close", [np.nan, 0.0, -1.0, np.inf])
def test_invalid_daily_mark_close_fails_closed_instead_of_stale_marking(missing_close):
    dates = _dates(5)
    prices = _prices(["AAA"], dates)
    prices.loc[prices["Date"].eq(dates[2]), "Close"] = missing_close

    with pytest.raises(ValueError, match="mark Close"):
        run_portfolio_backtest(
            pd.DataFrame({"Symbol": ["AAA"], "signal_date": [dates[0]], "model_score": [1.0]}),
            prices,
            _universe("AAA"),
            PortfolioConfig(
                initial_cash=90.0,
                horizon_days=3,
                top_k=1,
                round_trip_cost_bps=0.0,
                max_sector_weight=1.0,
                max_adv_participation=1.0,
            ),
        )


def test_output_schemas_diagnostics_and_input_immutability_are_stable():
    dates = _dates(5)
    scores = pd.DataFrame(
        {"Symbol": ["aaa"], "Date": [dates[0]], "model_score": [1.0], "Sector": ["Wrong"]},
        index=[17],
    )
    prices = _prices(["AAA"], dates)
    universe = pd.DataFrame({"Symbol": ["aaa"], "NasdaqSector": [None]})
    originals = [frame.copy(deep=True) for frame in (scores, prices, universe)]
    result = run_portfolio_backtest(
        scores,
        prices,
        universe,
        PortfolioConfig(
            initial_cash=90.0,
            horizon_days=3,
            top_k=1,
            round_trip_cost_bps=0.0,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )

    assert isinstance(result, PortfolioBacktestResult)
    assert result.trades.columns.tolist() == TRADE_COLUMNS
    assert result.positions.columns.tolist() == POSITION_COLUMNS
    assert result.nav.columns.tolist() == NAV_COLUMNS
    assert set(result.diagnostics) == DIAGNOSTIC_KEYS
    assert result.trades.iloc[0]["Sector"] == "Unknown"
    assert result.diagnostics == {
        "initial_cash": 90.0,
        "final_nav": 90.0,
        "cohort_count": 1,
        "filled_entry_count": 1,
        "exit_count": 1,
        "rejected_order_count": 0,
        "total_cost": 0.0,
        "maximum_gross_exposure": pytest.approx(1.0 / 3.0),
        "price_basis": "raw_ohlc_ex_dividends",
        "horizon_days": 3,
        "top_k": 1,
        "round_trip_cost_bps": 0.0,
        "slippage_bps": 0.0,
        "universe_symbol_count": 1,
    }
    for actual, original in zip((scores, prices, universe), originals):
        pd.testing.assert_frame_equal(actual, original)
