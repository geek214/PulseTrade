"""Realized portfolio-path metrics and deterministic transaction-cost stress tests."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import numpy as np
import pandas as pd

from pulsestock.portfolio_backtest import (
    PortfolioBacktestResult,
    PortfolioConfig,
    run_portfolio_backtest,
)


_ANNUALIZATION_SESSIONS = 252


def _none_if_not_finite(value: float) -> float | None:
    return float(value) if np.isfinite(value) else None


def _date_series(
    frame: pd.DataFrame, column: str, label: str, *, require_unique: bool = True
) -> pd.Series:
    try:
        dates = pd.to_datetime(frame[column], errors="raise", utc=True).dt.tz_localize(None).dt.normalize()
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} contain invalid dates") from exc
    if dates.isna().any():
        raise ValueError(f"{label} contain missing dates")
    if require_unique and dates.duplicated().any():
        raise ValueError(f"{label} contain duplicate dates")
    return dates


def _finite_positive(values: pd.Series, label: str) -> pd.Series:
    numeric = pd.to_numeric(values, errors="coerce")
    array = numeric.to_numpy(dtype=float)
    if not np.isfinite(array).all():
        raise ValueError(f"{label} must be finite")
    if (array <= 0).any():
        raise ValueError(f"{label} must be positive")
    return numeric.astype(float)


def _validated_nav(result: PortfolioBacktestResult) -> pd.DataFrame:
    if not isinstance(result, PortfolioBacktestResult):
        raise ValueError("result must be a PortfolioBacktestResult")
    if not isinstance(result.nav, pd.DataFrame) or {"date", "nav"}.difference(result.nav.columns):
        raise ValueError("result.nav must contain date and nav columns")
    if result.nav.empty:
        raise ValueError("result.nav must contain at least one row")
    nav = result.nav.loc[:, ["date", "nav"]].copy(deep=True)
    nav["date"] = _date_series(nav, "date", "NAV dates")
    nav["nav"] = _finite_positive(nav["nav"], "NAV values")
    return nav.sort_values("date", kind="mergesort").reset_index(drop=True)


def _path_metrics(nav: pd.DataFrame) -> tuple[dict[str, Any], pd.Series]:
    values = nav["nav"].to_numpy(dtype=float)
    daily_returns = pd.Series(
        values[1:] / values[:-1] - 1.0,
        index=pd.DatetimeIndex(nav["date"].iloc[1:]),
        dtype=float,
        name="portfolio_return",
    )
    observations = len(daily_returns)
    annualized_return = (
        float((values[-1] / values[0]) ** (_ANNUALIZATION_SESSIONS / observations) - 1.0)
        if observations
        else None
    )
    annualized_volatility = (
        float(daily_returns.std(ddof=1) * np.sqrt(_ANNUALIZATION_SESSIONS))
        if observations >= 2 and daily_returns.std(ddof=1) > 0
        else None
    )
    sharpe_ratio = (
        annualized_return / annualized_volatility
        if annualized_return is not None and annualized_volatility not in (None, 0.0)
        else None
    )
    drawdown = values / np.maximum.accumulate(values) - 1.0
    maximum_drawdown = float(drawdown.min())
    calmar_ratio = (
        annualized_return / abs(maximum_drawdown)
        if annualized_return is not None and maximum_drawdown < 0
        else None
    )
    return (
        {
            "annualization_sessions": _ANNUALIZATION_SESSIONS,
            "return_observations": observations,
            "annualized_return": _none_if_not_finite(annualized_return) if annualized_return is not None else None,
            "annualized_volatility": _none_if_not_finite(annualized_volatility) if annualized_volatility is not None else None,
            "sharpe_ratio": _none_if_not_finite(sharpe_ratio) if sharpe_ratio is not None else None,
            "maximum_drawdown": maximum_drawdown,
            "calmar_ratio": _none_if_not_finite(calmar_ratio) if calmar_ratio is not None else None,
        },
        daily_returns,
    )


def _benchmark_metrics(nav: pd.DataFrame, benchmark: pd.DataFrame) -> dict[str, Any]:
    if not isinstance(benchmark, pd.DataFrame) or {"Date", "Close"}.difference(benchmark.columns):
        raise ValueError("benchmark must be a DataFrame containing Date and Close columns")
    benchmark_copy = benchmark.loc[:, ["Date", "Close"]].copy(deep=True)
    benchmark_copy["Date"] = _date_series(benchmark_copy, "Date", "benchmark dates")
    benchmark_copy["Close"] = _finite_positive(benchmark_copy["Close"], "benchmark Close values")
    portfolio_levels = nav.set_index("date")["nav"].rename("portfolio_level")
    benchmark_levels = benchmark_copy.set_index("Date")["Close"].rename("benchmark_level")
    aligned_levels = pd.concat([portfolio_levels, benchmark_levels], axis=1, join="inner").dropna()
    aligned_returns = aligned_levels.pct_change().dropna()
    if aligned_returns.empty:
        return {
            "benchmark_observations": 0,
            "benchmark_annualized_excess_return": None,
            "benchmark_beta": None,
            "tracking_error": None,
            "information_ratio": None,
            "benchmark_alignment_warning": "no_aligned_daily_returns",
        }
    portfolio = aligned_returns["portfolio_level"]
    benchmark_values = aligned_returns["benchmark_level"]
    active = portfolio - benchmark_values
    count = len(active)
    excess = float(
        ((1.0 + portfolio).prod() / (1.0 + benchmark_values).prod())
        ** (_ANNUALIZATION_SESSIONS / count)
        - 1.0
    )
    benchmark_variance = float(benchmark_values.var(ddof=1)) if count >= 2 else 0.0
    beta = (
        float(portfolio.cov(benchmark_values) / benchmark_variance)
        if benchmark_variance > 0
        else None
    )
    active_std = float(active.std(ddof=1)) if count >= 2 else 0.0
    tracking_error = float(active_std * np.sqrt(_ANNUALIZATION_SESSIONS)) if active_std > 0 else None
    information_ratio = (
        float(active.mean() / active_std * np.sqrt(_ANNUALIZATION_SESSIONS))
        if active_std > 0
        else None
    )
    return {
        "benchmark_observations": count,
        "benchmark_annualized_excess_return": _none_if_not_finite(excess),
        "benchmark_beta": _none_if_not_finite(beta) if beta is not None else None,
        "tracking_error": _none_if_not_finite(tracking_error) if tracking_error is not None else None,
        "information_ratio": _none_if_not_finite(information_ratio) if information_ratio is not None else None,
        "benchmark_alignment_warning": None,
    }


def _activity_metrics(result: PortfolioBacktestResult, nav: pd.DataFrame) -> dict[str, Any]:
    trades = result.trades.copy(deep=True) if isinstance(result.trades, pd.DataFrame) else pd.DataFrame()
    positions = result.positions.copy(deep=True) if isinstance(result.positions, pd.DataFrame) else pd.DataFrame()
    nav_by_date = nav.set_index("date")["nav"]
    daily_notional = pd.Series(0.0, index=nav_by_date.index)
    total_cost = 0.0
    rejection_rate = 0.0
    participation = np.asarray([], dtype=float)
    if not trades.empty:
        required = {"trade_date", "event", "filled_notional", "cost", "participation"}
        missing = required.difference(trades.columns)
        if missing:
            raise ValueError("result.trades missing required columns: " + ", ".join(sorted(missing)))
        trade_dates = _date_series(
            trades.rename(columns={"trade_date": "date"}),
            "date",
            "trade dates",
            require_unique=False,
        )
        filled = pd.to_numeric(trades["filled_notional"], errors="coerce")
        costs = pd.to_numeric(trades["cost"], errors="coerce")
        if not np.isfinite(filled.to_numpy(dtype=float)).all():
            raise ValueError("trade filled_notional must be finite")
        if (filled < 0).any():
            raise ValueError("trade filled_notional must be nonnegative")
        if not np.isfinite(costs.to_numpy(dtype=float)).all():
            raise ValueError("trade cost must be finite")
        if (costs < 0).any():
            raise ValueError("trade cost must be nonnegative")
        executed = trades["event"].isin(["entry", "exit"])
        for date, amount in pd.DataFrame({"date": trade_dates[executed], "amount": filled[executed]}).groupby("date")["amount"].sum().items():
            if date in daily_notional.index:
                daily_notional.loc[date] += float(amount)
        total_cost = float(costs.sum())
        entries = int(trades["event"].eq("entry").sum())
        rejected = int(trades["event"].eq("rejected").sum())
        rejection_rate = rejected / (entries + rejected) if entries + rejected else 0.0
        entry_participation = pd.to_numeric(trades.loc[trades["event"].eq("entry"), "participation"], errors="coerce")
        if not entry_participation.empty:
            if not np.isfinite(entry_participation.to_numpy(dtype=float)).all() or (entry_participation < 0).any():
                raise ValueError("entry participation must be finite and nonnegative")
            participation = entry_participation.to_numpy(dtype=float)
    daily_turnover = float((daily_notional / nav_by_date).mean())
    if positions.empty:
        sector_concentration = 0.0
        name_concentration = 0.0
    else:
        required = {"date", "Sector", "Symbol", "weight"}
        missing = required.difference(positions.columns)
        if missing:
            raise ValueError("result.positions missing required columns: " + ", ".join(sorted(missing)))
        weights = pd.to_numeric(positions["weight"], errors="coerce")
        if not np.isfinite(weights.to_numpy(dtype=float)).all():
            raise ValueError("position weights must be finite")
        copy = positions.loc[:, ["date", "Sector", "Symbol"]].copy(deep=True)
        try:
            copy["date"] = pd.to_datetime(copy["date"], errors="raise", utc=True).dt.tz_localize(None).dt.normalize()
        except (TypeError, ValueError) as exc:
            raise ValueError("position dates contain invalid dates") from exc
        if copy["date"].isna().any():
            raise ValueError("position dates contain missing dates")
        copy["weight"] = weights
        sector_concentration = float(copy.groupby(["date", "Sector"], dropna=False)["weight"].sum().groupby(level=0).max().max())
        name_concentration = float(copy.groupby(["date", "Symbol"], dropna=False)["weight"].sum().groupby(level=0).max().max())
    percentiles = {key: float(np.percentile(participation, pct)) if participation.size else 0.0 for key, pct in (("p50", 50), ("p95", 95), ("p99", 99))}
    return {
        "daily_turnover": daily_turnover,
        "annual_turnover": daily_turnover * _ANNUALIZATION_SESSIONS,
        "total_transaction_costs": total_cost,
        "gross_exposure": float(result.nav["gross_exposure"].mean()) if "gross_exposure" in result.nav else 0.0,
        "net_exposure": float(result.nav["net_exposure"].mean()) if "net_exposure" in result.nav else 0.0,
        "maximum_gross_exposure": float(result.nav["gross_exposure"].max()) if "gross_exposure" in result.nav else 0.0,
        "maximum_net_exposure": float(result.nav["net_exposure"].max()) if "net_exposure" in result.nav else 0.0,
        "sector_concentration": sector_concentration,
        "name_concentration": name_concentration,
        "adv_participation_percentiles": percentiles,
        "rejection_rate": rejection_rate,
    }


def portfolio_report(
    result: PortfolioBacktestResult,
    benchmark: pd.DataFrame,
    universe_metadata: dict[str, Any],
) -> dict[str, Any]:
    """Calculate realized-path metrics using a 252-session annualization convention."""
    if not isinstance(universe_metadata, dict):
        raise ValueError("universe_metadata must be a dictionary")
    universe_method = universe_metadata.get("universe_method")
    if not isinstance(universe_method, str) or not universe_method.strip():
        raise ValueError("universe_metadata must contain a nonempty universe_method")
    nav = _validated_nav(result)
    path, _ = _path_metrics(nav)
    report: dict[str, Any] = {
        "metric_scope": "realized_portfolio_path",
        "universe_method": universe_method,
        "point_in_time_membership": False,
        "survivorship_bias_warning": True,
        "universe_diagnostics": deepcopy(universe_metadata),
        "backtest_diagnostics": deepcopy(result.diagnostics),
    }
    report.update(path)
    report.update(_benchmark_metrics(nav, benchmark))
    report.update(_activity_metrics(result, nav))
    return report


def _cost_vector(config: PortfolioConfig) -> tuple[float, float]:
    return float(config.round_trip_cost_bps), float(config.slippage_bps)


def cost_stress_report(
    scores: pd.DataFrame,
    prices: pd.DataFrame,
    universe: pd.DataFrame,
    configs: list[PortfolioConfig] | tuple[PortfolioConfig, ...],
) -> dict[str, Any]:
    """Run independent simulator scenarios in caller-supplied order without return sorting."""
    if not isinstance(configs, (list, tuple)) or not configs:
        raise ValueError("configs must be a nonempty list or tuple of PortfolioConfig values")
    scenarios: list[dict[str, Any]] = []
    for index, config in enumerate(configs):
        if not isinstance(config, PortfolioConfig):
            raise ValueError("configs must contain only PortfolioConfig values")
        result = run_portfolio_backtest(scores, prices, universe, config)
        nav = _validated_nav(result)
        path, _ = _path_metrics(nav)
        round_trip_cost_bps, slippage_bps = _cost_vector(config)
        scenarios.append(
            {
                "scenario_index": index,
                "label": f"scenario_{index}",
                "round_trip_cost_bps": round_trip_cost_bps,
                "slippage_bps": slippage_bps,
                "cost_assumptions": {
                    "round_trip_cost_bps": round_trip_cost_bps,
                    "slippage_bps": slippage_bps,
                },
                "annualized_return": path["annualized_return"],
                "total_transaction_costs": float(result.diagnostics.get("total_cost", 0.0)),
                "final_nav": float(result.diagnostics.get("final_nav", nav.iloc[-1]["nav"])),
            }
        )
    violations: list[dict[str, int]] = []
    for lower_index, lower_config in enumerate(configs):
        lower_cost = _cost_vector(lower_config)
        for higher_index, higher_config in enumerate(configs):
            higher_cost = _cost_vector(higher_config)
            dominates = all(high >= low for high, low in zip(higher_cost, lower_cost)) and higher_cost != lower_cost
            lower_return = scenarios[lower_index]["annualized_return"]
            higher_return = scenarios[higher_index]["annualized_return"]
            if dominates and lower_return is not None and higher_return is not None and higher_return > lower_return + 1e-12:
                violations.append({"lower_cost_scenario_index": lower_index, "higher_cost_scenario_index": higher_index})
    return {
        "metric_scope": "realized_portfolio_path_cost_stress",
        "scenarios": scenarios,
        "cost_monotonicity_passed": not violations,
        "cost_monotonicity_warning": None if not violations else "higher_cost_improved_realized_return",
        "cost_monotonicity_violations": violations,
    }
