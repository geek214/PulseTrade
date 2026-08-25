"""Guarded paper/live execution primitives for scheduled Binance Stocks cycles."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any

from pulsestock.binance_stocks import BinanceStocksClient, StockQuote
from pulsestock.config import Settings
from pulsestock.safety import assert_live_execution_authorized


BLOCKING_FLAGS = {
    "BELOW_BINANCE_MIN_NOTIONAL",
    "NET_RR_BELOW_MINIMUM",
    "NO_BINANCE_QUOTE",
    "POSITION_TOO_SMALL",
    "SPREAD_TOO_WIDE",
    "STALE_BINANCE_QUOTE",
    "TRADE_BLOCKED",
}


@dataclass(frozen=True)
class ExecutionIntent:
    decision_id: str
    symbol: str
    side: str
    order_type: str
    price: float
    quantity: float
    notional: float
    trading_session: str
    time_in_force: str
    model_horizon_days: int
    created_at_utc: str


def synthetic_exit_order(
    plan: dict[str, Any],
    quote: StockQuote,
    market_session: str,
) -> dict[str, Any] | None:
    """Translate a monitored stop/target trigger into a supported Stocks order."""
    quantity = float(plan.get("suggested_quantity", 0.0))
    if quantity <= 0:
        raise ValueError("cannot protect a non-positive position quantity")
    stop = float(plan["stop_loss"])
    target = float(plan["take_profit"])
    session = str(market_session).upper()
    reason = ""
    if quote.bid <= stop:
        reason = "STOP_LOSS"
    elif quote.bid >= target:
        reason = "TAKE_PROFIT"
    else:
        return None

    if session == "RTH" and reason == "STOP_LOSS":
        return {
            "symbol": quote.symbol,
            "side": "SELL",
            "orderType": "MARKET",
            "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
            "reason": reason,
        }
    order_session = session if session in {"RTH", "EXTENDED", "24H"} else "RTH"
    return {
        "symbol": quote.symbol,
        "side": "SELL",
        "orderType": "LIMIT",
        "price": f"{quote.bid:.2f}",
        "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
        "tradingSession": order_session,
        "timeInForce": "DAY",
        "reason": reason,
    }


def _decision_id(plan: dict[str, Any], horizon_days: int) -> str:
    payload = "|".join(
        [
            str(plan.get("symbol", "")).upper(),
            str(horizon_days),
            str(plan.get("quote_timestamp", "")),
            str(plan.get("ask_reference", "")),
            str(plan.get("suggested_quantity", "")),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def build_execution_intent(
    plan: dict[str, Any],
    horizon_days: int,
    execution_config: dict[str, Any],
) -> ExecutionIntent:
    flags = {flag for flag in str(plan.get("flags", "")).split("|") if flag}
    blocked = sorted(flags & BLOCKING_FLAGS)
    if blocked:
        raise ValueError("trade plan is blocked: " + ", ".join(blocked))
    if plan.get("trade_allowed") is not True:
        raise ValueError("trade plan is not allowed by the decision overlays")
    quantity = float(plan["suggested_quantity"])
    price = float(plan["ask_reference"])
    notional = quantity * price
    if quantity <= 0 or price <= 0:
        raise ValueError("trade plan has a non-positive price or quantity")
    max_order = float(execution_config.get("max_order_usdc", 0.0))
    if max_order > 0 and notional > max_order + 1e-9:
        raise ValueError(
            f"order notional {notional:.2f} exceeds configured maximum {max_order:.2f}"
        )
    return ExecutionIntent(
        decision_id=_decision_id(plan, horizon_days),
        symbol=str(plan["symbol"]).upper(),
        side="BUY",
        order_type="LIMIT",
        price=round(price, 2),
        quantity=quantity,
        notional=round(notional, 4),
        trading_session=str(
            execution_config.get("default_trading_session", "RTH")
        ).upper(),
        time_in_force="DAY",
        model_horizon_days=int(horizon_days),
        created_at_utc=datetime.now(timezone.utc).isoformat(),
    )


class ExecutionLedger:
    """Append-only idempotency and audit ledger for paper and live decisions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def contains(self, decision_id: str) -> bool:
        if not self.path.exists():
            return False
        with self.path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if row.get("decision_id") == decision_id:
                    return True
        return False

    def append(
        self,
        intent: ExecutionIntent,
        mode: str,
        response: dict[str, Any],
    ) -> dict[str, Any]:
        if self.contains(intent.decision_id):
            raise RuntimeError(f"duplicate decision blocked: {intent.decision_id}")
        row = {
            **asdict(intent),
            "mode": mode,
            "response": response,
            "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return row


class AutomatedExecutionEngine:
    """Submit validated intents to a paper ledger or the official Stocks SAPI."""

    def __init__(
        self,
        settings: Settings,
        client: BinanceStocksClient | None = None,
    ) -> None:
        self.settings = settings
        self.config = dict(settings.section("execution"))
        self.mode = str(self.config.get("mode", "paper")).lower()
        allow_trading = self.mode == "live"
        self.client = client or BinanceStocksClient.from_settings(
            settings,
            allow_trading=allow_trading,
        )
        ledger_value = str(
            self.config.get("ledger_path", "outputs/execution_ledger.jsonl")
        )
        self.ledger = ExecutionLedger(settings.path(ledger_value))

    def submit(
        self,
        plan: dict[str, Any],
        horizon_days: int,
        *,
        current_positions: int = 0,
        daily_pnl: float = 0.0,
        account_equity: float,
    ) -> dict[str, Any]:
        maximum_positions = int(self.config.get("max_positions", 1))
        if current_positions >= maximum_positions:
            raise ValueError("maximum open-position count has been reached")
        maximum_daily_loss = float(
            self.config.get("max_daily_loss_pct", 0.01)
        ) * float(account_equity)
        if daily_pnl <= -maximum_daily_loss:
            raise ValueError("daily-loss circuit breaker is active")
        intent = build_execution_intent(plan, horizon_days, self.config)

        if self.mode == "paper":
            return self.ledger.append(
                intent,
                "paper",
                {
                    "status": "SIMULATED",
                    "message": "No external order was submitted.",
                },
            )
        if self.mode != "live":
            raise RuntimeError(f"unsupported execution mode: {self.mode}")

        assert_live_execution_authorized(
            bool(self.settings.section("project").get("execution_enabled", False)),
            self.config,
        )
        response = self.client.place_order(
            symbol=intent.symbol,
            side=intent.side,
            orderType=intent.order_type,
            price=f"{intent.price:.2f}",
            quantity=f"{intent.quantity:.8f}".rstrip("0").rstrip("."),
            tradingSession=intent.trading_session,
            timeInForce=intent.time_in_force,
            quoteAsset=str(
                self.settings.section("binance_stocks").get(
                    "default_quote_asset", "USDC"
                )
            ).upper(),
            walletType=str(
                self.settings.section("binance_stocks").get(
                    "default_wallet_type", "CARD"
                )
            ).upper(),
        )
        return self.ledger.append(intent, "live", response)
