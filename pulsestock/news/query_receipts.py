"""Strict query receipts, resumable checkpoints, and archive-bound snapshots.

The collection runner accepts only injected provider/clock/path inputs.  It never
discovers current pointers, credentials, or network transports on its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from pulsestock.news.bounded_provider import (
    BoundedQueryResultV1,
    NewsQueryDefinitionV1,
    ProviderAuditBundleV1,
    ProviderCapabilitySnapshotV1,
    ProviderNormalizedResultV1,
    ProviderPageAuditV1,
    _request_for,
    _verified_result_hash,
    build_query_definitions,
    verify_provider_audit_bundle,
)
from pulsestock.news.event_rule_catalog import EventDiscoveryQueryCatalogV1
from pulsestock.news.event_types import NewsQueryStatus
from pulsestock.news.source_rating_archive_catalog import (
    ArchiveDecisionSnapshot,
    ArchiveDecisionSnapshotV2,
    normalise_publisher,
    resolve_archive_publisher_identity,
)
from pulsestock.news.universe_snapshot import CanonicalUniverseSnapshotV1
from pulsestock.news.workflow_primitives import (
    canonical_json_bytes,
    canonical_sha256,
    canonicalize_article_url,
    format_utc_z,
    validate_exact_keys,
)
from pulsestock.research_archive import append_provider_result_observation


_PROVIDERS = {"newsapi-everything-v1", "yahoo-unbounded"}
_QUERY_KINDS = {"SYMBOL_DIRECT", "EVENT_DISCOVERY"}
_COMPLETE = {NewsQueryStatus.COMPLETE_WITH_NEWS, NewsQueryStatus.COMPLETE_NO_NEWS}
_CHECKPOINT_NAME = "checkpoint.json"
_UNATTEMPTED_ERROR_CODES = {
    "PROVIDER_CAPACITY_INSUFFICIENT", "UNBOUNDED_PROVIDER", "STOP_LOSS_NOT_ATTEMPTED",
}
_ATTEMPTED_ERROR_CODES = {
    "REQUEST_TIMEOUT", "TRANSPORT_ERROR", "MALFORMED_RESPONSE", "DEADLINE_EXCEEDED",
    "HTTP_429", "HTTP_INVALID", "DUPLICATE_RESPONSE", "RESULT_CAP_EXHAUSTED",
    "TOTAL_RESULTS_CHANGED", "EMPTY_INTERMEDIATE_PAGE", "PAGE_GAP", "DUPLICATE_RESULT",
    "CONTENT_WINDOW_VIOLATION",
}
_SUCCESS_HTTP_FAILURE_CODES = {
    "MALFORMED_RESPONSE", "DEADLINE_EXCEEDED", "DUPLICATE_RESPONSE",
    "RESULT_CAP_EXHAUSTED", "TOTAL_RESULTS_CHANGED", "EMPTY_INTERMEDIATE_PAGE",
    "PAGE_GAP", "DUPLICATE_RESULT", "CONTENT_WINDOW_VIOLATION",
}


def _utc(value: datetime, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _parse_utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"{context} must be a UTC Z timestamp")
    try:
        return _utc(datetime.fromisoformat(value[:-1] + "+00:00"), context=context)
    except ValueError as exc:
        raise ValueError(f"{context} must be a UTC Z timestamp") from exc


def _optional_utc(value: object, *, context: str) -> datetime | None:
    return None if value is None else _parse_utc(value, context=context)


def _text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} is required")
    return " ".join(value.strip().split())


def _optional_text(value: object, *, context: str) -> str | None:
    return None if value is None else _text(value, context=context)


def _sha(value: object, *, context: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


def _nonnegative_int(value: object, *, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{context} must be a non-negative integer")
    return value


def _is_attempted_error_code(value: str) -> bool:
    if value in _ATTEMPTED_ERROR_CODES:
        return True
    if not value.startswith("HTTP_"):
        return False
    status = value.removeprefix("HTTP_")
    return len(status) == 3 and status.isdigit() and 100 <= int(status) <= 599


def _run_id(value: object) -> str:
    text = _text(value, context="run_id")
    if text != text.lower():
        raise ValueError("run_id must be lowercase UUIDv4")
    try:
        parsed = UUID(text)
    except ValueError as exc:
        raise ValueError("run_id must be lowercase UUIDv4") from exc
    if parsed.version != 4 or str(parsed) != text:
        raise ValueError("run_id must be lowercase UUIDv4")
    return text


def _query_catalog_hash(
    definitions: Sequence[NewsQueryDefinitionV1],
    universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    capability: ProviderCapabilitySnapshotV1,
    start: datetime,
    cutoff: datetime,
    publisher_aliases_hash: str,
) -> str:
    return canonical_sha256({
        "definitions": [item.to_mapping() for item in definitions],
        "canonical_universe_snapshot_hash": universe.snapshot_hash,
        "canonical_symbol_list_hash": universe.symbol_list_hash,
        "issuer_projection_hash": universe.issuer_projection_hash,
        "event_discovery_query_catalog_hash": discovery_catalog.catalog_hash,
        "provider": capability.provider,
        "capability_snapshot_hash": capability.snapshot_hash,
        "publisher_aliases_hash": _sha(publisher_aliases_hash, context="publisher_aliases_hash"),
        "request_parameters": {"language": "en", "sort_by": "publishedAt", "page_size": 100},
        "article_window_started_at_utc": format_utc_z(start),
        "news_content_cutoff_utc": format_utc_z(cutoff),
    })


def _publisher_aliases_hash(value: Mapping[str, str] | None) -> str:
    aliases = {} if value is None else value
    if not isinstance(aliases, Mapping):
        raise TypeError("publisher_aliases must be a mapping or None")
    normalized: dict[str, str] = {}
    for key, target in aliases.items():
        if not isinstance(key, str) or not key.strip() or not isinstance(target, str) or not target.strip():
            raise ValueError("publisher_aliases keys and values must be non-empty strings")
        if key != key.strip() or target != target.strip():
            raise ValueError("publisher_aliases keys and values must already be canonical text")
        normalized[key] = target
    return canonical_sha256(dict(sorted(normalized.items())))


@dataclass(frozen=True)
class ProviderResultBindingV1:
    provider_result_hash: str
    provider_result_id: str | None
    occurrence_id: str
    publisher_source_id: str
    publisher_display_name: str
    publisher_normalized_name: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "provider_result_hash", _sha(self.provider_result_hash, context="provider_result_hash"))
        object.__setattr__(self, "provider_result_id", _optional_text(self.provider_result_id, context="provider_result_id"))
        object.__setattr__(self, "occurrence_id", _sha(self.occurrence_id, context="occurrence_id"))
        object.__setattr__(self, "publisher_source_id", _text(self.publisher_source_id, context="publisher_source_id"))
        object.__setattr__(self, "publisher_display_name", _text(self.publisher_display_name, context="publisher_display_name"))
        normalized = _text(self.publisher_normalized_name, context="publisher_normalized_name")
        if normalise_publisher(normalized) != normalized:
            raise ValueError("publisher_normalized_name must use archive normalization")
        object.__setattr__(self, "publisher_normalized_name", normalized)

    def to_mapping(self) -> dict[str, object]:
        return {
            "provider_result_hash": self.provider_result_hash,
            "provider_result_id": self.provider_result_id,
            "occurrence_id": self.occurrence_id,
            "publisher_source_id": self.publisher_source_id,
            "publisher_display_name": self.publisher_display_name,
            "publisher_normalized_name": self.publisher_normalized_name,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ProviderResultBindingV1":
        validate_exact_keys(value, (
            "provider_result_hash", "provider_result_id", "occurrence_id", "publisher_source_id",
            "publisher_display_name", "publisher_normalized_name",
        ), context="provider result binding")
        return cls(**value)


@dataclass(frozen=True)
class NewsQueryReceiptV2:
    query_id: str
    query_kind: Literal["SYMBOL_DIRECT", "EVENT_DISCOVERY"]
    symbol: str | None
    rule_ids: tuple[str, ...]
    query_text: str
    status: NewsQueryStatus
    query_started_at_utc: datetime | None
    completed_at_utc: datetime | None
    requested_from_utc: datetime
    requested_through_utc: datetime
    covered_from_utc: datetime | None
    covered_through_utc: datetime | None
    coverage_scope: str | None
    provider_total_results: int | None
    returned_result_count: int
    page_count: int
    result_bindings: tuple[ProviderResultBindingV1, ...]
    result_binding_list_hash: str
    page_audit_hashes: tuple[str, ...]
    query_definition_hash: str
    coverage_proven: bool
    error_code: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "query_id", _text(self.query_id, context="query_id"))
        if self.query_kind not in _QUERY_KINDS:
            raise ValueError("query_kind is unsupported")
        symbol = None if self.symbol is None else _text(self.symbol, context="symbol").upper()
        rules = tuple(_text(item, context="rule_id") for item in self.rule_ids)
        if len(rules) != len(set(rules)) or rules != tuple(sorted(rules)):
            raise ValueError("rule_ids must be sorted and unique")
        if self.query_kind == "SYMBOL_DIRECT" and (symbol is None or rules):
            raise ValueError("SYMBOL_DIRECT receipt requires one symbol and no rules")
        if self.query_kind == "EVENT_DISCOVERY" and symbol is not None:
            raise ValueError("EVENT_DISCOVERY receipt requires no symbol")
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "rule_ids", rules)
        object.__setattr__(self, "query_text", _text(self.query_text, context="query_text"))
        coverage_scope = _optional_text(self.coverage_scope, context="coverage_scope")
        error_code = _optional_text(self.error_code, context="error_code")
        object.__setattr__(self, "coverage_scope", coverage_scope)
        object.__setattr__(self, "error_code", error_code)
        try:
            status = self.status if isinstance(self.status, NewsQueryStatus) else NewsQueryStatus(self.status)
        except ValueError as exc:
            raise ValueError("receipt status is unsupported") from exc
        if status is NewsQueryStatus.STALE:
            raise ValueError("STALE can only be derived from a valid COMPLETE receipt")
        object.__setattr__(self, "status", status)
        start = None if self.query_started_at_utc is None else _utc(self.query_started_at_utc, context="query_started_at_utc")
        completed = None if self.completed_at_utc is None else _utc(self.completed_at_utc, context="completed_at_utc")
        requested_from = _utc(self.requested_from_utc, context="requested_from_utc")
        requested_through = _utc(self.requested_through_utc, context="requested_through_utc")
        if requested_from > requested_through or (start is None) != (completed is None):
            raise ValueError("receipt request/attempt times are invalid")
        if start is not None and not requested_through <= start <= completed:
            raise ValueError("attempted receipt times are not ordered")
        covered_from = None if self.covered_from_utc is None else _utc(self.covered_from_utc, context="covered_from_utc")
        covered_through = None if self.covered_through_utc is None else _utc(self.covered_through_utc, context="covered_through_utc")
        object.__setattr__(self, "query_started_at_utc", start)
        object.__setattr__(self, "completed_at_utc", completed)
        object.__setattr__(self, "requested_from_utc", requested_from)
        object.__setattr__(self, "requested_through_utc", requested_through)
        object.__setattr__(self, "covered_from_utc", covered_from)
        object.__setattr__(self, "covered_through_utc", covered_through)
        bindings = tuple(self.result_bindings)
        if any(not isinstance(item, ProviderResultBindingV1) for item in bindings):
            raise TypeError("result_bindings must contain ProviderResultBindingV1 values")
        if len({item.provider_result_hash for item in bindings}) != len(bindings) or len({item.occurrence_id for item in bindings}) != len(bindings):
            raise ValueError("result bindings must be unique")
        object.__setattr__(self, "result_bindings", bindings)
        returned = _nonnegative_int(self.returned_result_count, context="returned_result_count")
        pages = _nonnegative_int(self.page_count, context="page_count")
        audit_hashes = tuple(_sha(item, context="page_audit_hash") for item in self.page_audit_hashes)
        if pages != len(audit_hashes):
            raise ValueError("page_count must equal page_audit_hashes length")
        if _sha(self.result_binding_list_hash, context="result_binding_list_hash") != canonical_sha256([item.to_mapping() for item in bindings]):
            raise ValueError("result_binding_list_hash does not match bindings")
        object.__setattr__(self, "page_audit_hashes", audit_hashes)
        object.__setattr__(self, "query_definition_hash", _sha(self.query_definition_hash, context="query_definition_hash"))
        if not isinstance(self.coverage_proven, bool):
            raise TypeError("coverage_proven must be bool")
        if status in _COMPLETE:
            if start is None or covered_from != requested_from or covered_through != requested_through:
                raise ValueError("COMPLETE receipt must prove the exact requested window")
            if not self.coverage_proven or coverage_scope != "NEWSAPI_EVERYTHING_EN_QUERY_V1" or error_code is not None or pages == 0:
                raise ValueError("COMPLETE receipt coverage/error/page matrix is invalid")
            if isinstance(self.provider_total_results, bool) or not isinstance(self.provider_total_results, int) or self.provider_total_results < 0:
                raise ValueError("COMPLETE receipt requires provider_total_results")
            if self.provider_total_results != returned or returned != len(bindings):
                raise ValueError("COMPLETE receipt result counts do not match bindings")
            expected = NewsQueryStatus.COMPLETE_WITH_NEWS if returned else NewsQueryStatus.COMPLETE_NO_NEWS
            if status is not expected:
                raise ValueError("COMPLETE receipt status does not match returned result count")
        else:
            if self.coverage_proven or covered_from is not None or covered_through is not None or coverage_scope is not None:
                raise ValueError("FAILED receipt cannot claim coverage")
            if self.provider_total_results is not None:
                raise ValueError("FAILED receipt provider_total_results must be None")
            if error_code is None or bindings or returned:
                raise ValueError("FAILED receipt requires error and no bindings/results")
            if start is None:
                if pages != 0 or error_code not in _UNATTEMPTED_ERROR_CODES:
                    raise ValueError("FAILED no-attempt error_code/page matrix is invalid")
            elif pages == 0:
                if error_code != "DEADLINE_EXCEEDED":
                    raise ValueError("FAILED pre-transport error_code must be DEADLINE_EXCEEDED")
            elif not _is_attempted_error_code(error_code):
                raise ValueError("FAILED attempted error_code is unsupported")

    def to_mapping(self) -> dict[str, object]:
        return {
            "query_id": self.query_id, "query_kind": self.query_kind, "symbol": self.symbol,
            "rule_ids": list(self.rule_ids), "query_text": self.query_text, "status": self.status.value,
            "query_started_at_utc": None if self.query_started_at_utc is None else format_utc_z(self.query_started_at_utc),
            "completed_at_utc": None if self.completed_at_utc is None else format_utc_z(self.completed_at_utc),
            "requested_from_utc": format_utc_z(self.requested_from_utc),
            "requested_through_utc": format_utc_z(self.requested_through_utc),
            "covered_from_utc": None if self.covered_from_utc is None else format_utc_z(self.covered_from_utc),
            "covered_through_utc": None if self.covered_through_utc is None else format_utc_z(self.covered_through_utc),
            "coverage_scope": self.coverage_scope, "provider_total_results": self.provider_total_results,
            "returned_result_count": self.returned_result_count, "page_count": self.page_count,
            "result_bindings": [item.to_mapping() for item in self.result_bindings],
            "result_binding_list_hash": self.result_binding_list_hash,
            "page_audit_hashes": list(self.page_audit_hashes), "query_definition_hash": self.query_definition_hash,
            "coverage_proven": self.coverage_proven, "error_code": self.error_code,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsQueryReceiptV2":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news query receipt")
        raw_bindings, raw_rules, raw_audits = value["result_bindings"], value["rule_ids"], value["page_audit_hashes"]
        if not isinstance(raw_bindings, list) or not isinstance(raw_rules, list) or not isinstance(raw_audits, list):
            raise TypeError("receipt collection fields must be lists")
        return cls(
            query_id=value["query_id"], query_kind=value["query_kind"], symbol=value["symbol"],
            rule_ids=tuple(raw_rules), query_text=value["query_text"], status=NewsQueryStatus(value["status"]),
            query_started_at_utc=_optional_utc(value["query_started_at_utc"], context="query_started_at_utc"),
            completed_at_utc=_optional_utc(value["completed_at_utc"], context="completed_at_utc"),
            requested_from_utc=_parse_utc(value["requested_from_utc"], context="requested_from_utc"),
            requested_through_utc=_parse_utc(value["requested_through_utc"], context="requested_through_utc"),
            covered_from_utc=_optional_utc(value["covered_from_utc"], context="covered_from_utc"),
            covered_through_utc=_optional_utc(value["covered_through_utc"], context="covered_through_utc"),
            coverage_scope=value["coverage_scope"], provider_total_results=value["provider_total_results"],
            returned_result_count=value["returned_result_count"], page_count=value["page_count"],
            result_bindings=tuple(ProviderResultBindingV1.from_mapping(item) for item in raw_bindings),
            result_binding_list_hash=value["result_binding_list_hash"], page_audit_hashes=tuple(raw_audits),
            query_definition_hash=value["query_definition_hash"], coverage_proven=value["coverage_proven"],
            error_code=value["error_code"],
        )


def _definition_from_mapping(value: Mapping[str, object]) -> NewsQueryDefinitionV1:
    validate_exact_keys(value, tuple(NewsQueryDefinitionV1.__dataclass_fields__), context="news query definition")
    rules = value["rule_ids"]
    if not isinstance(rules, list):
        raise TypeError("definition rule_ids must be a list")
    return NewsQueryDefinitionV1(
        query_id=value["query_id"], query_kind=value["query_kind"], symbol=value["symbol"],
        issuer_id=value["issuer_id"], cik=value["cik"], rule_ids=tuple(rules), query_text=value["query_text"],
        language=value["language"], sort_by=value["sort_by"], page_size=value["page_size"],
        event_discovery_query_catalog_hash=value["event_discovery_query_catalog_hash"],
        query_definition_hash=value["query_definition_hash"],
    )


def _page_from_mapping(value: Mapping[str, object]) -> ProviderPageAuditV1:
    validate_exact_keys(value, tuple(ProviderPageAuditV1.__dataclass_fields__), context="provider page audit")
    request, envelope, hashes = value["request_without_secret"], value["normalized_response_envelope"], value["ordered_provider_result_hashes"]
    if not isinstance(request, Mapping) or not isinstance(envelope, Mapping) or not isinstance(hashes, list):
        raise TypeError("provider page audit nested fields are invalid")
    page = ProviderPageAuditV1(
        query_id=value["query_id"], page_number=value["page_number"], request_without_secret=dict(request),
        requested_at_utc=_parse_utc(value["requested_at_utc"], context="requested_at_utc"),
        completed_at_utc=_parse_utc(value["completed_at_utc"], context="completed_at_utc"),
        http_status=value["http_status"], provider_total_results=value["provider_total_results"],
        normalized_response_envelope=dict(envelope), ordered_provider_result_hashes=tuple(hashes),
        terminal_page=value["terminal_page"], response_sha256=value["response_sha256"],
    )
    if page.page_audit_hash != canonical_sha256(page.to_mapping()):
        raise ValueError("provider page audit hash is invalid")
    return page


@dataclass(frozen=True)
class NewsCollectionCheckpointV1:
    schema_version: Literal["news-collection-checkpoint-v1"]
    run_id: str
    provider: Literal["newsapi-everything-v1", "yahoo-unbounded"]
    capability_snapshot_hash: str
    canonical_universe_snapshot_hash: str
    query_catalog_hash: str
    canonical_symbol_list_hash: str
    event_discovery_query_catalog_hash: str
    publisher_aliases_hash: str
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    deadline_utc: datetime
    run_started_at_utc: datetime | None
    run_completed_at_utc: datetime | None
    definitions: tuple[NewsQueryDefinitionV1, ...]
    page_audits: tuple[ProviderPageAuditV1, ...]
    records: tuple[NewsQueryReceiptV2, ...]
    checkpoint_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-collection-checkpoint-v1":
            raise ValueError("unsupported checkpoint schema")
        object.__setattr__(self, "run_id", _run_id(self.run_id))
        if self.provider not in _PROVIDERS:
            raise ValueError("checkpoint provider is unsupported")
        for name in (
            "capability_snapshot_hash", "canonical_universe_snapshot_hash", "query_catalog_hash",
            "canonical_symbol_list_hash", "event_discovery_query_catalog_hash",
            "publisher_aliases_hash",
        ):
            object.__setattr__(self, name, _sha(getattr(self, name), context=name))
        start = _utc(self.article_window_started_at_utc, context="article_window_started_at_utc")
        cutoff = _utc(self.news_content_cutoff_utc, context="news_content_cutoff_utc")
        deadline = _utc(self.deadline_utc, context="deadline_utc")
        run_start = None if self.run_started_at_utc is None else _utc(self.run_started_at_utc, context="run_started_at_utc")
        run_end = None if self.run_completed_at_utc is None else _utc(self.run_completed_at_utc, context="run_completed_at_utc")
        if (
            start > cutoff
            or deadline <= cutoff
            or (run_end is not None and run_end < cutoff)
            or (run_end is not None and run_start is not None and run_end < run_start)
        ):
            raise ValueError("checkpoint times are invalid")
        object.__setattr__(self, "article_window_started_at_utc", start)
        object.__setattr__(self, "news_content_cutoff_utc", cutoff)
        object.__setattr__(self, "deadline_utc", deadline)
        object.__setattr__(self, "run_started_at_utc", run_start)
        object.__setattr__(self, "run_completed_at_utc", run_end)
        definitions, pages, records = tuple(self.definitions), tuple(self.page_audits), tuple(self.records)
        if not definitions or any(not isinstance(item, NewsQueryDefinitionV1) for item in definitions):
            raise ValueError("checkpoint definitions are required")
        if len({item.query_id for item in definitions}) != len(definitions):
            raise ValueError("checkpoint definition IDs must be unique")
        if any(not isinstance(item, ProviderPageAuditV1) for item in pages) or any(not isinstance(item, NewsQueryReceiptV2) for item in records):
            raise TypeError("checkpoint pages/records use invalid contracts")
        definition_ids = [item.query_id for item in definitions]
        record_ids = [item.query_id for item in records]
        if len(record_ids) != len(set(record_ids)) or record_ids != definition_ids[:len(record_ids)]:
            raise ValueError("checkpoint records must be an exact definition-order prefix")
        if run_end is not None and len(records) != len(definitions):
            raise ValueError("completed checkpoint requires every terminal receipt")
        if any(page.query_id not in definition_ids for page in pages):
            raise ValueError("checkpoint contains page for an unknown query")
        referenced_page_count = sum(item.page_count for item in records)
        referenced_hashes = tuple(item for record in records for item in record.page_audit_hashes)
        actual_referenced_hashes = tuple(page.page_audit_hash for page in pages[:referenced_page_count])
        if referenced_hashes != actual_referenced_hashes:
            raise ValueError("checkpoint page hashes do not match terminal receipt page hashes")
        for page in pages:
            if page.response_sha256 != canonical_sha256(dict(page.normalized_response_envelope)):
                raise ValueError("checkpoint page response hash does not match envelope")
        trailing = pages[referenced_page_count:]
        if trailing:
            if len(records) >= len(definitions) or any(page.query_id != definitions[len(records)].query_id for page in trailing):
                raise ValueError("checkpoint trailing pages do not belong to the next query")
            if tuple(page.page_number for page in trailing) != tuple(range(1, len(trailing) + 1)):
                raise ValueError("checkpoint trailing page numbers are not contiguous")
        object.__setattr__(self, "definitions", definitions)
        object.__setattr__(self, "page_audits", pages)
        object.__setattr__(self, "records", records)
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if _sha(self.checkpoint_hash, context="checkpoint_hash") != expected:
            raise ValueError("checkpoint_hash does not match checkpoint")

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version, "run_id": self.run_id, "provider": self.provider,
            "capability_snapshot_hash": self.capability_snapshot_hash,
            "canonical_universe_snapshot_hash": self.canonical_universe_snapshot_hash,
            "query_catalog_hash": self.query_catalog_hash, "canonical_symbol_list_hash": self.canonical_symbol_list_hash,
            "event_discovery_query_catalog_hash": self.event_discovery_query_catalog_hash,
            "publisher_aliases_hash": self.publisher_aliases_hash,
            "article_window_started_at_utc": format_utc_z(self.article_window_started_at_utc),
            "news_content_cutoff_utc": format_utc_z(self.news_content_cutoff_utc),
            "deadline_utc": format_utc_z(self.deadline_utc),
            "run_started_at_utc": None if self.run_started_at_utc is None else format_utc_z(self.run_started_at_utc),
            "run_completed_at_utc": None if self.run_completed_at_utc is None else format_utc_z(self.run_completed_at_utc),
            "definitions": [item.to_mapping() for item in self.definitions],
            "page_audits": [item.to_mapping() for item in self.page_audits],
            "records": [item.to_mapping() for item in self.records],
        }
        if include_hash:
            value["checkpoint_hash"] = self.checkpoint_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsCollectionCheckpointV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news collection checkpoint")
        definitions, pages, records = value["definitions"], value["page_audits"], value["records"]
        if not isinstance(definitions, list) or not isinstance(pages, list) or not isinstance(records, list):
            raise TypeError("checkpoint definitions/pages/records must be lists")
        return cls(
            schema_version=value["schema_version"], run_id=value["run_id"], provider=value["provider"],
            capability_snapshot_hash=value["capability_snapshot_hash"],
            canonical_universe_snapshot_hash=value["canonical_universe_snapshot_hash"],
            query_catalog_hash=value["query_catalog_hash"], canonical_symbol_list_hash=value["canonical_symbol_list_hash"],
            event_discovery_query_catalog_hash=value["event_discovery_query_catalog_hash"],
            publisher_aliases_hash=value["publisher_aliases_hash"],
            article_window_started_at_utc=_parse_utc(value["article_window_started_at_utc"], context="article_window_started_at_utc"),
            news_content_cutoff_utc=_parse_utc(value["news_content_cutoff_utc"], context="news_content_cutoff_utc"),
            deadline_utc=_parse_utc(value["deadline_utc"], context="deadline_utc"),
            run_started_at_utc=_optional_utc(value["run_started_at_utc"], context="run_started_at_utc"),
            run_completed_at_utc=_optional_utc(value["run_completed_at_utc"], context="run_completed_at_utc"),
            definitions=tuple(_definition_from_mapping(item) for item in definitions),
            page_audits=tuple(_page_from_mapping(item) for item in pages),
            records=tuple(NewsQueryReceiptV2.from_mapping(item) for item in records),
            checkpoint_hash=value["checkpoint_hash"],
        )


def _rehash_checkpoint(checkpoint: NewsCollectionCheckpointV1, **changes: object) -> NewsCollectionCheckpointV1:
    raw = {**checkpoint.__dict__, **changes, "checkpoint_hash": "0" * 64}
    probe = object.__new__(NewsCollectionCheckpointV1)
    for name, value in raw.items():
        object.__setattr__(probe, name, value)
    raw["checkpoint_hash"] = canonical_sha256(probe.to_mapping(include_hash=False))
    return NewsCollectionCheckpointV1(**raw)


def write_news_collection_checkpoint(checkpoint: NewsCollectionCheckpointV1, staging_directory: str | Path) -> Path:
    if not isinstance(checkpoint, NewsCollectionCheckpointV1):
        raise TypeError("checkpoint must be NewsCollectionCheckpointV1")
    root = Path(staging_directory)
    if not root.is_dir():
        raise ValueError("staging_directory must already exist")
    target = root / _CHECKPOINT_NAME
    temporary = root / f".{_CHECKPOINT_NAME}.tmp"
    data = canonical_json_bytes(checkpoint.to_mapping()) + b"\n"
    try:
        with temporary.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def read_news_collection_checkpoint(staging_directory: str | Path) -> NewsCollectionCheckpointV1:
    root = Path(staging_directory)
    path = root / _CHECKPOINT_NAME if root.is_dir() else root
    raw = json.loads(path.read_bytes())
    if not isinstance(raw, Mapping):
        raise TypeError("checkpoint file must contain an object")
    return NewsCollectionCheckpointV1.from_mapping(raw)


def _capability_from_mapping(value: Mapping[str, object]) -> ProviderCapabilitySnapshotV1:
    validate_exact_keys(value, tuple(ProviderCapabilitySnapshotV1.__dataclass_fields__), context="provider capability")
    evidence = value["normalized_capability_evidence"]
    if not isinstance(evidence, Mapping):
        raise TypeError("capability evidence must be a mapping")
    payload = dict(value)
    payload["normalized_capability_evidence"] = dict(evidence)
    payload["observed_at_utc"] = _parse_utc(payload["observed_at_utc"], context="observed_at_utc")
    return ProviderCapabilitySnapshotV1(**payload)


def _bundle_from_mapping(value: Mapping[str, object]) -> ProviderAuditBundleV1:
    validate_exact_keys(value, tuple(ProviderAuditBundleV1.__dataclass_fields__), context="provider audit bundle")
    pages = value["pages"]
    if not isinstance(pages, list):
        raise TypeError("provider audit pages must be a list")
    return ProviderAuditBundleV1(
        schema_version=value["schema_version"], origin=value["origin"],
        capability_snapshot_hash=value["capability_snapshot_hash"],
        pages=tuple(_page_from_mapping(item) for item in pages), bundle_hash=value["bundle_hash"],
    )


@dataclass(frozen=True)
class NewsCollectionRunSnapshotV1:
    schema_version: Literal["news-collection-run-v1"]
    run_id: str
    provider: Literal["newsapi-everything-v1", "yahoo-unbounded"]
    provider_capability: ProviderCapabilitySnapshotV1
    canonical_universe_snapshot_hash: str
    query_catalog_hash: str
    canonical_symbol_list_hash: str
    event_discovery_query_catalog_hash: str
    planned_query_count: int
    terminal_receipt_count: int
    attempted_query_count: int
    completed_provider_query_count: int
    request_count: int
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    run_started_at_utc: datetime | None
    run_completed_at_utc: datetime
    deadline_utc: datetime
    checkpoint_manifest_hash: str
    records: tuple[NewsQueryReceiptV2, ...]
    provider_audit_bundle: ProviderAuditBundleV1
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-collection-run-v1":
            raise ValueError("unsupported collection run schema")
        object.__setattr__(self, "run_id", _run_id(self.run_id))
        if self.provider not in _PROVIDERS or not isinstance(self.provider_capability, ProviderCapabilitySnapshotV1) or self.provider_capability.provider != self.provider:
            raise ValueError("collection provider/capability identity is invalid")
        for name in (
            "canonical_universe_snapshot_hash", "query_catalog_hash", "canonical_symbol_list_hash",
            "event_discovery_query_catalog_hash", "checkpoint_manifest_hash",
        ):
            object.__setattr__(self, name, _sha(getattr(self, name), context=name))
        records = tuple(self.records)
        if any(not isinstance(item, NewsQueryReceiptV2) for item in records):
            raise TypeError("records must contain NewsQueryReceiptV2 values")
        if len({item.query_id for item in records}) != len(records):
            raise ValueError("collection receipt IDs must be unique")
        planned = _nonnegative_int(self.planned_query_count, context="planned_query_count")
        terminal = _nonnegative_int(self.terminal_receipt_count, context="terminal_receipt_count")
        attempted = _nonnegative_int(self.attempted_query_count, context="attempted_query_count")
        completed_queries = _nonnegative_int(self.completed_provider_query_count, context="completed_provider_query_count")
        requests = _nonnegative_int(self.request_count, context="request_count")
        if planned == 0 or planned != terminal or terminal != len(records):
            raise ValueError("collection run must contain every planned terminal receipt")
        if attempted != sum(item.query_started_at_utc is not None for item in records):
            raise ValueError("attempted_query_count does not match records")
        if completed_queries != sum(item.status in _COMPLETE for item in records):
            raise ValueError("completed_provider_query_count does not match records")
        if requests != sum(item.page_count for item in records):
            raise ValueError("request_count does not match receipt pages")
        start = _utc(self.article_window_started_at_utc, context="article_window_started_at_utc")
        cutoff = _utc(self.news_content_cutoff_utc, context="news_content_cutoff_utc")
        run_start = None if self.run_started_at_utc is None else _utc(self.run_started_at_utc, context="run_started_at_utc")
        run_end = _utc(self.run_completed_at_utc, context="run_completed_at_utc")
        deadline = _utc(self.deadline_utc, context="deadline_utc")
        if start > cutoff or deadline <= cutoff or run_end < cutoff or (attempted == 0) != (run_start is None):
            raise ValueError("collection run times are invalid")
        if run_start is not None and not cutoff <= run_start <= run_end:
            raise ValueError("collection run attempt times are invalid")
        if any(item.completed_at_utc is not None and item.completed_at_utc > run_end for item in records):
            raise ValueError("receipt completion follows run completion")
        bundle = self.provider_audit_bundle
        if not isinstance(bundle, ProviderAuditBundleV1) or bundle.origin != self.provider_capability.origin or bundle.capability_snapshot_hash != self.provider_capability.snapshot_hash:
            raise ValueError("collection provider audit bundle is missing or mismatched")
        if requests == 0 and bundle.pages:
            raise ValueError("zero-request run cannot contain provider audit pages")
        if requests > 0 and not bundle.pages:
            raise ValueError("attempted run requires provider audit pages")
        page_hashes = tuple(page.page_audit_hash for page in bundle.pages)
        receipt_hashes = tuple(item for record in records for item in record.page_audit_hashes)
        if page_hashes != receipt_hashes:
            raise ValueError("provider audit pages do not equal receipt page order")
        if self.provider == "yahoo-unbounded" and any(item.status in _COMPLETE for item in records):
            raise ValueError("Yahoo unbounded provider cannot form COMPLETE")
        object.__setattr__(self, "records", records)
        object.__setattr__(self, "article_window_started_at_utc", start)
        object.__setattr__(self, "news_content_cutoff_utc", cutoff)
        object.__setattr__(self, "run_started_at_utc", run_start)
        object.__setattr__(self, "run_completed_at_utc", run_end)
        object.__setattr__(self, "deadline_utc", deadline)
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if _sha(self.snapshot_hash, context="snapshot_hash") != expected:
            raise ValueError("collection run snapshot hash does not match")

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version, "run_id": self.run_id, "provider": self.provider,
            "provider_capability": self.provider_capability.to_mapping(),
            "canonical_universe_snapshot_hash": self.canonical_universe_snapshot_hash,
            "query_catalog_hash": self.query_catalog_hash, "canonical_symbol_list_hash": self.canonical_symbol_list_hash,
            "event_discovery_query_catalog_hash": self.event_discovery_query_catalog_hash,
            "planned_query_count": self.planned_query_count, "terminal_receipt_count": self.terminal_receipt_count,
            "attempted_query_count": self.attempted_query_count,
            "completed_provider_query_count": self.completed_provider_query_count,
            "request_count": self.request_count,
            "article_window_started_at_utc": format_utc_z(self.article_window_started_at_utc),
            "news_content_cutoff_utc": format_utc_z(self.news_content_cutoff_utc),
            "run_started_at_utc": None if self.run_started_at_utc is None else format_utc_z(self.run_started_at_utc),
            "run_completed_at_utc": format_utc_z(self.run_completed_at_utc), "deadline_utc": format_utc_z(self.deadline_utc),
            "checkpoint_manifest_hash": self.checkpoint_manifest_hash,
            "records": [item.to_mapping() for item in self.records],
            "provider_audit_bundle": self.provider_audit_bundle.to_mapping(),
        }
        if include_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsCollectionRunSnapshotV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news collection run")
        capability, records, bundle = value["provider_capability"], value["records"], value["provider_audit_bundle"]
        if not isinstance(capability, Mapping) or not isinstance(records, list) or not isinstance(bundle, Mapping):
            raise TypeError("collection run nested fields are invalid")
        return cls(
            schema_version=value["schema_version"], run_id=value["run_id"], provider=value["provider"],
            provider_capability=_capability_from_mapping(capability),
            canonical_universe_snapshot_hash=value["canonical_universe_snapshot_hash"],
            query_catalog_hash=value["query_catalog_hash"], canonical_symbol_list_hash=value["canonical_symbol_list_hash"],
            event_discovery_query_catalog_hash=value["event_discovery_query_catalog_hash"],
            planned_query_count=value["planned_query_count"], terminal_receipt_count=value["terminal_receipt_count"],
            attempted_query_count=value["attempted_query_count"],
            completed_provider_query_count=value["completed_provider_query_count"], request_count=value["request_count"],
            article_window_started_at_utc=_parse_utc(value["article_window_started_at_utc"], context="article_window_started_at_utc"),
            news_content_cutoff_utc=_parse_utc(value["news_content_cutoff_utc"], context="news_content_cutoff_utc"),
            run_started_at_utc=_optional_utc(value["run_started_at_utc"], context="run_started_at_utc"),
            run_completed_at_utc=_parse_utc(value["run_completed_at_utc"], context="run_completed_at_utc"),
            deadline_utc=_parse_utc(value["deadline_utc"], context="deadline_utc"),
            checkpoint_manifest_hash=value["checkpoint_manifest_hash"],
            records=tuple(NewsQueryReceiptV2.from_mapping(item) for item in records),
            provider_audit_bundle=_bundle_from_mapping(bundle), snapshot_hash=value["snapshot_hash"],
        )


@dataclass(frozen=True)
class NewsQuerySnapshotV2:
    schema_version: Literal["news-query-snapshot-v2"]
    collection_frozen_at_utc: datetime
    artifact_created_at_utc: datetime
    archive_decision_snapshot_hash: str
    collection_run: NewsCollectionRunSnapshotV1
    collection_run_snapshot_hash: str
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-query-snapshot-v2" or not isinstance(self.collection_run, NewsCollectionRunSnapshotV1):
            raise ValueError("news query snapshot schema/run is invalid")
        frozen = _utc(self.collection_frozen_at_utc, context="collection_frozen_at_utc")
        created = _utc(self.artifact_created_at_utc, context="artifact_created_at_utc")
        if frozen != self.collection_run.run_completed_at_utc or created < frozen:
            raise ValueError("news query snapshot times are invalid")
        object.__setattr__(self, "collection_frozen_at_utc", frozen)
        object.__setattr__(self, "artifact_created_at_utc", created)
        object.__setattr__(self, "archive_decision_snapshot_hash", _sha(self.archive_decision_snapshot_hash, context="archive_decision_snapshot_hash"))
        if _sha(self.collection_run_snapshot_hash, context="collection_run_snapshot_hash") != self.collection_run.snapshot_hash:
            raise ValueError("collection_run_snapshot_hash does not match embedded run")
        expected = canonical_sha256(self.to_mapping(include_hash=False))
        if _sha(self.snapshot_hash, context="snapshot_hash") != expected:
            raise ValueError("news query snapshot hash does not match")

    def to_mapping(self, *, include_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "collection_frozen_at_utc": format_utc_z(self.collection_frozen_at_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "archive_decision_snapshot_hash": self.archive_decision_snapshot_hash,
            "collection_run": self.collection_run.to_mapping(),
            "collection_run_snapshot_hash": self.collection_run_snapshot_hash,
        }
        if include_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsQuerySnapshotV2":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news query snapshot")
        run = value["collection_run"]
        if not isinstance(run, Mapping):
            raise TypeError("collection_run must be a mapping")
        return cls(
            schema_version=value["schema_version"],
            collection_frozen_at_utc=_parse_utc(value["collection_frozen_at_utc"], context="collection_frozen_at_utc"),
            artifact_created_at_utc=_parse_utc(value["artifact_created_at_utc"], context="artifact_created_at_utc"),
            archive_decision_snapshot_hash=value["archive_decision_snapshot_hash"],
            collection_run=NewsCollectionRunSnapshotV1.from_mapping(run),
            collection_run_snapshot_hash=value["collection_run_snapshot_hash"], snapshot_hash=value["snapshot_hash"],
        )


def _failed_receipt(
    definition: NewsQueryDefinitionV1,
    *,
    requested_from: datetime,
    requested_through: datetime,
    error_code: str,
    started: datetime | None = None,
    completed: datetime | None = None,
    pages: Sequence[ProviderPageAuditV1] = (),
) -> NewsQueryReceiptV2:
    return NewsQueryReceiptV2(
        query_id=definition.query_id, query_kind=definition.query_kind, symbol=definition.symbol,
        rule_ids=definition.rule_ids, query_text=definition.query_text, status=NewsQueryStatus.FAILED,
        query_started_at_utc=started, completed_at_utc=completed, requested_from_utc=requested_from,
        requested_through_utc=requested_through, covered_from_utc=None, covered_through_utc=None,
        coverage_scope=None, provider_total_results=None, returned_result_count=0,
        page_count=len(pages), result_bindings=(), result_binding_list_hash=canonical_sha256([]),
        page_audit_hashes=tuple(page.page_audit_hash for page in pages),
        query_definition_hash=definition.query_definition_hash, coverage_proven=False, error_code=error_code,
    )


def _complete_receipt(
    definition: NewsQueryDefinitionV1,
    result: BoundedQueryResultV1,
    bindings: Sequence[ProviderResultBindingV1],
    *,
    requested_from: datetime,
    requested_through: datetime,
    started: datetime,
    completed: datetime,
) -> NewsQueryReceiptV2:
    return NewsQueryReceiptV2(
        query_id=definition.query_id, query_kind=definition.query_kind, symbol=definition.symbol,
        rule_ids=definition.rule_ids, query_text=definition.query_text, status=result.status,
        query_started_at_utc=started, completed_at_utc=completed, requested_from_utc=requested_from,
        requested_through_utc=requested_through, covered_from_utc=requested_from,
        covered_through_utc=requested_through, coverage_scope="NEWSAPI_EVERYTHING_EN_QUERY_V1",
        provider_total_results=result.provider_total_results, returned_result_count=len(result.normalized_results),
        page_count=len(result.page_audits), result_bindings=tuple(bindings),
        result_binding_list_hash=canonical_sha256([item.to_mapping() for item in bindings]),
        page_audit_hashes=tuple(page.page_audit_hash for page in result.page_audits),
        query_definition_hash=definition.query_definition_hash, coverage_proven=True, error_code=None,
    )


def _checkpoint_initial(
    *,
    run_id: str,
    capability: ProviderCapabilitySnapshotV1,
    universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    definitions: Sequence[NewsQueryDefinitionV1],
    catalog_hash: str,
    publisher_aliases_hash: str,
    start: datetime,
    cutoff: datetime,
    deadline: datetime,
) -> NewsCollectionCheckpointV1:
    payload = {
        "schema_version": "news-collection-checkpoint-v1", "run_id": run_id, "provider": capability.provider,
        "capability_snapshot_hash": capability.snapshot_hash,
        "canonical_universe_snapshot_hash": universe.snapshot_hash, "query_catalog_hash": catalog_hash,
        "canonical_symbol_list_hash": universe.symbol_list_hash,
        "event_discovery_query_catalog_hash": discovery_catalog.catalog_hash,
        "publisher_aliases_hash": publisher_aliases_hash,
        "article_window_started_at_utc": format_utc_z(start), "news_content_cutoff_utc": format_utc_z(cutoff),
        "deadline_utc": format_utc_z(deadline), "run_started_at_utc": None, "run_completed_at_utc": None,
        "definitions": [item.to_mapping() for item in definitions], "page_audits": [], "records": [],
    }
    return NewsCollectionCheckpointV1(
        schema_version="news-collection-checkpoint-v1", run_id=run_id, provider=capability.provider,
        capability_snapshot_hash=capability.snapshot_hash, canonical_universe_snapshot_hash=universe.snapshot_hash,
        query_catalog_hash=catalog_hash, canonical_symbol_list_hash=universe.symbol_list_hash,
        event_discovery_query_catalog_hash=discovery_catalog.catalog_hash,
        publisher_aliases_hash=publisher_aliases_hash,
        article_window_started_at_utc=start, news_content_cutoff_utc=cutoff, deadline_utc=deadline,
        run_started_at_utc=None, run_completed_at_utc=None, definitions=tuple(definitions), page_audits=(), records=(),
        checkpoint_hash=canonical_sha256(payload),
    )


def _audit_bundle(pages: Sequence[ProviderPageAuditV1], capability: ProviderCapabilitySnapshotV1) -> ProviderAuditBundleV1:
    pages = tuple(pages)
    payload = {
        "schema_version": "provider-audit-bundle-v1", "origin": capability.origin,
        "capability_snapshot_hash": capability.snapshot_hash, "pages": [item.to_mapping() for item in pages],
    }
    return ProviderAuditBundleV1(
        schema_version="provider-audit-bundle-v1", origin=capability.origin,
        capability_snapshot_hash=capability.snapshot_hash, pages=pages, bundle_hash=canonical_sha256(payload),
    )


def _build_run(checkpoint: NewsCollectionCheckpointV1, capability: ProviderCapabilitySnapshotV1) -> NewsCollectionRunSnapshotV1:
    if checkpoint.run_completed_at_utc is None:
        raise ValueError("cannot build a run from an incomplete checkpoint")
    records = checkpoint.records
    attempted = sum(item.query_started_at_utc is not None for item in records)
    completed_queries = sum(item.status in _COMPLETE for item in records)
    bundle = _audit_bundle(checkpoint.page_audits, capability)
    payload = {
        "schema_version": "news-collection-run-v1", "run_id": checkpoint.run_id, "provider": checkpoint.provider,
        "provider_capability": capability.to_mapping(),
        "canonical_universe_snapshot_hash": checkpoint.canonical_universe_snapshot_hash,
        "query_catalog_hash": checkpoint.query_catalog_hash,
        "canonical_symbol_list_hash": checkpoint.canonical_symbol_list_hash,
        "event_discovery_query_catalog_hash": checkpoint.event_discovery_query_catalog_hash,
        "planned_query_count": len(checkpoint.definitions), "terminal_receipt_count": len(records),
        "attempted_query_count": attempted, "completed_provider_query_count": completed_queries,
        "request_count": sum(item.page_count for item in records),
        "article_window_started_at_utc": format_utc_z(checkpoint.article_window_started_at_utc),
        "news_content_cutoff_utc": format_utc_z(checkpoint.news_content_cutoff_utc),
        "run_started_at_utc": None if checkpoint.run_started_at_utc is None else format_utc_z(checkpoint.run_started_at_utc),
        "run_completed_at_utc": format_utc_z(checkpoint.run_completed_at_utc),
        "deadline_utc": format_utc_z(checkpoint.deadline_utc),
        "checkpoint_manifest_hash": checkpoint.checkpoint_hash,
        "records": [item.to_mapping() for item in records],
        "provider_audit_bundle": bundle.to_mapping(),
    }
    return NewsCollectionRunSnapshotV1(
        schema_version="news-collection-run-v1", run_id=checkpoint.run_id, provider=checkpoint.provider,
        provider_capability=capability, canonical_universe_snapshot_hash=checkpoint.canonical_universe_snapshot_hash,
        query_catalog_hash=checkpoint.query_catalog_hash, canonical_symbol_list_hash=checkpoint.canonical_symbol_list_hash,
        event_discovery_query_catalog_hash=checkpoint.event_discovery_query_catalog_hash,
        planned_query_count=len(checkpoint.definitions), terminal_receipt_count=len(records),
        attempted_query_count=attempted, completed_provider_query_count=completed_queries,
        request_count=sum(item.page_count for item in records),
        article_window_started_at_utc=checkpoint.article_window_started_at_utc,
        news_content_cutoff_utc=checkpoint.news_content_cutoff_utc,
        run_started_at_utc=checkpoint.run_started_at_utc, run_completed_at_utc=checkpoint.run_completed_at_utc,
        deadline_utc=checkpoint.deadline_utc, checkpoint_manifest_hash=checkpoint.checkpoint_hash,
        records=records, provider_audit_bundle=bundle, snapshot_hash=canonical_sha256(payload),
    )


def _validate_checkpoint_context(
    checkpoint: NewsCollectionCheckpointV1,
    *,
    run_id: str,
    capability: ProviderCapabilitySnapshotV1,
    universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    definitions: Sequence[NewsQueryDefinitionV1],
    catalog_hash: str,
    publisher_aliases_hash: str,
    start: datetime,
    cutoff: datetime,
    deadline: datetime,
) -> None:
    expected = (
        run_id, capability.provider, capability.snapshot_hash, universe.snapshot_hash, catalog_hash,
        universe.symbol_list_hash, discovery_catalog.catalog_hash, start, cutoff, deadline,
        publisher_aliases_hash,
        tuple(item.to_mapping() for item in definitions),
    )
    actual = (
        checkpoint.run_id, checkpoint.provider, checkpoint.capability_snapshot_hash,
        checkpoint.canonical_universe_snapshot_hash, checkpoint.query_catalog_hash,
        checkpoint.canonical_symbol_list_hash, checkpoint.event_discovery_query_catalog_hash,
        checkpoint.article_window_started_at_utc, checkpoint.news_content_cutoff_utc, checkpoint.deadline_utc,
        checkpoint.publisher_aliases_hash,
        tuple(item.to_mapping() for item in checkpoint.definitions),
    )
    if actual != expected:
        if checkpoint.run_id != run_id:
            raise ValueError("checkpoint run_id does not match resume context")
        raise ValueError("checkpoint catalog/capability/window context does not match resume context")


def _verify_receipt_sequence_pattern(
    records: Sequence[NewsQueryReceiptV2],
    *,
    provider: str,
    expected_preflight_error_code: str | None,
    complete_catalog: bool,
) -> None:
    preflight_error = _optional_text(
        expected_preflight_error_code, context="expected_preflight_error_code",
    )
    if preflight_error not in {None, "PROVIDER_CAPACITY_INSUFFICIENT", "UNBOUNDED_PROVIDER"}:
        raise ValueError("expected_preflight_error_code is unsupported")
    if preflight_error == "PROVIDER_CAPACITY_INSUFFICIENT" and provider != "newsapi-everything-v1":
        raise ValueError("capacity preflight failure requires NewsAPI provider")
    if preflight_error == "UNBOUNDED_PROVIDER" and provider != "yahoo-unbounded":
        raise ValueError("UNBOUNDED_PROVIDER preflight mode requires Yahoo")
    if provider == "yahoo-unbounded" and preflight_error != "UNBOUNDED_PROVIDER":
        raise ValueError("Yahoo run requires authoritative UNBOUNDED_PROVIDER preflight mode")
    values = tuple(records)
    if preflight_error is not None:
        if complete_catalog and not values:
            raise ValueError("preflight failure run requires the full receipt catalog")
        if any(
            receipt.status is not NewsQueryStatus.FAILED
            or receipt.error_code != preflight_error
            or receipt.query_started_at_utc is not None
            or receipt.page_count != 0
            for receipt in values
        ):
            raise ValueError("preflight failure receipts do not match the authoritative whole-run mode")
        return
    first_failed = next(
        (index for index, receipt in enumerate(values) if receipt.status is NewsQueryStatus.FAILED),
        None,
    )
    if first_failed is None:
        return
    if any(receipt.status not in _COMPLETE for receipt in values[:first_failed]):
        raise ValueError("runtime failure must follow only COMPLETE receipt prefix")
    current = values[first_failed]
    if current.error_code in _UNATTEMPTED_ERROR_CODES:
        raise ValueError("runtime first failure cannot use preflight or STOP_LOSS mode")
    if any(
        receipt.status is not NewsQueryStatus.FAILED
        or receipt.error_code != "STOP_LOSS_NOT_ATTEMPTED"
        or receipt.query_started_at_utc is not None
        or receipt.page_count != 0
        for receipt in values[first_failed + 1:]
    ):
        raise ValueError("every receipt after runtime failure must be STOP_LOSS_NOT_ATTEMPTED")


def _verify_checkpoint_prefix(
    checkpoint: NewsCollectionCheckpointV1,
    capability: ProviderCapabilitySnapshotV1,
    *,
    definitions: Sequence[NewsQueryDefinitionV1],
    start: datetime,
    cutoff: datetime,
    authoritative_now: datetime,
    expected_preflight_error_code: str | None,
    publisher_aliases: Mapping[str, str] | None,
) -> None:
    page_offset = 0
    bound = checkpoint.run_completed_at_utc or authoritative_now
    for definition, receipt in zip(definitions, checkpoint.records, strict=False):
        if (
            receipt.query_id,
            receipt.query_kind,
            receipt.symbol,
            receipt.rule_ids,
            receipt.query_text,
            receipt.query_definition_hash,
            receipt.requested_from_utc,
            receipt.requested_through_utc,
        ) != (
            definition.query_id,
            definition.query_kind,
            definition.symbol,
            definition.rule_ids,
            definition.query_text,
            definition.query_definition_hash,
            start,
            cutoff,
        ):
            raise ValueError("checkpoint receipt does not match authoritative definition/context")
        query_pages = checkpoint.page_audits[page_offset:page_offset + receipt.page_count]
        _verify_receipt_pages_against_context(
            receipt, definition, query_pages, capability, start=start, cutoff=cutoff,
            run_started=checkpoint.run_started_at_utc, run_completed=bound,
            deadline=checkpoint.deadline_utc,
            publisher_aliases=publisher_aliases,
        )
        page_offset += receipt.page_count
    _verify_receipt_sequence_pattern(
        checkpoint.records, provider=checkpoint.provider,
        expected_preflight_error_code=expected_preflight_error_code,
        complete_catalog=checkpoint.run_completed_at_utc is not None,
    )
    trailing = checkpoint.page_audits[page_offset:]
    if trailing and any(receipt.status is NewsQueryStatus.FAILED for receipt in checkpoint.records):
        raise ValueError("checkpoint cannot retain trailing pages after runtime stop-loss")
    if not trailing:
        return
    definition = definitions[len(checkpoint.records)]
    total: int | None = None
    seen_responses: set[str] = set()
    seen_results: set[str] = set()
    for index, page in enumerate(trailing, start=1):
        envelope = page.normalized_response_envelope
        articles = envelope.get("articles")
        page_total = envelope.get("totalResults")
        if (
            page.query_id != definition.query_id
            or page.page_number != index
            or dict(page.request_without_secret) != _request_for(definition, start, cutoff, index)
            or page.requested_at_utc > page.completed_at_utc
            or checkpoint.run_started_at_utc is None
            or page.requested_at_utc < checkpoint.run_started_at_utc
            or page.completed_at_utc > bound
            or set(envelope) != {"status", "totalResults", "articles"}
            or envelope.get("status") != "ok"
            or page.http_status != 200
            or isinstance(page_total, bool)
            or not isinstance(page_total, int)
            or not isinstance(articles, list)
            or page.response_sha256 != canonical_sha256(dict(envelope))
            or page.response_sha256 in seen_responses
        ):
            raise ValueError("checkpoint trailing page fails authoritative resume context")
        if total is not None and total != page_total:
            raise ValueError("checkpoint trailing page totalResults changed")
        total = page_total
        reconstructed = tuple(
            _verified_result_hash(article, capability.adapter_version, start, cutoff)
            for article in articles
        )
        if reconstructed != page.ordered_provider_result_hashes or any(item in seen_results for item in reconstructed):
            raise ValueError("checkpoint trailing page result evidence is invalid")
        seen_responses.add(page.response_sha256)
        seen_results.update(reconstructed)
        returned = sum(len(item.ordered_provider_result_hashes) for item in trailing[:index])
        if page.terminal_page != (returned == total):
            raise ValueError("checkpoint trailing page terminal marker is invalid")
        if not page.terminal_page and len(articles) != 100:
            raise ValueError("checkpoint trailing page is incomplete")
        if page.terminal_page and index != len(trailing):
            raise ValueError("checkpoint retains pages after a terminal page")


def _result_from_terminal_pages(
    pages: Sequence[ProviderPageAuditV1],
    capability: ProviderCapabilitySnapshotV1,
    definition: NewsQueryDefinitionV1,
    *,
    start: datetime,
    cutoff: datetime,
) -> BoundedQueryResultV1:
    query_pages = tuple(pages)
    bundle = _audit_bundle(query_pages, capability)
    if not query_pages or not query_pages[-1].terminal_page:
        raise ValueError("checkpoint cannot resume an incomplete nonterminal provider page sequence")
    verify_provider_audit_bundle(
        bundle, capability, definition=definition, window_started_at_utc=start,
        content_cutoff_utc=cutoff, expected_origin=capability.origin,
    )
    normalized: list[ProviderNormalizedResultV1] = []
    for page in query_pages:
        articles = page.normalized_response_envelope["articles"]
        assert isinstance(articles, list)
        for provider_hash, article in zip(page.ordered_provider_result_hashes, articles, strict=True):
            if not isinstance(article, Mapping):
                raise ValueError("checkpoint provider article is invalid")
            title = _text(article.get("title"), context="provider title")
            url = canonicalize_article_url(_text(article.get("url"), context="provider url"))
            normalized.append(ProviderNormalizedResultV1(
                provider_result_hash=provider_hash,
                provider_result_id=_optional_text(article.get("providerResultId"), context="providerResultId"),
                provider_source_id=_optional_text(article.get("providerSourceId"), context="providerSourceId"),
                provider_source_name=_text(article.get("providerSourceName"), context="providerSourceName"),
                title=title, url=url,
                published_at_utc=_parse_utc(article.get("publishedAt"), context="provider publishedAt"),
                content_fingerprint=canonical_sha256({"title": title, "url": url}),
            ))
    status = NewsQueryStatus.COMPLETE_WITH_NEWS if normalized else NewsQueryStatus.COMPLETE_NO_NEWS
    return BoundedQueryResultV1(
        status=status, provider_total_results=query_pages[0].provider_total_results,
        page_audits=query_pages, normalized_results=tuple(normalized), error_code=None,
    )


def _verify_receipt_pages_against_context(
    receipt: NewsQueryReceiptV2,
    definition: NewsQueryDefinitionV1,
    pages: Sequence[ProviderPageAuditV1],
    capability: ProviderCapabilitySnapshotV1,
    *,
    start: datetime,
    cutoff: datetime,
    run_started: datetime | None,
    run_completed: datetime,
    deadline: datetime,
    publisher_aliases: Mapping[str, str] | None,
) -> None:
    query_pages = tuple(pages)
    if receipt.query_started_at_utc is not None:
        if (
            receipt.completed_at_utc is None
            or run_started is None
            or not run_started <= receipt.query_started_at_utc <= receipt.completed_at_utc <= run_completed
            or (query_pages and receipt.query_started_at_utc > query_pages[0].requested_at_utc)
            or (query_pages and receipt.completed_at_utc < query_pages[-1].completed_at_utc)
        ):
            raise ValueError("receipt attempt times fall outside authoritative run/page bounds")
    if tuple(page.page_audit_hash for page in query_pages) != receipt.page_audit_hashes:
        raise ValueError("receipt page hashes do not match contextual audit pages")
    for index, page in enumerate(query_pages, start=1):
        if (
            page.query_id != definition.query_id
            or page.page_number != index
            or dict(page.request_without_secret) != _request_for(definition, start, cutoff, index)
            or page.requested_at_utc > page.completed_at_utc
            or run_started is None
            or page.requested_at_utc < run_started
            or page.completed_at_utc > run_completed
        ):
            raise ValueError("provider page falls outside authoritative definition/run context")
    if receipt.status in _COMPLETE:
        if receipt.query_started_at_utc is None or receipt.completed_at_utc is None:
            raise ValueError("COMPLETE receipt lacks attempt times")
        verify_provider_audit_bundle(
            _audit_bundle(query_pages, capability), capability, definition=definition,
            window_started_at_utc=start, content_cutoff_utc=cutoff,
            expected_origin=capability.origin,
        )
        articles = tuple(
            article
            for page in query_pages
            for article in page.normalized_response_envelope["articles"]
        )
        hashes = tuple(item for page in query_pages for item in page.ordered_provider_result_hashes)
        if (
            receipt.provider_total_results != len(articles)
            or receipt.returned_result_count != len(articles)
            or hashes != tuple(item.provider_result_hash for item in receipt.result_bindings)
            or len(articles) != len(receipt.result_bindings)
        ):
            raise ValueError("COMPLETE receipt result evidence does not reconstruct")
        for article, binding in zip(articles, receipt.result_bindings, strict=True):
            if not isinstance(article, Mapping):
                raise ValueError("provider audit article is invalid")
            identity = resolve_archive_publisher_identity(
                _text(article.get("providerSourceName"), context="providerSourceName"),
                aliases=publisher_aliases,
            )
            if (
                article.get("providerResultId") != binding.provider_result_id
                or identity.source_id != binding.publisher_source_id
                or identity.display_name != binding.publisher_display_name
                or identity.normalized_name != binding.publisher_normalized_name
            ):
                raise ValueError("receipt publisher binding does not match authoritative alias resolver")
        return
    if receipt.query_started_at_utc is None:
        if query_pages or receipt.completed_at_utc is not None:
            raise ValueError("unattempted FAILED receipt cannot retain page evidence")
        return
    if receipt.completed_at_utc is None:
        raise ValueError("attempted FAILED receipt requires completion time")
    if not query_pages:
        if (
            receipt.error_code != "DEADLINE_EXCEEDED"
            or receipt.query_started_at_utc < deadline
            or receipt.completed_at_utc < deadline
        ):
            raise ValueError("zero-transport FAILED receipt must be DEADLINE_EXCEEDED")
        return
    deadline_continuation = (
        receipt.error_code == "DEADLINE_EXCEEDED"
        and receipt.completed_at_utc >= deadline
        and query_pages[-1].normalized_response_envelope.get("status") == "ok"
    )
    total: int | None = None
    seen_responses: set[str] = set()
    seen_results: set[str] = set()
    for index, page in enumerate(query_pages, start=1):
        envelope = page.normalized_response_envelope
        if set(envelope) != {"status", "totalResults", "articles"} or page.response_sha256 != canonical_sha256(dict(envelope)):
            raise ValueError("FAILED receipt page envelope/hash is invalid")
        if page.response_sha256 in seen_responses:
            raise ValueError("FAILED receipt repeats a response")
        seen_responses.add(page.response_sha256)
        is_failure = envelope == {"status": "FAILED", "totalResults": None, "articles": []}
        if is_failure:
            if index != len(query_pages) or page.terminal_page or page.provider_total_results is not None or page.ordered_provider_result_hashes:
                raise ValueError("FAILED receipt sanitized failure page is contradictory")
            continue
        articles = envelope.get("articles")
        page_total = envelope.get("totalResults")
        if (
                (index == len(query_pages) and not deadline_continuation)
            or page.http_status != 200
            or envelope.get("status") != "ok"
            or isinstance(page_total, bool)
            or not isinstance(page_total, int)
            or page_total <= 0
            or page.provider_total_results != page_total
            or not isinstance(articles, list)
            or len(articles) != 100
            or page.terminal_page
            ):
                raise ValueError("FAILED receipt cannot hide terminal-success or malformed page evidence")
        if total is not None and total != page_total:
            raise ValueError("FAILED receipt totalResults changes across partial pages")
        total = page_total
        reconstructed = tuple(
            _verified_result_hash(article, capability.adapter_version, start, cutoff)
            for article in articles
        )
        if reconstructed != page.ordered_provider_result_hashes or any(item in seen_results for item in reconstructed):
            raise ValueError("FAILED receipt partial page result evidence is invalid")
        seen_results.update(reconstructed)
    if deadline_continuation:
        if query_pages[-1].terminal_page:
            raise ValueError("deadline continuation cannot retain a terminal-success page")
        return
    if query_pages[-1].normalized_response_envelope != {"status": "FAILED", "totalResults": None, "articles": []}:
        raise ValueError("FAILED receipt requires a terminal sanitized failure audit")
    failure_status = query_pages[-1].http_status
    error_code = receipt.error_code
    if failure_status == 0:
        allowed = {"REQUEST_TIMEOUT", "TRANSPORT_ERROR", "HTTP_INVALID", "DEADLINE_EXCEEDED"}
    elif 200 <= failure_status < 300:
        allowed = _SUCCESS_HTTP_FAILURE_CODES
    else:
        allowed = {f"HTTP_{failure_status}", "DEADLINE_EXCEEDED"}
    if error_code not in allowed:
        raise ValueError("FAILED error_code does not match sanitized failure marker/http status")


def execute_news_collection(
    provider: object,
    *,
    canonical_universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    run_id: str,
    staging_directory: str | Path,
    observation_journal_path: str | Path,
    publisher_aliases: Mapping[str, str] | None,
    article_window_started_at_utc: datetime,
    news_content_cutoff_utc: datetime,
    deadline_utc: datetime,
    clock: Callable[[], datetime],
    resume: bool = False,
) -> NewsCollectionRunSnapshotV1:
    """Preflight and execute the exact full catalog with resumable receipts."""

    if not isinstance(canonical_universe, CanonicalUniverseSnapshotV1):
        raise TypeError("canonical_universe must be CanonicalUniverseSnapshotV1")
    if not isinstance(discovery_catalog, EventDiscoveryQueryCatalogV1):
        raise TypeError("discovery_catalog must be EventDiscoveryQueryCatalogV1")
    resolved_run_id = _run_id(run_id)
    if not callable(clock):
        raise TypeError("clock must be callable")
    capability = getattr(provider, "capability", None)
    if not isinstance(capability, ProviderCapabilitySnapshotV1):
        raise TypeError("provider must expose ProviderCapabilitySnapshotV1 capability")
    start = _utc(article_window_started_at_utc, context="article_window_started_at_utc")
    cutoff = _utc(news_content_cutoff_utc, context="news_content_cutoff_utc")
    deadline = _utc(deadline_utc, context="deadline_utc")
    if start > cutoff or deadline <= cutoff:
        raise ValueError("collection window/deadline is invalid")
    definitions = build_query_definitions(canonical_universe, discovery_catalog)
    aliases_hash = _publisher_aliases_hash(publisher_aliases)
    catalog_hash = _query_catalog_hash(
        definitions, canonical_universe, discovery_catalog, capability, start, cutoff, aliases_hash,
    )
    staging = Path(staging_directory)
    journal = Path(observation_journal_path)
    authoritative_preflight_error: str | None = (
        "UNBOUNDED_PROVIDER" if capability.provider == "yahoo-unbounded" else None
    )
    if resume:
        checkpoint = read_news_collection_checkpoint(staging)
        if (
            capability.provider == "newsapi-everything-v1"
            and checkpoint.records
            and all(item.error_code == "PROVIDER_CAPACITY_INSUFFICIENT" for item in checkpoint.records)
        ):
            authoritative_preflight_error = "PROVIDER_CAPACITY_INSUFFICIENT"
        _validate_checkpoint_context(
            checkpoint, run_id=resolved_run_id, capability=capability, universe=canonical_universe,
            discovery_catalog=discovery_catalog, definitions=definitions, catalog_hash=catalog_hash,
            publisher_aliases_hash=aliases_hash, start=start, cutoff=cutoff, deadline=deadline,
        )
        _verify_checkpoint_prefix(
            checkpoint, capability, definitions=definitions, start=start, cutoff=cutoff,
            authoritative_now=_utc(clock(), context="clock"),
            expected_preflight_error_code=authoritative_preflight_error,
            publisher_aliases=publisher_aliases,
        )
        if checkpoint.run_completed_at_utc is not None:
            run = _build_run(checkpoint, capability)
            verify_news_collection_run_against_inputs(
                run, canonical_universe=canonical_universe, discovery_catalog=discovery_catalog,
                expected_provider=capability.provider,
                expected_capability_snapshot_hash=capability.snapshot_hash,
                expected_origin=capability.origin,
                expected_query_definitions=definitions,
                expected_query_catalog_hash=catalog_hash,
                expected_canonical_universe_snapshot_hash=canonical_universe.snapshot_hash,
                expected_canonical_symbol_list_hash=canonical_universe.symbol_list_hash,
                expected_event_discovery_query_catalog_hash=discovery_catalog.catalog_hash,
                expected_publisher_aliases=publisher_aliases,
                expected_publisher_aliases_hash=aliases_hash,
                expected_article_window_started_at_utc=start,
                expected_news_content_cutoff_utc=cutoff,
                expected_run_started_at_utc=checkpoint.run_started_at_utc,
                expected_run_completed_at_utc=checkpoint.run_completed_at_utc,
                expected_deadline_utc=deadline,
                expected_checkpoint_manifest_hash=checkpoint.checkpoint_hash,
                expected_preflight_error_code=authoritative_preflight_error,
            )
            return run
    else:
        if staging.exists():
            raise FileExistsError("staging_directory must be previously nonexistent")
        staging.mkdir(parents=True)
        checkpoint = _checkpoint_initial(
            run_id=resolved_run_id, capability=capability, universe=canonical_universe,
            discovery_catalog=discovery_catalog, definitions=definitions, catalog_hash=catalog_hash,
            publisher_aliases_hash=aliases_hash, start=start, cutoff=cutoff, deadline=deadline,
        )
        write_news_collection_checkpoint(checkpoint, staging)

    records = list(checkpoint.records)
    pages = list(checkpoint.page_audits)

    def persist(*, run_started: datetime | None = checkpoint.run_started_at_utc, run_completed: datetime | None = None) -> None:
        nonlocal checkpoint
        checkpoint = _rehash_checkpoint(
            checkpoint, run_started_at_utc=run_started, run_completed_at_utc=run_completed,
            page_audits=tuple(pages), records=tuple(records),
        )
        write_news_collection_checkpoint(checkpoint, staging)

    run_started = checkpoint.run_started_at_utc
    if not records and not pages:
        if capability.provider == "yahoo-unbounded":
            authoritative_preflight_error = "UNBOUNDED_PROVIDER"
        else:
            preflight = getattr(provider, "preflight", None)
            if not callable(preflight):
                raise TypeError("bounded provider must expose preflight")
            try:
                preflight(definitions, window_started_at_utc=start, content_cutoff_utc=cutoff, deadline_utc=deadline)
            except ValueError:
                authoritative_preflight_error = "PROVIDER_CAPACITY_INSUFFICIENT"
        if authoritative_preflight_error is not None:
            records.extend(
                _failed_receipt(
                    definition, requested_from=start, requested_through=cutoff,
                    error_code=authoritative_preflight_error,
                )
                for definition in definitions
            )
            persist(run_completed=_utc(clock(), context="clock"))
            return _build_run(checkpoint, capability)

    referenced_page_count = sum(item.page_count for item in records)
    trailing_pages = tuple(pages[referenced_page_count:])
    if trailing_pages and trailing_pages[-1].terminal_page:
        definition = definitions[len(records)]
        recovered = _result_from_terminal_pages(
            trailing_pages, capability, definition, start=start, cutoff=cutoff,
        )
        query_started = trailing_pages[0].requested_at_utc
        completed = trailing_pages[-1].completed_at_utc
        if run_started is None:
            run_started = query_started
        bindings: list[ProviderResultBindingV1] = []
        for normalized in recovered.normalized_results:
            observation = append_provider_result_observation(
                journal, normalized,
                primary_symbol=definition.symbol if definition.query_kind == "SYMBOL_DIRECT" else None,
                observed_at_utc=completed, publisher_aliases=publisher_aliases,
            )
            identity = observation.occurrence.identity
            bindings.append(ProviderResultBindingV1(
                normalized.provider_result_hash, normalized.provider_result_id, observation.occurrence_id,
                identity.source_id, identity.display_name, identity.normalized_name,
            ))
        records.append(_complete_receipt(
            definition, recovered, bindings, requested_from=start, requested_through=cutoff,
            started=query_started, completed=completed,
        ))
        persist(run_started=run_started)

    stop_loss = any(receipt.status is NewsQueryStatus.FAILED for receipt in records)
    for definition in definitions[len(records):]:
        if stop_loss:
            records.append(_failed_receipt(
                definition, requested_from=start, requested_through=cutoff,
                error_code="STOP_LOSS_NOT_ATTEMPTED",
            ))
            persist(run_started=run_started)
            continue
        referenced_page_count = sum(item.page_count for item in records)
        resume_pages = tuple(pages[referenced_page_count:])
        runner_now = _utc(clock(), context="clock")
        query_started = resume_pages[0].requested_at_utc if resume_pages else runner_now
        if run_started is None:
            run_started = query_started
            persist(run_started=run_started)
        if runner_now >= deadline:
            records.append(_failed_receipt(
                definition, requested_from=start, requested_through=cutoff,
                error_code="DEADLINE_EXCEEDED", started=query_started, completed=runner_now,
                pages=resume_pages,
            ))
            stop_loss = True
            persist(run_started=run_started)
            continue

        def observe_page(page: ProviderPageAuditV1) -> None:
            if (
                not isinstance(page, ProviderPageAuditV1)
                or page.query_id != definition.query_id
                or page.page_number != len(pages) - referenced_page_count + 1
            ):
                raise ValueError("provider page observer received out-of-order page")
            pages.append(page)
            persist(run_started=run_started)

        result = provider.query(
            definition, window_started_at_utc=start, content_cutoff_utc=cutoff,
            request_timeout_seconds=capability.request_timeout_seconds, deadline_utc=deadline,
            resume_page_audits=resume_pages, page_observer=observe_page,
        )
        if not isinstance(result, BoundedQueryResultV1):
            raise TypeError("provider query must return BoundedQueryResultV1")
        completed = _utc(clock(), context="clock")
        query_pages = tuple(result.page_audits)
        persisted_query_pages = tuple(pages[referenced_page_count:])
        if tuple(page.page_audit_hash for page in query_pages[:len(persisted_query_pages)]) != tuple(
            page.page_audit_hash for page in persisted_query_pages
        ):
            raise ValueError("provider result does not preserve checkpointed page prefix")
        for page in query_pages[len(persisted_query_pages):]:
            if not isinstance(page, ProviderPageAuditV1) or page.query_id != definition.query_id:
                raise ValueError("provider returned a page for the wrong query")
            pages.append(page)
            persist(run_started=run_started)
        if result.status in _COMPLETE:
            per_query_bundle = _audit_bundle(query_pages, capability)
            verify_provider_audit_bundle(
                per_query_bundle, capability, definition=definition,
                window_started_at_utc=start, content_cutoff_utc=cutoff,
                expected_origin=capability.origin,
            )
            if result.provider_total_results != len(result.normalized_results):
                raise ValueError("provider result count does not match normalized results")
            bindings: list[ProviderResultBindingV1] = []
            for normalized in result.normalized_results:
                observation = append_provider_result_observation(
                    journal, normalized,
                    primary_symbol=definition.symbol if definition.query_kind == "SYMBOL_DIRECT" else None,
                    observed_at_utc=completed, publisher_aliases=publisher_aliases,
                )
                identity = observation.occurrence.identity
                bindings.append(ProviderResultBindingV1(
                    provider_result_hash=normalized.provider_result_hash,
                    provider_result_id=normalized.provider_result_id,
                    occurrence_id=observation.occurrence_id,
                    publisher_source_id=identity.source_id,
                    publisher_display_name=identity.display_name,
                    publisher_normalized_name=identity.normalized_name,
                ))
            receipt = _complete_receipt(
                definition, result, bindings, requested_from=start, requested_through=cutoff,
                started=query_started, completed=completed,
            )
        else:
            receipt = _failed_receipt(
                definition, requested_from=start, requested_through=cutoff,
                error_code=result.error_code or "PROVIDER_QUERY_FAILED", started=query_started,
                completed=completed, pages=query_pages,
            )
            stop_loss = True
        records.append(receipt)
        persist(run_started=run_started)

    run_completed = _utc(clock(), context="clock")
    persist(run_started=run_started, run_completed=run_completed)
    run = _build_run(checkpoint, capability)
    verify_news_collection_run_against_inputs(
        run, canonical_universe=canonical_universe, discovery_catalog=discovery_catalog,
        expected_provider=capability.provider,
        expected_capability_snapshot_hash=capability.snapshot_hash,
        expected_origin=capability.origin,
        expected_query_definitions=definitions,
        expected_query_catalog_hash=catalog_hash,
        expected_canonical_universe_snapshot_hash=canonical_universe.snapshot_hash,
        expected_canonical_symbol_list_hash=canonical_universe.symbol_list_hash,
        expected_event_discovery_query_catalog_hash=discovery_catalog.catalog_hash,
        expected_publisher_aliases=publisher_aliases,
        expected_publisher_aliases_hash=aliases_hash,
        expected_article_window_started_at_utc=start,
        expected_news_content_cutoff_utc=cutoff,
        expected_run_started_at_utc=run.run_started_at_utc,
        expected_run_completed_at_utc=run.run_completed_at_utc,
        expected_deadline_utc=deadline,
        expected_checkpoint_manifest_hash=checkpoint.checkpoint_hash,
        expected_preflight_error_code=authoritative_preflight_error,
    )
    return run


def verify_news_collection_run_against_inputs(
    run: NewsCollectionRunSnapshotV1,
    *,
    canonical_universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    expected_provider: str,
    expected_capability_snapshot_hash: str,
    expected_origin: str,
    expected_query_definitions: Sequence[NewsQueryDefinitionV1],
    expected_query_catalog_hash: str,
    expected_canonical_universe_snapshot_hash: str,
    expected_canonical_symbol_list_hash: str,
    expected_event_discovery_query_catalog_hash: str,
    expected_publisher_aliases: Mapping[str, str] | None,
    expected_publisher_aliases_hash: str,
    expected_article_window_started_at_utc: datetime,
    expected_news_content_cutoff_utc: datetime,
    expected_run_started_at_utc: datetime | None,
    expected_run_completed_at_utc: datetime,
    expected_deadline_utc: datetime,
    expected_checkpoint_manifest_hash: str,
    expected_preflight_error_code: str | None,
) -> None:
    """Rebuild catalog, page coverage, result order, and every dynamic count."""

    if not isinstance(run, NewsCollectionRunSnapshotV1):
        raise TypeError("run must be NewsCollectionRunSnapshotV1")
    NewsCollectionRunSnapshotV1.from_mapping(json.loads(canonical_json_bytes(run.to_mapping())))
    rebuilt_definitions = build_query_definitions(canonical_universe, discovery_catalog)
    definitions = tuple(expected_query_definitions)
    if any(not isinstance(item, NewsQueryDefinitionV1) for item in definitions):
        raise TypeError("expected_query_definitions must contain NewsQueryDefinitionV1")
    if tuple(item.to_mapping() for item in definitions) != tuple(item.to_mapping() for item in rebuilt_definitions):
        raise ValueError("external query definitions do not match authoritative source inputs")
    start = _utc(expected_article_window_started_at_utc, context="expected_article_window_started_at_utc")
    cutoff = _utc(expected_news_content_cutoff_utc, context="expected_news_content_cutoff_utc")
    expected_run_start = None if expected_run_started_at_utc is None else _utc(expected_run_started_at_utc, context="expected_run_started_at_utc")
    expected_run_end = _utc(expected_run_completed_at_utc, context="expected_run_completed_at_utc")
    deadline = _utc(expected_deadline_utc, context="expected_deadline_utc")
    aliases_hash = _publisher_aliases_hash(expected_publisher_aliases)
    if aliases_hash != _sha(expected_publisher_aliases_hash, context="expected_publisher_aliases_hash"):
        raise ValueError("external publisher alias mapping/hash does not match")
    expected_provider = _text(expected_provider, context="expected_provider")
    expected_capability_snapshot_hash = _sha(expected_capability_snapshot_hash, context="expected_capability_snapshot_hash")
    expected_query_catalog_hash = _sha(expected_query_catalog_hash, context="expected_query_catalog_hash")
    expected_origin = _text(expected_origin, context="expected_origin")
    expected_checkpoint_hash = _sha(
        expected_checkpoint_manifest_hash, context="expected_checkpoint_manifest_hash",
    )
    expected_catalog_hash = _query_catalog_hash(
        definitions, canonical_universe, discovery_catalog, run.provider_capability, start, cutoff, aliases_hash,
    )
    if (
        run.provider != expected_provider
        or run.provider_capability.provider != expected_provider
        or run.provider_capability.snapshot_hash != expected_capability_snapshot_hash
        or run.provider_capability.origin != expected_origin
        or run.provider_audit_bundle.origin != expected_origin
        or run.provider_audit_bundle.capability_snapshot_hash != expected_capability_snapshot_hash
        or expected_canonical_universe_snapshot_hash != canonical_universe.snapshot_hash
        or expected_canonical_symbol_list_hash != canonical_universe.symbol_list_hash
        or expected_event_discovery_query_catalog_hash != discovery_catalog.catalog_hash
        or run.canonical_universe_snapshot_hash != expected_canonical_universe_snapshot_hash
        or run.canonical_symbol_list_hash != expected_canonical_symbol_list_hash
        or run.event_discovery_query_catalog_hash != expected_event_discovery_query_catalog_hash
        or expected_catalog_hash != expected_query_catalog_hash
        or run.query_catalog_hash != expected_query_catalog_hash
        or run.article_window_started_at_utc != start
        or run.news_content_cutoff_utc != cutoff
        or run.run_started_at_utc != expected_run_start
        or run.run_completed_at_utc != expected_run_end
        or run.deadline_utc != deadline
        or run.checkpoint_manifest_hash != expected_checkpoint_hash
        or len(run.records) != len(definitions)
    ):
        raise ValueError("collection run does not match authoritative provider/catalog/origin/time/checkpoint inputs")
    _verify_receipt_sequence_pattern(
        run.records, provider=expected_provider,
        expected_preflight_error_code=expected_preflight_error_code,
        complete_catalog=True,
    )
    pages = run.provider_audit_bundle.pages
    by_query: dict[str, tuple[ProviderPageAuditV1, ...]] = {
        definition.query_id: tuple(page for page in pages if page.query_id == definition.query_id)
        for definition in definitions
    }
    for definition, receipt in zip(definitions, run.records, strict=True):
        if (
            receipt.query_id, receipt.query_kind, receipt.symbol, receipt.rule_ids,
            receipt.query_text, receipt.query_definition_hash,
        ) != (
            definition.query_id, definition.query_kind, definition.symbol, definition.rule_ids,
            definition.query_text, definition.query_definition_hash,
        ):
            raise ValueError("receipt does not match authoritative query definition")
        query_pages = by_query[definition.query_id]
        _verify_receipt_pages_against_context(
            receipt, definition, query_pages, run.provider_capability,
            start=start, cutoff=cutoff, run_started=expected_run_start,
            run_completed=expected_run_end, deadline=deadline,
            publisher_aliases=expected_publisher_aliases,
        )


def direct_occurrence_ids_for_symbol(
    run: NewsCollectionRunSnapshotV1,
    symbol: str,
    *,
    receipt_query_id: str | None = None,
) -> tuple[str, ...]:
    target = _text(symbol, context="symbol").upper()
    selected = [
        item for item in run.records
        if item.query_kind == "SYMBOL_DIRECT" and (receipt_query_id is None or item.query_id == receipt_query_id)
    ]
    if receipt_query_id is not None and (len(selected) != 1 or selected[0].symbol != target):
        raise ValueError("SYMBOL_DIRECT binding is usable only for the same symbol")
    return tuple(binding.occurrence_id for item in selected if item.symbol == target for binding in item.result_bindings)


def discovery_occurrence_ids_for_propagation(
    run: NewsCollectionRunSnapshotV1,
    *,
    receipt_query_ids: Sequence[str] | None = None,
) -> tuple[str, ...]:
    allowed = None if receipt_query_ids is None else tuple(receipt_query_ids)
    if allowed is not None:
        by_id = {item.query_id: item for item in run.records}
        if any(item not in by_id or by_id[item].query_kind != "EVENT_DISCOVERY" for item in allowed):
            raise ValueError("only EVENT_DISCOVERY receipts may seed propagation")
    return tuple(
        binding.occurrence_id
        for receipt in run.records
        if receipt.query_kind == "EVENT_DISCOVERY" and (allowed is None or receipt.query_id in allowed)
        for binding in receipt.result_bindings
    )


def query_status_at_information_cutoff(
    receipt: NewsQueryReceiptV2,
    information_cutoff_utc: datetime,
    *,
    query_max_age_seconds: int = 900,
) -> NewsQueryStatus:
    cutoff = _utc(information_cutoff_utc, context="information_cutoff_utc")
    if isinstance(query_max_age_seconds, bool) or not isinstance(query_max_age_seconds, int) or query_max_age_seconds <= 0:
        raise ValueError("query_max_age_seconds must be positive")
    if receipt.completed_at_utc is not None and cutoff < receipt.completed_at_utc:
        raise ValueError("information cutoff cannot precede receipt completion")
    if receipt.status in _COMPLETE and receipt.completed_at_utc is not None and cutoff - receipt.completed_at_utc > timedelta(seconds=query_max_age_seconds):
        return NewsQueryStatus.STALE
    return receipt.status


def build_news_query_snapshot(
    collection_run: NewsCollectionRunSnapshotV1,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    artifact_created_at_utc: datetime,
    publisher_aliases: Mapping[str, str] | None,
) -> NewsQuerySnapshotV2:
    if not isinstance(collection_run, NewsCollectionRunSnapshotV1):
        raise TypeError("collection_run must be NewsCollectionRunSnapshotV1")
    if not isinstance(archive_snapshot, ArchiveDecisionSnapshotV2):
        raise TypeError("archive_snapshot must be ArchiveDecisionSnapshotV2")
    try:
        ArchiveDecisionSnapshotV2.from_mapping(json.loads(canonical_json_bytes(archive_snapshot.to_mapping())))
    except (TypeError, ValueError) as exc:
        raise ValueError("archive snapshot fails intrinsic verification") from exc
    created = _utc(artifact_created_at_utc, context="artifact_created_at_utc")
    if (
        archive_snapshot.collection_frozen_at_utc != collection_run.run_completed_at_utc
        or archive_snapshot.article_window_started_at_utc != collection_run.article_window_started_at_utc
        or archive_snapshot.news_content_cutoff_utc != collection_run.news_content_cutoff_utc
        or archive_snapshot.artifact_created_at_utc > created
    ):
        raise ValueError("archive snapshot does not match collection run times")
    payload = {
        "schema_version": "news-query-snapshot-v2",
        "collection_frozen_at_utc": format_utc_z(collection_run.run_completed_at_utc),
        "artifact_created_at_utc": format_utc_z(created),
        "archive_decision_snapshot_hash": archive_snapshot.snapshot_hash,
        "collection_run": collection_run.to_mapping(),
        "collection_run_snapshot_hash": collection_run.snapshot_hash,
    }
    snapshot = NewsQuerySnapshotV2(
        schema_version="news-query-snapshot-v2",
        collection_frozen_at_utc=collection_run.run_completed_at_utc,
        artifact_created_at_utc=created,
        archive_decision_snapshot_hash=archive_snapshot.snapshot_hash,
        collection_run=collection_run,
        collection_run_snapshot_hash=collection_run.snapshot_hash,
        snapshot_hash=canonical_sha256(payload),
    )
    _verify_archive_bindings(snapshot.collection_run, archive_snapshot, publisher_aliases=publisher_aliases)
    return snapshot


def _provider_articles_by_hash(run: NewsCollectionRunSnapshotV1) -> dict[str, Mapping[str, object]]:
    values: dict[str, Mapping[str, object]] = {}
    for page in run.provider_audit_bundle.pages:
        articles = page.normalized_response_envelope.get("articles")
        if not isinstance(articles, list):
            continue
        if len(articles) != len(page.ordered_provider_result_hashes):
            raise ValueError("provider page article/result order is invalid")
        for provider_hash, article in zip(page.ordered_provider_result_hashes, articles, strict=True):
            if not isinstance(article, Mapping):
                raise ValueError("provider result hash is missing")
            prior = values.setdefault(provider_hash, article)
            if dict(prior) != dict(article):
                raise ValueError("one provider result hash maps to conflicting audit articles")
    return values


def _verify_archive_bindings(
    run: NewsCollectionRunSnapshotV1,
    archive_snapshot: ArchiveDecisionSnapshot,
    *,
    publisher_aliases: Mapping[str, str] | None,
) -> None:
    if archive_snapshot.collection_frozen_at_utc != run.run_completed_at_utc:
        raise ValueError("archive collection freeze does not equal run completion")
    occurrences = {
        occurrence.occurrence_id: occurrence
        for article in archive_snapshot.articles
        for occurrence in article.occurrences
    }
    provider_articles = _provider_articles_by_hash(run)
    expected_bound_ids = {
        binding.occurrence_id for receipt in run.records for binding in receipt.result_bindings
    }
    if not expected_bound_ids.issubset(occurrences):
        raise ValueError("archive snapshot omits a bound occurrence")
    for receipt in run.records:
        for binding in receipt.result_bindings:
            article = provider_articles.get(binding.provider_result_hash)
            occurrence = occurrences.get(binding.occurrence_id)
            if article is None or occurrence is None:
                raise ValueError("provider result/archive occurrence binding is missing")
            identity = occurrence.publisher_identity
            expected_identity = resolve_archive_publisher_identity(
                _text(article.get("providerSourceName"), context="providerSourceName"),
                aliases=publisher_aliases,
            )
            if (
                article.get("providerResultId") != binding.provider_result_id
                or expected_identity.source_id != binding.publisher_source_id
                or expected_identity.display_name != binding.publisher_display_name
                or expected_identity.normalized_name != binding.publisher_normalized_name
                or identity.source_id != binding.publisher_source_id
                or identity.display_name != binding.publisher_display_name
                or identity.normalized_name != binding.publisher_normalized_name
                or article.get("title") != occurrence.title
                or article.get("url") != occurrence.link
                or _parse_utc(article.get("publishedAt"), context="provider publishedAt") != occurrence.published_at_utc
            ):
                raise ValueError("provider result/hash/publisher/occurrence binding does not match archive")
            if receipt.query_kind == "SYMBOL_DIRECT" and occurrence.primary_symbol != receipt.symbol:
                raise ValueError("SYMBOL_DIRECT occurrence is not bound to the same symbol")
            if receipt.query_kind == "EVENT_DISCOVERY" and occurrence.primary_symbol is not None:
                raise ValueError("EVENT_DISCOVERY occurrence cannot establish direct stock relevance")


def verify_news_query_snapshot_against_inputs(
    snapshot: NewsQuerySnapshotV2,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    canonical_universe: CanonicalUniverseSnapshotV1,
    discovery_catalog: EventDiscoveryQueryCatalogV1,
    expected_collection_frozen_at_utc: datetime,
    expected_artifact_created_at_utc: datetime,
    expected_provider: str,
    expected_capability_snapshot_hash: str,
    expected_origin: str,
    expected_query_definitions: Sequence[NewsQueryDefinitionV1],
    expected_query_catalog_hash: str,
    expected_canonical_universe_snapshot_hash: str,
    expected_canonical_symbol_list_hash: str,
    expected_event_discovery_query_catalog_hash: str,
    expected_publisher_aliases: Mapping[str, str] | None,
    expected_publisher_aliases_hash: str,
    expected_article_window_started_at_utc: datetime,
    expected_news_content_cutoff_utc: datetime,
    expected_run_started_at_utc: datetime | None,
    expected_run_completed_at_utc: datetime,
    expected_deadline_utc: datetime,
    expected_checkpoint_manifest_hash: str,
    expected_preflight_error_code: str | None,
) -> None:
    if not isinstance(snapshot, NewsQuerySnapshotV2):
        raise TypeError("snapshot must be NewsQuerySnapshotV2")
    NewsQuerySnapshotV2.from_mapping(json.loads(canonical_json_bytes(snapshot.to_mapping())))
    expected_frozen = _utc(expected_collection_frozen_at_utc, context="expected_collection_frozen_at_utc")
    expected_created = _utc(expected_artifact_created_at_utc, context="expected_artifact_created_at_utc")
    if snapshot.collection_frozen_at_utc != expected_frozen or snapshot.artifact_created_at_utc != expected_created:
        raise ValueError("query snapshot does not match authoritative external times")
    if not isinstance(archive_snapshot, ArchiveDecisionSnapshotV2):
        raise TypeError("archive_snapshot must be ArchiveDecisionSnapshotV2")
    ArchiveDecisionSnapshotV2.from_mapping(json.loads(canonical_json_bytes(archive_snapshot.to_mapping())))
    if snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
        raise ValueError("query snapshot does not match authoritative archive hash")
    verify_news_collection_run_against_inputs(
        snapshot.collection_run,
        canonical_universe=canonical_universe,
        discovery_catalog=discovery_catalog,
        expected_provider=expected_provider,
        expected_capability_snapshot_hash=expected_capability_snapshot_hash,
        expected_origin=expected_origin,
        expected_query_definitions=expected_query_definitions,
        expected_query_catalog_hash=expected_query_catalog_hash,
        expected_canonical_universe_snapshot_hash=expected_canonical_universe_snapshot_hash,
        expected_canonical_symbol_list_hash=expected_canonical_symbol_list_hash,
        expected_event_discovery_query_catalog_hash=expected_event_discovery_query_catalog_hash,
        expected_publisher_aliases=expected_publisher_aliases,
        expected_publisher_aliases_hash=expected_publisher_aliases_hash,
        expected_article_window_started_at_utc=expected_article_window_started_at_utc,
        expected_news_content_cutoff_utc=expected_news_content_cutoff_utc,
        expected_run_started_at_utc=expected_run_started_at_utc,
        expected_run_completed_at_utc=expected_run_completed_at_utc,
        expected_deadline_utc=expected_deadline_utc,
        expected_checkpoint_manifest_hash=expected_checkpoint_manifest_hash,
        expected_preflight_error_code=expected_preflight_error_code,
    )
    if (
        archive_snapshot.article_window_started_at_utc != _utc(expected_article_window_started_at_utc, context="expected_article_window_started_at_utc")
        or archive_snapshot.news_content_cutoff_utc != _utc(expected_news_content_cutoff_utc, context="expected_news_content_cutoff_utc")
        or archive_snapshot.collection_frozen_at_utc != _utc(expected_run_completed_at_utc, context="expected_run_completed_at_utc")
    ):
        raise ValueError("archive snapshot does not match authoritative external time bounds")
    _verify_archive_bindings(
        snapshot.collection_run, archive_snapshot, publisher_aliases=expected_publisher_aliases,
    )


def write_news_query_snapshot(snapshot: NewsQuerySnapshotV2, path: str | Path) -> Path:
    if not isinstance(snapshot, NewsQuerySnapshotV2):
        raise TypeError("snapshot must be NewsQuerySnapshotV2")
    target = Path(path)
    if target.exists():
        raise FileExistsError(f"destination already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    try:
        with temporary.open("xb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()) + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
        if target.exists():
            raise FileExistsError(f"destination already exists: {target}")
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink()
    return target


def read_news_query_snapshot(path: str | Path) -> NewsQuerySnapshotV2:
    raw = json.loads(Path(path).read_bytes())
    if not isinstance(raw, Mapping):
        raise TypeError("news query snapshot file must contain an object")
    return NewsQuerySnapshotV2.from_mapping(raw)


__all__ = [
    "NewsCollectionCheckpointV1", "NewsCollectionRunSnapshotV1", "NewsQueryReceiptV2",
    "NewsQuerySnapshotV2", "ProviderResultBindingV1", "build_news_query_snapshot",
    "direct_occurrence_ids_for_symbol", "discovery_occurrence_ids_for_propagation",
    "execute_news_collection", "query_status_at_information_cutoff",
    "read_news_collection_checkpoint", "read_news_query_snapshot",
    "verify_news_collection_run_against_inputs", "verify_news_query_snapshot_against_inputs",
    "write_news_collection_checkpoint", "write_news_query_snapshot",
]
