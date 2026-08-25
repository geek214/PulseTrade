"""Deterministic, offline issuer and security master normalization."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import pandas as pd


SEC_COMPANY_TICKERS_URI = "https://www.sec.gov/files/company_tickers.json"
ISSUER_COLUMNS = ["IssuerId", "CIK", "IssuerName", "ObservedAtUtc", "KnownAtUtc", "SourceUri"]
SECURITY_COLUMNS = [
    "SecurityId",
    "IssuerId",
    "Symbol",
    "Exchange",
    "SecurityType",
    "SecurityTypeConfidence",
    "IsADR",
    "IsBenchmark",
    "ObservedAtUtc",
]
_CANONICAL_IVV_COLUMNS = {"UniverseRank", "Symbol", "Name", "Sector", "Weight"}


def _utc_timestamp(observed_at: datetime) -> pd.Timestamp:
    timestamp = pd.Timestamp(observed_at)
    if timestamp.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware")
    return timestamp.tz_convert(timezone.utc)


def _normalise_symbol(value: Any) -> str:
    symbol = "" if value is None or pd.isna(value) else str(value).strip().upper().replace(".", "-")
    if not symbol:
        raise ValueError("security symbol must not be blank")
    return symbol


def _normalise_cik(value: Any) -> str:
    raw = str(value).strip()
    if not re.fullmatch(r"\d+", raw):
        raise ValueError(f"CIK must contain only digits: {value!r}")
    return raw.zfill(10)


def _normalise_exchange(value: Any) -> str:
    exchange = "" if value is None or pd.isna(value) else str(value).strip().upper()
    return exchange if exchange and exchange != "-" else "UNKNOWN"


def _known_exchange(value: Any) -> str | None:
    exchange = _normalise_exchange(value)
    return None if exchange == "UNKNOWN" else exchange


def _value(row: pd.Series, column: str, default: Any = None) -> Any:
    return row[column] if column in row.index else default


def _empty_issuers() -> pd.DataFrame:
    return pd.DataFrame(columns=ISSUER_COLUMNS)


def _empty_securities() -> pd.DataFrame:
    return pd.DataFrame(columns=SECURITY_COLUMNS)


def normalise_sec_company_tickers(
    payload: dict[str, Any], observed_at: datetime
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Normalize the SEC ticker map into stable issuer and security facts."""
    observed = _utc_timestamp(observed_at)
    records = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(records, dict):
        raise ValueError("SEC company tickers payload must be a dictionary")

    by_symbol: dict[str, dict[str, Any]] = {}
    issuer_names: dict[str, set[str]] = {}
    for record in records.values():
        if not isinstance(record, dict):
            continue
        symbol = _normalise_symbol(record.get("ticker"))
        cik = _normalise_cik(record.get("cik_str"))
        existing = by_symbol.get(symbol)
        if existing is not None and existing["CIK"] != cik:
            raise ValueError(f"contradictory CIK mappings for normalized ticker {symbol}")
        title = str(record.get("title") or "").strip()
        by_symbol[symbol] = {"CIK": cik, "IssuerName": title}
        issuer_names.setdefault(cik, set()).add(title)

    issuer_rows = [
        {
            "IssuerId": f"CIK:{cik}",
            "CIK": cik,
            "IssuerName": min(names),
            "ObservedAtUtc": observed,
            "KnownAtUtc": observed,
            "SourceUri": SEC_COMPANY_TICKERS_URI,
        }
        for cik, names in issuer_names.items()
    ]
    security_rows = [
        {
            "SecurityId": f"US:UNKNOWN:{symbol}",
            "IssuerId": f"CIK:{fact['CIK']}",
            "Symbol": symbol,
            "Exchange": "UNKNOWN",
            "SecurityType": "UNKNOWN",
            "SecurityTypeConfidence": 0.0,
            "IsADR": pd.NA,
            "IsBenchmark": False,
            "ObservedAtUtc": observed,
        }
        for symbol, fact in by_symbol.items()
    ]
    issuers = pd.DataFrame(issuer_rows, columns=ISSUER_COLUMNS).sort_values("IssuerId").reset_index(drop=True)
    securities = pd.DataFrame(security_rows, columns=SECURITY_COLUMNS).sort_values("Symbol").reset_index(drop=True)
    return issuers if not issuers.empty else _empty_issuers(), securities if not securities.empty else _empty_securities()


def _source_rows(frame: pd.DataFrame, source: str) -> list[dict[str, Any]]:
    if frame is None or frame.empty or "Symbol" not in frame.columns:
        return []
    rows: list[dict[str, Any]] = []
    for _, row in frame.iterrows():
        symbol_value = _value(row, "Symbol")
        if pd.isna(symbol_value) or not str(symbol_value).strip():
            continue
        rows.append({"Symbol": _normalise_symbol(symbol_value), "row": row, "source": source})
    return rows


def _first_known_exchange(entries: list[dict[str, Any]], symbol: str, source: str) -> str | None:
    exchanges = {
        exchange
        for entry in entries
        for exchange in [_known_exchange(_value(entry["row"], "Exchange"))]
        if exchange is not None
    }
    if len(exchanges) > 1:
        raise ValueError(f"conflicting known exchanges for normalized ticker {symbol} in {source}")
    return min(exchanges) if exchanges else None


def _ivv_is_proven_equity(row: pd.Series, ivv: pd.DataFrame) -> bool:
    has_raw_proof = "Asset Class" in ivv.columns or "Location" in ivv.columns
    if has_raw_proof:
        return (
            str(_value(row, "Asset Class", "")).strip().casefold() == "equity"
            and str(_value(row, "Location", "")).strip().casefold() == "united states"
        )
    return _CANONICAL_IVV_COLUMNS.issubset(ivv.columns)


def _sec_security_index(sec_securities: pd.DataFrame) -> dict[str, dict[str, Any]]:
    index: dict[str, dict[str, Any]] = {}
    for entry in _source_rows(sec_securities, "sec"):
        row = entry["row"]
        symbol = entry["Symbol"]
        issuer_id = _value(row, "IssuerId", pd.NA)
        existing = index.get(symbol)
        if existing is not None and pd.notna(issuer_id) and pd.notna(existing["IssuerId"]) and issuer_id != existing["IssuerId"]:
            raise ValueError(f"contradictory issuer mappings for normalized ticker {symbol}")
        prior_issuer_id = existing["IssuerId"] if existing is not None else pd.NA
        prior_exchange = existing["Exchange"] if existing is not None else None
        current_exchange = _known_exchange(_value(row, "Exchange"))
        if prior_exchange is not None and current_exchange is not None and prior_exchange != current_exchange:
            raise ValueError(f"conflicting known exchanges for normalized ticker {symbol} in SEC")
        index[symbol] = {
            "IssuerId": prior_issuer_id if pd.notna(prior_issuer_id) else issuer_id,
            "Exchange": prior_exchange or current_exchange,
        }
    return index


def build_security_master(
    ivv: pd.DataFrame,
    sec_issuers: pd.DataFrame,
    sec_securities: pd.DataFrame,
    binance: pd.DataFrame,
    observed_at: datetime,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Build the candidate-only, fail-closed issuer and security master."""
    observed = _utc_timestamp(observed_at)
    sec_index = _sec_security_index(sec_securities)
    candidates: dict[str, list[dict[str, Any]]] = {"SPY": [], "QQQ": []}
    for frame, source in ((ivv, "ivv"), (binance, "binance")):
        for entry in _source_rows(frame, source):
            candidates.setdefault(entry["Symbol"], []).append(entry)

    security_rows: list[dict[str, Any]] = []
    for symbol in sorted(candidates):
        entries = candidates[symbol]
        ivv_entries = [entry for entry in entries if entry["source"] == "ivv"]
        binance_entries = [entry for entry in entries if entry["source"] == "binance"]
        proven_ivv_equity = any(_ivv_is_proven_equity(entry["row"], ivv) for entry in ivv_entries)
        is_benchmark = symbol in {"SPY", "QQQ"}
        ivv_exchange = _first_known_exchange(ivv_entries, symbol, "IVV")
        binance_exchange = _first_known_exchange(binance_entries, symbol, "Binance")
        exchange = (
            ivv_exchange
            or sec_index.get(symbol, {}).get("Exchange")
            or binance_exchange
            or "UNKNOWN"
        )
        if is_benchmark:
            security_type, confidence, is_adr = "ETF", 1.0, False
        elif proven_ivv_equity:
            security_type, confidence, is_adr = "COMMON_STOCK", 1.0, False
        else:
            security_type, confidence, is_adr = "UNKNOWN", 0.0, pd.NA
        issuer_id = sec_index.get(symbol, {}).get("IssuerId", pd.NA)
        security_rows.append(
            {
                "SecurityId": f"US:{exchange}:{symbol}",
                "IssuerId": issuer_id,
                "Symbol": symbol,
                "Exchange": exchange,
                "SecurityType": security_type,
                "SecurityTypeConfidence": confidence,
                "IsADR": is_adr,
                "IsBenchmark": is_benchmark,
                "ObservedAtUtc": observed,
            }
        )

    securities = pd.DataFrame(security_rows, columns=SECURITY_COLUMNS).sort_values("Symbol").reset_index(drop=True)
    referenced_issuer_ids = set(securities["IssuerId"].dropna())
    issuers = _empty_issuers() if sec_issuers is None or sec_issuers.empty else sec_issuers.reindex(columns=ISSUER_COLUMNS).copy()
    issuers = issuers.loc[issuers["IssuerId"].isin(referenced_issuer_ids)]
    missing_issuer_ids = referenced_issuer_ids.difference(set(issuers["IssuerId"]))
    if missing_issuer_ids:
        raise ValueError(f"referenced Security IssuerId is absent from issuer facts: {sorted(missing_issuer_ids)}")
    for issuer_id, issuer_rows in issuers.groupby("IssuerId", sort=False):
        if len(issuer_rows.drop_duplicates()) != 1:
            raise ValueError(f"conflicting issuer facts for IssuerId {issuer_id}")
    issuers = issuers.drop_duplicates("IssuerId").sort_values("IssuerId").reset_index(drop=True)
    return issuers, securities
