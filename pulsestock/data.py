from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable
import time
from urllib.parse import quote

import pandas as pd
import requests


PRICE_COLUMNS = ["Date", "Symbol", "Open", "High", "Low", "Close", "AdjClose", "Volume"]


def _normalise_yfinance_frame(frame: pd.DataFrame, symbols: list[str]) -> pd.DataFrame:
    if frame.empty:
        raise RuntimeError("data provider returned no rows")

    rows: list[pd.DataFrame] = []
    if isinstance(frame.columns, pd.MultiIndex):
        level0 = set(frame.columns.get_level_values(0))
        ticker_first = bool(set(symbols) & level0)
        for symbol in symbols:
            try:
                part = frame[symbol].copy() if ticker_first else frame.xs(symbol, axis=1, level=1)
            except KeyError:
                continue
            part["Symbol"] = symbol
            rows.append(part.reset_index())
    else:
        part = frame.copy()
        part["Symbol"] = symbols[0]
        rows.append(part.reset_index())

    if not rows:
        raise RuntimeError("none of the requested symbols were returned")

    result = pd.concat(rows, ignore_index=True)
    result = result.rename(
        columns={
            "Datetime": "Date",
            "Adj Close": "AdjClose",
        }
    )
    if "AdjClose" not in result.columns:
        result["AdjClose"] = result["Close"]
    missing = [column for column in PRICE_COLUMNS if column not in result.columns]
    if missing:
        raise ValueError(f"provider data is missing columns: {missing}")
    result = result[PRICE_COLUMNS].copy()
    result["Date"] = pd.to_datetime(result["Date"], utc=True).dt.tz_localize(None)
    result["Symbol"] = result["Symbol"].astype(str).str.upper()
    for column in ("Open", "High", "Low", "Close", "AdjClose", "Volume"):
        result[column] = pd.to_numeric(result[column], errors="coerce")
    adjustment = result["AdjClose"] / result["Close"].replace(0, pd.NA)
    for column in ("Open", "High", "Low"):
        result[column] = result[column] * adjustment
    result["Close"] = result["AdjClose"]
    return result.dropna(subset=["Date", "Symbol", "Close"]).sort_values(
        ["Date", "Symbol"]
    )


def import_price_file(input_path: str | Path, output_path: str | Path) -> pd.DataFrame:
    source = Path(input_path)
    if not source.exists():
        raise FileNotFoundError(f"input price file not found: {source}")
    if source.suffix.lower() in {".parquet", ".pq"}:
        frame = pd.read_parquet(source)
    elif source.suffix.lower() == ".csv":
        frame = pd.read_csv(source)
    else:
        raise ValueError("input price file must be CSV or Parquet")

    aliases = {
        "date": "Date",
        "datetime": "Date",
        "symbol": "Symbol",
        "ticker": "Symbol",
        "open": "Open",
        "high": "High",
        "low": "Low",
        "close": "Close",
        "adjclose": "AdjClose",
        "adj close": "AdjClose",
        "adjusted_close": "AdjClose",
        "volume": "Volume",
    }
    frame = frame.rename(
        columns={
            column: aliases.get(str(column).strip().lower(), column)
            for column in frame.columns
        }
    )
    if "AdjClose" not in frame.columns and "Close" in frame.columns:
        frame["AdjClose"] = frame["Close"]
    missing = [column for column in PRICE_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"input price file is missing columns: {missing}")
    result = frame[PRICE_COLUMNS].copy()
    result["Date"] = pd.to_datetime(result["Date"], utc=True).dt.tz_localize(None)
    result["Symbol"] = result["Symbol"].astype(str).str.strip().str.upper()
    for column in ("Open", "High", "Low", "Close", "AdjClose", "Volume"):
        result[column] = pd.to_numeric(result[column], errors="coerce")
    result = (
        result.dropna(subset=["Date", "Symbol", "Close"])
        .drop_duplicates(["Symbol", "Date"], keep="last")
        .sort_values(["Date", "Symbol"])
    )
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    result.to_parquet(destination, index=False)
    return result


def download_yahoo_prices(
    symbols: Iterable[str],
    start: str,
    end: str | None,
    output_path: str | Path,
    batch_size: int = 12,
    maximum_attempts: int = 3,
) -> pd.DataFrame:
    unique_symbols = list(dict.fromkeys(str(symbol).upper() for symbol in symbols))
    if not unique_symbols:
        raise ValueError("the symbol universe is empty")

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    completed: list[pd.DataFrame] = []
    failures: list[str] = []

    start_timestamp = int(
        datetime.combine(pd.Timestamp(start).date(), datetime.min.time(), tzinfo=timezone.utc).timestamp()
    )
    end_date = pd.Timestamp(end).date() if end else date.today() + timedelta(days=1)
    end_timestamp = int(
        datetime.combine(end_date, datetime.min.time(), tzinfo=timezone.utc).timestamp()
    )

    def fetch_symbol(symbol: str) -> pd.DataFrame:
        last_error: Exception | None = None
        for attempt in range(1, maximum_attempts + 1):
            try:
                response = requests.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
                    params={
                        "period1": start_timestamp,
                        "period2": end_timestamp,
                        "interval": "1d",
                        "events": "history",
                        "includeAdjustedClose": "true",
                    },
                    headers={"User-Agent": "Mozilla/5.0 PulseStock/0.1"},
                    timeout=(5, 20),
                )
                response.raise_for_status()
                payload = response.json()
                chart = payload.get("chart", {})
                if chart.get("error"):
                    raise RuntimeError(str(chart["error"]))
                results = chart.get("result") or []
                if not results:
                    raise RuntimeError("Yahoo returned no chart result")
                result = results[0]
                timestamps = result.get("timestamp") or []
                quote_rows = (result.get("indicators", {}).get("quote") or [{}])[0]
                adjusted_rows = (result.get("indicators", {}).get("adjclose") or [{}])[0]
                if not timestamps:
                    raise RuntimeError("Yahoo returned no daily rows")
                closes = quote_rows.get("close") or [None] * len(timestamps)
                adjusted = adjusted_rows.get("adjclose") or closes
                frame = pd.DataFrame(
                    {
                        "Date": pd.to_datetime(timestamps, unit="s", utc=True).tz_localize(None).normalize(),
                        "Symbol": symbol,
                        "Open": quote_rows.get("open"),
                        "High": quote_rows.get("high"),
                        "Low": quote_rows.get("low"),
                        "Close": closes,
                        "AdjClose": adjusted,
                        "Volume": quote_rows.get("volume"),
                    }
                )
                return _normalise_yfinance_frame(frame.set_index("Date"), [symbol])
            except (requests.RequestException, ValueError, KeyError, RuntimeError) as exc:
                last_error = exc
                if attempt < maximum_attempts:
                    time.sleep(min(2 * attempt, 5))
        raise RuntimeError(f"{symbol}: {last_error}")

    worker_count = max(1, min(int(batch_size), 8, len(unique_symbols)))
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {executor.submit(fetch_symbol, symbol): symbol for symbol in unique_symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                completed.append(future.result())
            except RuntimeError:
                failures.append(symbol)

    if not completed:
        raise RuntimeError(
            "Yahoo returned no rows through its chart API. Check the network/proxy, "
            "retry later, or import a licensed OHLCV parquet/CSV dataset."
        )
    result = pd.concat(completed, ignore_index=True)
    if destination.exists():
        previous = pd.read_parquet(destination)
        result = pd.concat([previous, result], ignore_index=True)
        result = result.drop_duplicates(["Symbol", "Date"], keep="last")
    result = result.loc[
        result["Date"].ge(pd.Timestamp(start))
        & result["Symbol"].isin(unique_symbols)
    ].copy()
    result = result.sort_values(["Date", "Symbol"]).reset_index(drop=True)
    result.to_parquet(destination, index=False)
    if failures:
        failure_path = destination.with_suffix(".failed.txt")
        failure_path.write_text("\n".join(failures), encoding="utf-8")
    return result


def load_prices(path: str | Path) -> pd.DataFrame:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(
            f"price dataset not found: {source}. Run 'pulsestock download' first."
        )
    frame = pd.read_parquet(source)
    missing = [column for column in PRICE_COLUMNS if column not in frame.columns]
    if missing:
        raise ValueError(f"price dataset is missing columns: {missing}")
    frame = frame[PRICE_COLUMNS].copy()
    frame["Date"] = pd.to_datetime(frame["Date"])
    frame["Symbol"] = frame["Symbol"].astype(str).str.upper()
    return frame.sort_values(["Symbol", "Date"]).drop_duplicates(
        ["Symbol", "Date"], keep="last"
    )


def validate_prices(
    frame: pd.DataFrame,
    minimum_history_rows: int,
    benchmark: str,
) -> dict[str, object]:
    counts = frame.groupby("Symbol", observed=True).size().sort_values()
    eligible = counts[counts >= minimum_history_rows].index.tolist()
    rejected = counts[counts < minimum_history_rows].to_dict()
    if benchmark.upper() not in counts.index:
        raise ValueError(f"benchmark {benchmark} is missing from the dataset")
    if len(eligible) < 20:
        raise ValueError(
            f"only {len(eligible)} symbols have sufficient history; at least 20 are required"
        )
    return {
        "as_of": frame["Date"].max().date().isoformat(),
        "rows": int(len(frame)),
        "symbols": int(frame["Symbol"].nunique()),
        "eligible_symbols": eligible,
        "rejected_symbols": rejected,
    }


def today_iso() -> str:
    return date.today().isoformat()
