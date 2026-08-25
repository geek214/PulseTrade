from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd
import pytest

from pulsestock.portfolio_backtest import (
    PortfolioBacktestResult,
    PortfolioConfig,
    run_portfolio_backtest,
)
from pulsestock.portfolio_metrics import cost_stress_report, portfolio_report


def _result(nav_values=(100.0, 110.0, 99.0, 120.0)):
    dates = pd.date_range("2026-01-02", periods=len(nav_values), freq="B")
    nav = pd.DataFrame(
        {
            "date": dates.strftime("%Y-%m-%d"),
            "cash": nav_values,
            "market_value": 0.0,
            "nav": nav_values,
            "gross_exposure": 0.0,
            "net_exposure": 0.0,
            "daily_return": [0.0] * len(nav_values),
        },
        index=[31, 7, 18, 42][: len(nav_values)],
    )
    return PortfolioBacktestResult(
        trades=pd.DataFrame(), positions=pd.DataFrame(), nav=nav, diagnostics={"total_cost": 0.0}
    )


def _benchmark():
    return pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-01-05", "2026-01-02", "2026-01-06", "2026-01-07"]),
            "Close": [101.0, 100.0, 99.0, 105.0],
        },
        index=[99, 3, 40, 8],
    )


def _metadata():
    return {"universe_method": "fixed_catalog_snapshot", "catalog_release": "2026-01-01"}


def _prices(symbols, dates):
    return pd.DataFrame(
        [
            {"Date": date, "Symbol": symbol, "Open": 100.0, "Close": 110.0, "Volume": 1_000_000.0}
            for date in dates
            for symbol in symbols
        ]
    )


def test_report_calculates_drawdown_and_fixed_universe_disclosure():
    report = portfolio_report(_result(), _benchmark(), _metadata())

    assert report["metric_scope"] == "realized_portfolio_path"
    assert report["maximum_drawdown"] == pytest.approx(-0.10)
    assert report["universe_method"] == "fixed_catalog_snapshot"
    assert report["point_in_time_membership"] is False
    assert report["survivorship_bias_warning"] is True


def test_benchmark_metrics_align_dates_not_input_order_or_index():
    first = portfolio_report(_result(), _benchmark(), _metadata())
    second = portfolio_report(_result(), _benchmark().sample(frac=1.0, random_state=4), _metadata())

    for key in ("benchmark_annualized_excess_return", "benchmark_beta", "tracking_error", "information_ratio"):
        assert second[key] == pytest.approx(first[key])


def test_report_handles_empty_activity_and_does_not_mutate_inputs():
    result = _result()
    nav_before = result.nav.copy(deep=True)
    benchmark = _benchmark()
    benchmark_before = benchmark.copy(deep=True)
    metadata = _metadata()
    report = portfolio_report(result, benchmark, metadata)

    assert report["daily_turnover"] == 0.0
    assert report["annual_turnover"] == 0.0
    assert report["total_transaction_costs"] == 0.0
    assert report["rejection_rate"] == 0.0
    assert report["adv_participation_percentiles"] == {"p50": 0.0, "p95": 0.0, "p99": 0.0}
    pd.testing.assert_frame_equal(result.nav, nav_before)
    pd.testing.assert_frame_equal(benchmark, benchmark_before)
    assert metadata == _metadata()


@pytest.mark.parametrize(
    "bad_result, message",
    [
        (_result((100.0, 0.0, 101.0)), "positive"),
        (_result((100.0, np.nan, 101.0)), "finite"),
    ],
)
def test_report_rejects_invalid_nav_values(bad_result, message):
    with pytest.raises(ValueError, match=message):
        portfolio_report(bad_result, _benchmark(), _metadata())


def test_report_rejects_duplicate_nav_dates_and_malformed_metadata():
    result = _result()
    result.nav.loc[result.nav.index[1], "date"] = result.nav.iloc[0]["date"]
    with pytest.raises(ValueError, match="duplicate"):
        portfolio_report(result, _benchmark(), _metadata())
    with pytest.raises(ValueError, match="universe_method"):
        portfolio_report(_result(), _benchmark(), {})


def test_zero_variance_and_short_history_use_none_not_infinity():
    report = portfolio_report(_result((100.0, 100.0)), _benchmark().iloc[:2], _metadata())

    assert report["annualized_volatility"] is None
    assert report["sharpe_ratio"] is None
    assert report["tracking_error"] is None
    assert report["information_ratio"] is None


def test_cost_stress_runs_each_config_in_supplied_order_without_mutating_inputs():
    dates = pd.bdate_range("2026-02-02", periods=4)
    scores = pd.DataFrame({"Date": [dates[0]], "Symbol": ["AAA"], "model_score": [1.0]})
    prices = _prices(["AAA"], dates)
    universe = pd.DataFrame({"Symbol": ["AAA"], "Sector": ["Technology"]})
    originals = [frame.copy(deep=True) for frame in (scores, prices, universe)]
    base = PortfolioConfig(
        initial_cash=300.0, horizon_days=3, top_k=1, max_sector_weight=1.0, max_adv_participation=1.0
    )
    configs = [replace(base, round_trip_cost_bps=value) for value in (0.0, 40.0, 100.0)]

    report = cost_stress_report(scores, prices, universe, configs)

    assert [row["round_trip_cost_bps"] for row in report["scenarios"]] == [0.0, 40.0, 100.0]
    assert [row["scenario_index"] for row in report["scenarios"]] == [0, 1, 2]
    returns = [row["annualized_return"] for row in report["scenarios"]]
    assert returns[0] >= returns[1] >= returns[2]
    assert report["cost_monotonicity_passed"] is True
    for actual, original in zip((scores, prices, universe), originals):
        pd.testing.assert_frame_equal(actual, original)


def test_report_accepts_real_task5_same_date_multi_name_and_exit_entry_activity():
    dates = pd.bdate_range("2026-03-02", periods=7)
    scores = pd.DataFrame(
        {
            "Date": [dates[0], dates[0], dates[2]],
            "Symbol": ["AAA", "BBB", "CCC"],
            "model_score": [3.0, 2.0, 1.0],
        }
    )
    result = run_portfolio_backtest(
        scores,
        _prices(["AAA", "BBB", "CCC"], dates),
        pd.DataFrame({"Symbol": ["AAA", "BBB", "CCC"], "Sector": ["Tech", "Health", "Finance"]}),
        PortfolioConfig(
            initial_cash=300.0,
            horizon_days=3,
            top_k=2,
            max_sector_weight=1.0,
            max_adv_participation=1.0,
        ),
    )
    benchmark = pd.DataFrame({"Date": dates, "Close": np.linspace(100.0, 106.0, len(dates))})

    report = portfolio_report(result, benchmark, _metadata())

    assert (result.trades["trade_date"].value_counts() > 1).any()
    assert report["daily_turnover"] > 0.0
    assert report["total_transaction_costs"] > 0.0
    assert report["adv_participation_percentiles"]["p50"] > 0.0


def test_benchmark_levels_align_before_returns_when_benchmark_skips_a_portfolio_day():
    result = _result((100.0, 101.0, 102.0, 103.0))
    benchmark = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-01-02", "2026-01-06", "2026-01-07"]),
            "Close": [100.0, 110.0, 110.0],
        }
    )

    report = portfolio_report(result, benchmark, _metadata())

    assert report["benchmark_observations"] == 2
    assert report["benchmark_beta"] == pytest.approx(0.1019607843)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("filled_notional", -25.0),
        ("filled_notional", np.nan),
        ("filled_notional", np.inf),
        ("cost", -3.0),
        ("cost", np.nan),
        ("cost", np.inf),
    ],
)
def test_report_rejects_negative_or_nonfinite_executed_trade_values(field, value):
    base = _result()
    trades = pd.DataFrame(
        {
            "trade_date": ["2026-01-05"],
            "event": ["entry"],
            "filled_notional": [25.0],
            "cost": [1.0],
            "participation": [0.01],
        }
    )
    trades.loc[0, field] = value
    result = PortfolioBacktestResult(
        trades=trades,
        positions=base.positions,
        nav=base.nav,
        diagnostics=base.diagnostics,
    )

    with pytest.raises(ValueError, match=field):
        portfolio_report(result, _benchmark(), _metadata())
