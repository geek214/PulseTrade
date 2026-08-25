"""Binance Stocks market-data, universe, fee, and guarded trading adapters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any
from urllib.parse import urlencode

import pandas as pd
import requests

from pulsestock.config import Settings


POOL_COLUMNS = [
    "Symbol",
    "BinanceProduct",
    "Name",
    "Status",
    "Tradability",
    "OrderSupported",
    "CanBuy",
    "CanSell",
    "Fractionable",
    "FractionableExtendedHours",
    "ExtendedSession",
    "MinQuantity",
    "QuantityStep",
    "MinNotional",
    "Sessions",
    "BinanceUrl",
    "PoolUpdatedAtUtc",
]
HISTORY_COLUMNS = [*POOL_COLUMNS, "ObservedAtUtc"]


class BinanceStocksError(RuntimeError):
    """Raised when the Binance Stocks API rejects or cannot service a request."""


@dataclass(frozen=True)
class StockQuote:
    symbol: str
    bid: float
    ask: float
    bid_size: float
    ask_size: float
    timestamp: pd.Timestamp

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> float:
        return (self.ask - self.bid) / self.mid * 10_000 if self.mid > 0 else float("nan")


def _first(mapping: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        value = mapping.get(name)
        if value is not None:
            return value
    return default


def _number(mapping: dict[str, Any], *names: str, default: float = 0.0) -> float:
    value = _first(mapping, *names, default=default)
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


def _filter_values(row: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    filters = row.get("filters") or []
    if not isinstance(filters, list):
        return result
    for item in filters:
        if not isinstance(item, dict):
            continue
        for key, value in item.items():
            if key != "filterType" and value is not None:
                result.setdefault(str(key), value)
    return result


def _utc_observed_at(observed_at: datetime) -> datetime:
    """Return a canonical UTC observation instant and reject ambiguous input."""
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    return observed_at.astimezone(timezone.utc)


_HISTORY_TEXT_COLUMNS = {
    "Symbol",
    "BinanceProduct",
    "Name",
    "Status",
    "Tradability",
    "Sessions",
    "BinanceUrl",
    "PoolUpdatedAtUtc",
}
_HISTORY_BOOLEAN_COLUMNS = {
    "OrderSupported",
    "CanBuy",
    "CanSell",
    "Fractionable",
    "FractionableExtendedHours",
    "ExtendedSession",
}
_HISTORY_FLOAT_COLUMNS = {"MinQuantity", "QuantityStep", "MinNotional"}


def _empty_history_frame() -> pd.DataFrame:
    """Return an empty history frame with stable nullable column dtypes."""
    frame = pd.DataFrame(index=pd.RangeIndex(0))
    for column in HISTORY_COLUMNS:
        if column == "ObservedAtUtc":
            dtype = "datetime64[ns, UTC]"
        elif column in _HISTORY_BOOLEAN_COLUMNS:
            dtype = "boolean"
        elif column in _HISTORY_FLOAT_COLUMNS:
            dtype = "Float64"
        else:
            dtype = "string"
        frame[column] = pd.Series(index=frame.index, dtype=dtype)
    return frame


def _history_timestamp(value: Any) -> pd.Timestamp | pd.NaT:
    """Parse one stored observation timestamp without assuming a timezone."""
    try:
        missing = bool(pd.isna(value))
    except (TypeError, ValueError):
        missing = False
    if missing:
        return pd.NaT
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("invalid history ObservedAtUtc timestamp") from exc
    if pd.isna(timestamp):
        return pd.NaT
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("history ObservedAtUtc timestamps must be timezone-aware")
    return timestamp.tz_convert("UTC")


def _normalise_history_frame(
    frame: pd.DataFrame,
    *,
    derive_observed_at: bool,
    current: bool = False,
) -> pd.DataFrame:
    """Normalize history columns and timestamps for load/update paths."""
    result = frame.copy()
    has_observed_at = "ObservedAtUtc" in result.columns
    if derive_observed_at and not has_observed_at:
        if "PoolUpdatedAtUtc" not in result.columns:
            if current:
                raise ValueError("current Binance products require PoolUpdatedAtUtc")
            result["ObservedAtUtc"] = pd.NaT
        else:
            result["ObservedAtUtc"] = result["PoolUpdatedAtUtc"]
    for column in HISTORY_COLUMNS:
        if column not in result.columns:
            result[column] = pd.NA
    result["Symbol"] = result["Symbol"].astype("string").str.upper()
    result["ObservedAtUtc"] = pd.Series(
        [_history_timestamp(value) for value in result["ObservedAtUtc"]],
        index=result.index,
        dtype="datetime64[ns, UTC]",
    )
    for column in _HISTORY_TEXT_COLUMNS:
        result[column] = result[column].astype("string")
    for column in _HISTORY_BOOLEAN_COLUMNS:
        result[column] = result[column].astype("boolean")
    for column in _HISTORY_FLOAT_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="coerce").astype("Float64")
    return result[HISTORY_COLUMNS]


def _atomic_write(destination: Path, write: Any) -> None:
    """Write a sibling temporary artifact and publish it only after success."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        write(temporary)
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def archive_exchange_info_snapshot(
    settings: Settings,
    payload: dict[str, Any],
    observed_at: datetime,
) -> Path:
    """Atomically archive an unmodified public exchange-info response as gzip JSON."""
    timestamp = _utc_observed_at(observed_at)
    destination = (
        settings.root
        / "data/binance/stocks/raw/exchange_info"
        / f"{timestamp.strftime('%Y%m%dT%H%M%SZ')}.json.gz"
    )

    def write_snapshot(temporary: Path) -> None:
        with gzip.open(temporary, "wt", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))

    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(
        mode="wb",
        prefix=f".{destination.name}.",
        suffix=".tmp",
        dir=destination.parent,
        delete=False,
    )
    temporary = Path(handle.name)
    handle.close()
    try:
        write_snapshot(temporary)
        try:
            os.link(temporary, destination)
        except FileExistsError:
            try:
                with gzip.open(destination, "rt", encoding="utf-8") as handle:
                    existing_payload = json.load(handle)
            except (OSError, json.JSONDecodeError) as exc:
                raise BinanceStocksError(
                    f"unable to read finalized Binance snapshot at {destination}"
                ) from exc
            if existing_payload != payload:
                raise BinanceStocksError(
                    f"immutable Binance snapshot collision at {destination}"
                )
        return destination
    finally:
        temporary.unlink(missing_ok=True)


def update_binance_product_history(
    existing: pd.DataFrame,
    current: pd.DataFrame,
) -> pd.DataFrame:
    """Append a point-in-time pool observation without erasing state transitions."""
    existing_rows = _normalise_history_frame(
        existing,
        derive_observed_at=True,
    )
    current_rows = _normalise_history_frame(
        current,
        derive_observed_at=True,
        current=True,
    )
    inputs = [frame for frame in (existing_rows, current_rows) if not frame.empty]
    history = (
        pd.concat(inputs, ignore_index=True)
        if inputs
        else _empty_history_frame()
    )
    return (
        history.drop_duplicates(["Symbol", "ObservedAtUtc"], keep="last")
        .sort_values(["Symbol", "ObservedAtUtc"], kind="stable")
        .reset_index(drop=True)
    )


def load_binance_product_history(settings: Settings) -> pd.DataFrame:
    """Load prospective Binance product observations from the configured path."""
    config = settings.section("binance_stocks")
    source = settings.path(
        str(config.get("history_path", "data/binance/binance_products_history.parquet"))
    )
    if not source.exists():
        return _empty_history_frame()

    stored = pd.read_parquet(source)
    history = _normalise_history_frame(stored, derive_observed_at=False)
    observed = history.loc[
        history["Symbol"].notna() & history["ObservedAtUtc"].notna(),
        ["Symbol", "ObservedAtUtc"],
    ]
    if observed.duplicated(keep=False).any():
        raise ValueError("duplicate Binance product history observation")
    return (
        history.sort_values(
            ["Symbol", "ObservedAtUtc"],
            kind="stable",
            na_position="last",
        )
        .reset_index(drop=True)
    )


def summarize_binance_product_history(history: pd.DataFrame) -> dict[str, Any]:
    """Return compact availability and coverage diagnostics for product history."""
    frame = history.copy()
    symbols = (
        frame["Symbol"].astype("string").str.upper()
        if "Symbol" in frame
        else pd.Series(dtype="string")
    )
    if "ObservedAtUtc" in frame:
        observed = pd.to_datetime(frame["ObservedAtUtc"], errors="coerce", utc=True)
    else:
        observed = pd.Series(dtype="datetime64[ns, UTC]")
    valid_observed = observed.dropna()
    first = valid_observed.min() if not valid_observed.empty else None
    latest = valid_observed.max() if not valid_observed.empty else None
    return {
        "history_available": bool(not frame.empty),
        "first_observed_at_utc": first.isoformat() if first is not None else None,
        "latest_observed_at_utc": latest.isoformat() if latest is not None else None,
        "observation_count": int(valid_observed.nunique()),
        "symbol_count": int(symbols.dropna().nunique()),
    }


def normalise_exchange_info(
    payload: dict[str, Any] | list[dict[str, Any]],
    updated_at: datetime | None = None,
) -> pd.DataFrame:
    """Normalise Binance's active-symbol response into the local pool schema."""
    if isinstance(payload, dict):
        rows = payload.get("symbols") or payload.get("data") or []
        if isinstance(rows, dict):
            rows = rows.get("symbols") or rows.get("syms") or []
    else:
        rows = payload
    if not isinstance(rows, list):
        raise ValueError("Binance exchangeInfo response has no symbol list")

    timestamp = _utc_observed_at(
        updated_at or datetime.now(timezone.utc)
    ).isoformat()
    normalised: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        symbol = str(_first(raw, "symbol", "ticker", "s", default="")).strip().upper()
        if not symbol:
            continue
        filters = _filter_values(raw)
        merged = {**filters, **raw}
        tradability = str(
            _first(raw, "tradability", "tradeDirection", "tr", default="NONE")
        ).upper()
        status_info = raw.get("si") if isinstance(raw.get("si"), dict) else {}
        status = str(
            _first(raw, "status", "tradingStatus", default=status_info.get("status", "UNKNOWN"))
        ).upper()
        order_supported = bool(_first(raw, "orderSupported", "os", default=True))
        fractionable = bool(_first(raw, "fractionable", "fr", default=False))
        fractionable_extended = bool(
            _first(raw, "fractionableExtendedHours", "fractionableEh", "fe", default=False)
        )
        extended_session = bool(
            _first(raw, "extendedSession", "es", default=False)
        )
        sessions_value = _first(
            raw,
            "tradingSessions",
            "sessions",
            "supportedSessions",
            default=[],
        )
        if isinstance(sessions_value, str):
            sessions = sessions_value
        elif isinstance(sessions_value, list):
            sessions = "|".join(str(value).upper() for value in sessions_value)
        else:
            sessions = ""
        if not sessions and ("es" in raw or "extendedSession" in raw):
            sessions = "REGULAR|EXTENDED" if extended_session else "REGULAR"
        status_allows_trade = status not in {
            "HALTED",
            "SUSPENDED",
            "DELISTED",
            "CLOSED",
            "NONE",
        }
        normalised.append(
            {
                "Symbol": symbol,
                "BinanceProduct": str(_first(raw, "assetCode", "ac", default=f"EQ_{symbol}")),
                "Name": str(_first(raw, "name", "displayName", "description", default="")),
                "Status": status,
                "Tradability": tradability,
                "OrderSupported": order_supported,
                "CanBuy": order_supported and status_allows_trade and tradability in {"BUY", "BUY_SELL"},
                "CanSell": order_supported and status_allows_trade and tradability in {"SELL", "BUY_SELL"},
                "Fractionable": fractionable,
                "FractionableExtendedHours": fractionable_extended,
                "ExtendedSession": extended_session,
                "MinQuantity": _number(
                    merged,
                    "minQty",
                    "minQuantity",
                    "minOrderQuantity",
                    "mnq",
                    default=0.0,
                ),
                "QuantityStep": _number(
                    merged,
                    "stepSize",
                    "quantityStep",
                    "minQtyIncrement",
                    "ss",
                    default=0.01,
                ),
                "MinNotional": _number(
                    merged,
                    "minNotional",
                    "minOrderValue",
                    "minOrderAmount",
                    "mnn",
                    default=5.0,
                ),
                "Sessions": sessions,
                "BinanceUrl": f"https://www.binance.com/zh-CN/stocks/EQ_{symbol}",
                "PoolUpdatedAtUtc": timestamp,
            }
        )
    if not normalised:
        return pd.DataFrame(columns=POOL_COLUMNS)
    return (
        pd.DataFrame(normalised, columns=POOL_COLUMNS)
        .drop_duplicates("Symbol", keep="last")
        .sort_values("Symbol")
        .reset_index(drop=True)
    )


def normalise_quote(payload: dict[str, Any], symbol: str) -> StockQuote:
    data = payload.get("data", payload)
    if not isinstance(data, dict) or not data:
        raise BinanceStocksError(f"no Binance Stocks quote is available for {symbol}")
    bid = _number(data, "bidPrice", "bid", "bp")
    ask = _number(data, "askPrice", "ask", "ap")
    if bid <= 0 or ask <= 0 or ask < bid:
        raise BinanceStocksError(f"invalid Binance Stocks quote for {symbol}")
    raw_time = _first(data, "transactionTime", "timestamp", "time", "T", "E")
    if raw_time is None:
        timestamp = pd.Timestamp.now(tz="UTC")
    else:
        timestamp = pd.to_datetime(raw_time, unit="ms", utc=True)
    return StockQuote(
        symbol=str(_first(data, "symbol", "s", default=symbol)).upper(),
        bid=bid,
        ask=ask,
        bid_size=_number(data, "bidSize", "bs"),
        ask_size=_number(data, "askSize", "as"),
        timestamp=timestamp,
    )


def estimate_stock_order_fee(notional: float) -> float:
    """Estimate one side using Binance's published Stocks fee schedule."""
    value = max(0.0, float(notional))
    if value == 0:
        return 0.0
    return 0.35 if value <= 350.0 else value * 0.001


def quote_stream_url(symbols: list[str]) -> str:
    unique = list(dict.fromkeys(str(symbol).strip().upper() for symbol in symbols))
    if not unique:
        raise ValueError("at least one stock symbol is required")
    streams = "/".join(f"{symbol}@quote" for symbol in unique)
    if len(unique) == 1:
        return f"wss://nbstream.binance.com/equity/ws/{streams}"
    return f"wss://nbstream.binance.com/equity/stream?streams={streams}"


class BinanceStocksClient:
    """Small official-SAPI client with an explicit live-trading gate."""

    def __init__(
        self,
        api_key: str | None = None,
        api_secret: str | None = None,
        base_url: str = "https://api.binance.com",
        public_base_url: str = "https://www.binance.com",
        recv_window_ms: int = 5_000,
        timeout_seconds: int = 20,
        allow_trading: bool = False,
        session: requests.Session | None = None,
    ) -> None:
        self.api_key = api_key or os.environ.get("BINANCE_API_KEY", "")
        self.api_secret = api_secret or os.environ.get("BINANCE_API_SECRET", "")
        self.base_url = base_url.rstrip("/")
        self.public_base_url = public_base_url.rstrip("/")
        self.recv_window_ms = int(recv_window_ms)
        self.timeout_seconds = int(timeout_seconds)
        self.allow_trading = bool(allow_trading)
        self.session = session or requests.Session()

    @classmethod
    def from_settings(cls, settings: Settings, allow_trading: bool = False):
        config = settings.section("binance_stocks")
        return cls(
            base_url=str(config.get("base_url", "https://api.binance.com")),
            public_base_url=str(config.get("public_base_url", "https://www.binance.com")),
            recv_window_ms=int(config.get("recv_window_ms", 5_000)),
            timeout_seconds=int(config.get("timeout_seconds", 20)),
            allow_trading=allow_trading,
        )

    def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        signed: bool = False,
        api_key_required: bool = True,
        base_url: str | None = None,
    ) -> Any:
        query = {key: value for key, value in (params or {}).items() if value is not None}
        headers: dict[str, str] = {}
        if api_key_required:
            if not self.api_key:
                raise BinanceStocksError(
                    "BINANCE_API_KEY is required for Binance Stocks market/account endpoints"
                )
            headers["X-MBX-APIKEY"] = self.api_key
        if signed:
            if not self.api_secret:
                raise BinanceStocksError("BINANCE_API_SECRET is required for signed requests")
            query["recvWindow"] = self.recv_window_ms
            query["timestamp"] = int(time.time() * 1000)
            encoded = urlencode(query)
            query["signature"] = hmac.new(
                self.api_secret.encode("utf-8"),
                encoded.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
        response = self.session.request(
            method.upper(),
            f"{(base_url or self.base_url).rstrip('/')}{path}",
            params=query,
            headers=headers,
            timeout=self.timeout_seconds,
        )
        if not response.ok:
            try:
                detail = response.json()
            except ValueError:
                detail = response.text
            raise BinanceStocksError(
                f"Binance Stocks API {response.status_code}: {detail}"
            )
        if not response.content:
            return {}
        return response.json()

    def exchange_info(self, symbol: str | None = None) -> dict[str, Any]:
        return self._request(
            "GET",
            "/bapi/equity/v2/public/equity/symbol/get-exchange-info",
            {"assetCode": f"EQ_{symbol.upper()}" if symbol else None},
            api_key_required=False,
            base_url=self.public_base_url,
        )

    def latest_quote(self, symbol: str) -> StockQuote:
        payload = self._request(
            "GET",
            "/sapi/v1/equity/market/quote",
            {"symbol": symbol.upper()},
            api_key_required=True,
        )
        return normalise_quote(payload, symbol)

    def place_order(self, **params: Any) -> dict[str, Any]:
        if not self.allow_trading:
            raise BinanceStocksError(
                "live Binance Stocks trading is disabled; use paper mode until explicitly enabled"
            )
        return self._request(
            "POST",
            "/sapi/v1/equity/order/place",
            params,
            signed=True,
        )

    def cancel_order(self, order_id: str) -> dict[str, Any]:
        if not self.allow_trading:
            raise BinanceStocksError("live Binance Stocks trading is disabled")
        return self._request(
            "POST",
            "/sapi/v1/equity/order/cancel",
            {"orderId": order_id},
            signed=True,
        )

    def cancel_all_orders(self) -> dict[str, Any]:
        if not self.allow_trading:
            raise BinanceStocksError("live Binance Stocks trading is disabled")
        return self._request(
            "POST",
            "/sapi/v1/equity/order/cancel-all",
            signed=True,
        )

    def open_orders(self) -> list[dict[str, Any]]:
        payload = self._request(
            "GET",
            "/sapi/v1/equity/order/open-orders",
            signed=True,
        )
        if isinstance(payload, list):
            return payload
        return list(payload.get("rows") or payload.get("data") or [])

    def order_detail(self, order_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            "/sapi/v1/equity/order/detail",
            {"orderId": order_id},
            signed=True,
        )

    def create_or_renew_listen_key(self) -> str:
        payload = self._request(
            "POST",
            "/sapi/v1/equity/listenKey",
            api_key_required=True,
        )
        listen_key = str(payload.get("listenKey") or "")
        if not listen_key:
            raise BinanceStocksError("Binance returned no Stocks listenKey")
        return listen_key


def refresh_binance_stock_pool(
    settings: Settings,
    client: BinanceStocksClient | None = None,
    observed_at: datetime | None = None,
) -> pd.DataFrame:
    config = settings.section("binance_stocks")
    adapter = client or BinanceStocksClient.from_settings(settings)
    observation = _utc_observed_at(observed_at or datetime.now(timezone.utc))
    payload = adapter.exchange_info()
    archive_exchange_info_snapshot(settings, payload, observation)
    frame = normalise_exchange_info(payload, observation)
    if frame.empty:
        raise BinanceStocksError("Binance returned an empty Stocks trading universe")
    destination = settings.path(
        str(config.get("universe_path", "data/binance/stocks_universe.csv"))
    )
    _atomic_write(destination, lambda temporary: frame.to_csv(temporary, index=False, encoding="utf-8-sig"))

    history_destination = settings.path(
        str(config.get("history_path", "data/binance/binance_products_history.parquet"))
    )
    existing = load_binance_product_history(settings)
    history = update_binance_product_history(existing, frame)
    _atomic_write(history_destination, lambda temporary: history.to_parquet(temporary, index=False))
    return frame


def load_binance_stock_pool(settings: Settings) -> pd.DataFrame:
    config = settings.section("binance_stocks")
    source = settings.path(
        str(config.get("universe_path", "data/binance/stocks_universe.csv"))
    )
    if not source.exists():
        return pd.DataFrame(columns=POOL_COLUMNS)
    frame = pd.read_csv(source)
    for column in POOL_COLUMNS:
        if column not in frame:
            frame[column] = pd.NA
    frame["Symbol"] = frame["Symbol"].astype(str).str.upper()
    frame["CanBuy"] = frame["CanBuy"].astype("boolean").fillna(False)
    frame["CanSell"] = frame["CanSell"].astype("boolean").fillna(False)
    for column in (
        "OrderSupported",
        "Fractionable",
        "FractionableExtendedHours",
        "ExtendedSession",
    ):
        frame[column] = frame[column].astype("boolean").fillna(False)
    return frame[POOL_COLUMNS].drop_duplicates("Symbol", keep="last")


def merge_binance_stock_pool(
    ranking: pd.DataFrame,
    pool: pd.DataFrame,
    require_buyable: bool,
) -> pd.DataFrame:
    result = ranking.copy()
    if pool.empty:
        result["BinanceProduct"] = result["Symbol"].map(lambda value: f"EQ_{value}")
        result["BinanceTradability"] = "UNKNOWN"
        result["BinanceCanBuy"] = False
        result["BinanceUrl"] = result["Symbol"].map(
            lambda value: f"https://www.binance.com/zh-CN/stocks/EQ_{value}"
        )
        result["binance_pool_available"] = False
        if require_buyable:
            raise BinanceStocksError(
                "Binance Stocks pool cache is missing; run 'pulsestock binance-pool' "
                "with BINANCE_API_KEY before producing a tradable ranking"
            )
        return result

    columns = [
        "Symbol",
        "BinanceProduct",
        "Tradability",
        "CanBuy",
        "CanSell",
        "MinQuantity",
        "QuantityStep",
        "MinNotional",
        "Sessions",
        "BinanceUrl",
        "PoolUpdatedAtUtc",
    ]
    result = result.merge(pool[columns], on="Symbol", how="left")
    result = result.rename(
        columns={
            "Tradability": "BinanceTradability",
            "CanBuy": "BinanceCanBuy",
            "CanSell": "BinanceCanSell",
        }
    )
    result["binance_pool_available"] = True
    result["BinanceCanBuy"] = result["BinanceCanBuy"].astype("boolean").fillna(False)
    if require_buyable:
        result = result.loc[result["BinanceCanBuy"]].copy()
    return result.reset_index(drop=True)
