"""Deterministic Chinese company-name resolution and public label adapters."""

from __future__ import annotations

from datetime import datetime, timezone
import re
import time
from typing import Any, Callable
import unicodedata

import pandas as pd
import requests


WIKIDATA_SPARQL_URL = "https://query.wikidata.org/sparql"
TRANSLATION_URL = "https://translate.googleapis.com/translate_a/single"
MAX_WIKIDATA_CIKS = 150
MAX_TRANSLATION_CHARACTERS = 3_000
RETRY_BACKOFF_SECONDS = (0.25, 0.5, 1.0)

OUTPUT_COLUMNS = [
    "Symbol",
    "CIK",
    "NameEN",
    "NameCN",
    "NameCNStatus",
    "NameCNSourceUri",
    "NameCNConfidence",
    "NameCNObservedAtUtc",
]
WIKIDATA_COLUMNS = OUTPUT_COLUMNS[1:]
_CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


def _text(value: object) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value).strip()


def _cik(value: object) -> str:
    digits = "".join(character for character in _text(value) if character.isdigit())
    return digits.zfill(10) if digits else ""


def _has_cjk(value: object) -> bool:
    return bool(_CJK_PATTERN.search(_text(value)))


def _utc_iso(value: object) -> str | None:
    text = _text(value)
    if not text:
        return None
    timestamp = pd.Timestamp(text)
    if timestamp.tzinfo is None:
        return None
    return timestamp.tz_convert("UTC").isoformat()


def _observed_at_utc(observed_at: datetime) -> str:
    if observed_at.tzinfo is None or observed_at.utcoffset() is None:
        raise ValueError("observed_at must be timezone-aware")
    return observed_at.astimezone(timezone.utc).isoformat()


def _binding_value(binding: dict[str, Any], *names: str) -> str:
    for name in names:
        field = binding.get(name)
        if isinstance(field, dict) and field.get("value") is not None:
            return _text(field["value"])
        if field is not None:
            return _text(field)
    return ""


def normalise_wikidata_labels(payload: dict, observed_at: datetime) -> pd.DataFrame:
    """Convert a Wikidata SPARQL JSON response to verified Chinese-name rows."""
    observation = _observed_at_utc(observed_at)
    bindings = payload.get("results", {}).get("bindings", []) if isinstance(payload, dict) else []
    rows: list[dict[str, Any]] = []
    for binding in bindings if isinstance(bindings, list) else []:
        if not isinstance(binding, dict):
            continue
        name_cn = _binding_value(
            binding,
            "labelZhHans",
            "itemLabelZhHans",
            "labelZh",
            "itemLabelZh",
        )
        if not _has_cjk(name_cn):
            item_label = _binding_value(binding, "itemLabel")
            name_cn = item_label if _has_cjk(item_label) else ""
        if not _has_cjk(name_cn):
            continue
        cik = _cik(_binding_value(binding, "cik", "CIK"))
        name_en = _binding_value(binding, "labelEn", "itemLabelEn", "nameEn")
        if not name_en:
            item_label = _binding_value(binding, "itemLabel")
            name_en = "" if _has_cjk(item_label) else item_label
        item_uri = _binding_value(binding, "item", "entity", "uri")
        if item_uri.startswith("http://"):
            item_uri = f"https://{item_uri.removeprefix('http://')}"
        rows.append(
            {
                "CIK": cik,
                "NameEN": name_en,
                "NameCN": name_cn,
                "NameCNStatus": "public_verified",
                "NameCNSourceUri": item_uri or None,
                "NameCNConfidence": 0.90,
                "NameCNObservedAtUtc": observation,
            }
        )
    return pd.DataFrame(rows, columns=WIKIDATA_COLUMNS)


def _request_json(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    *,
    response_recorder: Callable[[dict[str, Any]], None] | None = None,
) -> object | None:
    """Make a public read request, retrying only transient status codes."""
    result = _request_json_result(
        session,
        url,
        params,
        response_recorder=response_recorder,
    )
    return result["payload"] if result["request_succeeded"] else None


def _request_json_result(
    session: requests.Session,
    url: str,
    params: dict[str, Any],
    *,
    response_recorder: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Return a distinguishable request outcome and record every response first."""
    for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
        try:
            response = session.get(url, params=params, timeout=20)
        except requests.RequestException as exc:
            envelope = {
                "request": {"url": url, "params": params},
                "response": {
                    "status_code": None,
                    "json_parsed": False,
                    "json": None,
                    "error": f"{type(exc).__name__}: {exc}",
                },
            }
            if response_recorder is not None:
                response_recorder(envelope)
            return {
                "payload": None,
                "status_code": None,
                "json_parsed": False,
                "request_succeeded": False,
            }
        status = int(getattr(response, "status_code", 0))
        try:
            payload = response.json()
            parsed = True
        except ValueError:
            payload = None
            parsed = False
        envelope = {
            "request": {"url": url, "params": params},
            "response": {
                "status_code": status,
                "json_parsed": parsed,
                "json": payload,
            },
        }
        if response_recorder is not None:
            response_recorder(envelope)
        if 200 <= status < 300:
            return {
                "payload": payload,
                "status_code": status,
                "json_parsed": parsed,
                "request_succeeded": parsed,
            }
        retryable = status == 429 or 500 <= status < 600
        if not retryable or attempt == len(RETRY_BACKOFF_SECONDS):
            return {
                "payload": None,
                "status_code": status,
                "json_parsed": parsed,
                "request_succeeded": False,
            }
        time.sleep(RETRY_BACKOFF_SECONDS[attempt])
    raise AssertionError("unreachable request retry state")


def _chunks(values: list[str], size: int) -> list[list[str]]:
    return [values[index : index + size] for index in range(0, len(values), size)]


def _wikidata_query(ciks: list[str]) -> str:
    values = " ".join(f'"{cik}"' for cik in ciks)
    return f"""
SELECT ?item ?cik ?labelZhHans ?labelZh ?labelEn WHERE {{
  VALUES ?cik {{ {values} }}
  ?item wdt:P5531 ?cik.
  OPTIONAL {{ ?item rdfs:label ?labelZhHans. FILTER(LANG(?labelZhHans) = \"zh-hans\") }}
  OPTIONAL {{ ?item rdfs:label ?labelZh. FILTER(LANG(?labelZh) = \"zh\") }}
  OPTIONAL {{ ?item rdfs:label ?labelEn. FILTER(LANG(?labelEn) = \"en\") }}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language \"zh-hans,zh,en\". }}
}}
""".strip()


def fetch_wikidata_labels(
    ciks: list[str],
    session: requests.Session,
    *,
    response_recorder: Callable[[dict[str, Any]], None] | None = None,
) -> dict:
    """Fetch P5531-linked labels from Wikidata in bounded, retrying batches."""
    clean_ciks = list(dict.fromkeys(cik for value in ciks if (cik := _cik(value))))
    bindings: list[dict[str, Any]] = []
    for batch in _chunks(clean_ciks, MAX_WIKIDATA_CIKS):
        payload = _request_json(
            session,
            WIKIDATA_SPARQL_URL,
            {"format": "json", "query": _wikidata_query(batch)},
            response_recorder=response_recorder,
        )
        if not isinstance(payload, dict):
            continue
        batch_bindings = payload.get("results", {}).get("bindings", [])
        if isinstance(batch_bindings, list):
            bindings.extend(binding for binding in batch_bindings if isinstance(binding, dict))
    return {"results": {"bindings": bindings}}


def _translation_batches(names: list[str]) -> list[list[str]]:
    batches: list[list[str]] = []
    current: list[str] = []
    current_size = 0
    for name in names:
        if not name or len(name) >= MAX_TRANSLATION_CHARACTERS:
            continue
        required = len(name) + (1 if current else 0)
        if current and current_size + required >= MAX_TRANSLATION_CHARACTERS:
            batches.append(current)
            current = []
            current_size = 0
        current.append(name)
        current_size += len(name) + (1 if len(current) > 1 else 0)
    if current:
        batches.append(current)
    return batches


def _translated_lines(payload: object, count: int) -> list[str]:
    if isinstance(payload, dict):
        values = payload.get("data", {}).get("translations", [])
        if isinstance(values, list):
            lines = [_text(value.get("translatedText")) for value in values if isinstance(value, dict)]
            return lines if len(lines) == count else []
    if isinstance(payload, list) and payload and isinstance(payload[0], list):
        text = "".join(
            _text(part[0]) for part in payload[0] if isinstance(part, list) and part
        )
        lines = text.splitlines()
        return lines if len(lines) == count else ([text] if count == 1 else [])
    return []


def normalise_candidate_translation(payload: object) -> str | None:
    """Return one translated response value without applying acceptance policy."""
    lines = _translated_lines(payload, 1)
    translated = lines[0] if lines else ""
    return translated or None


def fetch_candidate_translations(
    names: list[str],
    session: requests.Session,
    *,
    response_recorder: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, str]:
    """Fetch unverified Chinese translation candidates in character-bounded batches."""
    unique_names = list(dict.fromkeys(_text(name) for name in names if _text(name)))
    translations: dict[str, str] = {}
    for batch in _translation_batches(unique_names):
        payload = _request_json(
            session,
            TRANSLATION_URL,
            {"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": "\n".join(batch)},
            response_recorder=response_recorder,
        )
        for name, translated in zip(batch, _translated_lines(payload, len(batch))):
            if _has_cjk(translated):
                translations[name] = translated
    return translations


def _equivalent_text(left: object, right: object) -> bool:
    def canonical(value: object) -> str:
        return " ".join(unicodedata.normalize("NFKC", _text(value)).casefold().split())

    return bool(canonical(left)) and canonical(left) == canonical(right)


def fetch_candidate_translation_attempt(
    name: str,
    session: requests.Session,
    *,
    response_recorder: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Fetch one candidate while preserving success/parse/echo distinctions."""
    clean_name = _text(name)
    result = _request_json_result(
        session,
        TRANSLATION_URL,
        {"client": "gtx", "sl": "en", "tl": "zh-CN", "dt": "t", "q": clean_name},
        response_recorder=response_recorder,
    )
    translated = ""
    if result["request_succeeded"]:
        translated = normalise_candidate_translation(result["payload"]) or ""
    return {
        **result,
        "translated_text": translated or None,
        "input_echo": _equivalent_text(clean_name, translated),
    }


def _frame_records(frame: pd.DataFrame) -> list[dict[str, Any]]:
    return frame.to_dict("records") if isinstance(frame, pd.DataFrame) else []


def _matching_verified_name(
    records: list[dict[str, Any]],
    *,
    symbol: str | None,
    cik: str,
    source: str,
) -> dict[str, Any] | None:
    for record in records:
        record_cik = _cik(record.get("CIK"))
        if record_cik and record_cik != cik:
            continue
        if source == "binance" and _text(record.get("Symbol")).upper() != symbol:
            continue
        if source == "public" and (not cik or record_cik != cik):
            continue
        if not _has_cjk(record.get("NameCN")):
            continue
        return record
    return None


_CORPORATE_SUFFIXES = {
    "ag",
    "co",
    "company",
    "corp",
    "corporation",
    "inc",
    "incorporated",
    "limited",
    "llc",
    "lp",
    "ltd",
    "nv",
    "plc",
    "sa",
    "se",
}


def _normalise_issuer_identity(value: object) -> str:
    """Normalize case/punctuation and trailing legal suffixes, but not brands."""
    tokens = re.findall(
        r"[a-z0-9]+", unicodedata.normalize("NFKC", _text(value)).casefold()
    )
    while tokens and tokens[-1] in _CORPORATE_SUFFIXES:
        tokens.pop()
    return " ".join(tokens)


def _matching_public_name(
    records: list[dict[str, Any]],
    *,
    cik: str,
    issuer_name: str,
) -> dict[str, Any] | None:
    candidates: list[dict[str, Any]] = []
    seen_entities: set[tuple[str, ...]] = set()
    for record in records:
        if not cik or _cik(record.get("CIK")) != cik or not _has_cjk(record.get("NameCN")):
            continue
        uri = _text(record.get("NameCNSourceUri") or record.get("SourceUri"))
        entity_key = (
            ("uri", uri.casefold())
            if uri
            else (
                "labels",
                _normalise_issuer_identity(record.get("NameEN")),
                _text(record.get("NameCN")),
            )
        )
        if entity_key in seen_entities:
            continue
        seen_entities.add(entity_key)
        candidates.append(record)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        return None
    current_identity = _normalise_issuer_identity(issuer_name)
    if not current_identity:
        return None
    compatible = [
        record
        for record in candidates
        if _normalise_issuer_identity(record.get("NameEN")) == current_identity
    ]
    return compatible[0] if len(compatible) == 1 else None


def resolve_bilingual_names(
    stock_pool: pd.DataFrame,
    binance_names: pd.DataFrame,
    public_names: pd.DataFrame,
    candidate_names: pd.DataFrame,
) -> pd.DataFrame:
    """Resolve each pool stock using Binance, strict Wikidata, then candidates."""
    binance_records = _frame_records(binance_names)
    public_records = _frame_records(public_names)
    candidate_records = _frame_records(candidate_names)
    rows: list[dict[str, Any]] = []
    for stock in _frame_records(stock_pool):
        symbol = _text(stock.get("Symbol")).upper()
        cik = _cik(stock.get("CIK"))
        name_en = _text(stock.get("NameEN") or stock.get("Name"))
        issuer_name = _text(stock.get("IssuerName"))
        row: dict[str, Any] = {
            "Symbol": symbol,
            "CIK": cik,
            "NameEN": name_en,
            "NameCN": None,
            "NameCNStatus": "unresolved",
            "NameCNSourceUri": None,
            "NameCNConfidence": None,
            "NameCNObservedAtUtc": None,
        }
        binance = _matching_verified_name(
            binance_records, symbol=symbol, cik=cik, source="binance"
        )
        public = _matching_public_name(
            public_records,
            cik=cik,
            issuer_name=issuer_name,
        )
        candidate = next(
            (
                record
                for record in candidate_records
                if _text(record.get("NameEN")) == name_en and _has_cjk(record.get("NameCN"))
            ),
            None,
        )
        if binance:
            row.update(
                NameCN=_text(binance["NameCN"]),
                NameCNStatus="binance_official",
                NameCNSourceUri=_text(binance.get("NameCNSourceUri") or binance.get("SourceUri")) or None,
                NameCNConfidence=1.00,
                NameCNObservedAtUtc=_utc_iso(binance.get("NameCNObservedAtUtc")),
            )
        elif public:
            row.update(
                NameCN=_text(public["NameCN"]),
                NameCNStatus="public_verified",
                NameCNSourceUri=_text(public.get("NameCNSourceUri") or public.get("SourceUri")) or None,
                NameCNConfidence=0.90,
                NameCNObservedAtUtc=_utc_iso(public.get("NameCNObservedAtUtc")),
            )
        elif candidate:
            row.update(
                NameCN=_text(candidate["NameCN"]),
                NameCNStatus="candidate_translation",
                NameCNSourceUri=_text(candidate.get("NameCNSourceUri") or candidate.get("SourceUri")) or None,
                NameCNConfidence=0.55,
                NameCNObservedAtUtc=_utc_iso(candidate.get("NameCNObservedAtUtc")),
            )
        rows.append(row)
    result = pd.DataFrame(rows, columns=OUTPUT_COLUMNS)
    result["NameCNConfidence"] = result["NameCNConfidence"].astype(object).where(
        result["NameCNConfidence"].notna(), None
    )
    return result
