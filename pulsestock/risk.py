from __future__ import annotations

import math
from dataclasses import dataclass, asdict

import numpy as np
import pandas as pd

from pulsestock.binance_stocks import StockQuote, estimate_stock_order_fee


@dataclass(frozen=True)
class TradePlan:
    symbol: str
    rank: int
    model_score: float
    outperform_probability: float
    entry_reference: float
    stop_loss: float
    take_profit: float
    stop_distance_pct: float
    target_distance_pct: float
    reward_risk: float
    net_reward_risk: float
    suggested_quantity: float
    planned_max_loss: float
    estimated_entry_fee: float
    estimated_exit_fee: float
    estimated_roundtrip_spread: float
    bid_reference: float
    ask_reference: float
    spread_bps: float
    quote_timestamp: str
    entry_source: str
    binance_product: str
    trade_allowed: bool
    flags: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def _floor_step(value: float, step: float) -> float:
    if step <= 0:
        raise ValueError("quantity_step must be positive")
    return math.floor(value / step + 1e-12) * step


def build_trade_plan(
    row: pd.Series,
    rank: int,
    account_equity: float,
    risk_per_trade_pct: float,
    atr_stop_multiplier: float,
    minimum_stop_pct: float,
    maximum_stop_pct: float,
    minimum_reward_risk: float,
    maximum_target_pct: float,
    quantity_step: float,
    quote: StockQuote | None = None,
    max_spread_bps: float = 30.0,
    quote_max_age_seconds: float = 5.0,
) -> TradePlan:
    if account_equity <= 0:
        raise ValueError("account_equity must be positive")
    if not 0 < risk_per_trade_pct < 1:
        raise ValueError("risk_per_trade_pct must be between 0 and 1")

    feature_close = float(row["feature_close"])
    entry = float(quote.ask) if quote is not None else feature_close
    bid_reference = float(quote.bid) if quote is not None else feature_close
    ask_reference = float(quote.ask) if quote is not None else feature_close
    spread_bps = float(quote.spread_bps) if quote is not None else 0.0
    quote_timestamp = quote.timestamp.isoformat() if quote is not None else ""
    entry_source = "BINANCE_ASK" if quote is not None else "LAST_COMPLETED_DAILY_BAR"
    atr_pct = max(float(row["atr_pct_14"]), 0.0)
    rolling_low = float(row["rolling_low_20"])

    noise_distance = max(minimum_stop_pct, atr_stop_multiplier * atr_pct)
    structural_stop = rolling_low * 0.995 if 0 < rolling_low < entry else entry * (
        1 - noise_distance
    )
    structural_distance = max(0.0, (entry - structural_stop) / entry)
    stop_distance = min(
        maximum_stop_pct,
        max(noise_distance, structural_distance),
    )
    stop_loss = entry * (1 - stop_distance)

    has_direct_return_forecast = (
        "predicted_excess_return" in row and pd.notna(row["predicted_excess_return"])
    )
    predicted_return = (
        max(0.0, float(row["predicted_excess_return"]))
        if has_direct_return_forecast
        else 0.0
    )
    chronos_return = max(0.0, float(row.get("chronos_median_return", 0.0) or 0.0))
    forecast_move = max(predicted_return, chronos_return, atr_pct * 1.5)
    target_distance = min(
        maximum_target_pct,
        max(minimum_reward_risk * stop_distance, forecast_move),
    )
    take_profit = entry * (1 + target_distance)
    reward_risk = target_distance / stop_distance

    raw_step = row.get("QuantityStep", 0.0)
    row_step = float(raw_step) if pd.notna(raw_step) else 0.0
    effective_step = row_step if row_step > 0 else quantity_step
    max_loss = account_equity * risk_per_trade_pct
    raw_quantity = max_loss / max(entry - stop_loss, 1e-12)
    quantity = _floor_step(raw_quantity, effective_step)
    entry_fee = 0.0
    exit_fee = 0.0
    spread_cost = 0.0
    actual_max_loss = 0.0
    for _ in range(8):
        entry_fee = estimate_stock_order_fee(quantity * entry)
        exit_fee = estimate_stock_order_fee(quantity * stop_loss)
        spread_cost = quantity * max(0.0, ask_reference - bid_reference)
        actual_max_loss = (
            quantity * (entry - stop_loss) + entry_fee + exit_fee + spread_cost
        )
        if actual_max_loss <= max_loss + 1e-9 or quantity <= 0:
            break
        scaled = quantity * max_loss / max(actual_max_loss, 1e-12)
        quantity = _floor_step(scaled, effective_step)

    exit_fee_at_target = estimate_stock_order_fee(quantity * take_profit)
    net_profit = (
        quantity * (take_profit - entry)
        - entry_fee
        - exit_fee_at_target
        - spread_cost
    )
    net_reward_risk = net_profit / actual_max_loss if actual_max_loss > 0 else 0.0
    if quantity > 0 and net_reward_risk < minimum_reward_risk:
        required_profit = minimum_reward_risk * actual_max_loss
        required_target = entry + (
            required_profit + entry_fee + exit_fee_at_target + spread_cost
        ) / quantity
        take_profit = min(entry * (1 + maximum_target_pct), required_target)
        target_distance = (take_profit - entry) / entry
        reward_risk = target_distance / stop_distance
        exit_fee_at_target = estimate_stock_order_fee(quantity * take_profit)
        net_profit = (
            quantity * (take_profit - entry)
            - entry_fee
            - exit_fee_at_target
            - spread_cost
        )
        net_reward_risk = net_profit / actual_max_loss if actual_max_loss > 0 else 0.0

    flags: list[str] = []
    probability = float(row["outperform_probability"])
    if probability < 0.30:
        flags.append("LOW_PROBABILITY")
    if atr_pct > 0.05:
        flags.append("HIGH_VOLATILITY")
    if stop_distance >= maximum_stop_pct - 1e-12:
        flags.append("STOP_CAPPED")
    if has_direct_return_forecast and predicted_return < stop_distance:
        flags.append("FORECAST_BELOW_1R")
    if quantity <= 0:
        flags.append("POSITION_TOO_SMALL")
    raw_min_notional = row.get("MinNotional", 5.0)
    min_notional = float(raw_min_notional) if pd.notna(raw_min_notional) else 5.0
    if quantity * entry < min_notional:
        flags.append("BELOW_BINANCE_MIN_NOTIONAL")
    if quote is None:
        flags.append("NO_BINANCE_QUOTE")
    else:
        now = pd.Timestamp.now(tz="UTC")
        quote_time = quote.timestamp
        if quote_time.tzinfo is None:
            quote_time = quote_time.tz_localize("UTC")
        quote_age = max(0.0, (now - quote_time).total_seconds())
        if quote_age > quote_max_age_seconds:
            flags.append("STALE_BINANCE_QUOTE")
        if spread_bps > max_spread_bps:
            flags.append("SPREAD_TOO_WIDE")
    if net_reward_risk < minimum_reward_risk - 1e-3:
        flags.append("NET_RR_BELOW_MINIMUM")
    trade_allowed = bool(row.get("trade_allowed", True))
    if "BinanceCanBuy" in row and pd.notna(row.get("BinanceCanBuy")):
        trade_allowed = trade_allowed and bool(row.get("BinanceCanBuy"))
    if not trade_allowed:
        flags.append("TRADE_BLOCKED")
    if "chronos_uncertainty" in row and pd.notna(row["chronos_uncertainty"]):
        if float(row["chronos_uncertainty"]) > 0.15:
            flags.append("CHRONOS_UNCERTAIN")

    return TradePlan(
        symbol=str(row["Symbol"]),
        rank=rank,
        model_score=float(row["review_score"]),
        outperform_probability=probability,
        entry_reference=round(entry, 4),
        stop_loss=round(stop_loss, 4),
        take_profit=round(take_profit, 4),
        stop_distance_pct=round(stop_distance, 6),
        target_distance_pct=round(target_distance, 6),
        reward_risk=round(reward_risk, 3),
        net_reward_risk=round(net_reward_risk, 3),
        suggested_quantity=round(quantity, 8),
        planned_max_loss=round(actual_max_loss, 2),
        estimated_entry_fee=round(entry_fee, 4),
        estimated_exit_fee=round(exit_fee_at_target, 4),
        estimated_roundtrip_spread=round(spread_cost, 4),
        bid_reference=round(bid_reference, 4),
        ask_reference=round(ask_reference, 4),
        spread_bps=round(spread_bps, 3),
        quote_timestamp=quote_timestamp,
        entry_source=entry_source,
        binance_product=str(row.get("BinanceProduct", f"EQ_{row['Symbol']}")),
        trade_allowed=trade_allowed,
        flags="|".join(flags),
    )


def greedy_correlation_rerank(
    candidates: pd.DataFrame,
    prices: pd.DataFrame,
    top_n: int,
    lookback_days: int,
    penalty_weight: float,
) -> pd.DataFrame:
    if not 0 <= penalty_weight <= 1:
        raise ValueError("correlation penalty weight must be between 0 and 1")
    symbols = candidates["Symbol"].tolist()
    returns = (
        prices.loc[prices["Symbol"].isin(symbols)]
        .pivot(index="Date", columns="Symbol", values="AdjClose")
        .sort_index()
        .tail(lookback_days + 1)
        .pct_change(fill_method=None)
        .dropna(how="all")
    )
    correlation = returns.corr(min_periods=max(10, lookback_days // 3))

    remaining = candidates.set_index("Symbol", drop=False).copy()
    selected_rows: list[pd.Series] = []
    selected_symbols: list[str] = []
    while not remaining.empty and len(selected_rows) < min(top_n, len(candidates)):
        best_symbol: str | None = None
        best_score = -np.inf
        for symbol, row in remaining.iterrows():
            if selected_symbols and symbol in correlation.index:
                correlations = [
                    correlation.loc[symbol, chosen]
                    for chosen in selected_symbols
                    if chosen in correlation.columns
                    and pd.notna(correlation.loc[symbol, chosen])
                ]
                max_correlation = max([0.0, *correlations])
            else:
                max_correlation = 0.0
            adjusted = float(row["model_score"]) - penalty_weight * max_correlation
            if adjusted > best_score:
                best_symbol = symbol
                best_score = adjusted
        assert best_symbol is not None
        chosen_row = remaining.loc[best_symbol].copy()
        chosen_row["review_score"] = best_score
        chosen_row["max_selected_correlation"] = (
            max(
                [
                    float(correlation.loc[best_symbol, chosen])
                    for chosen in selected_symbols
                    if best_symbol in correlation.index
                    and chosen in correlation.columns
                    and pd.notna(correlation.loc[best_symbol, chosen])
                ],
                default=0.0,
            )
        )
        selected_rows.append(chosen_row)
        selected_symbols.append(best_symbol)
        remaining = remaining.drop(index=best_symbol)

    result = pd.DataFrame(selected_rows).reset_index(drop=True)
    result["review_rank"] = np.arange(1, len(result) + 1)
    return result


def create_trade_plans(
    selected: pd.DataFrame,
    risk_config: dict[str, float],
    quotes: dict[str, StockQuote] | None = None,
) -> pd.DataFrame:
    plans = [
        build_trade_plan(
            row=row,
            rank=int(row["review_rank"]),
            account_equity=float(risk_config["account_equity"]),
            risk_per_trade_pct=float(risk_config["risk_per_trade_pct"]),
            atr_stop_multiplier=float(risk_config["atr_stop_multiplier"]),
            minimum_stop_pct=float(risk_config["minimum_stop_pct"]),
            maximum_stop_pct=float(risk_config["maximum_stop_pct"]),
            minimum_reward_risk=float(risk_config["minimum_reward_risk"]),
            maximum_target_pct=float(risk_config["maximum_target_pct"]),
            quantity_step=float(risk_config["quantity_step"]),
            quote=(quotes or {}).get(str(row["Symbol"]).upper()),
            max_spread_bps=float(risk_config.get("max_spread_bps", 30.0)),
            quote_max_age_seconds=float(
                risk_config.get("quote_max_age_seconds", 5.0)
            ),
        ).to_dict()
        for _, row in selected.iterrows()
    ]
    return pd.DataFrame(plans)
