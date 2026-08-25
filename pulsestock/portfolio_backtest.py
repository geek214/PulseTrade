from __future__ import annotations

from dataclasses import dataclass
from numbers import Integral
from typing import Any

import numpy as np
import pandas as pd

from pulsestock.execution_prices import resolve_next_session_entries


_TRADE_COLUMNS = [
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
_POSITION_COLUMNS = [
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
_NAV_COLUMNS = [
    "date",
    "cash",
    "market_value",
    "nav",
    "gross_exposure",
    "net_exposure",
    "daily_return",
]
_REQUIRED_PRICE_COLUMNS = {"Date", "Symbol", "Open", "Close", "Volume"}
_TOLERANCE = 1e-10


def _finite_number(value: object) -> bool:
    try:
        return bool(np.isfinite(float(value)))
    except (TypeError, ValueError):
        return False


@dataclass(frozen=True)
class PortfolioConfig:
    initial_cash: float = 1_000_000.0
    horizon_days: int = 18
    top_k: int = 50
    round_trip_cost_bps: float = 40.0
    slippage_bps: float = 0.0
    max_sector_weight: float = 0.40
    max_adv_participation: float = 0.01
    score_column: str = "model_score"

    def __post_init__(self) -> None:
        if not _finite_number(self.initial_cash) or float(self.initial_cash) <= 0:
            raise ValueError("initial_cash must be finite and positive")
        for name in ("horizon_days", "top_k"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if self.horizon_days == 1:
            raise ValueError("horizon_days must be greater than one")
        for name in ("round_trip_cost_bps", "slippage_bps"):
            value = getattr(self, name)
            if not _finite_number(value) or float(value) < 0:
                raise ValueError(f"{name} must be finite and nonnegative")
        if float(self.slippage_bps) >= 10_000:
            raise ValueError("slippage_bps must be less than 10000")
        for name in ("max_sector_weight", "max_adv_participation"):
            value = getattr(self, name)
            if not _finite_number(value) or not 0 < float(value) <= 1:
                raise ValueError(f"{name} must be finite and in (0, 1]")
        if not isinstance(self.score_column, str) or not self.score_column.strip():
            raise ValueError("score_column must be a nonempty string")


@dataclass(frozen=True)
class PortfolioBacktestResult:
    trades: pd.DataFrame
    positions: pd.DataFrame
    nav: pd.DataFrame
    diagnostics: dict[str, Any]


def _market_dates(values: pd.Series, label: str) -> pd.Series:
    try:
        normalized = (
            pd.to_datetime(values, errors="raise", utc=True)
            .dt.tz_localize(None)
            .dt.normalize()
        )
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} contain invalid dates") from exc
    if normalized.isna().any():
        raise ValueError(f"{label} contain missing dates")
    return normalized


def _symbols(values: pd.Series, label: str) -> pd.Series:
    if values.isna().any():
        raise ValueError(f"{label} contain missing Symbol")
    normalized = values.astype(str).str.strip().str.upper()
    if normalized.eq("").any():
        raise ValueError(f"{label} contain empty Symbol")
    return normalized


def _normalize_inputs(
    scores: pd.DataFrame,
    prices: pd.DataFrame,
    universe: pd.DataFrame,
    config: PortfolioConfig,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    if not isinstance(scores, pd.DataFrame):
        raise ValueError("scores must be a DataFrame")
    if not isinstance(prices, pd.DataFrame):
        raise ValueError("prices must be a DataFrame")
    if not isinstance(universe, pd.DataFrame):
        raise ValueError("universe must be a DataFrame")

    score_date_column = "signal_date" if "signal_date" in scores else "Date"
    required_scores = {"Symbol", config.score_column, score_date_column}
    missing_scores = required_scores.difference(scores.columns)
    if missing_scores:
        raise ValueError(
            "scores missing required columns: " + ", ".join(sorted(missing_scores))
        )
    missing_prices = _REQUIRED_PRICE_COLUMNS.difference(prices.columns)
    if missing_prices:
        raise ValueError(
            "prices missing required columns: " + ", ".join(sorted(missing_prices))
        )
    if "Symbol" not in universe:
        raise ValueError("universe missing required column: Symbol")
    sector_column = next(
        (column for column in ("Sector", "NasdaqSector") if column in universe),
        None,
    )
    if sector_column is None:
        raise ValueError("universe must contain a sector column")

    normalized_universe = universe.loc[:, ["Symbol", sector_column]].copy(deep=True)
    normalized_universe["Symbol"] = _symbols(normalized_universe["Symbol"], "universe")
    if normalized_universe.duplicated(["Symbol"]).any():
        raise ValueError("universe contains duplicate Symbol rows")
    sector_values = normalized_universe[sector_column]
    normalized_universe["Sector"] = sector_values.where(sector_values.notna(), "Unknown")
    normalized_universe["Sector"] = normalized_universe["Sector"].astype(str).str.strip()
    normalized_universe.loc[normalized_universe["Sector"].eq(""), "Sector"] = "Unknown"
    normalized_universe = normalized_universe.loc[:, ["Symbol", "Sector"]]

    normalized_scores = scores.copy(deep=True)
    normalized_scores["Symbol"] = _symbols(normalized_scores["Symbol"], "scores")
    normalized_scores["signal_date"] = _market_dates(
        normalized_scores[score_date_column], "scores"
    )
    normalized_scores[config.score_column] = pd.to_numeric(
        normalized_scores[config.score_column], errors="coerce"
    )
    if not np.isfinite(normalized_scores[config.score_column].to_numpy(dtype=float)).all():
        raise ValueError("scores must contain finite score values")
    if normalized_scores.duplicated(["signal_date", "Symbol"]).any():
        raise ValueError("scores contain duplicate (signal_date, Symbol) rows")
    normalized_scores = normalized_scores.drop(columns=["Sector"], errors="ignore")
    normalized_scores = normalized_scores.merge(
        normalized_universe, on="Symbol", how="inner", sort=False, validate="many_to_one"
    )

    normalized_prices = prices.loc[:, ["Date", "Symbol", "Open", "Close", "Volume"]].copy(
        deep=True
    )
    normalized_prices["Date"] = _market_dates(normalized_prices["Date"], "prices")
    normalized_prices["Symbol"] = _symbols(normalized_prices["Symbol"], "prices")
    if normalized_prices.duplicated(["Date", "Symbol"]).any():
        raise ValueError("prices contain duplicate (Date, Symbol) rows")
    for column in ("Open", "Close", "Volume"):
        normalized_prices[column] = pd.to_numeric(normalized_prices[column], errors="coerce")

    return normalized_scores, normalized_prices, normalized_universe


def _trade_row(
    *,
    trade_date: pd.Timestamp,
    order: dict[str, Any],
    event: str,
    intended_notional: float,
    filled_notional: float = 0.0,
    quantity: float = 0.0,
    price: float = np.nan,
    cost: float = 0.0,
    participation: float = 0.0,
    holding_sessions: int = 0,
    rejection_reason: str | None = None,
    sequence: int,
) -> dict[str, Any]:
    return {
        "trade_date": trade_date.date().isoformat(),
        "signal_date": order["signal_date"].date().isoformat(),
        "cohort_id": order["cohort_id"],
        "Symbol": order["Symbol"],
        "Sector": order["Sector"],
        "event": event,
        "intended_notional": float(intended_notional),
        "filled_notional": float(filled_notional),
        "quantity": float(quantity),
        "price": float(price),
        "cost": float(cost),
        "participation": float(participation),
        "holding_sessions": int(holding_sessions),
        "rejection_reason": rejection_reason,
        "_sequence": sequence,
    }


def run_portfolio_backtest(
    scores: pd.DataFrame,
    prices: pd.DataFrame,
    universe: pd.DataFrame,
    config: PortfolioConfig,
) -> PortfolioBacktestResult:
    """Run a deterministic long-only staggered-cohort historical simulation."""
    if not isinstance(config, PortfolioConfig):
        raise ValueError("config must be a PortfolioConfig")
    normalized_scores, normalized_prices, normalized_universe = _normalize_inputs(
        scores, prices, universe, config
    )

    market_dates = pd.DatetimeIndex(normalized_prices["Date"].unique()).sort_values()
    date_index = {pd.Timestamp(date): index for index, date in enumerate(market_dates)}
    price_lookup = normalized_prices.set_index(["Date", "Symbol"])
    orders_by_entry: dict[pd.Timestamp, list[dict[str, Any]]] = {}
    unresolved_orders: list[dict[str, Any]] = []
    sequence = 0

    for signal_date, cohort_scores in normalized_scores.groupby("signal_date", sort=True):
        ranked = cohort_scores.sort_values(
            [config.score_column, "Symbol"],
            ascending=[False, True],
            kind="mergesort",
        ).head(config.top_k)
        if ranked.empty:
            continue
        candidates = ranked.loc[:, ["Symbol", "signal_date", "Sector"]].reset_index(drop=True)
        resolved = resolve_next_session_entries(candidates, normalized_prices)
        for rank, row in resolved.iterrows():
            sequence += 1
            order = {
                "signal_date": pd.Timestamp(signal_date),
                "cohort_id": pd.Timestamp(signal_date).date().isoformat(),
                "Symbol": row["Symbol"],
                "Sector": row["Sector"],
                "rank": int(rank),
                "resolver_rejection": row["rejection_reason"],
                "raw_open": row["entry_price"],
                "sequence": sequence,
            }
            if pd.isna(row["entry_date"]):
                unresolved_orders.append(order)
            else:
                entry_date = pd.Timestamp(row["entry_date"])
                order["entry_date"] = entry_date
                orders_by_entry.setdefault(entry_date, []).append(order)

    cash = float(config.initial_cash)
    base_cohort_budget = float(config.initial_cash) / config.horizon_days
    side_cost_rate = float(config.round_trip_cost_bps) / 2.0 / 10_000.0
    slippage_rate = float(config.slippage_bps) / 10_000.0
    trades: list[dict[str, Any]] = []
    position_rows: list[dict[str, Any]] = []
    nav_rows: list[dict[str, Any]] = []
    open_positions: dict[tuple[str, str], dict[str, Any]] = {}

    for market_date in market_dates:
        market_date = pd.Timestamp(market_date)

        exiting_keys = sorted(
            (
                key
                for key, position in open_positions.items()
                if position["exit_date"] == market_date
            ),
            key=lambda key: (key[0], key[1]),
        )
        for key in exiting_keys:
            position = open_positions.pop(key)
            raw_close = float(price_lookup.loc[(market_date, position["Symbol"]), "Close"])
            exit_price = raw_close * (1.0 - slippage_rate)
            exit_notional = position["quantity"] * exit_price
            exit_cost = exit_notional * side_cost_rate
            cash += exit_notional - exit_cost
            trades.append(
                _trade_row(
                    trade_date=market_date,
                    order=position,
                    event="exit",
                    intended_notional=position["intended_notional"],
                    filled_notional=exit_notional,
                    quantity=position["quantity"],
                    price=exit_price,
                    cost=exit_cost,
                    participation=0.0,
                    holding_sessions=config.horizon_days,
                    sequence=position["sequence"],
                )
            )

        date_orders = orders_by_entry.get(market_date, [])
        cohort_ids = sorted({order["cohort_id"] for order in date_orders})
        for cohort_id in cohort_ids:
            cohort_orders = sorted(
                (order for order in date_orders if order["cohort_id"] == cohort_id),
                key=lambda order: order["rank"],
            )
            cohort_budget = min(base_cohort_budget, max(cash, 0.0))
            intended_notional = cohort_budget / config.top_k
            sector_limit = config.max_sector_weight * cohort_budget
            sector_allocations: dict[str, float] = {}

            for order in cohort_orders:
                allocated = sector_allocations.get(order["Sector"], 0.0)
                if allocated + intended_notional > sector_limit + _TOLERANCE:
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="sector_cap",
                            sequence=order["sequence"],
                        )
                    )
                    continue
                sector_allocations[order["Sector"]] = allocated + intended_notional

                if pd.notna(order["resolver_rejection"]):
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason=str(order["resolver_rejection"]),
                            sequence=order["sequence"],
                        )
                    )
                    continue

                entry_index = date_index[market_date]
                exit_index = entry_index + config.horizon_days - 1
                if exit_index >= len(market_dates):
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="insufficient_future_sessions",
                            sequence=order["sequence"],
                        )
                    )
                    continue
                exit_date = pd.Timestamp(market_dates[exit_index])
                try:
                    exit_close = float(price_lookup.loc[(exit_date, order["Symbol"]), "Close"])
                except KeyError:
                    exit_close = np.nan
                if not np.isfinite(exit_close) or exit_close <= 0:
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="invalid_exit_close",
                            sequence=order["sequence"],
                        )
                    )
                    continue

                entry_row = price_lookup.loc[(market_date, order["Symbol"])]
                raw_open = float(order["raw_open"])
                volume = float(entry_row["Volume"])
                if not np.isfinite(volume) or volume <= 0:
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="invalid_volume",
                            sequence=order["sequence"],
                        )
                    )
                    continue

                adv = raw_open * volume
                if not np.isfinite(adv) or adv <= 0:
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="invalid_adv",
                            sequence=order["sequence"],
                        )
                    )
                    continue
                available_notional = max(cash, 0.0) / (1.0 + side_cost_rate)
                filled_notional = min(
                    intended_notional,
                    config.max_adv_participation * adv,
                    available_notional,
                )
                if not np.isfinite(filled_notional) or filled_notional <= 0:
                    trades.append(
                        _trade_row(
                            trade_date=market_date,
                            order=order,
                            event="rejected",
                            intended_notional=intended_notional,
                            rejection_reason="insufficient_cash",
                            sequence=order["sequence"],
                        )
                    )
                    continue

                entry_price = raw_open * (1.0 + slippage_rate)
                quantity = filled_notional / entry_price
                entry_cost = filled_notional * side_cost_rate
                cash -= filled_notional + entry_cost
                if -_TOLERANCE < cash < 0:
                    cash = 0.0
                position = {
                    **order,
                    "entry_price": entry_price,
                    "quantity": quantity,
                    "filled_notional": filled_notional,
                    "intended_notional": intended_notional,
                    "entry_cost": entry_cost,
                    "exit_date": exit_date,
                }
                open_positions[(order["cohort_id"], order["Symbol"])] = position
                trades.append(
                    _trade_row(
                        trade_date=market_date,
                        order=order,
                        event="entry",
                        intended_notional=intended_notional,
                        filled_notional=filled_notional,
                        quantity=quantity,
                        price=entry_price,
                        cost=entry_cost,
                        participation=filled_notional / adv,
                        holding_sessions=1,
                        sequence=order["sequence"],
                    )
                )

        marked: list[tuple[dict[str, Any], float, float]] = []
        for key in sorted(open_positions, key=lambda item: (item[0], item[1])):
            position = open_positions[key]
            try:
                mark_close = float(price_lookup.loc[(market_date, position["Symbol"]), "Close"])
            except KeyError:
                mark_close = np.nan
            if not np.isfinite(mark_close) or mark_close <= 0:
                raise ValueError(
                    "missing/non-finite/non-positive mark Close for "
                    f"{position['Symbol']} on {market_date.date().isoformat()}"
                )
            market_value = position["quantity"] * mark_close
            marked.append((position, mark_close, market_value))

        market_value = float(sum(value for _, _, value in marked))
        nav = cash + market_value
        if cash < -_TOLERANCE:
            raise ValueError("portfolio cash became negative")
        gross_exposure = market_value / nav if nav > 0 else 0.0
        if gross_exposure < -_TOLERANCE or gross_exposure > 1.0 + _TOLERANCE:
            raise ValueError("portfolio gross exposure violated the unlevered invariant")
        previous_nav = nav_rows[-1]["nav"] if nav_rows else None
        daily_return = nav / previous_nav - 1.0 if previous_nav and previous_nav > 0 else 0.0
        date_text = market_date.date().isoformat()
        nav_rows.append(
            {
                "date": date_text,
                "cash": cash,
                "market_value": market_value,
                "nav": nav,
                "gross_exposure": gross_exposure,
                "net_exposure": gross_exposure,
                "daily_return": daily_return,
            }
        )
        for position, mark_close, value in marked:
            position_rows.append(
                {
                    "date": date_text,
                    "cohort_id": position["cohort_id"],
                    "signal_date": position["signal_date"].date().isoformat(),
                    "Symbol": position["Symbol"],
                    "Sector": position["Sector"],
                    "quantity": position["quantity"],
                    "entry_price": position["entry_price"],
                    "mark_price": mark_close,
                    "market_value": value,
                    "weight": value / nav,
                    "unrealized_pnl": value - position["filled_notional"],
                }
            )

    if open_positions:
        raise ValueError("simulation ended with open positions; incomplete exit path")

    unresolved_intended = min(base_cohort_budget, float(config.initial_cash)) / config.top_k
    for order in unresolved_orders:
        trades.append(
            _trade_row(
                trade_date=order["signal_date"],
                order=order,
                event="rejected",
                intended_notional=unresolved_intended,
                rejection_reason=str(order["resolver_rejection"]),
                sequence=order["sequence"],
            )
        )

    if trades:
        trade_frame = pd.DataFrame(trades)
        event_priority = trade_frame["event"].map({"exit": 0, "entry": 1, "rejected": 2})
        trade_frame = (
            trade_frame.assign(_event_priority=event_priority)
            .sort_values(
                ["trade_date", "_event_priority", "_sequence"],
                kind="mergesort",
            )
            .loc[:, _TRADE_COLUMNS]
            .reset_index(drop=True)
        )
    else:
        trade_frame = pd.DataFrame(columns=_TRADE_COLUMNS)
    position_frame = pd.DataFrame(position_rows, columns=_POSITION_COLUMNS)
    nav_frame = pd.DataFrame(nav_rows, columns=_NAV_COLUMNS)

    total_cost = float(trade_frame["cost"].sum()) if not trade_frame.empty else 0.0
    final_nav = float(nav_frame.iloc[-1]["nav"]) if not nav_frame.empty else float(config.initial_cash)
    maximum_gross = (
        float(nav_frame["gross_exposure"].max()) if not nav_frame.empty else 0.0
    )
    diagnostics = {
        "initial_cash": float(config.initial_cash),
        "final_nav": final_nav,
        "cohort_count": int(normalized_scores["signal_date"].nunique()),
        "filled_entry_count": int(trade_frame["event"].eq("entry").sum()),
        "exit_count": int(trade_frame["event"].eq("exit").sum()),
        "rejected_order_count": int(trade_frame["event"].eq("rejected").sum()),
        "total_cost": total_cost,
        "maximum_gross_exposure": maximum_gross,
        "price_basis": "raw_ohlc_ex_dividends",
        "horizon_days": config.horizon_days,
        "top_k": config.top_k,
        "round_trip_cost_bps": float(config.round_trip_cost_bps),
        "slippage_bps": float(config.slippage_bps),
        "universe_symbol_count": int(len(normalized_universe)),
    }
    return PortfolioBacktestResult(
        trades=trade_frame,
        positions=position_frame,
        nav=nav_frame,
        diagnostics=diagnostics,
    )
