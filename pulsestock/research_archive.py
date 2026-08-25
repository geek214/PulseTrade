"""Incremental company-level and shared research-data archives."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import gzip
import json
import os
from pathlib import Path
from threading import Lock
import time
from typing import Any, Iterable
from urllib.parse import quote

import pandas as pd
import requests

from pulsestock.config import Settings
from pulsestock.news.source_rating_archive_catalog import (
    ArchiveArticleOccurrence,
    PublisherIdentity,
    resolve_archive_publisher_identity,
)
from pulsestock.news.workflow_primitives import (
    canonical_sha256,
    canonicalize_article_url,
    format_utc_z,
    validate_exact_keys,
)
from pulsestock.universe import load_universe


SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
YAHOO_SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp_text(value: datetime | None = None) -> str:
    return (value or utc_now()).strftime("%Y%m%dT%H%M%SZ")


def _date_text(value: datetime | None = None) -> str:
    return (value or utc_now()).date().isoformat()


def _json_default(value: Any) -> Any:
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(f"cannot serialise {type(value).__name__}")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=_json_default),
        encoding="utf-8",
    )
    temporary.replace(path)


def _write_gzip_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with gzip.open(temporary, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, default=_json_default)
    temporary.replace(path)


def _merge_parquet(
    path: Path,
    incoming: pd.DataFrame,
    keys: list[str],
    sort_by: list[str] | None = None,
) -> int:
    if incoming.empty:
        return 0
    path.parent.mkdir(parents=True, exist_ok=True)
    combined = incoming.copy()
    if path.exists():
        combined = pd.concat([pd.read_parquet(path), combined], ignore_index=True)
    usable_keys = [column for column in keys if column in combined.columns]
    if usable_keys:
        combined = combined.drop_duplicates(usable_keys, keep="last")
    if sort_by:
        usable_sort = [column for column in sort_by if column in combined.columns]
        if usable_sort:
            combined = combined.sort_values(usable_sort)
    combined.to_parquet(path, index=False)
    return int(len(combined))


def _merge_jsonl(path: Path, incoming: list[dict[str, Any]], keys: list[str]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    rows.extend(incoming)
    deduplicated: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        identity = next((str(row.get(key)) for key in keys if row.get(key)), str(index))
        deduplicated[identity] = row
    ordered = sorted(
        deduplicated.values(),
        key=lambda row: str(row.get("published_at_utc") or ""),
        reverse=True,
    )
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, default=_json_default) + "\n"
            for row in ordered
        ),
        encoding="utf-8",
    )
    temporary.replace(path)
    return len(ordered)


def _require_aware_utc(value: datetime | None, *, context: str, nullable: bool) -> datetime | None:
    if value is None and nullable:
        return None
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _archive_occurrence_payload(
    article_key: str,
    occurrence: ArchiveArticleOccurrence,
) -> dict[str, object]:
    """Build the frozen occurrence-identity payload from a resolved archive row."""

    key = str(article_key).strip()
    if not key:
        raise ValueError("article_key is required")
    if not isinstance(occurrence, ArchiveArticleOccurrence):
        raise TypeError("occurrence must be an ArchiveArticleOccurrence")
    identity = occurrence.identity
    for field_name, value in (
        ("publisher_source_id", identity.source_id),
        ("publisher_display_name", identity.display_name),
        ("publisher_normalized_name", identity.normalized_name),
        ("title", occurrence.title),
    ):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field_name} is required")
    return {
        "article_key": key,
        "publisher_source_id": identity.source_id.strip(),
        "publisher_display_name": identity.display_name.strip(),
        "publisher_normalized_name": identity.normalized_name.strip(),
        "primary_symbol": occurrence.primary_symbol,
        "related_symbols": tuple(occurrence.related_symbols),
        "title": occurrence.title.strip(),
        "canonical_url": canonicalize_article_url(occurrence.link),
        "published_at_utc": _require_aware_utc(
            occurrence.published_at_utc,
            context="published_at_utc",
            nullable=True,
        ),
        "ingested_at_utc": _require_aware_utc(
            occurrence.ingested_at_utc,
            context="ingested_at_utc",
            nullable=True,
        ),
    }


def archive_occurrence_id(article_key: str, occurrence: ArchiveArticleOccurrence) -> str:
    """SHA-256 of the exact canonical resolved-article occurrence identity."""

    return canonical_sha256(_archive_occurrence_payload(article_key, occurrence))


def _same_occurrence_content(
    left: ArchiveOccurrenceObservationV1 | ArchiveArticleOccurrence,
    right: ArchiveOccurrenceObservationV1 | ArchiveArticleOccurrence,
    *,
    left_article_key: str | None = None,
    right_article_key: str | None = None,
) -> bool:
    """Compare all occurrence identity fields except first ingestion time."""

    left_occurrence = left.occurrence if isinstance(left, ArchiveOccurrenceObservationV1) else left
    right_occurrence = right.occurrence if isinstance(right, ArchiveOccurrenceObservationV1) else right
    left_key = left.article_key if isinstance(left, ArchiveOccurrenceObservationV1) else left_article_key
    right_key = right.article_key if isinstance(right, ArchiveOccurrenceObservationV1) else right_article_key
    if left_key is None or right_key is None:
        raise ValueError("article_key is required for content comparison")
    left_payload = _archive_occurrence_payload(left_key, left_occurrence)
    right_payload = _archive_occurrence_payload(right_key, right_occurrence)
    left_payload.pop("ingested_at_utc")
    right_payload.pop("ingested_at_utc")
    return left_payload == right_payload


def _with_first_ingestion(
    incoming: ArchiveOccurrenceObservationV1,
    existing: ArchiveOccurrenceObservationV1,
) -> ArchiveOccurrenceObservationV1:
    occurrence = ArchiveArticleOccurrence(
        identity=incoming.occurrence.identity,
        publisher=incoming.occurrence.publisher,
        primary_symbol=incoming.occurrence.primary_symbol,
        related_symbols=incoming.occurrence.related_symbols,
        title=incoming.occurrence.title,
        link=incoming.occurrence.link,
        published_at_utc=incoming.occurrence.published_at_utc,
        ingested_at_utc=existing.occurrence.ingested_at_utc,
    )
    return ArchiveOccurrenceObservationV1(
        incoming.article_key,
        existing.occurrence_id,
        occurrence,
        incoming.seen_at_utc,
    )


@dataclass(frozen=True)
class ArchiveOccurrenceObservationV1:
    """One append-only sighting of an immutable resolved article occurrence."""

    article_key: str
    occurrence_id: str
    occurrence: ArchiveArticleOccurrence
    seen_at_utc: datetime

    def __post_init__(self) -> None:
        payload = _archive_occurrence_payload(self.article_key, self.occurrence)
        object.__setattr__(self, "article_key", str(payload["article_key"]))
        if not isinstance(self.occurrence_id, str) or not self.occurrence_id.strip():
            raise ValueError("occurrence_id is required")
        object.__setattr__(self, "occurrence_id", self.occurrence_id.strip())
        seen_at = _require_aware_utc(self.seen_at_utc, context="seen_at_utc", nullable=False)
        assert seen_at is not None
        object.__setattr__(self, "seen_at_utc", seen_at)
        identity = PublisherIdentity(
            source_id=str(payload["publisher_source_id"]),
            display_name=str(payload["publisher_display_name"]),
            normalized_name=str(payload["publisher_normalized_name"]),
        )
        object.__setattr__(
            self,
            "occurrence",
            ArchiveArticleOccurrence(
                identity=identity,
                publisher=self.occurrence.publisher,
                primary_symbol=payload["primary_symbol"],
                related_symbols=tuple(payload["related_symbols"]),
                title=str(payload["title"]),
                link=str(payload["canonical_url"]),
                published_at_utc=payload["published_at_utc"],
                ingested_at_utc=payload["ingested_at_utc"],
            ),
        )

    @property
    def identity_payload(self) -> dict[str, object]:
        return _archive_occurrence_payload(self.article_key, self.occurrence)

    def to_mapping(self) -> dict[str, object]:
        payload = self.identity_payload
        return {
            "article_key": self.article_key,
            "occurrence_id": self.occurrence_id,
            "occurrence": {
                **payload,
                "published_at_utc": (
                    format_utc_z(payload["published_at_utc"])
                    if payload["published_at_utc"] is not None
                    else None
                ),
                "ingested_at_utc": (
                    format_utc_z(payload["ingested_at_utc"])
                    if payload["ingested_at_utc"] is not None
                    else None
                ),
            },
            "seen_at_utc": format_utc_z(self.seen_at_utc),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArchiveOccurrenceObservationV1":
        validate_exact_keys(
            value,
            ("article_key", "occurrence_id", "occurrence", "seen_at_utc"),
            context="archive observation",
        )
        occurrence_data = value["occurrence"]
        if not isinstance(occurrence_data, Mapping):
            raise TypeError("archive observation occurrence must be a mapping")
        validate_exact_keys(
            occurrence_data,
            (
                "article_key",
                "publisher_source_id",
                "publisher_display_name",
                "publisher_normalized_name",
                "primary_symbol",
                "related_symbols",
                "title",
                "canonical_url",
                "published_at_utc",
                "ingested_at_utc",
            ),
            context="archive observation occurrence",
        )
        article_key = str(value["article_key"])
        if occurrence_data["article_key"] != article_key:
            raise ValueError("archive observation article_key conflicts with occurrence identity")

        def parse_timestamp(raw: object, context: str, *, nullable: bool) -> datetime | None:
            if raw is None and nullable:
                return None
            if not isinstance(raw, str) or not raw.endswith("Z"):
                raise ValueError(f"{context} must be a UTC Z timestamp")
            try:
                parsed = datetime.fromisoformat(raw.removesuffix("Z") + "+00:00")
            except ValueError as exc:
                raise ValueError(f"{context} must be a UTC Z timestamp") from exc
            return _require_aware_utc(parsed, context=context, nullable=nullable)

        related = occurrence_data["related_symbols"]
        if not isinstance(related, list) or any(not isinstance(item, str) for item in related):
            raise TypeError("related_symbols must be a list of strings")
        occurrence = ArchiveArticleOccurrence(
            identity=PublisherIdentity(
                source_id=str(occurrence_data["publisher_source_id"]),
                display_name=str(occurrence_data["publisher_display_name"]),
                normalized_name=str(occurrence_data["publisher_normalized_name"]),
            ),
            publisher=str(occurrence_data["publisher_display_name"]),
            primary_symbol=occurrence_data["primary_symbol"],
            related_symbols=tuple(related),
            title=str(occurrence_data["title"]),
            link=str(occurrence_data["canonical_url"]),
            published_at_utc=parse_timestamp(
                occurrence_data["published_at_utc"],
                "published_at_utc",
                nullable=True,
            ),
            ingested_at_utc=parse_timestamp(
                occurrence_data["ingested_at_utc"],
                "ingested_at_utc",
                nullable=True,
            ),
        )
        return cls(
            article_key,
            str(value["occurrence_id"]),
            occurrence,
            parse_timestamp(value["seen_at_utc"], "seen_at_utc", nullable=False),
        )


def merge_article_observations(
    existing: Sequence[ArchiveOccurrenceObservationV1],
    incoming: Sequence[ArchiveOccurrenceObservationV1],
) -> tuple[ArchiveOccurrenceObservationV1, ...]:
    """Append valid sightings, retaining every prior journal row byte-for-byte on disk."""

    identities: dict[str, dict[str, object]] = {}
    merged: list[ArchiveOccurrenceObservationV1] = []
    for observation in tuple(existing):
        if not isinstance(observation, ArchiveOccurrenceObservationV1):
            raise TypeError("article observations must be ArchiveOccurrenceObservationV1 rows")
        expected_id = archive_occurrence_id(observation.article_key, observation.occurrence)
        if observation.occurrence_id != expected_id:
            raise ValueError("occurrence id does not match occurrence identity")
        current = observation.identity_payload
        prior = identities.setdefault(observation.occurrence_id, current)
        if prior != current:
            raise ValueError("occurrence id conflicts with occurrence identity")
        merged.append(observation)
    for observation in incoming:
        if not isinstance(observation, ArchiveOccurrenceObservationV1):
            raise TypeError("article observations must be ArchiveOccurrenceObservationV1 rows")
        prior_content = next(
            (prior for prior in merged if _same_occurrence_content(prior, observation)),
            None,
        )
        if prior_content is not None:
            observation = _with_first_ingestion(observation, prior_content)
        expected_id = archive_occurrence_id(observation.article_key, observation.occurrence)
        if observation.occurrence_id != expected_id:
            raise ValueError("occurrence id does not match occurrence identity")
        current = observation.identity_payload
        prior = identities.setdefault(observation.occurrence_id, current)
        if prior != current:
            raise ValueError("occurrence id conflicts with occurrence identity")
        if any(
            existing_observation.occurrence_id == observation.occurrence_id
            and existing_observation.seen_at_utc == observation.seen_at_utc
            and existing_observation.identity_payload == current
            for existing_observation in merged
        ):
            continue
        merged.append(observation)
    return tuple(merged)


def append_article_observations_jsonl(
    path: Path,
    incoming: Sequence[ArchiveOccurrenceObservationV1],
) -> tuple[ArchiveOccurrenceObservationV1, ...]:
    """Validate then append resolved observations without rewriting existing JSONL bytes."""

    existing: list[ArchiveOccurrenceObservationV1] = []
    if path.exists():
        for line_number, raw_line in enumerate(path.read_bytes().splitlines(), start=1):
            if not raw_line.strip():
                raise ValueError(f"archive observation journal has blank row at line {line_number}")
            try:
                decoded = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError(f"archive observation journal has malformed row at line {line_number}") from exc
            if not isinstance(decoded, Mapping):
                raise ValueError(f"archive observation journal row {line_number} must be an object")
            existing.append(ArchiveOccurrenceObservationV1.from_mapping(decoded))
    merged = merge_article_observations(existing, incoming)
    appended = merged[len(existing):]
    if appended:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("ab") as handle:
            if path.stat().st_size and not path.read_bytes().endswith(b"\n"):
                handle.write(b"\n")
            for observation in appended:
                handle.write(
                    json.dumps(
                        observation.to_mapping(),
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                    + b"\n"
                )
    return merged


def append_provider_result_observation(
    path: Path,
    result: object,
    *,
    primary_symbol: str | None,
    observed_at_utc: datetime,
    publisher_aliases: Mapping[str, str] | None = None,
) -> ArchiveOccurrenceObservationV1:
    """Resolve and append one bounded-provider result at the archive-owned boundary."""

    from pulsestock.news.bounded_provider import ProviderNormalizedResultV1

    if not isinstance(result, ProviderNormalizedResultV1):
        raise TypeError("result must be ProviderNormalizedResultV1")
    observed = _require_aware_utc(observed_at_utc, context="observed_at_utc", nullable=False)
    assert observed is not None
    if result.published_at_utc > observed:
        raise ValueError("provider result cannot be observed before publication")
    symbol = None
    if primary_symbol is not None:
        symbol = str(primary_symbol).strip().upper()
        if not symbol:
            raise ValueError("primary_symbol cannot be blank")
    identity = resolve_archive_publisher_identity(result.provider_source_name, aliases=publisher_aliases)
    article_key = canonical_sha256({"canonical_url": result.url})
    occurrence = ArchiveArticleOccurrence(
        identity=identity,
        publisher=identity.display_name,
        primary_symbol=symbol,
        related_symbols=(),
        title=result.title,
        link=result.url,
        published_at_utc=result.published_at_utc,
        ingested_at_utc=observed,
    )
    incoming = ArchiveOccurrenceObservationV1(
        article_key,
        archive_occurrence_id(article_key, occurrence),
        occurrence,
        observed,
    )
    merged = append_article_observations_jsonl(Path(path), (incoming,))
    return next(
        observation
        for observation in merged
        if observation.seen_at_utc == incoming.seen_at_utc
        and _same_occurrence_content(observation, incoming)
    )


class _RateLimiter:
    def __init__(self, minimum_interval_seconds: float) -> None:
        self.minimum_interval_seconds = max(0.0, minimum_interval_seconds)
        self._lock = Lock()
        self._last_request = 0.0

    def wait(self) -> None:
        with self._lock:
            elapsed = time.monotonic() - self._last_request
            remaining = self.minimum_interval_seconds - elapsed
            if remaining > 0:
                time.sleep(remaining)
            self._last_request = time.monotonic()


class ResearchHttpClient:
    def __init__(self, sec_user_agent: str, maximum_attempts: int = 3) -> None:
        self.sec_user_agent = sec_user_agent.strip()
        self.maximum_attempts = max(1, int(maximum_attempts))
        self.sec_limiter = _RateLimiter(0.15)
        self.yahoo_limiter = _RateLimiter(0.04)

    def get_json(
        self,
        url: str,
        *,
        source: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if source == "sec" and not self.sec_user_agent:
            raise RuntimeError(
                "SEC 未采集：请配置 research_archive.sec_user_agent，"
                "内容需包含应用名称和有效联系邮箱"
            )
        limiter = self.sec_limiter if source == "sec" else self.yahoo_limiter
        user_agent = (
            self.sec_user_agent
            if source == "sec"
            else "Mozilla/5.0 PulseStock/0.1 local research"
        )
        last_error: Exception | None = None
        for attempt in range(1, self.maximum_attempts + 1):
            try:
                limiter.wait()
                response = requests.get(
                    url,
                    params=params,
                    headers={"User-Agent": user_agent, "Accept": "application/json"},
                    timeout=(8, 45),
                )
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise ValueError("JSON root is not an object")
                return payload
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt < self.maximum_attempts:
                    time.sleep(min(2**attempt, 8))
        raise RuntimeError(f"{source} request failed: {last_error}")


def normalise_sec_ticker_map(payload: dict[str, Any]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for item in payload.values():
        if not isinstance(item, dict) or not item.get("ticker"):
            continue
        symbol = str(item["ticker"]).strip().upper().replace(".", "-")
        mapping[symbol] = {
            "cik": str(item.get("cik_str", "")).zfill(10),
            "sec_name": item.get("title"),
        }
    return mapping


def normalise_sec_filings(payload: dict[str, Any]) -> pd.DataFrame:
    recent = payload.get("filings", {}).get("recent", {})
    if not isinstance(recent, dict) or not recent:
        return pd.DataFrame()
    lengths = [len(value) for value in recent.values() if isinstance(value, list)]
    if not lengths:
        return pd.DataFrame()
    row_count = max(lengths)
    rows = []
    for index in range(row_count):
        row = {
            key: values[index] if isinstance(values, list) and index < len(values) else None
            for key, values in recent.items()
        }
        rows.append(row)
    frame = pd.DataFrame(rows)
    frame.insert(0, "cik", str(payload.get("cik", "")).zfill(10))
    frame.insert(1, "entity_name", payload.get("name"))
    return frame


def normalise_company_facts(payload: dict[str, Any]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    entity_name = payload.get("entityName")
    cik = str(payload.get("cik", "")).zfill(10)
    for taxonomy, concepts in payload.get("facts", {}).items():
        if not isinstance(concepts, dict):
            continue
        for concept, definition in concepts.items():
            if not isinstance(definition, dict):
                continue
            for unit, facts in definition.get("units", {}).items():
                if not isinstance(facts, list):
                    continue
                for fact in facts:
                    if not isinstance(fact, dict):
                        continue
                    rows.append(
                        {
                            "cik": cik,
                            "entity_name": entity_name,
                            "taxonomy": taxonomy,
                            "concept": concept,
                            "label": definition.get("label"),
                            "description": definition.get("description"),
                            "unit": unit,
                            "value": fact.get("val"),
                            "period_start": fact.get("start"),
                            "period_end": fact.get("end"),
                            "fiscal_year": fact.get("fy"),
                            "fiscal_period": fact.get("fp"),
                            "form": fact.get("form"),
                            "filed": fact.get("filed"),
                            "accession_number": fact.get("accn"),
                            "frame": fact.get("frame"),
                        }
                    )
    frame = pd.DataFrame(rows)
    if "value" in frame.columns:
        # SEC occasionally publishes integers larger than Parquet's signed int64
        # range. The lossless value remains in the archived raw JSON; the
        # analytical table uses float64 so every company can share one schema.
        frame["value"] = pd.to_numeric(frame["value"], errors="coerce").astype("float64")
    return frame


def parse_yahoo_chart(payload: dict[str, Any], symbol: str) -> tuple[dict[str, Any], pd.DataFrame]:
    chart = payload.get("chart", {})
    if chart.get("error"):
        raise RuntimeError(str(chart["error"]))
    results = chart.get("result") or []
    if not results:
        raise RuntimeError("Yahoo returned no chart result")
    result = results[0]
    metadata = dict(result.get("meta") or {})
    timestamps = result.get("timestamp") or []
    quotes = (result.get("indicators", {}).get("quote") or [{}])[0]
    if not timestamps:
        return metadata, pd.DataFrame()
    length = len(timestamps)

    def values(name: str) -> list[Any]:
        result_values = quotes.get(name)
        return result_values if isinstance(result_values, list) else [None] * length

    frame = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(timestamps, unit="s", utc=True),
            "Symbol": symbol,
            "Open": values("open"),
            "High": values("high"),
            "Low": values("low"),
            "Close": values("close"),
            "Volume": values("volume"),
        }
    )
    frame = frame.dropna(subset=["Datetime", "Close"])
    return metadata, frame


def parse_yahoo_news(payload: dict[str, Any], symbol: str, ingested_at: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in payload.get("news") or []:
        if not isinstance(item, dict):
            continue
        publish_time = item.get("providerPublishTime")
        published = (
            datetime.fromtimestamp(publish_time, tz=timezone.utc).isoformat()
            if isinstance(publish_time, (int, float))
            else None
        )
        rows.append(
            {
                "id": item.get("uuid"),
                "symbol": symbol,
                "title": item.get("title"),
                "publisher": item.get("publisher"),
                "link": item.get("link"),
                "published_at_utc": published,
                "related_symbols": item.get("relatedTickers") or [],
                "source": "yahoo_finance_search",
                "ingested_at_utc": ingested_at,
            }
        )
    return rows


def _yahoo_article_observations(
    payload: dict[str, Any],
    symbol: str,
    collected_at: datetime,
) -> tuple[ArchiveOccurrenceObservationV1, ...]:
    observations: list[ArchiveOccurrenceObservationV1] = []
    for row in parse_yahoo_news(payload, symbol, collected_at.isoformat()):
        article_key = str(row.get("id") or row.get("link") or "").strip()
        if not article_key:
            raise ValueError("Yahoo article requires an id or link")
        published = row.get("published_at_utc")
        published_at = datetime.fromisoformat(published) if isinstance(published, str) else None
        related = tuple(sorted({str(item).upper() for item in row.get("related_symbols", []) if str(item).strip()}))
        occurrence = ArchiveArticleOccurrence(
            identity=resolve_archive_publisher_identity(row.get("publisher")),
            publisher=str(row.get("publisher") or "").strip(),
            primary_symbol=symbol,
            related_symbols=related,
            title=str(row.get("title") or "").strip(),
            link=str(row.get("link") or "").strip(),
            published_at_utc=published_at,
            ingested_at_utc=collected_at,
        )
        observations.append(
            ArchiveOccurrenceObservationV1(
                article_key,
                archive_occurrence_id(article_key, occurrence),
                occurrence,
                collected_at,
            )
        )
    return tuple(observations)


@dataclass
class CompanyCollectionResult:
    symbol: str
    status: str
    collected: dict[str, Any]
    errors: dict[str, str]


class ResearchArchiveCollector:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        config = settings.section("research_archive")
        self.config = config
        self.root = settings.path(str(config.get("root", "data/research")))
        self.company_root = self.root / "companies"
        self.public_root = self.root / "public"
        sec_user_agent = os.environ.get(
            "PULSESTOCK_SEC_USER_AGENT",
            str(config.get("sec_user_agent", "")),
        )
        self.client = ResearchHttpClient(
            sec_user_agent=sec_user_agent,
            maximum_attempts=int(config.get("maximum_attempts", 3)),
        )
        self.company_root.mkdir(parents=True, exist_ok=True)
        self.public_root.mkdir(parents=True, exist_ok=True)

    def _archive_raw(
        self,
        base: Path,
        payload: dict[str, Any],
        collected_at: datetime,
    ) -> None:
        _write_gzip_json(base / "latest.json.gz", payload)
        _write_gzip_json(
            base / "history" / f"{_date_text(collected_at)}.json.gz",
            payload,
        )

    def _collect_sec(
        self,
        symbol: str,
        company_dir: Path,
        sec_entry: dict[str, Any],
        collected_at: datetime,
    ) -> dict[str, Any]:
        cik = str(sec_entry["cik"]).zfill(10)
        submissions = self.client.get_json(
            SEC_SUBMISSIONS_URL.format(cik=cik),
            source="sec",
        )
        facts = self.client.get_json(
            SEC_FACTS_URL.format(cik=cik),
            source="sec",
        )
        self._archive_raw(company_dir / "sec" / "submissions", submissions, collected_at)
        self._archive_raw(company_dir / "sec" / "companyfacts", facts, collected_at)
        filings = normalise_sec_filings(submissions)
        fact_rows = normalise_company_facts(facts)
        filing_count = _merge_parquet(
            company_dir / "sec" / "filings.parquet",
            filings,
            keys=["accessionNumber"],
            sort_by=["filingDate"],
        )
        fact_count = _merge_parquet(
            company_dir / "sec" / "fundamentals.parquet",
            fact_rows,
            keys=[
                "taxonomy",
                "concept",
                "unit",
                "period_start",
                "period_end",
                "filed",
                "accession_number",
            ],
            sort_by=["filed", "concept"],
        )
        return {
            "cik": cik,
            "filing_rows": filing_count,
            "fundamental_fact_rows": fact_count,
        }

    def _collect_yahoo(
        self,
        symbol: str,
        company_dir: Path,
        collected_at: datetime,
        collect_news: bool,
        collect_intraday: bool,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        metadata: dict[str, Any] = {}
        collected: dict[str, Any] = {}
        if collect_intraday:
            payload = self.client.get_json(
                YAHOO_CHART_URL.format(symbol=quote(symbol, safe="")),
                source="yahoo",
                params={
                    "range": str(self.config.get("intraday_range", "5d")),
                    "interval": str(self.config.get("intraday_interval", "5m")),
                    "includePrePost": "true",
                    "events": "div,splits",
                },
            )
            metadata, bars = parse_yahoo_chart(payload, symbol)
            collected["intraday_rows"] = _merge_parquet(
                company_dir / "intraday" / "bars.parquet",
                bars,
                keys=["Symbol", "Datetime"],
                sort_by=["Datetime"],
            )
        if collect_news:
            payload = self.client.get_json(
                YAHOO_SEARCH_URL,
                source="yahoo",
                params={
                    "q": symbol,
                    "quotesCount": 1,
                    "newsCount": int(self.config.get("news_count", 30)),
                    "enableFuzzyQuery": "false",
                },
            )
            news = _yahoo_article_observations(payload, symbol, collected_at)
            collected["news_rows"] = len(append_article_observations_jsonl(
                company_dir / "news" / "articles.jsonl",
                news,
            ))
        return metadata, collected

    def collect_company(
        self,
        universe_row: dict[str, Any],
        sec_map: dict[str, dict[str, Any]],
        *,
        collect_sec: bool,
        collect_news: bool,
        collect_intraday: bool,
    ) -> CompanyCollectionResult:
        symbol = str(universe_row["Symbol"]).upper()
        company_dir = self.company_root / symbol
        company_dir.mkdir(parents=True, exist_ok=True)
        collected_at = utc_now()
        collected: dict[str, Any] = {}
        errors: dict[str, str] = {}
        yahoo_metadata: dict[str, Any] = {}

        try:
            yahoo_metadata, yahoo_collected = self._collect_yahoo(
                symbol,
                company_dir,
                collected_at,
                collect_news,
                collect_intraday,
            )
            collected.update(yahoo_collected)
        except Exception as exc:
            errors["yahoo"] = str(exc)

        sec_entry = sec_map.get(symbol)
        if collect_sec:
            if sec_entry:
                try:
                    collected["sec"] = self._collect_sec(
                        symbol,
                        company_dir,
                        sec_entry,
                        collected_at,
                    )
                except Exception as exc:
                    errors["sec"] = str(exc)
            else:
                errors["sec"] = "SEC ticker mapping not found"

        identity = {
            "symbol": symbol,
            "name": universe_row.get("Name"),
            "sector": universe_row.get("Sector"),
            "universe_rank": universe_row.get("UniverseRank"),
            "universe_weight": universe_row.get("Weight"),
            "sec": sec_entry,
            "market_metadata": yahoo_metadata,
            "updated_at_utc": collected_at.isoformat(),
        }
        _write_json(company_dir / "identity" / "latest.json", identity)
        status = "成功" if not errors else ("部分成功" if collected else "失败")
        return CompanyCollectionResult(symbol, status, collected, errors)

    def _write_public_reference_files(self, universe: pd.DataFrame) -> None:
        universe_dir = self.public_root / "universe"
        universe_dir.mkdir(parents=True, exist_ok=True)
        universe.to_csv(universe_dir / "latest.csv", index=False, encoding="utf-8-sig")
        if "Sector" in universe.columns:
            sectors = universe[["Symbol", "Name", "Sector"]].copy()
            (self.public_root / "sectors").mkdir(parents=True, exist_ok=True)
            sectors.to_csv(
                self.public_root / "sectors" / "latest.csv",
                index=False,
                encoding="utf-8-sig",
            )

    def _collect_public_market(self) -> dict[str, Any]:
        symbols = [
            str(symbol).upper()
            for symbol in self.config.get(
                "public_market_symbols",
                ["SPY", "QQQ", "IWM", "^VIX", "^TNX"],
            )
        ]
        frames: list[pd.DataFrame] = []
        errors: dict[str, str] = {}
        for symbol in symbols:
            try:
                payload = self.client.get_json(
                    YAHOO_CHART_URL.format(symbol=quote(symbol, safe="")),
                    source="yahoo",
                    params={
                        "range": str(self.config.get("intraday_range", "5d")),
                        "interval": str(self.config.get("intraday_interval", "5m")),
                        "includePrePost": "true",
                    },
                )
                _, bars = parse_yahoo_chart(payload, symbol)
                frames.append(bars)
            except Exception as exc:
                errors[symbol] = str(exc)
        rows = _merge_parquet(
            self.public_root / "market" / "intraday.parquet",
            pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(),
            keys=["Symbol", "Datetime"],
            sort_by=["Symbol", "Datetime"],
        )
        return {"symbols": symbols, "rows": rows, "errors": errors}

    def collect(
        self,
        *,
        symbols: Iterable[str] | None = None,
        limit: int | None = None,
        workers: int = 4,
        collect_sec: bool = True,
        collect_news: bool = True,
        collect_intraday: bool = True,
    ) -> dict[str, Any]:
        started_at = utc_now()
        universe = load_universe(self.settings).copy()
        universe["Symbol"] = universe["Symbol"].astype(str).str.upper()
        if symbols:
            requested = {str(symbol).upper() for symbol in symbols}
            universe = universe.loc[universe["Symbol"].isin(requested)]
        if limit is not None:
            universe = universe.head(max(0, int(limit)))
        if universe.empty:
            raise ValueError("no matching companies in the research universe")

        self._write_public_reference_files(load_universe(self.settings))
        public_market = self._collect_public_market() if collect_intraday else {}

        sec_map: dict[str, dict[str, Any]] = {}
        sec_map_error: str | None = None
        if collect_sec:
            try:
                ticker_payload = self.client.get_json(SEC_TICKERS_URL, source="sec")
                sec_map = normalise_sec_ticker_map(ticker_payload)
                self._archive_raw(
                    self.public_root / "sec" / "ticker_map",
                    ticker_payload,
                    started_at,
                )
            except Exception as exc:
                sec_map_error = str(exc)

        results: list[CompanyCollectionResult] = []
        row_dicts = universe.to_dict("records")
        worker_count = max(1, min(int(workers), 8, len(row_dicts)))
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            futures = {
                executor.submit(
                    self.collect_company,
                    row,
                    sec_map,
                    collect_sec=collect_sec and sec_map_error is None,
                    collect_news=collect_news,
                    collect_intraday=collect_intraday,
                ): row["Symbol"]
                for row in row_dicts
            }
            for future in as_completed(futures):
                results.append(future.result())

        if collect_sec and sec_map_error is not None:
            for item in results:
                item.errors["sec"] = sec_map_error
                if item.status == "成功":
                    item.status = "部分成功"
        results.sort(key=lambda item: item.symbol)
        finished_at = utc_now()
        manifest = {
            "started_at_utc": started_at.isoformat(),
            "finished_at_utc": finished_at.isoformat(),
            "duration_seconds": round((finished_at - started_at).total_seconds(), 3),
            "company_count": len(results),
            "success_count": sum(item.status == "成功" for item in results),
            "partial_count": sum(item.status == "部分成功" for item in results),
            "failure_count": sum(item.status == "失败" for item in results),
            "sources": {
                "sec": collect_sec,
                "news": collect_news,
                "intraday": collect_intraday,
            },
            "sec_ticker_map_error": sec_map_error,
            "public_market": public_market,
            "companies": [
                {
                    "symbol": item.symbol,
                    "status": item.status,
                    "collected": item.collected,
                    "errors": item.errors,
                }
                for item in results
            ],
        }
        manifest_dir = self.public_root / "manifests"
        _write_json(manifest_dir / f"collection_{_timestamp_text(finished_at)}.json", manifest)
        _write_json(manifest_dir / "latest.json", manifest)
        return manifest
