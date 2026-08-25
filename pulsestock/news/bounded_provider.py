"""Bounded, auditable NewsAPI Everything adapter with no credential persistence.

This module intentionally stops at provider collection.  Archive bindings,
receipts, checkpoints, and collection snapshots belong to later workflow units.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Callable, Literal, Protocol

from pulsestock.news.event_types import NewsQueryStatus
from pulsestock.news.event_rule_catalog import (
    CatalogValidationError,
    EventDiscoveryQueryCatalogV1,
    _parse_query,
)
from pulsestock.news.universe_snapshot import CanonicalUniverseSnapshotV1
from pulsestock.news.workflow_primitives import (
    canonical_sha256,
    canonicalize_article_url,
    format_utc_z,
)


_ORIGINS = {"SYNTHETIC_TEST", "REAL_PROVIDER"}
_REQUEST_KEYS = {"q", "from", "to", "language", "sortBy", "pageSize", "page"}
_ENVELOPE_KEYS = {"status", "totalResults", "articles"}


def _utc(value: datetime, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} is required")
    return " ".join(value.strip().split())


def _optional_text(value: object, *, context: str) -> str | None:
    if value is None:
        return None
    return _text(value, context=context)


def _positive_finite(value: object, *, context: str, zero_allowed: bool = False) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{context} must be finite")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context} must be finite") from exc
    if not math.isfinite(number) or number < 0 or (not zero_allowed and number == 0):
        raise ValueError(f"{context} must be {'non-negative' if zero_allowed else 'positive'} finite")
    return number


def _positive_int_or_none(value: object, *, context: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{context} must be a positive integer or None")
    return value


def _parse_provider_time(value: object) -> datetime:
    raw = _text(value, context="article publishedAt")
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("article publishedAt is invalid") from exc
    return _utc(parsed, context="article publishedAt")


def _sha256(value: object, *, context: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


def _validated_discovery_catalog(value: object) -> EventDiscoveryQueryCatalogV1:
    """Round-trip the concrete U03 catalog through its intrinsic verifier."""

    if not isinstance(value, EventDiscoveryQueryCatalogV1):
        raise TypeError("discovery_catalog must be EventDiscoveryQueryCatalogV1")
    try:
        payload = {
            "schema_version": value.schema_version,
            "definitions": [
                {
                    "query_id": item.query_id, "rule_families": list(item.rule_families),
                    "query_text": item.query_text, "language": item.language,
                    "sort_by": item.sort_by, "page_size": item.page_size,
                }
                for item in value.definitions
            ],
            "rule_query_mapping": {key: list(item) for key, item in value.rule_query_mapping.items()},
            "rule_clauses": {key: list(item) for key, item in value.rule_clauses.items()},
            "recall_corpus_sha256": value.recall_corpus_sha256,
            "catalog_hash": value.catalog_hash,
        }
        return _parse_query(payload, expected_schema_version=value.schema_version)
    except (AttributeError, CatalogValidationError, TypeError, ValueError) as exc:
        raise ValueError("discovery catalog fails intrinsic schema/hash/mapping validation") from exc


@dataclass(frozen=True)
class NewsQueryDefinitionV1:
    query_id: str
    query_kind: Literal["SYMBOL_DIRECT", "EVENT_DISCOVERY"]
    symbol: str | None
    issuer_id: str | None
    cik: str | None
    rule_ids: tuple[str, ...]
    query_text: str
    language: Literal["en"] = "en"
    sort_by: Literal["publishedAt"] = "publishedAt"
    page_size: Literal[100] = 100
    event_discovery_query_catalog_hash: str = ""
    query_definition_hash: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "query_id", _text(self.query_id, context="query_id"))
        if self.query_kind not in {"SYMBOL_DIRECT", "EVENT_DISCOVERY"}:
            raise ValueError("query_kind is unsupported")
        object.__setattr__(self, "rule_ids", tuple(_text(item, context="rule_id") for item in self.rule_ids))
        object.__setattr__(self, "query_text", _text(self.query_text, context="query_text"))
        if self.language != "en" or self.sort_by != "publishedAt" or self.page_size != 100:
            raise ValueError("query request parameters must be NewsAPI English publishedAt pageSize=100")
        if self.query_kind == "SYMBOL_DIRECT":
            if not all((self.symbol, self.issuer_id, self.cik)) or self.rule_ids:
                raise ValueError("direct query identity and rule permissions are invalid")
            symbol = _text(self.symbol, context="symbol").upper()
            issuer_id = _text(self.issuer_id, context="issuer_id")
            cik = _text(self.cik, context="cik").zfill(10)
            if issuer_id != f"CIK:{cik}" or not cik.isdigit():
                raise ValueError("direct query identity is inconsistent")
            object.__setattr__(self, "symbol", symbol)
            object.__setattr__(self, "issuer_id", issuer_id)
            object.__setattr__(self, "cik", cik)
        elif any(value is not None for value in (self.symbol, self.issuer_id, self.cik)):
            raise ValueError("discovery query identity and rule permissions are invalid")
        if len(set(self.rule_ids)) != len(self.rule_ids):
            raise ValueError("rule_ids must be unique and ordered")
        object.__setattr__(self, "event_discovery_query_catalog_hash", _sha256(self.event_discovery_query_catalog_hash, context="event_discovery_query_catalog_hash"))
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if self.query_definition_hash and self.query_definition_hash != expected:
            raise ValueError("query_definition_hash does not match definition")
        object.__setattr__(self, "query_definition_hash", expected)

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "query_id": self.query_id, "query_kind": self.query_kind, "symbol": self.symbol,
            "issuer_id": self.issuer_id, "cik": self.cik,
            "rule_ids": list(self.rule_ids), "query_text": self.query_text, "language": self.language,
            "sort_by": self.sort_by, "page_size": self.page_size,
            "event_discovery_query_catalog_hash": self.event_discovery_query_catalog_hash,
        }
        if include_hash:
            value["query_definition_hash"] = self.query_definition_hash
        return value


def build_query_definitions(
    universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
) -> tuple[NewsQueryDefinitionV1, ...]:
    """Build ordered direct queries bound to one intrinsically valid U03 catalog."""

    if not isinstance(universe, CanonicalUniverseSnapshotV1):
        raise TypeError("universe must be CanonicalUniverseSnapshotV1")
    catalog = _validated_discovery_catalog(discovery_catalog)
    direct = tuple(
        NewsQueryDefinitionV1(
            query_id=f"SYMBOL_DIRECT:{row.symbol}", query_kind="SYMBOL_DIRECT", symbol=row.symbol,
            issuer_id=row.issuer_id, cik=row.cik,
            rule_ids=(), query_text=f'"{row.symbol}" AND "{row.issuer_name}"',
            event_discovery_query_catalog_hash=catalog.catalog_hash,
        )
        for row in universe.rows
    )
    discovery: list[NewsQueryDefinitionV1] = []
    for raw in catalog.definitions:
        rules = tuple(sorted(rule_id for rule_id, query_ids in catalog.rule_query_mapping.items() if raw.query_id in query_ids))
        discovery.append(NewsQueryDefinitionV1(
            query_id=raw.query_id, query_kind="EVENT_DISCOVERY", symbol=None, issuer_id=None,
            cik=None, rule_ids=rules, query_text=raw.query_text,
            language=raw.language, sort_by=raw.sort_by, page_size=raw.page_size,
            event_discovery_query_catalog_hash=catalog.catalog_hash,
        ))
    ordered = tuple(sorted(discovery, key=lambda item: item.query_id))
    all_ids = [item.query_id for item in (*direct, *ordered)]
    if len(all_ids) != len(set(all_ids)):
        raise ValueError("query IDs must be globally unique")
    return (*direct, *ordered)


@dataclass(frozen=True)
class ProviderNormalizedResultV1:
    provider_result_hash: str
    provider_result_id: str | None
    provider_source_id: str | None
    provider_source_name: str
    title: str
    url: str
    published_at_utc: datetime
    content_fingerprint: str

    def to_mapping(self) -> dict[str, object]:
        return {
            "provider_result_hash": self.provider_result_hash, "provider_result_id": self.provider_result_id,
            "provider_source_id": self.provider_source_id, "provider_source_name": self.provider_source_name,
            "title": self.title, "url": self.url, "published_at_utc": format_utc_z(self.published_at_utc),
            "content_fingerprint": self.content_fingerprint,
        }


@dataclass(frozen=True)
class ProviderPageAuditV1:
    query_id: str
    page_number: int
    request_without_secret: Mapping[str, object]
    requested_at_utc: datetime
    completed_at_utc: datetime
    http_status: int
    provider_total_results: int | None
    normalized_response_envelope: Mapping[str, object]
    ordered_provider_result_hashes: tuple[str, ...]
    terminal_page: bool
    response_sha256: str

    @property
    def page_audit_hash(self) -> str:
        return canonical_sha256(self.to_mapping())

    def to_mapping(self) -> dict[str, object]:
        return {
            "query_id": self.query_id, "page_number": self.page_number,
            "request_without_secret": dict(self.request_without_secret),
            "requested_at_utc": format_utc_z(self.requested_at_utc), "completed_at_utc": format_utc_z(self.completed_at_utc),
            "http_status": self.http_status, "provider_total_results": self.provider_total_results,
            "normalized_response_envelope": dict(self.normalized_response_envelope),
            "ordered_provider_result_hashes": list(self.ordered_provider_result_hashes),
            "terminal_page": self.terminal_page, "response_sha256": self.response_sha256,
        }


@dataclass(frozen=True)
class ProviderAuditBundleV1:
    schema_version: Literal["provider-audit-bundle-v1"]
    origin: Literal["SYNTHETIC_TEST", "REAL_PROVIDER"]
    capability_snapshot_hash: str
    pages: tuple[ProviderPageAuditV1, ...]
    bundle_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "provider-audit-bundle-v1" or self.origin not in _ORIGINS:
            raise ValueError("provider audit bundle schema or origin is invalid")
        pages = tuple(self.pages)
        if any(not isinstance(page, ProviderPageAuditV1) for page in pages):
            raise ValueError("provider audit bundle pages are invalid")
        object.__setattr__(self, "pages", pages)
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if self.bundle_hash != expected:
            raise ValueError("provider audit bundle hash does not match")

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version, "origin": self.origin,
            "capability_snapshot_hash": self.capability_snapshot_hash,
            "pages": [page.to_mapping() for page in self.pages],
        }
        if include_hash:
            value["bundle_hash"] = self.bundle_hash
        return value


@dataclass(frozen=True)
class BoundedQueryResultV1:
    status: NewsQueryStatus
    provider_total_results: int | None
    page_audits: tuple[ProviderPageAuditV1, ...]
    normalized_results: tuple[ProviderNormalizedResultV1, ...]
    error_code: str | None


@dataclass(frozen=True)
class ProviderCapabilitySnapshotV1:
    schema_version: Literal["provider-capability-snapshot-v1"]
    provider: Literal["newsapi-everything-v1", "yahoo-unbounded"]
    origin: Literal["SYNTHETIC_TEST", "REAL_PROVIDER"]
    adapter_version: str
    provider_tier: str
    capability_source_url: str
    normalized_capability_evidence: Mapping[str, object]
    capability_evidence_sha256: str
    observed_at_utc: datetime
    request_timeout_seconds: float
    max_run_duration_seconds: float
    max_requests_per_run: int | None
    max_requests_per_day: int | None
    max_requests_per_month: int | None
    max_results_per_query: int | None
    max_page_size: int
    max_concurrency: int
    minimum_inter_request_seconds: float
    p95_request_latency_seconds: float
    content_delay_seconds: int
    supports_from_to_window: bool
    supports_total_results: bool
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "provider-capability-snapshot-v1" or self.provider not in {"newsapi-everything-v1", "yahoo-unbounded"} or self.origin not in _ORIGINS:
            raise ValueError("provider capability identity is invalid")
        for name in ("adapter_version", "provider_tier", "capability_source_url"):
            object.__setattr__(self, name, _text(getattr(self, name), context=name))
        observed = _utc(self.observed_at_utc, context="observed_at_utc")
        object.__setattr__(self, "observed_at_utc", observed)
        if canonical_sha256(dict(self.normalized_capability_evidence)) != self.capability_evidence_sha256:
            raise ValueError("capability evidence hash does not match")
        for name in ("request_timeout_seconds", "max_run_duration_seconds", "p95_request_latency_seconds"):
            object.__setattr__(self, name, _positive_finite(getattr(self, name), context=name))
        object.__setattr__(self, "minimum_inter_request_seconds", _positive_finite(self.minimum_inter_request_seconds, context="minimum_inter_request_seconds", zero_allowed=True))
        for name in ("max_requests_per_run", "max_requests_per_day", "max_requests_per_month", "max_results_per_query"):
            object.__setattr__(self, name, _positive_int_or_none(getattr(self, name), context=name))
        if isinstance(self.max_page_size, bool) or not isinstance(self.max_page_size, int) or self.max_page_size <= 0:
            raise ValueError("max_page_size must be positive")
        if isinstance(self.max_concurrency, bool) or not isinstance(self.max_concurrency, int) or self.max_concurrency <= 0:
            raise ValueError("max_concurrency must be positive")
        if isinstance(self.content_delay_seconds, bool) or not isinstance(self.content_delay_seconds, int) or self.content_delay_seconds < 0:
            raise ValueError("content_delay_seconds must be non-negative")
        if not isinstance(self.supports_from_to_window, bool) or not isinstance(self.supports_total_results, bool):
            raise ValueError("provider capability support fields must be booleans")
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if self.snapshot_hash != expected:
            raise ValueError("provider capability snapshot hash does not match")

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version, "provider": self.provider, "origin": self.origin,
            "adapter_version": self.adapter_version, "provider_tier": self.provider_tier,
            "capability_source_url": self.capability_source_url,
            "normalized_capability_evidence": dict(self.normalized_capability_evidence),
            "capability_evidence_sha256": self.capability_evidence_sha256,
            "observed_at_utc": format_utc_z(self.observed_at_utc),
            "request_timeout_seconds": self.request_timeout_seconds, "max_run_duration_seconds": self.max_run_duration_seconds,
            "max_requests_per_run": self.max_requests_per_run, "max_requests_per_day": self.max_requests_per_day,
            "max_requests_per_month": self.max_requests_per_month, "max_results_per_query": self.max_results_per_query,
            "max_page_size": self.max_page_size, "max_concurrency": self.max_concurrency,
            "minimum_inter_request_seconds": self.minimum_inter_request_seconds,
            "p95_request_latency_seconds": self.p95_request_latency_seconds,
            "content_delay_seconds": self.content_delay_seconds, "supports_from_to_window": self.supports_from_to_window,
            "supports_total_results": self.supports_total_results,
        }
        if include_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value


class BoundedNewsProviderV1(Protocol):
    def query(
        self,
        definition: NewsQueryDefinitionV1,
        *,
        window_started_at_utc: datetime,
        content_cutoff_utc: datetime,
        request_timeout_seconds: float,
        deadline_utc: datetime,
        resume_page_audits: Sequence[ProviderPageAuditV1] = (),
        page_observer: Callable[[ProviderPageAuditV1], None] | None = None,
    ) -> BoundedQueryResultV1: ...


def _request_for(definition: NewsQueryDefinitionV1, start: datetime, cutoff: datetime, page_number: int) -> dict[str, object]:
    return {
        "q": definition.query_text, "from": format_utc_z(start), "to": format_utc_z(cutoff),
        "language": "en", "sortBy": "publishedAt", "pageSize": 100, "page": page_number,
    }


def _verified_result_hash(article: object, adapter_version: str, start: datetime, cutoff: datetime) -> str:
    required = {"providerResultId", "providerSourceId", "providerSourceName", "title", "url", "publishedAt", "description", "content", "fieldHashes"}
    if not isinstance(article, Mapping) or set(article) != required or not isinstance(article["fieldHashes"], Mapping):
        raise ValueError("provider normalized article keys are invalid")
    fields = {key: article[key] for key in required if key != "fieldHashes"}
    if set(article["fieldHashes"]) != set(fields) or any(article["fieldHashes"][key] != canonical_sha256(value) for key, value in fields.items()):
        raise ValueError("provider normalized article field hashes are invalid")
    if _text(fields["providerSourceName"], context="provider source name") != fields["providerSourceName"] or _text(fields["title"], context="title") != fields["title"] or canonicalize_article_url(_text(fields["url"], context="url")) != fields["url"]:
        raise ValueError("provider normalized article fields are not canonical")
    for name in ("providerResultId", "providerSourceId", "description", "content"):
        if fields[name] is not None and (_text(fields[name], context=name) != fields[name]):
            raise ValueError("provider normalized optional article field is not canonical")
    published = _parse_provider_time(fields["publishedAt"])
    if format_utc_z(published) != fields["publishedAt"] or not start <= published <= cutoff:
        raise ValueError("provider normalized article time is invalid")
    return canonical_sha256({"provider": "newsapi-everything-v1", "adapter_version": adapter_version, **fields, "fieldHashes": dict(article["fieldHashes"])})


def verify_provider_audit_bundle(bundle: ProviderAuditBundleV1, capability: ProviderCapabilitySnapshotV1, *, definition: NewsQueryDefinitionV1, window_started_at_utc: datetime, content_cutoff_utc: datetime, expected_origin: Literal["SYNTHETIC_TEST", "REAL_PROVIDER"] | None = None, allow_empty_zero_call: bool = False) -> None:
    """Rebuild page/bundle integrity and prevent synthetic artifacts becoming real evidence."""

    if not isinstance(bundle, ProviderAuditBundleV1) or not isinstance(capability, ProviderCapabilitySnapshotV1):
        raise TypeError("bundle and capability must use V1 contracts")
    if bundle.origin != capability.origin or bundle.capability_snapshot_hash != capability.snapshot_hash:
        raise ValueError("provider audit origin or capability does not match")
    if expected_origin is not None and bundle.origin != expected_origin:
        raise ValueError("provider audit origin does not match required context")
    if not isinstance(definition, NewsQueryDefinitionV1):
        raise TypeError("definition must be NewsQueryDefinitionV1")
    start = _utc(window_started_at_utc, context="window_started_at_utc")
    cutoff = _utc(content_cutoff_utc, context="content_cutoff_utc")
    if start > cutoff:
        raise ValueError("provider audit window is inverted")
    if not isinstance(allow_empty_zero_call, bool):
        raise TypeError("allow_empty_zero_call must be bool")
    if not bundle.pages:
        if not allow_empty_zero_call:
            raise ValueError("empty provider audit requires explicit zero-call context")
        if bundle.bundle_hash != canonical_sha256(bundle.to_mapping(include_hash=False)):
            raise ValueError("provider audit bundle hash does not match")
        return
    response_hashes: set[str] = set()
    result_hashes: set[str] = set()
    total: int | None = None
    returned = 0
    for index, page in enumerate(bundle.pages, start=1):
        expected_request = _request_for(definition, start, cutoff, index)
        if page.query_id != definition.query_id or page.page_number != index or dict(page.request_without_secret) != expected_request or set(page.normalized_response_envelope) != _ENVELOPE_KEYS:
            raise ValueError("provider page audit structure is invalid")
        if page.response_sha256 != canonical_sha256(dict(page.normalized_response_envelope)):
            raise ValueError("provider page audit response hash does not match")
        if page.response_sha256 in response_hashes:
            raise ValueError("provider audit contains a duplicate response")
        response_hashes.add(page.response_sha256)
        page_total = page.normalized_response_envelope["totalResults"]
        articles = page.normalized_response_envelope["articles"]
        if page.http_status != 200 or page.normalized_response_envelope["status"] != "ok" or not isinstance(page_total, int) or isinstance(page_total, bool) or page_total < 0 or not isinstance(articles, list) or len(articles) > 100:
            raise ValueError("provider audit envelope is invalid")
        if total is None:
            total = page_total
        elif total != page_total:
            raise ValueError("provider audit totalResults changes across pages")
        reconstructed = tuple(_verified_result_hash(article, capability.adapter_version, start, cutoff) for article in articles)
        if reconstructed != page.ordered_provider_result_hashes or any(item in result_hashes for item in reconstructed):
            raise ValueError("provider audit result order or uniqueness is invalid")
        result_hashes.update(reconstructed)
        returned += len(reconstructed)
        expected_count = min(100, total - (index - 1) * 100)
        if expected_count < 0 or len(articles) != expected_count or page.terminal_page != (returned == total):
            raise ValueError("provider audit terminal marker is invalid")
    if total is None or returned != total or not bundle.pages[-1].terminal_page:
        raise ValueError("provider audit does not reconstruct complete pagination")
    if bundle.bundle_hash != canonical_sha256(bundle.to_mapping(include_hash=False)):
        raise ValueError("provider audit bundle hash does not match")


class NewsApiEverythingProviderV1:
    endpoint = "https://newsapi.org/v2/everything"
    page_size = 100

    def __init__(self, api_key: str, capability: ProviderCapabilitySnapshotV1, *, session: Any, clock: Callable[[], datetime]) -> None:
        self._api_key = _text(api_key, context="api_key")
        if not isinstance(capability, ProviderCapabilitySnapshotV1) or capability.provider != "newsapi-everything-v1":
            raise ValueError("NewsAPI provider requires newsapi-everything-v1 capability")
        self.capability = capability
        self._session = session
        self._clock = clock

    def __repr__(self) -> str:
        return f"NewsApiEverythingProviderV1(origin={self.capability.origin!r}, tier={self.capability.provider_tier!r})"

    def preflight(self, definitions: Sequence[NewsQueryDefinitionV1], *, window_started_at_utc: datetime, content_cutoff_utc: datetime, deadline_utc: datetime) -> None:
        """Validate a bounded whole catalog before any transport is allowed."""

        start = _utc(window_started_at_utc, context="window_started_at_utc")
        cutoff = _utc(content_cutoff_utc, context="content_cutoff_utc")
        deadline = _utc(deadline_utc, context="deadline_utc")
        now = _utc(self._clock(), context="clock")
        if not definitions or start > cutoff or deadline <= now or not self.capability.supports_from_to_window or not self.capability.supports_total_results or self.capability.max_page_size < self.page_size or self.capability.max_results_per_query is None:
            raise ValueError("PROVIDER_CAPACITY_INSUFFICIENT")
        if cutoff > now - timedelta(seconds=self.capability.content_delay_seconds):
            raise ValueError("PROVIDER_CAPACITY_INSUFFICIENT")
        for definition in definitions:
            if not isinstance(definition, NewsQueryDefinitionV1):
                raise ValueError("PROVIDER_CAPACITY_INSUFFICIENT")
        pages_per_query = math.ceil(self.capability.max_results_per_query / self.page_size)
        required_requests = len(definitions) * pages_per_query
        concurrency_groups = math.ceil(required_requests / self.capability.max_concurrency)
        hard_worst_case_duration = (
            concurrency_groups * self.capability.request_timeout_seconds
            + max(0, required_requests - 1) * self.capability.minimum_inter_request_seconds
        )
        limits = (self.capability.max_requests_per_run, self.capability.max_requests_per_day, self.capability.max_requests_per_month)
        if any(limit is not None and required_requests > limit for limit in limits) or hard_worst_case_duration > self.capability.max_run_duration_seconds or hard_worst_case_duration > (deadline - now).total_seconds():
            raise ValueError("PROVIDER_CAPACITY_INSUFFICIENT")

    def query(
        self,
        definition: NewsQueryDefinitionV1,
        *,
        window_started_at_utc: datetime,
        content_cutoff_utc: datetime,
        request_timeout_seconds: float,
        deadline_utc: datetime,
        resume_page_audits: Sequence[ProviderPageAuditV1] = (),
        page_observer: Callable[[ProviderPageAuditV1], None] | None = None,
    ) -> BoundedQueryResultV1:
        start = _utc(window_started_at_utc, context="window_started_at_utc")
        cutoff = _utc(content_cutoff_utc, context="content_cutoff_utc")
        deadline = _utc(deadline_utc, context="deadline_utc")
        timeout_requested = _positive_finite(request_timeout_seconds, context="request_timeout_seconds")
        if timeout_requested > self.capability.request_timeout_seconds:
            raise ValueError("request_timeout_seconds exceeds admitted provider capability")
        if not isinstance(definition, NewsQueryDefinitionV1) or start > cutoff:
            raise ValueError("query definition or window is invalid")
        if deadline <= _utc(self._clock(), context="clock"):
            return self._failed("DEADLINE_EXCEEDED", (), None)
        if not self.capability.supports_from_to_window or not self.capability.supports_total_results or self.capability.max_page_size < self.page_size or self.capability.max_results_per_query is None:
            return self._failed("PROVIDER_CAPABILITY_UNSUPPORTED", (), None)
        if page_observer is not None and not callable(page_observer):
            raise TypeError("page_observer must be callable or None")
        pages, results, seen_responses, seen_results, seen_result_ids, total = self._validated_resume_state(
            definition, start, cutoff, resume_page_audits
        )
        page_number = len(pages) + 1
        while True:
            now = _utc(self._clock(), context="clock")
            remaining = (deadline - now).total_seconds()
            if remaining <= 0:
                return self._failed("DEADLINE_EXCEEDED", pages, total)
            request = _request_for(definition, start, cutoff, page_number)
            try:
                response = self._session.get(self.endpoint, params=request, headers={"X-Api-Key": self._api_key}, timeout=min(timeout_requested, self.capability.request_timeout_seconds, remaining))
            except TimeoutError:
                completed = _utc(self._clock(), context="clock")
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, 0, {}))
                return self._failed("REQUEST_TIMEOUT", pages, total)
            except Exception:
                completed = _utc(self._clock(), context="clock")
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, 0, {}))
                return self._failed("TRANSPORT_ERROR", pages, total)
            status_code = getattr(response, "status_code", None)
            completed = _utc(self._clock(), context="clock")
            if completed > deadline:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, status_code, {}))
                return self._failed("DEADLINE_EXCEEDED", pages, total)
            if status_code == 429:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, status_code, {}))
                return self._failed("HTTP_429", pages, total)
            if not isinstance(status_code, int) or status_code < 200 or status_code >= 300:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, status_code, {}))
                return self._failed(f"HTTP_{status_code}" if isinstance(status_code, int) else "HTTP_INVALID", pages, total)
            try:
                raw = response.json()
            except Exception:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, status_code, {}))
                return self._failed("MALFORMED_RESPONSE", pages, total)
            try:
                envelope, page_results = self._normalize_response(raw)
            except (TypeError, ValueError):
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, completed, status_code, raw))
                return self._failed("MALFORMED_RESPONSE", pages, total)
            normalized_at = _utc(self._clock(), context="clock")
            response_hash = canonical_sha256(envelope)
            hashes = tuple(item.provider_result_hash for item in page_results)
            if normalized_at > deadline:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                return self._failed("DEADLINE_EXCEEDED", pages, total)
            if response_hash in seen_responses:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                return self._failed("DUPLICATE_RESPONSE", pages, total)
            seen_responses.add(response_hash)
            page_total = envelope["totalResults"]
            if total is None:
                total = page_total
                if total > self.capability.max_results_per_query:
                    pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                    return self._failed("RESULT_CAP_EXHAUSTED", pages, total)
            elif total != page_total:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                return self._failed("TOTAL_RESULTS_CHANGED", pages, total)
            if not page_results and len(results) < total:
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                return self._failed("EMPTY_INTERMEDIATE_PAGE", pages, total)
            if len(page_results) > self.page_size or (len(results) + len(page_results) < total and len(page_results) != self.page_size):
                pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                return self._failed("PAGE_GAP" if len(page_results) <= self.page_size else "MALFORMED_RESPONSE", pages, total)
            try:
                for result in page_results:
                    if result.provider_result_hash in seen_results or (
                        result.provider_result_id is not None and result.provider_result_id in seen_result_ids
                    ):
                        pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                        return self._failed("DUPLICATE_RESULT", pages, total)
                    if not start <= result.published_at_utc <= cutoff:
                        pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                        return self._failed("CONTENT_WINDOW_VIOLATION", pages, total)
                    seen_results.add(result.provider_result_hash)
                    if result.provider_result_id is not None:
                        seen_result_ids.add(result.provider_result_id)
                terminal = len(results) + len(page_results) == total
                if len(results) + len(page_results) > total:
                    pages.append(self._failure_audit(definition.query_id, page_number, request, now, normalized_at, status_code, raw))
                    return self._failed("MALFORMED_RESPONSE", pages, total)
                page_audit = ProviderPageAuditV1(definition.query_id, page_number, request, now, normalized_at, status_code, total, envelope, hashes, terminal, response_hash)
                pages.append(page_audit)
                results.extend(page_results)
            except ValueError:
                return self._failed("MALFORMED_RESPONSE", pages, total)
            if page_observer is not None:
                page_observer(page_audit)
            if terminal:
                status = NewsQueryStatus.COMPLETE_WITH_NEWS if results else NewsQueryStatus.COMPLETE_NO_NEWS
                return BoundedQueryResultV1(status, total, tuple(pages), tuple(results), None)
            page_number += 1

    def _validated_resume_state(
        self,
        definition: NewsQueryDefinitionV1,
        start: datetime,
        cutoff: datetime,
        resume_page_audits: Sequence[ProviderPageAuditV1],
    ) -> tuple[list[ProviderPageAuditV1], list[ProviderNormalizedResultV1], set[str], set[str], set[str], int | None]:
        if isinstance(resume_page_audits, (str, bytes)) or not isinstance(resume_page_audits, Sequence):
            raise TypeError("resume_page_audits must be a sequence")
        pages = list(resume_page_audits)
        results: list[ProviderNormalizedResultV1] = []
        seen_responses: set[str] = set()
        seen_results: set[str] = set()
        seen_result_ids: set[str] = set()
        total: int | None = None
        for index, page in enumerate(pages, start=1):
            if not isinstance(page, ProviderPageAuditV1):
                raise TypeError("resume_page_audits must contain ProviderPageAuditV1")
            envelope = page.normalized_response_envelope
            expected_request = _request_for(definition, start, cutoff, index)
            if (
                page.query_id != definition.query_id
                or page.page_number != index
                or dict(page.request_without_secret) != expected_request
                or page.http_status != 200
                or page.terminal_page
                or set(envelope) != _ENVELOPE_KEYS
                or envelope["status"] != "ok"
                or page.response_sha256 != canonical_sha256(dict(envelope))
                or page.response_sha256 in seen_responses
            ):
                raise ValueError("resume page audit is invalid")
            page_total = envelope["totalResults"]
            articles = envelope["articles"]
            if isinstance(page_total, bool) or not isinstance(page_total, int) or page_total <= 0 or not isinstance(articles, list) or len(articles) != self.page_size:
                raise ValueError("resume page envelope is invalid")
            if page.provider_total_results != page_total or (total is not None and total != page_total):
                raise ValueError("resume page totalResults is inconsistent")
            total = page_total
            reconstructed: list[ProviderNormalizedResultV1] = []
            for article in articles:
                result_hash = _verified_result_hash(article, self.capability.adapter_version, start, cutoff)
                if result_hash in seen_results:
                    raise ValueError("resume page result is duplicated")
                result_id = article["providerResultId"]
                if result_id is not None and result_id in seen_result_ids:
                    raise ValueError("resume page result ID is duplicated")
                published = _parse_provider_time(article["publishedAt"])
                result = ProviderNormalizedResultV1(
                    result_hash,
                    result_id,
                    article["providerSourceId"],
                    article["providerSourceName"],
                    article["title"],
                    article["url"],
                    published,
                    canonical_sha256({"title": article["title"], "url": article["url"]}),
                )
                reconstructed.append(result)
                seen_results.add(result_hash)
                if result_id is not None:
                    seen_result_ids.add(result_id)
            hashes = tuple(item.provider_result_hash for item in reconstructed)
            if page.ordered_provider_result_hashes != hashes or index * self.page_size >= page_total:
                raise ValueError("resume page order or terminal state is invalid")
            seen_responses.add(page.response_sha256)
            results.extend(reconstructed)
        return pages, results, seen_responses, seen_results, seen_result_ids, total

    def _normalize_response(self, raw: object) -> tuple[dict[str, object], list[ProviderNormalizedResultV1]]:
        if not isinstance(raw, Mapping) or set(raw) != _ENVELOPE_KEYS or raw["status"] != "ok" or isinstance(raw["totalResults"], bool) or not isinstance(raw["totalResults"], int) or raw["totalResults"] < 0 or not isinstance(raw["articles"], list):
            raise ValueError("invalid response envelope")
        articles: list[dict[str, object]] = []
        results: list[ProviderNormalizedResultV1] = []
        if len(raw["articles"]) > self.page_size:
            raise ValueError("page exceeds pageSize")
        for raw_article in raw["articles"]:
            envelope_article, result = self._normalize_article(raw_article)
            articles.append(envelope_article)
            results.append(result)
        return {"status": "ok", "totalResults": raw["totalResults"], "articles": articles}, results

    def _normalize_article(self, raw: object) -> tuple[dict[str, object], ProviderNormalizedResultV1]:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("source"), Mapping):
            raise ValueError("article is malformed")
        source = raw["source"]
        source_id = _optional_text(source.get("id"), context="source id")
        source_name = _text(source.get("name"), context="source name")
        result_id = _optional_text(raw.get("id"), context="provider result id")
        title = _text(raw.get("title"), context="title")
        url = canonicalize_article_url(_text(raw.get("url"), context="url"))
        published = _parse_provider_time(raw.get("publishedAt"))
        description = _optional_text(raw.get("description"), context="description")
        content = _optional_text(raw.get("content"), context="content")
        article = {"providerResultId": result_id, "providerSourceId": source_id, "providerSourceName": source_name, "title": title, "url": url, "publishedAt": format_utc_z(published), "description": description, "content": content}
        article["fieldHashes"] = {key: canonical_sha256(value) for key, value in article.items()}
        result_hash = canonical_sha256({"provider": "newsapi-everything-v1", "adapter_version": self.capability.adapter_version, **article})
        result = ProviderNormalizedResultV1(result_hash, result_id, source_id, source_name, title, url, published, canonical_sha256({"title": title, "url": url}))
        return article, result

    def _failure_audit(self, query_id: str, page_number: int, request: Mapping[str, object], requested_at: datetime, completed_at: datetime, status_code: object, raw: object) -> ProviderPageAuditV1:
        """Keep one secret-free marker; raw provider payload is never persisted on failure."""

        envelope = {
            "status": "FAILED",
            "totalResults": None,
            "articles": [],
        }
        return ProviderPageAuditV1(
            query_id, page_number, dict(request), requested_at, completed_at,
            status_code if isinstance(status_code, int) else 0, envelope["totalResults"], envelope,
            (), False, canonical_sha256(envelope),
        )

    def _failed(self, error_code: str, pages: Sequence[ProviderPageAuditV1], total: int | None) -> BoundedQueryResultV1:
        return BoundedQueryResultV1(NewsQueryStatus.FAILED, total, tuple(pages), (), error_code)


__all__ = [
    "BoundedNewsProviderV1", "BoundedQueryResultV1", "NewsApiEverythingProviderV1", "NewsQueryDefinitionV1",
    "ProviderAuditBundleV1", "ProviderCapabilitySnapshotV1", "ProviderNormalizedResultV1", "ProviderPageAuditV1",
    "build_query_definitions", "verify_provider_audit_bundle",
]
