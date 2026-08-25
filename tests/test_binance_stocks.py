from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone

import pandas as pd
import pytest

import pulsestock.binance_stocks as binance_stocks
from pulsestock.binance_stocks import (
    BinanceStocksClient,
    BinanceStocksError,
    HISTORY_COLUMNS,
    archive_exchange_info_snapshot,
    estimate_stock_order_fee,
    normalise_exchange_info,
    normalise_quote,
    quote_stream_url,
    refresh_binance_stock_pool,
    update_binance_product_history,
)
from pulsestock.config import Settings


class FakeExchangeInfoClient:
    """Offline exchange-info source used to prove refresh persistence behavior."""

    api_key = "fake-api-key"
    api_secret = "fake-api-secret"

    def __init__(self, payload):
        self.payload = payload
        self.calls = 0

    def exchange_info(self):
        self.calls += 1
        return self.payload


class RecordingSession:
    """HTTP boundary double that returns a complete successful JSON response."""

    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append({"method": method, "url": url, **kwargs})
        payload = self.payload

        class Response:
            ok = True
            status_code = 200
            content = b"{}"
            text = "{}"

            @staticmethod
            def json():
                return payload

        return Response()


def _settings(tmp_path, *, history_path=None):
    binance_values = {"universe_path": "data/binance/stocks_universe.csv"}
    if history_path is not None:
        binance_values["history_path"] = history_path
    return Settings(
        root=tmp_path,
        values={
            "project": {"execution_enabled": False},
            "binance_stocks": binance_values,
        },
    )


def _exchange_info_payload(tradability="BUY_SELL"):
    return {
        "symbols": [
            {
                "symbol": "AAPL",
                "name": "Apple Inc.",
                "status": "TRADING",
                "tradability": tradability,
                "tradingSessions": ["RTH"],
                "filters": [
                    {"filterType": "LOT_SIZE", "minQty": "0.01", "stepSize": "0.01"},
                    {"filterType": "MIN_NOTIONAL", "minNotional": "5"},
                ],
            }
        ]
    }


def test_refresh_archives_exact_payload_and_writes_current_and_history(tmp_path):
    """Fails if refresh skips the immutable raw snapshot or either derived store."""
    observed_at = datetime(2026, 8, 15, 9, 10, 11, tzinfo=timezone.utc)
    payload = _exchange_info_payload()
    client = FakeExchangeInfoClient(payload)

    result = refresh_binance_stock_pool(_settings(tmp_path), client, observed_at)

    assert list(result["Symbol"]) == ["AAPL"]
    assert client.calls == 1
    snapshot = (
        tmp_path
        / "data/binance/stocks/raw/exchange_info/20260815T091011Z.json.gz"
    )
    assert snapshot.exists()
    with gzip.open(snapshot, "rt", encoding="utf-8") as handle:
        archived_text = handle.read()
    assert json.loads(archived_text) == payload
    assert not any(
        secret in archived_text
        for secret in ("api_key", "api_secret", "X-MBX-APIKEY", "fake-api-key", "fake-api-secret")
    )
    current_path = tmp_path / "data/binance/stocks_universe.csv"
    history_path = tmp_path / "data/binance/binance_products_history.parquet"
    assert current_path.exists()
    assert history_path.exists()
    assert list(pd.read_csv(current_path)["Symbol"]) == ["AAPL"]
    history = pd.read_parquet(history_path)
    assert history.loc[0, "Symbol"] == "AAPL"
    assert pd.Timestamp(history.loc[0, "ObservedAtUtc"]) == pd.Timestamp(observed_at)
    assert result.loc[0, "PoolUpdatedAtUtc"] == observed_at.isoformat()


def test_history_deduplicates_exact_observations_but_preserves_later_state_change():
    """Fails if history collapses all symbol rows or retains exact duplicates."""
    first_seen = datetime(2026, 8, 15, 9, tzinfo=timezone.utc)
    later_seen = datetime(2026, 8, 16, 9, tzinfo=timezone.utc)
    first = normalise_exchange_info(_exchange_info_payload(), first_seen)
    duplicate = normalise_exchange_info(_exchange_info_payload(), first_seen)
    later = normalise_exchange_info(_exchange_info_payload("SELL"), later_seen)

    deduplicated = update_binance_product_history(first, duplicate)
    history = update_binance_product_history(deduplicated, later)

    assert len(deduplicated) == 1
    assert list(history["ObservedAtUtc"]) == [
        pd.Timestamp(first_seen),
        pd.Timestamp(later_seen),
    ]
    assert list(history["CanBuy"].astype(bool)) == [True, False]


def test_snapshot_collision_is_idempotent_only_for_the_identical_payload(tmp_path):
    """Fails if a finalized raw snapshot can be overwritten after publication."""
    observed_at = datetime(2026, 8, 15, 9, 10, 11, tzinfo=timezone.utc)
    first_payload = {"symbols": [], "revision": "first"}
    destination = archive_exchange_info_snapshot(_settings(tmp_path), first_payload, observed_at)
    published_bytes = destination.read_bytes()

    assert archive_exchange_info_snapshot(_settings(tmp_path), first_payload, observed_at) == destination
    assert destination.read_bytes() == published_bytes
    with pytest.raises(BinanceStocksError, match="snapshot collision"):
        archive_exchange_info_snapshot(
            _settings(tmp_path), {"symbols": [], "revision": "second"}, observed_at
        )
    assert destination.read_bytes() == published_bytes
    with gzip.open(destination, "rt", encoding="utf-8") as handle:
        assert json.load(handle) == first_payload


def test_refresh_rejects_naive_observation_before_calling_fake_client(tmp_path):
    """Fails if an ambiguous refresh can fetch or publish artifacts before rejection."""
    client = FakeExchangeInfoClient(_exchange_info_payload())

    with pytest.raises(ValueError, match="timezone-aware"):
        refresh_binance_stock_pool(
            _settings(tmp_path), client, datetime(2026, 8, 15, 9, 10, 11)
        )

    assert client.calls == 0
    assert not (tmp_path / "data/binance/stocks/raw/exchange_info").exists()
    assert not (tmp_path / "data/binance/stocks_universe.csv").exists()
    assert not (tmp_path / "data/binance/binance_products_history.parquet").exists()


def test_history_uses_current_row_for_differing_exact_observation():
    """Fails if exact-observation merge precedence changes from current to existing."""
    observed_at = datetime(2026, 8, 15, 9, tzinfo=timezone.utc)
    existing = normalise_exchange_info(_exchange_info_payload(), observed_at)
    current = normalise_exchange_info(_exchange_info_payload("SELL"), observed_at)

    history = update_binance_product_history(existing, current)

    assert len(history) == 1
    assert not bool(history.loc[0, "CanBuy"])


def test_missing_history_is_typed_and_unavailable(tmp_path):
    history = binance_stocks.load_binance_product_history(_settings(tmp_path))

    assert history.empty
    assert list(history.columns) == HISTORY_COLUMNS
    assert str(history["ObservedAtUtc"].dtype) == "datetime64[ns, UTC]"
    assert str(history["CanBuy"].dtype) == "boolean"
    assert binance_stocks.summarize_binance_product_history(history) == {
        "history_available": False,
        "first_observed_at_utc": None,
        "latest_observed_at_utc": None,
        "observation_count": 0,
        "symbol_count": 0,
    }


def test_configured_history_path_is_used_by_load_and_refresh(tmp_path):
    configured_path = "synthetic/history/custom.parquet"
    settings = _settings(tmp_path, history_path=configured_path)
    observed_at = datetime(2026, 8, 15, 9, 10, 11, tzinfo=timezone.utc)

    refresh_binance_stock_pool(
        settings,
        FakeExchangeInfoClient(_exchange_info_payload()),
        observed_at,
    )

    destination = tmp_path / configured_path
    default_destination = tmp_path / "data/binance/binance_products_history.parquet"
    assert destination.exists()
    assert not default_destination.exists()
    loaded = binance_stocks.load_binance_product_history(settings)
    assert list(loaded["Symbol"]) == ["AAPL"]
    assert loaded.loc[0, "ObservedAtUtc"] == pd.Timestamp(observed_at)


def test_refresh_preserves_prospective_buyability_transition(tmp_path):
    settings = _settings(tmp_path)
    first_seen = datetime(2026, 8, 15, 9, tzinfo=timezone.utc)
    later_seen = datetime(2026, 8, 16, 9, tzinfo=timezone.utc)

    refresh_binance_stock_pool(
        settings,
        FakeExchangeInfoClient(_exchange_info_payload("BUY_SELL")),
        first_seen,
    )
    refresh_binance_stock_pool(
        settings,
        FakeExchangeInfoClient(_exchange_info_payload("SELL")),
        later_seen,
    )

    history = binance_stocks.load_binance_product_history(settings)
    assert list(history["ObservedAtUtc"]) == [
        pd.Timestamp(first_seen),
        pd.Timestamp(later_seen),
    ]
    assert list(history["CanBuy"].astype(bool)) == [True, False]


def test_refresh_same_payload_and_timestamp_is_idempotent(tmp_path):
    settings = _settings(tmp_path)
    observed_at = datetime(2026, 8, 15, 9, 10, 11, tzinfo=timezone.utc)
    payload = _exchange_info_payload()

    refresh_binance_stock_pool(settings, FakeExchangeInfoClient(payload), observed_at)
    refresh_binance_stock_pool(settings, FakeExchangeInfoClient(payload), observed_at)

    history = binance_stocks.load_binance_product_history(settings)
    assert len(history) == 1
    assert history.loc[0, "ObservedAtUtc"] == pd.Timestamp(observed_at)


def test_load_rejects_duplicate_symbol_and_observation_rows(tmp_path):
    settings = _settings(tmp_path)
    destination = tmp_path / "data/binance/binance_products_history.parquet"
    observation = pd.Timestamp("2026-08-15T09:00:00Z")
    duplicate = pd.DataFrame(
        {
            "Symbol": ["aapl", "AAPL"],
            "ObservedAtUtc": [observation, observation],
        }
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    duplicate.to_parquet(destination, index=False)

    with pytest.raises(ValueError, match="duplicate"):
        binance_stocks.load_binance_product_history(settings)


@pytest.mark.parametrize(
    ("raw_timestamp", "message"),
    [
        (pd.Timestamp("2026-08-15T09:00:00"), "timezone-aware"),
        ("not-a-timestamp", "invalid"),
    ],
)
def test_load_rejects_naive_or_invalid_stored_timestamps(tmp_path, raw_timestamp, message):
    settings = _settings(tmp_path)
    destination = tmp_path / "data/binance/binance_products_history.parquet"
    stored = pd.DataFrame({"Symbol": ["AAPL"], "ObservedAtUtc": [raw_timestamp]})
    destination.parent.mkdir(parents=True, exist_ok=True)
    stored.to_parquet(destination, index=False)

    with pytest.raises(ValueError, match=message):
        binance_stocks.load_binance_product_history(settings)


def test_load_adds_missing_history_columns_and_sorts_normalized_rows(tmp_path):
    settings = _settings(tmp_path)
    destination = tmp_path / "data/binance/binance_products_history.parquet"
    stored = pd.DataFrame(
        {
            "Symbol": ["msft", "aapl"],
            "ObservedAtUtc": [
                pd.Timestamp("2026-08-16T09:00:00Z"),
                pd.Timestamp("2026-08-15T09:00:00Z"),
            ],
            "CanBuy": [False, True],
        }
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    stored.to_parquet(destination, index=False)

    loaded = binance_stocks.load_binance_product_history(settings)

    assert list(loaded.columns) == HISTORY_COLUMNS
    assert list(loaded["Symbol"]) == ["AAPL", "MSFT"]
    assert loaded["Name"].isna().all()
    assert list(loaded["CanBuy"].astype(bool)) == [True, False]


def test_history_diagnostics_report_time_and_symbol_coverage(tmp_path):
    settings = _settings(tmp_path)
    destination = tmp_path / "data/binance/binance_products_history.parquet"
    first = pd.Timestamp("2026-08-15T09:00:00Z")
    latest = pd.Timestamp("2026-08-16T09:00:00Z")
    stored = pd.DataFrame(
        {
            "Symbol": ["aapl", "msft", "aapl"],
            "ObservedAtUtc": [first, first, latest],
        }
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    stored.to_parquet(destination, index=False)

    diagnostics = binance_stocks.summarize_binance_product_history(
        binance_stocks.load_binance_product_history(settings)
    )

    assert diagnostics == {
        "history_available": True,
        "first_observed_at_utc": first.isoformat(),
        "latest_observed_at_utc": latest.isoformat(),
        "observation_count": 2,
        "symbol_count": 2,
    }


def test_normalise_exchange_info_builds_plain_ticker_pool():
    payload = {
        "symbols": [
            {
                "symbol": "AAPL",
                "name": "Apple Inc.",
                "status": "TRADING",
                "tradability": "BUY_SELL",
                "tradingSessions": ["RTH", "EXTENDED", "24H"],
                "filters": [
                    {
                        "filterType": "LOT_SIZE",
                        "minQty": "0.01",
                        "stepSize": "0.01",
                    },
                    {
                        "filterType": "MIN_NOTIONAL",
                        "minNotional": "5",
                    },
                ],
            }
        ]
    }
    result = normalise_exchange_info(payload)
    row = result.iloc[0]
    assert row["Symbol"] == "AAPL"
    assert row["BinanceProduct"] == "EQ_AAPL"
    assert bool(row["CanBuy"])
    assert row["QuantityStep"] == pytest.approx(0.01)
    assert row["MinNotional"] == pytest.approx(5.0)


def test_normalise_exchange_info_parses_official_public_bapi_fields():
    """Fails if the API-free Binance website payload is mistaken for SAPI exchangeInfo."""
    payload = {
        "code": "000000",
        "success": True,
        "data": {
            "tz": "UTC",
            "syms": [
                {
                    "s": "AAPL",
                    "ac": "EQ_AAPL",
                    "tr": "BUY_SELL",
                    "os": True,
                    "fr": True,
                    "fe": True,
                    "es": True,
                    "mno": 200,
                    "ts": "0.01",
                    "ss": "0.000000001",
                    "mnq": None,
                    "mxq": "1000000.000000000",
                    "mnn": "5.00000000",
                    "mxn": "1000000.00000000",
                }
            ],
        },
    }

    row = normalise_exchange_info(payload).iloc[0]

    assert row["Symbol"] == "AAPL"
    assert row["BinanceProduct"] == "EQ_AAPL"
    assert row["Tradability"] == "BUY_SELL"
    assert bool(row["OrderSupported"])
    assert bool(row["CanBuy"])
    assert bool(row["Fractionable"])
    assert bool(row["ExtendedSession"])
    assert row["QuantityStep"] == pytest.approx(0.000000001)
    assert row["MinNotional"] == pytest.approx(5.0)
    assert row["Sessions"] == "REGULAR|EXTENDED"


def test_exchange_info_uses_public_binance_website_endpoint_without_api_key():
    """Fails if refreshing the website stock pool still demands a Binance API key."""
    payload = {"code": "000000", "success": True, "data": {"tz": "UTC", "syms": []}}
    session = RecordingSession(payload)
    client = BinanceStocksClient(api_key="", api_secret="", session=session)

    assert client.exchange_info() == payload
    assert session.calls == [
        {
            "method": "GET",
            "url": "https://www.binance.com/bapi/equity/v2/public/equity/symbol/get-exchange-info",
            "params": {},
            "headers": {},
            "timeout": 20,
        }
    ]


def test_quote_and_published_fee_schedule():
    quote = normalise_quote(
        {
            "symbol": "AAPL",
            "bidPrice": "199.90",
            "askPrice": "200.10",
            "bidSize": "12",
            "askSize": "10",
            "timestamp": 1_720_000_000_000,
        },
        "AAPL",
    )
    assert quote.mid == pytest.approx(200.0)
    assert quote.spread_bps == pytest.approx(10.0)
    assert quote.timestamp == pd.Timestamp(1_720_000_000_000, unit="ms", tz="UTC")
    assert estimate_stock_order_fee(100) == pytest.approx(0.35)
    assert estimate_stock_order_fee(400) == pytest.approx(0.40)


def test_live_order_is_blocked_by_default():
    client = BinanceStocksClient(api_key="x", api_secret="y", allow_trading=False)
    with pytest.raises(BinanceStocksError, match="disabled"):
        client.place_order(
            symbol="AAPL",
            side="BUY",
            orderType="LIMIT",
            price="200.00",
            quantity="1",
            tradingSession="RTH",
        )


def test_quote_stream_url_uses_plain_tickers():
    assert quote_stream_url(["AAPL"]).endswith("/ws/AAPL@quote")
    combined = quote_stream_url(["AAPL", "NVDA"])
    assert "AAPL@quote/NVDA@quote" in combined
    assert "EQ_" not in combined
