from __future__ import annotations

from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import math
from pathlib import Path

import pytest

from pulsestock.news.bounded_provider import (
    NewsApiEverythingProviderV1,
    NewsQueryDefinitionV1,
    ProviderAuditBundleV1,
    ProviderCapabilitySnapshotV1,
    BoundedQueryResultV1,
    build_query_definitions,
    verify_provider_audit_bundle,
)
from pulsestock.news.event_rule_catalog import (
    SYNTHETIC_QUERY_SCHEMA_VERSION,
    _parse_query,
    build_discovery_queries,
)
from pulsestock.news.universe_snapshot import CanonicalUniverseRowV1, CanonicalUniverseSnapshotV1
from pulsestock.news.workflow_primitives import canonical_json_bytes, canonical_sha256


UTC = timezone.utc
NOW = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
WINDOW = NOW - timedelta(hours=72)
SECRET = "sentinel-api-key-must-never-leak"


def _universe() -> CanonicalUniverseSnapshotV1:
    rows = (
        CanonicalUniverseRowV1(1, "ACME", "Acme Holdings Inc", "CIK:0000000001", "0000000001", "verified", "Industrial", True),
        CanonicalUniverseRowV1(2, "BETA", "Beta Corp", "CIK:0000000002", "0000000002", "verified", "Technology", True),
    )
    payload = {
        "schema_version": "canonical-universe-snapshot-v1", "canonical_release": "synthetic-release",
        "universe_captured_at_utc": NOW, "artifact_created_at_utc": NOW,
        "canonical_manifest_raw_sha256": "a" * 64, "canonical_stock_pool_raw_sha256": "b" * 64,
        "ivv_universe_raw_sha256": "c" * 64, "ivv_normalized_rows_hash": canonical_sha256([]),
        "rows": rows, "symbol_list_hash": canonical_sha256(["ACME", "BETA"]),
        "issuer_projection_hash": canonical_sha256([
            {"issuer_id": "CIK:0000000001", "symbols": ["ACME"]},
            {"issuer_id": "CIK:0000000002", "symbols": ["BETA"]},
        ]),
    }
    return CanonicalUniverseSnapshotV1(**payload, snapshot_hash=canonical_sha256(payload))


def _capability(**overrides: object) -> ProviderCapabilitySnapshotV1:
    evidence = {"fixture": "SYNTHETIC_TEST", "tier": "test"}
    payload: dict[str, object] = {
        "schema_version": "provider-capability-snapshot-v1", "provider": "newsapi-everything-v1",
        "origin": "SYNTHETIC_TEST", "adapter_version": "newsapi-everything-en-query-v1",
        "provider_tier": "synthetic", "capability_source_url": "https://fixture.invalid/capability",
        "normalized_capability_evidence": evidence, "capability_evidence_sha256": canonical_sha256(evidence),
        "observed_at_utc": NOW, "request_timeout_seconds": 5.0, "max_run_duration_seconds": 120.0,
        "max_requests_per_run": 20, "max_requests_per_day": 20, "max_requests_per_month": 100,
        "max_results_per_query": 300, "max_page_size": 100, "max_concurrency": 1,
        "minimum_inter_request_seconds": 0.0, "p95_request_latency_seconds": 0.1,
        "content_delay_seconds": 0, "supports_from_to_window": True, "supports_total_results": True,
    }
    payload.update(overrides)
    payload["snapshot_hash"] = canonical_sha256({key: value for key, value in payload.items() if key != "snapshot_hash"})
    return ProviderCapabilitySnapshotV1(**payload)


def _catalog():
    payload = build_discovery_queries(
        Path(__file__).resolve().parents[1], input_origin="SYNTHETIC_TEST"
    )
    return _parse_query(payload, expected_schema_version=SYNTHETIC_QUERY_SCHEMA_VERSION)


def _audit_bundle(pages, capability: ProviderCapabilitySnapshotV1) -> ProviderAuditBundleV1:
    payload = {
        "schema_version": "provider-audit-bundle-v1", "origin": capability.origin,
        "capability_snapshot_hash": capability.snapshot_hash, "pages": [page.to_mapping() for page in pages],
    }
    return ProviderAuditBundleV1(
        schema_version=payload["schema_version"], origin=payload["origin"],
        capability_snapshot_hash=payload["capability_snapshot_hash"], pages=tuple(pages),
        bundle_hash=canonical_sha256(payload),
    )


def _article(index: int, *, published_at: datetime = NOW - timedelta(hours=1)) -> dict[str, object]:
    return {
        "id": f"article-{index}", "source": {"id": f"source-{index % 3}", "name": "Fixture News"},
        "author": "Fixture Author", "title": f"Fixture title {index}",
        "description": f"Description {index}", "content": f"Content snippet {index}",
        "url": f"https://example.invalid/articles/{index}?b=2&a=1", "urlToImage": None,
        "publishedAt": published_at.isoformat().replace("+00:00", "Z"),
    }


class _Response:
    def __init__(self, status_code: int, body: object) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> object:
        return self._body


class _Session:
    def __init__(self, responses: list[_Response], *, advance: timedelta = timedelta(0), clock: "_Clock | None" = None) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []
        self.advance = advance
        self.clock = clock

    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected HTTP call")
        response = self.responses.pop(0)
        if self.clock is not None:
            self.clock.value += self.advance
        return response


class _Clock:
    def __init__(self) -> None:
        self.value = NOW

    def __call__(self) -> datetime:
        return self.value


def _provider(session: _Session, *, capability: ProviderCapabilitySnapshotV1 | None = None, clock: _Clock | None = None) -> NewsApiEverythingProviderV1:
    resolved_clock = clock or _Clock()
    if isinstance(session, _Session):
        session.clock = resolved_clock
    return NewsApiEverythingProviderV1(SECRET, capability or _capability(), session=session, clock=resolved_clock)


def test_query_definitions_keep_direct_identity_separate_from_synthetic_discovery() -> None:
    catalog = _catalog()
    definitions = build_query_definitions(_universe(), catalog)

    assert [(item.query_id, item.query_kind, item.symbol, item.rule_ids) for item in definitions[:2]] == [
        ("SYMBOL_DIRECT:ACME", "SYMBOL_DIRECT", "ACME", ()),
        ("SYMBOL_DIRECT:BETA", "SYMBOL_DIRECT", "BETA", ()),
    ]
    assert [item.query_id for item in definitions[2:]] == sorted(item.query_id for item in catalog.definitions)
    assert definitions[0].query_text == '"ACME" AND "Acme Holdings Inc"'
    assert {item.event_discovery_query_catalog_hash for item in definitions} == {catalog.catalog_hash}
    assert definitions[-1].query_text == next(item.query_text for item in catalog.definitions if item.query_id == definitions[-1].query_id)
    with pytest.raises(ValueError, match="direct|identity|rule"):
        NewsQueryDefinitionV1("bad", "SYMBOL_DIRECT", "ACME", "CIK:0000000001", "0000000001", ("R01",), '"ACME" AND "Acme Holdings Inc"')
    with pytest.raises(TypeError, match="EventDiscoveryQueryCatalogV1"):
        build_query_definitions(_universe(), ({"query_id": "Q01", "query_text": "ceasefire", "rule_ids": ("R01",)},))


def test_persisted_result_schemas_have_exact_u04_field_sets() -> None:
    assert {item.name for item in fields(NewsQueryDefinitionV1)} == {
        "query_id", "query_kind", "symbol", "issuer_id", "cik", "rule_ids", "query_text",
        "language", "sort_by", "page_size", "event_discovery_query_catalog_hash", "query_definition_hash",
    }
    assert {item.name for item in fields(BoundedQueryResultV1)} == {
        "status", "provider_total_results", "page_audits", "normalized_results", "error_code",
    }


def test_discovery_catalog_hash_and_exact_rule_clause_mapping_are_intrinsic_inputs() -> None:
    catalog = _catalog()
    with pytest.raises(ValueError, match="catalog"):
        build_query_definitions(_universe(), replace(catalog, catalog_hash="0" * 64))
    with pytest.raises(ValueError, match="catalog"):
        build_query_definitions(_universe(), replace(catalog, rule_clauses={**catalog.rule_clauses, "R001": ("bad",)}))


def test_three_pages_are_audited_in_order_without_secret_and_reconstruct_terminal_result() -> None:
    articles = [_article(index) for index in range(201)]
    session = _Session([
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[:100]}),
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[100:200]}),
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[200:]}),
    ])
    definition = build_query_definitions(_universe(), _catalog())[0]
    result = _provider(session).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10))

    assert result.status.value == "COMPLETE_WITH_NEWS"
    assert [page.page_number for page in result.page_audits] == [1, 2, 3]
    assert [page.terminal_page for page in result.page_audits] == [False, False, True]
    assert len(result.normalized_results) == 201
    assert set(result.page_audits[0].request_without_secret) == {"q", "from", "to", "language", "sortBy", "pageSize", "page"}
    assert result.page_audits[0].normalized_response_envelope["articles"][0]["description"] == "Description 0"
    assert result.page_audits[0].normalized_response_envelope["articles"][0]["content"] == "Content snippet 0"
    assert set(result.page_audits[0].normalized_response_envelope["articles"][0]["fieldHashes"]) == {
        "providerResultId", "providerSourceId", "providerSourceName", "title", "url", "publishedAt", "description", "content",
    }
    assert all(SECRET not in repr(value) for value in (result, result.page_audits))
    assert all(SECRET not in str(call["params"]) and SECRET not in call["url"] for call in session.calls)
    assert all(call["headers"] == {"X-Api-Key": SECRET} for call in session.calls)
    verify_provider_audit_bundle(_audit_bundle(result.page_audits, _capability()), _capability(), definition=definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW)


# Mutation caught: persisting page 1 only after page 2 transport has already started.
def test_page_observer_persists_before_next_transport_and_resume_starts_at_next_page() -> None:
    class Interrupted(RuntimeError):
        pass

    articles = [_article(index) for index in range(201)]
    first_session = _Session([
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[:100]}),
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[100:200]}),
    ])
    definition = build_query_definitions(_universe(), _catalog())[0]
    saved = []

    def interrupt_after_persist(page) -> None:
        saved.append(page)
        raise Interrupted("synthetic crash after atomic page checkpoint")

    with pytest.raises(Interrupted):
        _provider(first_session).query(
            definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
            request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10),
            page_observer=interrupt_after_persist,
        )
    assert [call["params"]["page"] for call in first_session.calls] == [1]
    assert [page.page_number for page in saved] == [1]

    resume_session = _Session([
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[100:200]}),
        _Response(200, {"status": "ok", "totalResults": 201, "articles": articles[200:]}),
    ])
    result = _provider(resume_session).query(
        definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
        request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10),
        resume_page_audits=tuple(saved), page_observer=saved.append,
    )
    assert [call["params"]["page"] for call in resume_session.calls] == [2, 3]
    assert [page.page_number for page in result.page_audits] == [1, 2, 3]
    assert len(result.normalized_results) == 201


# Mutation caught: forcing a zero-call preflight failure to use null or a fabricated request page.
def test_empty_audit_bundle_is_hash_bound_and_only_verifies_with_explicit_zero_call_context() -> None:
    bundle = _audit_bundle((), _capability())
    assert bundle.pages == ()
    with pytest.raises(ValueError, match="empty|zero"):
        verify_provider_audit_bundle(
            bundle, _capability(), definition=build_query_definitions(_universe(), _catalog())[0],
            window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
        )
    verify_provider_audit_bundle(
        bundle, _capability(), definition=build_query_definitions(_universe(), _catalog())[0],
        window_started_at_utc=WINDOW, content_cutoff_utc=NOW, allow_empty_zero_call=True,
    )


@pytest.mark.parametrize(
    ("responses", "expected"),
    [
        ([_Response(200, {"status": "ok", "totalResults": 101, "articles": [_article(index) for index in range(100)]}), _Response(200, {"status": "ok", "totalResults": 102, "articles": [_article(100)]})], "TOTAL_RESULTS_CHANGED"),
        ([_Response(200, {"status": "ok", "totalResults": 2, "articles": []})], "EMPTY_INTERMEDIATE_PAGE"),
        ([_Response(429, {"status": "error", "totalResults": 0, "articles": []})], "HTTP_429"),
        ([_Response(200, {"status": "ok", "totalResults": 1, "articles": [_article(1, published_at=WINDOW - timedelta(seconds=1))]})], "CONTENT_WINDOW_VIOLATION"),
        ([_Response(200, {"status": "ok", "totalResults": 1, "articles": [{"title": "missing fields"}]})], "MALFORMED_RESPONSE"),
    ],
)
def test_provider_fails_closed_for_invalid_or_incomplete_pages(responses: list[_Response], expected: str) -> None:
    definition = build_query_definitions(_universe(), _catalog())[0]
    result = _provider(_Session(responses)).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10))
    assert result.status.value == "FAILED"
    assert result.error_code == expected
    assert result.normalized_results == ()


# Mutation caught: JSON parsing runs before HTTP classification and turns malformed 500 into MALFORMED_RESPONSE.
def test_non_2xx_status_precedes_malformed_body_classification() -> None:
    class Malformed500Response:
        status_code = 500

        def json(self) -> object:
            raise ValueError("synthetic malformed body")

    definition = build_query_definitions(_universe(), _catalog())[0]
    result = _provider(_Session([Malformed500Response()])).query(
        definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
        request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10),
    )

    assert result.error_code == "HTTP_500"
    assert len(result.page_audits) == 1
    assert result.page_audits[0].http_status == 500
    assert result.page_audits[0].normalized_response_envelope == {
        "status": "FAILED", "totalResults": None, "articles": [],
    }


def test_duplicate_response_result_and_cap_fail_closed() -> None:
    duplicate_page = {"status": "ok", "totalResults": 101, "articles": [_article(index) for index in range(100)]}
    definition = build_query_definitions(_universe(), _catalog())[0]
    repeated = _provider(_Session([_Response(200, duplicate_page), _Response(200, duplicate_page)])).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10))
    assert repeated.error_code == "DUPLICATE_RESPONSE"
    capped = _provider(_Session([_Response(200, {"status": "ok", "totalResults": 301, "articles": [_article(1)]})])).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10))
    assert capped.error_code == "RESULT_CAP_EXHAUSTED"


def test_duplicate_provider_result_id_across_distinct_pages_fails_closed() -> None:
    first = [_article(index) for index in range(100)]
    second = _article(100)
    second["id"] = first[0]["id"]
    result = _provider(_Session([
        _Response(200, {"status": "ok", "totalResults": 101, "articles": first}),
        _Response(200, {"status": "ok", "totalResults": 101, "articles": [second]}),
    ])).query(build_query_definitions(_universe(), _catalog())[0], window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10))
    assert result.status.value == "FAILED"
    assert result.error_code == "DUPLICATE_RESULT"


@pytest.mark.parametrize(
    ("total", "articles", "expected"),
    (
        (101, [_article(index) for index in range(101)], "MALFORMED_RESPONSE"),
        (101, [_article(1)], "PAGE_GAP"),
        (0, [_article(1)], "MALFORMED_RESPONSE"),
    ),
)
def test_impossible_or_gapped_page_shapes_fail_closed_with_audited_current_page(total: int, articles: list[dict[str, object]], expected: str) -> None:
    result = _provider(_Session([_Response(200, {"status": "ok", "totalResults": total, "articles": articles})])).query(
        build_query_definitions(_universe(), _catalog())[0], window_started_at_utc=WINDOW,
        content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=10),
    )
    assert result.status.value == "FAILED" and result.error_code == expected
    assert len(result.page_audits) == 1
    assert result.page_audits[0].terminal_page is False


def test_audit_verifier_rejects_request_or_query_drift_against_authoritative_definition() -> None:
    definition = build_query_definitions(_universe(), _catalog())[0]
    completed = _provider(_Session([_Response(200, {"status": "ok", "totalResults": 0, "articles": []})])).query(
        definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=2.0, deadline_utc=NOW + timedelta(seconds=10),
    )
    bad_request = dict(completed.page_audits[0].request_without_secret)
    bad_request["q"] = "different"
    tampered = replace(completed.page_audits[0], query_id="wrong", request_without_secret=bad_request)
    with pytest.raises(ValueError, match="structure|query|request"):
        verify_provider_audit_bundle(_audit_bundle((tampered,), _capability()), _capability(), definition=definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW)


def test_preflight_is_zero_network_when_capability_cannot_bound_full_catalog() -> None:
    session = _Session([])
    capability = _capability(max_requests_per_day=1)
    provider = _provider(session, capability=capability)
    with pytest.raises(ValueError, match="PROVIDER_CAPACITY_INSUFFICIENT"):
        provider.preflight(build_query_definitions(_universe(), _catalog()), window_started_at_utc=WINDOW, content_cutoff_utc=NOW, deadline_utc=NOW + timedelta(seconds=10))
    assert session.calls == []


@pytest.mark.parametrize(
    "capability_overrides",
    (
        {"supports_total_results": False},
        {"content_delay_seconds": 3600},
        {"max_run_duration_seconds": 0.1},
    ),
)
def test_preflight_short_circuits_before_transport_for_other_insufficient_capabilities(capability_overrides: dict[str, object]) -> None:
    session = _Session([])
    provider = _provider(session, capability=_capability(**capability_overrides))
    with pytest.raises(ValueError, match="PROVIDER_CAPACITY_INSUFFICIENT"):
        provider.preflight(build_query_definitions(_universe(), _catalog()), window_started_at_utc=WINDOW, content_cutoff_utc=NOW, deadline_utc=NOW + timedelta(seconds=10))
    assert session.calls == []


def test_preflight_uses_timeout_upper_bound_not_p95_and_stays_zero_network() -> None:
    session = _Session([])
    provider = _provider(session, capability=_capability(
        request_timeout_seconds=30.0, p95_request_latency_seconds=0.01,
        max_run_duration_seconds=900.0, max_requests_per_run=1000,
        max_requests_per_day=1000, max_requests_per_month=1000,
    ))
    with pytest.raises(ValueError, match="PROVIDER_CAPACITY_INSUFFICIENT"):
        provider.preflight(build_query_definitions(_universe(), _catalog()), window_started_at_utc=WINDOW, content_cutoff_utc=NOW, deadline_utc=NOW + timedelta(seconds=900))
    assert session.calls == []


def _assert_secret_absent(value: object) -> None:
    rendered = repr(value)
    encoded = canonical_json_bytes(value)
    assert SECRET not in rendered
    assert SECRET.encode("utf-8") not in encoded
    assert SECRET not in canonical_sha256(value)


def test_http_and_malformed_failure_audits_never_persist_echoed_api_key() -> None:
    definition = build_query_definitions(_universe(), _catalog())[0]
    failures = (
        _provider(_Session([_Response(401, {"status": SECRET, "totalResults": SECRET, "articles": [SECRET]})])).query(
            definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=2.0, deadline_utc=NOW + timedelta(seconds=10),
        ),
        _provider(_Session([_Response(200, {"status": SECRET, "totalResults": 1, "articles": [SECRET]})])).query(
            definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=2.0, deadline_utc=NOW + timedelta(seconds=10),
        ),
    )
    for result in failures:
        assert result.status.value == "FAILED"
        assert result.page_audits[0].normalized_response_envelope == {"status": "FAILED", "totalResults": None, "articles": []}
        _assert_secret_absent(result)
        with pytest.raises(ValueError) as caught:
            verify_provider_audit_bundle(_audit_bundle(result.page_audits, _capability()), _capability(), definition=definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW)
        assert SECRET not in str(caught.value)


def test_synthetic_audit_cannot_validate_as_real_and_timeout_does_not_leak_secret() -> None:
    class TimeoutSession:
        def __init__(self) -> None:
            self.calls = 0

        def get(self, *_: object, **__: object) -> _Response:
            self.calls += 1
            raise TimeoutError(SECRET)

    session = TimeoutSession()
    definition = build_query_definitions(_universe(), _catalog())[0]
    result = _provider(session).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=2.0, deadline_utc=NOW + timedelta(seconds=10))
    assert result.status.value == "FAILED" and result.error_code == "REQUEST_TIMEOUT"
    assert len(result.page_audits) == 1
    assert result.page_audits[0].normalized_response_envelope == {"status": "FAILED", "totalResults": None, "articles": []}
    assert SECRET not in repr(result)
    completed = _provider(_Session([_Response(200, {"status": "ok", "totalResults": 0, "articles": []})])).query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=2.0, deadline_utc=NOW + timedelta(seconds=10))
    assert completed.page_audits
    with pytest.raises(ValueError, match="origin"):
        verify_provider_audit_bundle(_audit_bundle(completed.page_audits, _capability()), _capability(), definition=definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, expected_origin="REAL_PROVIDER")


@pytest.mark.parametrize("field", ["request_timeout_seconds", "max_run_duration_seconds", "max_concurrency", "p95_request_latency_seconds"])
def test_capability_rejects_nonpositive_or_nonfinite_bounds(field: str) -> None:
    for value in (0, -1, math.inf, math.nan):
        with pytest.raises(ValueError):
            _capability(**{field: value})


def test_deadline_prevents_transport_and_per_call_timeout_is_bounded() -> None:
    session = _Session([_Response(200, {"status": "ok", "totalResults": 0, "articles": []})])
    clock = _Clock()
    provider = _provider(session, clock=clock)
    definition = build_query_definitions(_universe(), _catalog())[0]
    expired = provider.query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW)
    assert expired.error_code == "DEADLINE_EXCEEDED" and session.calls == []
    result = provider.query(definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=2))
    assert result.status.value == "COMPLETE_NO_NEWS"
    assert session.calls[0]["timeout"] == 2.0


def test_caller_timeout_above_capability_fails_closed_before_transport() -> None:
    definition = build_query_definitions(_universe(), _catalog())[0]
    rejected_session = _Session([])
    with pytest.raises(ValueError, match="request_timeout_seconds"):
        _provider(rejected_session, capability=_capability(request_timeout_seconds=5.0)).query(
            definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
            request_timeout_seconds=30.0, deadline_utc=NOW + timedelta(seconds=10),
        )
    assert rejected_session.calls == []

    accepted_session = _Session([_Response(200, {"status": "ok", "totalResults": 0, "articles": []})])
    accepted = _provider(accepted_session, capability=_capability(request_timeout_seconds=5.0)).query(
        definition, window_started_at_utc=WINDOW, content_cutoff_utc=NOW,
        request_timeout_seconds=4.0, deadline_utc=NOW + timedelta(seconds=2),
    )
    assert accepted.status.value == "COMPLETE_NO_NEWS"
    assert accepted_session.calls[0]["timeout"] == 2.0


def test_deadline_after_transport_fails_closed_and_retains_sanitized_page_audit() -> None:
    clock = _Clock()
    result = _provider(
        _Session([_Response(200, {"status": "ok", "totalResults": 0, "articles": []})], advance=timedelta(seconds=2)),
        clock=clock,
    ).query(build_query_definitions(_universe(), _catalog())[0], window_started_at_utc=WINDOW, content_cutoff_utc=NOW, request_timeout_seconds=3.0, deadline_utc=NOW + timedelta(seconds=1))
    assert result.status.value == "FAILED" and result.error_code == "DEADLINE_EXCEEDED"
    assert len(result.page_audits) == 1 and result.page_audits[0].terminal_page is False
