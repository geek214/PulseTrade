from __future__ import annotations

from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

import pulsestock.news.query_receipts as query_receipts_module
import pulsestock.research_archive as research_archive_module
from pulsestock.news.bounded_provider import (
    NewsApiEverythingProviderV1,
    ProviderCapabilitySnapshotV1,
    build_query_definitions,
)
from pulsestock.news.event_rule_catalog import SYNTHETIC_QUERY_SCHEMA_VERSION, _parse_query, build_discovery_queries
from pulsestock.news.event_types import NewsQueryStatus
from pulsestock.news.query_receipts import (
    NewsCollectionCheckpointV1,
    NewsCollectionRunSnapshotV1,
    NewsQueryReceiptV2,
    NewsQuerySnapshotV2,
    ProviderResultBindingV1,
    build_news_query_snapshot,
    discovery_occurrence_ids_for_propagation,
    direct_occurrence_ids_for_symbol,
    execute_news_collection,
    query_status_at_information_cutoff,
    read_news_collection_checkpoint,
    read_news_query_snapshot,
    verify_news_collection_run_against_inputs,
    verify_news_query_snapshot_against_inputs,
    write_news_collection_checkpoint,
    write_news_query_snapshot,
)
from pulsestock.news.source_rating_archive_catalog import build_archive_decision_snapshot
from pulsestock.news.universe_snapshot import CanonicalUniverseRowV1, CanonicalUniverseSnapshotV1
from pulsestock.news.workflow_primitives import canonical_sha256
from pulsestock.research_archive import ArchiveOccurrenceObservationV1


UTC = timezone.utc
NOW = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
WINDOW = NOW - timedelta(hours=72)
RUN_ID = "12345678-1234-4234-9234-1234567890ab"
ALIASES = {"Fixture Wire": "Fixture News Service"}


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


def _catalog():
    payload = build_discovery_queries(Path(__file__).resolve().parents[1], input_origin="SYNTHETIC_TEST")
    return _parse_query(payload, expected_schema_version=SYNTHETIC_QUERY_SCHEMA_VERSION)


def _capability(**overrides: object) -> ProviderCapabilitySnapshotV1:
    evidence = {"fixture": "SYNTHETIC_TEST", "tier": "u05"}
    payload: dict[str, object] = {
        "schema_version": "provider-capability-snapshot-v1", "provider": "newsapi-everything-v1",
        "origin": "SYNTHETIC_TEST", "adapter_version": "newsapi-everything-en-query-v1",
        "provider_tier": "synthetic", "capability_source_url": "https://fixture.invalid/capability",
        "normalized_capability_evidence": evidence, "capability_evidence_sha256": canonical_sha256(evidence),
        "observed_at_utc": NOW, "request_timeout_seconds": 1.0, "max_run_duration_seconds": 300.0,
        "max_requests_per_run": 100, "max_requests_per_day": 100, "max_requests_per_month": 1000,
        "max_results_per_query": 100, "max_page_size": 100, "max_concurrency": 1,
        "minimum_inter_request_seconds": 0.0, "p95_request_latency_seconds": 0.1,
        "content_delay_seconds": 0, "supports_from_to_window": True, "supports_total_results": True,
    }
    payload.update(overrides)
    payload["snapshot_hash"] = canonical_sha256({key: value for key, value in payload.items() if key != "snapshot_hash"})
    return ProviderCapabilitySnapshotV1(**payload)


class _Response:
    status_code = 200

    def __init__(self, body: object) -> None:
        self._body = body

    def json(self) -> object:
        return self._body


def _article(article_id: str, title: str) -> dict[str, object]:
    return {
        "id": article_id, "source": {"id": "raw-fixture-id", "name": "Fixture Wire"},
        "author": "Fixture", "title": title, "description": "Synthetic description",
        "content": "Synthetic snippet", "url": f"https://fixture.invalid/{article_id}?b=2&a=1",
        "urlToImage": None, "publishedAt": (NOW - timedelta(hours=1)).isoformat().replace("+00:00", "Z"),
    }


class _Session:
    def __init__(self, *, timeout_first: bool = False, same_cross_query_result: bool = False) -> None:
        self.calls: list[dict[str, object]] = []
        self.timeout_first = timeout_first
        self.same_cross_query_result = same_cross_query_result

    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if self.timeout_first and len(self.calls) == 1:
            raise TimeoutError("synthetic timeout")
        index = len(self.calls) - 1
        articles = []
        if index == 0:
            articles = [_article("direct-acme", "ACME announces synthetic contract")]
        elif index == 2:
            articles = (
                [_article("direct-acme", "ACME announces synthetic contract")]
                if self.same_cross_query_result
                else [_article("event-ceasefire", "Ceasefire follows sanctions talks")]
            )
        return _Response({"status": "ok", "totalResults": len(articles), "articles": articles})


class _EmptySession(_Session):
    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return _Response({"status": "ok", "totalResults": 0, "articles": []})


class _PagedSession(_Session):
    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if params["q"] == '"ACME" AND "Acme Holdings Inc"':
            articles = [_article(f"page-result-{index}", f"Paged fixture {index}") for index in range(201)]
            page = int(params["page"])
            chunk = articles[(page - 1) * 100:page * 100]
            return _Response({"status": "ok", "totalResults": 201, "articles": chunk})
        return _Response({"status": "ok", "totalResults": 0, "articles": []})


class _TwoArticleSession(_Session):
    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if len(self.calls) == 1:
            articles = [
                _article("direct-acme-1", "ACME synthetic result one"),
                _article("direct-acme-2", "ACME synthetic result two"),
            ]
            return _Response({"status": "ok", "totalResults": 2, "articles": articles})
        return _Response({"status": "ok", "totalResults": 0, "articles": []})


class _Malformed500Session(_Session):
    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float):
        self.calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})

        class Malformed500Response:
            status_code = 500

            def json(self) -> object:
                raise ValueError("synthetic malformed body")

        return Malformed500Response()


class _SyntheticCrash(RuntimeError):
    pass


class _CrashAfterFirstPageProvider(NewsApiEverythingProviderV1):
    def query(self, definition, **kwargs):
        real_observer = kwargs["page_observer"]

        def crash_after_persist(page) -> None:
            real_observer(page)
            raise _SyntheticCrash("crash after page checkpoint")

        return super().query(definition, **{**kwargs, "page_observer": crash_after_persist})


class _Clock:
    def __init__(self, value: datetime = NOW) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value


def _provider(session: _Session, capability: ProviderCapabilitySnapshotV1 | None = None, clock: _Clock | None = None) -> NewsApiEverythingProviderV1:
    return NewsApiEverythingProviderV1("u05-sentinel-secret", capability or _capability(), session=session, clock=clock or _Clock())


def _execute(
    tmp_path: Path,
    provider: object,
    *,
    clock: _Clock | None = None,
    resume: bool = False,
    run_id: str = RUN_ID,
    aliases: dict[str, str] | None = None,
):
    return execute_news_collection(
        provider, canonical_universe=_universe(), discovery_catalog=_catalog(), run_id=run_id,
        staging_directory=tmp_path / "stage", observation_journal_path=tmp_path / "observations.jsonl",
        publisher_aliases=ALIASES if aliases is None else aliases,
        article_window_started_at_utc=WINDOW, news_content_cutoff_utc=NOW,
        deadline_utc=NOW + timedelta(minutes=5), clock=clock or _Clock(), resume=resume,
    )


def _observations(path: Path) -> tuple[ArchiveOccurrenceObservationV1, ...]:
    return tuple(ArchiveOccurrenceObservationV1.from_mapping(json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines())


def _expected_alias_hash(aliases: dict[str, str] | None = None) -> str:
    return canonical_sha256(dict(sorted((ALIASES if aliases is None else aliases).items())))


def _expected_catalog_hash(
    capability: ProviderCapabilitySnapshotV1 | None = None,
    aliases: dict[str, str] | None = None,
) -> str:
    cap = capability or _capability()
    universe = _universe()
    catalog = _catalog()
    definitions = build_query_definitions(universe, catalog)
    return canonical_sha256({
        "definitions": [item.to_mapping() for item in definitions],
        "canonical_universe_snapshot_hash": universe.snapshot_hash,
        "canonical_symbol_list_hash": universe.symbol_list_hash,
        "issuer_projection_hash": universe.issuer_projection_hash,
        "event_discovery_query_catalog_hash": catalog.catalog_hash,
        "provider": cap.provider,
        "capability_snapshot_hash": cap.snapshot_hash,
        "publisher_aliases_hash": _expected_alias_hash(aliases),
        "request_parameters": {"language": "en", "sort_by": "publishedAt", "page_size": 100},
        "article_window_started_at_utc": WINDOW.isoformat().replace("+00:00", "Z"),
        "news_content_cutoff_utc": NOW.isoformat().replace("+00:00", "Z"),
    })


def _run_context(
    *,
    checkpoint_manifest_hash: str,
    capability: ProviderCapabilitySnapshotV1 | None = None,
    aliases: dict[str, str] | None = None,
    run_started_at_utc: datetime | None = NOW,
    run_completed_at_utc: datetime = NOW,
    expected_preflight_error_code: str | None = None,
) -> dict[str, object]:
    cap = capability or _capability()
    universe = _universe()
    catalog = _catalog()
    return {
        "expected_provider": cap.provider,
        "expected_capability_snapshot_hash": cap.snapshot_hash,
        "expected_origin": cap.origin,
        "expected_query_definitions": build_query_definitions(universe, catalog),
        "expected_query_catalog_hash": _expected_catalog_hash(cap, aliases),
        "expected_canonical_universe_snapshot_hash": universe.snapshot_hash,
        "expected_canonical_symbol_list_hash": universe.symbol_list_hash,
        "expected_event_discovery_query_catalog_hash": catalog.catalog_hash,
        "expected_publisher_aliases": ALIASES if aliases is None else aliases,
        "expected_publisher_aliases_hash": _expected_alias_hash(aliases),
        "expected_article_window_started_at_utc": WINDOW,
        "expected_news_content_cutoff_utc": NOW,
        "expected_run_started_at_utc": run_started_at_utc,
        "expected_run_completed_at_utc": run_completed_at_utc,
        "expected_deadline_utc": NOW + timedelta(minutes=5),
        "expected_checkpoint_manifest_hash": checkpoint_manifest_hash,
        "expected_preflight_error_code": expected_preflight_error_code,
    }


# Mutation caught: a runner that queries a convenient subset instead of preflighting the exact catalog.
def test_full_catalog_preflight_is_zero_provider_calls_when_capacity_is_insufficient(tmp_path: Path) -> None:
    session = _Session()
    run = _execute(tmp_path, _provider(session, _capability(max_requests_per_run=1)))
    assert session.calls == []
    assert run.request_count == 0
    assert [record.query_id for record in run.records] == [
        "SYMBOL_DIRECT:ACME", "SYMBOL_DIRECT:BETA", *sorted(item.query_id for item in _catalog().definitions)
    ]
    assert all(record.status is NewsQueryStatus.FAILED for record in run.records)
    assert {record.error_code for record in run.records} == {"PROVIDER_CAPACITY_INSUFFICIENT"}
    assert run.provider_audit_bundle is not None and run.provider_audit_bundle.pages == ()
    assert read_news_collection_checkpoint(tmp_path / "stage").checkpoint_hash == run.checkpoint_manifest_hash
    verify_news_collection_run_against_inputs(
        run, canonical_universe=_universe(), discovery_catalog=_catalog(),
        **_run_context(
            capability=run.provider_capability, checkpoint_manifest_hash=run.checkpoint_manifest_hash,
            run_started_at_utc=None, expected_preflight_error_code="PROVIDER_CAPACITY_INSUFFICIENT",
        ),
    )

    raw = run.to_mapping()
    raw["records"][1]["error_code"] = "STOP_LOSS_NOT_ATTEMPTED"
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    mixed = NewsCollectionRunSnapshotV1.from_mapping(raw)
    with pytest.raises(ValueError, match="preflight|capacity|pattern|mode"):
        verify_news_collection_run_against_inputs(
            mixed, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(
                capability=run.provider_capability, checkpoint_manifest_hash=run.checkpoint_manifest_hash,
                run_started_at_utc=None, expected_preflight_error_code="PROVIDER_CAPACITY_INSUFFICIENT",
            ),
        )


# Mutation caught: COMPLETE receipts that trust declared counts/bindings instead of page audit order.
def test_complete_run_binds_audited_results_to_archive_and_preserves_direct_discovery_permissions(tmp_path: Path) -> None:
    session = _Session()
    run = _execute(tmp_path, _provider(session))
    catalog = _catalog()
    assert len(session.calls) == 2 + len(catalog.definitions)
    assert run.planned_query_count == run.terminal_receipt_count == len(run.records)
    assert run.request_count == sum(record.page_count for record in run.records)
    assert run.records[0].status is NewsQueryStatus.COMPLETE_WITH_NEWS
    assert run.records[1].status is NewsQueryStatus.COMPLETE_NO_NEWS
    assert len(run.records[0].result_bindings) == 1
    assert run.records[0].result_bindings[0].publisher_source_id.startswith("archive-")
    direct_ids = direct_occurrence_ids_for_symbol(run, "ACME")
    discovery_ids = discovery_occurrence_ids_for_propagation(run)
    assert direct_ids == (run.records[0].result_bindings[0].occurrence_id,)
    assert direct_occurrence_ids_for_symbol(run, "BETA") == ()
    assert set(direct_ids).isdisjoint(discovery_ids)
    with pytest.raises(ValueError, match="same symbol"):
        direct_occurrence_ids_for_symbol(run, "BETA", receipt_query_id="SYMBOL_DIRECT:ACME")
    with pytest.raises(ValueError, match="EVENT_DISCOVERY"):
        discovery_occurrence_ids_for_propagation(run, receipt_query_ids=("SYMBOL_DIRECT:ACME",))
    verify_news_collection_run_against_inputs(
        run, canonical_universe=_universe(), discovery_catalog=catalog,
        **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
    )


# Mutation caught: resume that repeats already validated pages or accepts a changed run context.
def test_checkpoint_resume_revalidates_context_and_does_not_redo_validated_pages(tmp_path: Path) -> None:
    first = _execute(tmp_path, _provider(_Session()))
    resumed_session = _Session()
    resumed = _execute(tmp_path, _provider(resumed_session), resume=True)
    assert resumed.snapshot_hash == first.snapshot_hash
    assert resumed_session.calls == []
    with pytest.raises(FileExistsError):
        _execute(tmp_path, _provider(_Session()), resume=False)
    with pytest.raises(ValueError, match="run_id"):
        _execute(tmp_path, _provider(_Session()), resume=True, run_id="22345678-1234-4234-9234-1234567890ab")


# Mutation caught: resume that discards a terminal audited page merely because its terminal receipt write crashed.
def test_checkpoint_resume_reconstructs_terminal_page_without_repeating_it(tmp_path: Path) -> None:
    _execute(tmp_path, _provider(_Session()))
    complete = read_news_collection_checkpoint(tmp_path / "stage")
    raw = complete.to_mapping()
    raw["page_audits"] = raw["page_audits"][:1]
    raw["records"] = []
    raw["run_completed_at_utc"] = None
    raw["checkpoint_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "checkpoint_hash"})
    partial = NewsCollectionCheckpointV1.from_mapping(raw)
    write_news_collection_checkpoint(partial, tmp_path / "stage")

    session = _EmptySession()
    resumed = _execute(tmp_path, _provider(session), resume=True)
    assert len(session.calls) == resumed.planned_query_count - 1
    assert resumed.records[0].status is NewsQueryStatus.COMPLETE_WITH_NEWS
    assert resumed.records[0].page_audit_hashes == (partial.page_audits[0].page_audit_hash,)


# Mutation caught: U05 passing no observer to U04, so a real page-1 interruption cannot resume at page 2.
def test_real_three_page_interruption_checkpoints_page_one_before_transport_resume(tmp_path: Path) -> None:
    capability = _capability(max_results_per_query=300)
    first_session = _PagedSession()
    interrupted = _CrashAfterFirstPageProvider(
        "u05-sentinel-secret", capability, session=first_session, clock=_Clock(),
    )
    with pytest.raises(_SyntheticCrash):
        _execute(tmp_path, interrupted)
    checkpoint = read_news_collection_checkpoint(tmp_path / "stage")
    assert [page.page_number for page in checkpoint.page_audits] == [1]
    assert checkpoint.records == ()
    assert [call["params"]["page"] for call in first_session.calls] == [1]
    assert not (tmp_path / "observations.jsonl").exists()

    resumed_session = _PagedSession()
    resumed = _execute(tmp_path, _provider(resumed_session, capability), resume=True)
    assert [call["params"]["page"] for call in resumed_session.calls[:2]] == [2, 3]
    assert len(resumed_session.calls) == resumed.planned_query_count + 1
    assert resumed.request_count == resumed.planned_query_count + 2
    assert resumed.records[0].page_count == 3


# Mutation caught: resume performs provider/archive side effects before contextual verification of stored receipts.
def test_resume_rejects_rehashed_receipt_drift_before_any_side_effect(tmp_path: Path) -> None:
    _execute(tmp_path, _provider(_Session()))
    complete = read_news_collection_checkpoint(tmp_path / "stage")
    raw = complete.to_mapping()
    raw["records"] = raw["records"][:1]
    raw["records"][0]["query_text"] = "rehashed altered query text"
    raw["page_audits"] = raw["page_audits"][:1]
    raw["run_completed_at_utc"] = None
    raw["checkpoint_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "checkpoint_hash"})
    altered = NewsCollectionCheckpointV1.from_mapping(raw)
    write_news_collection_checkpoint(altered, tmp_path / "stage")
    before = (tmp_path / "observations.jsonl").read_bytes()
    session = _EmptySession()
    with pytest.raises(ValueError, match="receipt|definition|context"):
        _execute(tmp_path, _provider(session), resume=True)
    assert session.calls == []
    assert (tmp_path / "observations.jsonl").read_bytes() == before


# Mutation caught: a rehashed checkpoint that changes a page while leaving the terminal receipt bound to old bytes.
def test_checkpoint_intrinsic_verifier_rejects_page_receipt_hash_drift(tmp_path: Path) -> None:
    _execute(tmp_path, _provider(_Session()))
    checkpoint = read_news_collection_checkpoint(tmp_path / "stage")
    raw = checkpoint.to_mapping()
    raw["page_audits"][0]["http_status"] = 201
    raw["checkpoint_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "checkpoint_hash"})
    with pytest.raises(ValueError, match="page.*receipt|receipt.*page"):
        NewsCollectionCheckpointV1.from_mapping(raw)


# Mutation caught: timeout handling that keeps querying or pretends not-started definitions were attempted.
def test_timeout_marks_current_failed_and_remaining_stop_loss_not_attempted(tmp_path: Path) -> None:
    session = _Session(timeout_first=True)
    run = _execute(tmp_path, _provider(session))
    assert len(session.calls) == 1
    assert run.records[0].error_code == "REQUEST_TIMEOUT"
    assert run.request_count == 1 and run.records[0].page_count == 1
    assert run.provider_audit_bundle is not None
    assert run.provider_audit_bundle.pages[0].normalized_response_envelope == {
        "status": "FAILED", "totalResults": None, "articles": [],
    }
    assert run.records[0].query_started_at_utc == NOW
    assert {record.error_code for record in run.records[1:]} == {"STOP_LOSS_NOT_ATTEMPTED"}
    assert all(record.query_started_at_utc is None for record in run.records[1:])


# Mutation caught: resume clears a validated runtime stop-loss prefix and attempts the next definition.
@pytest.mark.parametrize("persisted_stop_loss_count", [0, 1])
def test_runtime_failure_checkpoint_resume_emits_only_remaining_stop_loss_without_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    persisted_stop_loss_count: int,
) -> None:
    expected = _execute(tmp_path / "expected", _provider(_Session(timeout_first=True)))
    persisted_record_count = 1 + persisted_stop_loss_count
    original_write = query_receipts_module.write_news_collection_checkpoint
    crashed = False

    def crash_after_runtime_prefix(checkpoint, staging_directory):
        nonlocal crashed
        path = original_write(checkpoint, staging_directory)
        if (
            not crashed
            and checkpoint.run_completed_at_utc is None
            and len(checkpoint.records) == persisted_record_count
            and checkpoint.records[0].error_code == "REQUEST_TIMEOUT"
        ):
            crashed = True
            raise _SyntheticCrash("crash after runtime stop-loss prefix checkpoint")
        return path

    monkeypatch.setattr(query_receipts_module, "write_news_collection_checkpoint", crash_after_runtime_prefix)
    with pytest.raises(_SyntheticCrash):
        _execute(tmp_path / "crashed", _provider(_Session(timeout_first=True)))
    assert crashed
    partial = read_news_collection_checkpoint(tmp_path / "crashed" / "stage")
    assert [record.error_code for record in partial.records] == [
        record.error_code for record in expected.records[:persisted_record_count]
    ]
    journal = tmp_path / "crashed" / "observations.jsonl"
    journal_before_resume = journal.read_bytes() if journal.exists() else None

    monkeypatch.setattr(query_receipts_module, "write_news_collection_checkpoint", original_write)

    def reject_archive_side_effect(*args, **kwargs):
        raise AssertionError("resume after runtime failure must not append archive observations")

    monkeypatch.setattr(query_receipts_module, "append_provider_result_observation", reject_archive_side_effect)
    resumed_session = _Session()
    resumed = _execute(tmp_path / "crashed", _provider(resumed_session), resume=True)

    assert resumed_session.calls == []
    assert (journal.read_bytes() if journal.exists() else None) == journal_before_resume
    assert [record.error_code for record in resumed.records] == [
        "REQUEST_TIMEOUT",
        *["STOP_LOSS_NOT_ATTEMPTED"] * (resumed.planned_query_count - 1),
    ]
    assert resumed.to_mapping() == expected.to_mapping()
    assert resumed.snapshot_hash == expected.snapshot_hash


# Mutation caught: a hash-valid runtime stop-loss prefix retains a terminal page for the next query.
def test_resume_rejects_runtime_stop_loss_prefix_with_trailing_page_before_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed_root = tmp_path / "failed"
    _execute(failed_root, _provider(_Session(timeout_first=True)))
    failed_checkpoint = read_news_collection_checkpoint(failed_root / "stage")
    _execute(tmp_path / "complete", _provider(_Session()))
    complete_checkpoint = read_news_collection_checkpoint(tmp_path / "complete" / "stage")

    next_definition = failed_checkpoint.definitions[2]
    trailing_page = next(
        page for page in complete_checkpoint.page_audits
        if page.query_id == next_definition.query_id
    )
    assert trailing_page.terminal_page and trailing_page.ordered_provider_result_hashes

    raw = failed_checkpoint.to_mapping()
    raw["records"] = raw["records"][:2]
    raw["page_audits"] = [raw["page_audits"][0], trailing_page.to_mapping()]
    raw["run_completed_at_utc"] = None
    raw["checkpoint_hash"] = canonical_sha256({
        key: value for key, value in raw.items() if key != "checkpoint_hash"
    })
    crafted = NewsCollectionCheckpointV1.from_mapping(raw)
    write_news_collection_checkpoint(crafted, failed_root / "stage")

    journal = failed_root / "observations.jsonl"
    journal_before_resume = journal.read_bytes() if journal.exists() else None
    archive_calls = 0
    original_append = query_receipts_module.append_provider_result_observation

    def observe_archive_side_effect(*args, **kwargs):
        nonlocal archive_calls
        archive_calls += 1
        return original_append(*args, **kwargs)

    monkeypatch.setattr(
        query_receipts_module, "append_provider_result_observation", observe_archive_side_effect,
    )
    resumed_session = _Session()
    with pytest.raises(ValueError):
        _execute(failed_root, _provider(resumed_session), resume=True)

    assert resumed_session.calls == []
    assert archive_calls == 0
    assert (journal.read_bytes() if journal.exists() else None) == journal_before_resume


# Mutation caught: the runner calls transport after its authoritative clock reaches the deadline.
def test_deadline_before_transport_is_zero_request_current_failure_and_stop_loss(tmp_path: Path) -> None:
    session = _Session()
    run = _execute(tmp_path, _provider(session), clock=_Clock(NOW + timedelta(minutes=5)))

    assert session.calls == []
    assert run.request_count == 0
    assert run.provider_audit_bundle.pages == ()
    assert run.records[0].error_code == "DEADLINE_EXCEEDED"
    assert run.records[0].query_started_at_utc == NOW + timedelta(minutes=5)
    assert run.records[0].page_count == 0
    assert {record.error_code for record in run.records[1:]} == {"STOP_LOSS_NOT_ATTEMPTED"}
    verify_news_collection_run_against_inputs(
        run, canonical_universe=_universe(), discovery_catalog=_catalog(),
        **_run_context(
            checkpoint_manifest_hash=run.checkpoint_manifest_hash,
            run_started_at_utc=NOW + timedelta(minutes=5),
            run_completed_at_utc=NOW + timedelta(minutes=5),
        ),
    )

    raw = run.to_mapping()
    raw["run_started_at_utc"] = NOW.isoformat().replace("+00:00", "Z")
    raw["records"][0]["query_started_at_utc"] = NOW.isoformat().replace("+00:00", "Z")
    raw["records"][0]["completed_at_utc"] = NOW.isoformat().replace("+00:00", "Z")
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    early = NewsCollectionRunSnapshotV1.from_mapping(raw)
    with pytest.raises(ValueError, match="deadline|zero-transport"):
        verify_news_collection_run_against_inputs(
            early, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(
                checkpoint_manifest_hash=run.checkpoint_manifest_hash,
                run_started_at_utc=NOW, run_completed_at_utc=NOW + timedelta(minutes=5),
            ),
        )


# Mutation caught: a resumed nonterminal page bypasses the runner deadline check and transports page 2.
def test_expired_resume_prefix_fails_current_without_new_transport(tmp_path: Path) -> None:
    capability = _capability(max_results_per_query=300)
    with pytest.raises(_SyntheticCrash):
        _execute(
            tmp_path, _CrashAfterFirstPageProvider(
                "u05-sentinel-secret", capability, session=_PagedSession(), clock=_Clock(),
            ),
        )
    resumed_session = _PagedSession()
    resumed = _execute(
        tmp_path, _provider(resumed_session, capability), resume=True,
        clock=_Clock(NOW + timedelta(minutes=5)),
    )

    assert resumed_session.calls == []
    assert resumed.request_count == 1
    assert resumed.records[0].error_code == "DEADLINE_EXCEEDED"
    assert resumed.records[0].page_count == 1
    assert resumed.records[0].completed_at_utc == NOW + timedelta(minutes=5)
    assert {record.error_code for record in resumed.records[1:]} == {"STOP_LOSS_NOT_ATTEMPTED"}


# Mutation caught: malformed HTTP 500 is relabelled before U05 can bind its status evidence.
def test_malformed_http_500_survives_collection_as_http_500(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Malformed500Session()))

    assert run.records[0].error_code == "HTTP_500"
    assert run.provider_audit_bundle.pages[0].http_status == 500
    assert {record.error_code for record in run.records[1:]} == {"STOP_LOSS_NOT_ATTEMPTED"}


# Mutation caught: rehashing a timeout receipt as an unrelated HTTP error remains contextually valid.
def test_attempted_failure_error_code_is_bound_to_failure_http_marker(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session(timeout_first=True)))
    raw = run.to_mapping()
    raw["records"][0]["error_code"] = "HTTP_429"
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    altered = NewsCollectionRunSnapshotV1.from_mapping(raw)

    with pytest.raises(ValueError, match="error|failure|HTTP"):
        verify_news_collection_run_against_inputs(
            altered, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )

    mixed_raw = run.to_mapping()
    mixed_raw["records"][1]["error_code"] = "PROVIDER_CAPACITY_INSUFFICIENT"
    mixed_raw["snapshot_hash"] = canonical_sha256({key: value for key, value in mixed_raw.items() if key != "snapshot_hash"})
    mixed = NewsCollectionRunSnapshotV1.from_mapping(mixed_raw)
    with pytest.raises(ValueError, match="STOP_LOSS|pattern|runtime"):
        verify_news_collection_run_against_inputs(
            mixed, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )


# Mutation caught: FAILED receipt retaining a rehashed terminal-success page as contradictory hidden evidence.
def test_failed_context_rejects_rehashed_terminal_success_page(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session(timeout_first=True)))
    raw = run.to_mapping()
    page = raw["provider_audit_bundle"]["pages"][0]
    page["http_status"] = 200
    page["provider_total_results"] = 0
    page["normalized_response_envelope"] = {"status": "ok", "totalResults": 0, "articles": []}
    page["ordered_provider_result_hashes"] = []
    page["terminal_page"] = True
    page["response_sha256"] = canonical_sha256(page["normalized_response_envelope"])
    raw["records"][0]["page_audit_hashes"] = [canonical_sha256(page)]
    bundle = raw["provider_audit_bundle"]
    bundle["bundle_hash"] = canonical_sha256({key: value for key, value in bundle.items() if key != "bundle_hash"})
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    altered = NewsCollectionRunSnapshotV1.from_mapping(raw)
    with pytest.raises(ValueError, match="FAILED|failure|terminal"):
        verify_news_collection_run_against_inputs(
            altered, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )


# Mutation caught: storing STALE as an independently asserted provider result.
def test_receipt_state_matrix_and_stale_derivation_are_strict() -> None:
    binding = ProviderResultBindingV1("a" * 64, "provider-1", "b" * 64, "archive-source", "Source", "source")
    with pytest.raises(ValueError, match="STALE"):
        NewsQueryReceiptV2(
            "Q", "EVENT_DISCOVERY", None, ("R",), "ceasefire", NewsQueryStatus.STALE,
            NOW, NOW, WINDOW, NOW, WINDOW, NOW, "NEWSAPI_EVERYTHING_EN_QUERY_V1", 1, 1, 1,
            (binding,), canonical_sha256([binding.to_mapping()]), ("c" * 64,), "d" * 64, True, None,
        )
    failed = NewsQueryReceiptV2(
        "Q", "EVENT_DISCOVERY", None, ("R",), "ceasefire", NewsQueryStatus.FAILED,
        None, None, WINDOW, NOW, None, None, None, None, 0, 0, (), canonical_sha256([]), (),
        "d" * 64, False, "STOP_LOSS_NOT_ATTEMPTED",
    )
    assert query_status_at_information_cutoff(failed, NOW + timedelta(hours=1)) is NewsQueryStatus.FAILED
    with pytest.raises(ValueError, match="provider_total_results"):
        replace(failed, provider_total_results=0)
    with pytest.raises((TypeError, ValueError), match="error_code"):
        replace(failed, error_code=1)
    with pytest.raises(ValueError, match="error_code|FAILED"):
        replace(failed, error_code="PROVIDER_QUERY_FAILED")
    with pytest.raises(ValueError, match="information cutoff|completion"):
        query_status_at_information_cutoff(
            NewsQueryReceiptV2(
                "Q", "EVENT_DISCOVERY", None, ("R",), "ceasefire", NewsQueryStatus.COMPLETE_NO_NEWS,
                NOW, NOW, WINDOW, NOW, WINDOW, NOW, "NEWSAPI_EVERYTHING_EN_QUERY_V1", 0, 0, 1,
                (), canonical_sha256([]), ("c" * 64,), "d" * 64, True, None,
            ),
            NOW - timedelta(seconds=1),
        )


# Mutation caught: final snapshot that copies an archive hash without proving exact occurrences/times.
def test_final_snapshot_contextually_proves_archive_bindings_and_authoritative_times(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session()))
    archive = build_archive_decision_snapshot(
        _observations(tmp_path / "observations.jsonl"), article_window_started_at_utc=WINDOW,
        news_content_cutoff_utc=NOW, collection_frozen_at_utc=run.run_completed_at_utc,
        artifact_created_at_utc=NOW + timedelta(seconds=1),
    )
    snapshot = build_news_query_snapshot(
        run, archive_snapshot=archive, artifact_created_at_utc=NOW + timedelta(seconds=2),
        publisher_aliases=ALIASES,
    )
    assert isinstance(snapshot, NewsQuerySnapshotV2)
    assert snapshot.collection_run is run
    assert snapshot.archive_decision_snapshot_hash == archive.snapshot_hash
    verify_news_query_snapshot_against_inputs(
        snapshot, archive_snapshot=archive, canonical_universe=_universe(), discovery_catalog=_catalog(),
        expected_collection_frozen_at_utc=NOW, expected_artifact_created_at_utc=NOW + timedelta(seconds=2),
        **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
    )
    assert query_status_at_information_cutoff(run.records[0], NOW + timedelta(seconds=901)) is NewsQueryStatus.STALE
    with pytest.raises(ValueError, match="archive"):
        build_news_query_snapshot(
            run, archive_snapshot=replace(archive, snapshot_hash="f" * 64),
            artifact_created_at_utc=NOW + timedelta(seconds=2), publisher_aliases=ALIASES,
        )
    with pytest.raises((TypeError, ValueError), match="coverage_scope"):
        replace(run.records[0], coverage_scope=1)
    path = tmp_path / "news-query.json"
    write_news_query_snapshot(snapshot, path)
    assert read_news_query_snapshot(path).snapshot_hash == snapshot.snapshot_hash
    with pytest.raises(FileExistsError):
        write_news_query_snapshot(snapshot, path)
    changed_aliases = {"Fixture Wire": "Different Canonical Publisher"}
    with pytest.raises(ValueError, match="alias|catalog|publisher"):
        verify_news_query_snapshot_against_inputs(
            snapshot, archive_snapshot=archive, canonical_universe=_universe(), discovery_catalog=_catalog(),
            expected_collection_frozen_at_utc=NOW,
            expected_artifact_created_at_utc=NOW + timedelta(seconds=2),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash, aliases=changed_aliases),
        )


# Mutation caught: a fully rehashed SYNTHETIC_TEST run/snapshot relabelled as REAL_PROVIDER.
def test_context_rejects_rehashed_synthetic_to_real_provenance_drift(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session()))
    raw = run.to_mapping()
    capability = raw["provider_capability"]
    capability["origin"] = "REAL_PROVIDER"
    capability["snapshot_hash"] = canonical_sha256({key: value for key, value in capability.items() if key != "snapshot_hash"})
    bundle = raw["provider_audit_bundle"]
    bundle["origin"] = "REAL_PROVIDER"
    bundle["capability_snapshot_hash"] = capability["snapshot_hash"]
    bundle["bundle_hash"] = canonical_sha256({key: value for key, value in bundle.items() if key != "bundle_hash"})
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    relabelled_run = NewsCollectionRunSnapshotV1.from_mapping(raw)

    with pytest.raises(ValueError, match="origin|capability|provider"):
        verify_news_collection_run_against_inputs(
            relabelled_run, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )

    archive = build_archive_decision_snapshot(
        _observations(tmp_path / "observations.jsonl"), article_window_started_at_utc=WINDOW,
        news_content_cutoff_utc=NOW, collection_frozen_at_utc=run.run_completed_at_utc,
        artifact_created_at_utc=NOW + timedelta(seconds=1),
    )
    snapshot_raw = {
        "schema_version": "news-query-snapshot-v2",
        "collection_frozen_at_utc": NOW.isoformat().replace("+00:00", "Z"),
        "artifact_created_at_utc": (NOW + timedelta(seconds=2)).isoformat().replace("+00:00", "Z"),
        "archive_decision_snapshot_hash": archive.snapshot_hash,
        "collection_run": relabelled_run.to_mapping(),
        "collection_run_snapshot_hash": relabelled_run.snapshot_hash,
    }
    snapshot_raw["snapshot_hash"] = canonical_sha256(snapshot_raw)
    relabelled_snapshot = NewsQuerySnapshotV2.from_mapping(snapshot_raw)
    with pytest.raises(ValueError, match="origin|capability|provider"):
        verify_news_query_snapshot_against_inputs(
            relabelled_snapshot, archive_snapshot=archive, canonical_universe=_universe(),
            discovery_catalog=_catalog(), expected_collection_frozen_at_utc=NOW,
            expected_artifact_created_at_utc=NOW + timedelta(seconds=2),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )


# Mutation caught: a rehashed run substitutes an embedded checkpoint hash for the external manifest.
def test_context_rejects_rehashed_checkpoint_manifest_drift(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session()))
    raw = run.to_mapping()
    raw["checkpoint_manifest_hash"] = "e" * 64
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    altered = NewsCollectionRunSnapshotV1.from_mapping(raw)

    with pytest.raises(ValueError, match="checkpoint|manifest"):
        verify_news_collection_run_against_inputs(
            altered, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(checkpoint_manifest_hash=run.checkpoint_manifest_hash),
        )


# Mutation caught: a terminal-page resume repeats an already appended first binding after a crash.
def test_partial_archive_binding_crash_resume_is_idempotent_and_does_not_redo_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_append = research_archive_module.append_provider_result_observation
    calls = 0

    def crash_before_second_append(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise _SyntheticCrash("crash between archive binding appends")
        return original_append(*args, **kwargs)

    monkeypatch.setattr(query_receipts_module, "append_provider_result_observation", crash_before_second_append)
    first_session = _TwoArticleSession()
    with pytest.raises(_SyntheticCrash):
        _execute(tmp_path, _provider(first_session))
    checkpoint = read_news_collection_checkpoint(tmp_path / "stage")
    assert checkpoint.records == ()
    assert len(checkpoint.page_audits) == 1 and checkpoint.page_audits[0].terminal_page
    assert len((tmp_path / "observations.jsonl").read_text(encoding="utf-8").splitlines()) == 1

    monkeypatch.setattr(query_receipts_module, "append_provider_result_observation", original_append)
    resumed_session = _EmptySession()
    resumed = _execute(tmp_path, _provider(resumed_session), resume=True)
    rows = (tmp_path / "observations.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(rows) == 2
    assert len({json.loads(row)["occurrence_id"] for row in rows}) == 2
    assert len(resumed_session.calls) == resumed.planned_query_count - 1


# Mutation caught: zero-call terminal runs complete before their authoritative content cutoff.
def test_zero_call_runs_reject_completion_before_content_cutoff(tmp_path: Path) -> None:
    early_clock = _Clock(NOW - timedelta(seconds=1))
    with pytest.raises(ValueError, match="time|cutoff|chronology"):
        _execute(
            tmp_path / "preflight", _provider(_Session(), _capability(max_requests_per_run=1)),
            clock=early_clock,
        )

    class YahooProvider:
        capability = _capability(provider="yahoo-unbounded")

    with pytest.raises(ValueError, match="time|cutoff|chronology"):
        _execute(tmp_path / "yahoo", YahooProvider(), clock=early_clock)


# Mutation caught: treating the same legitimate provider result returned by two different queries as global audit corruption.
def test_same_provider_result_may_bind_separately_to_direct_and_discovery_occurrences(tmp_path: Path) -> None:
    run = _execute(tmp_path, _provider(_Session(same_cross_query_result=True)))
    archive = build_archive_decision_snapshot(
        _observations(tmp_path / "observations.jsonl"), article_window_started_at_utc=WINDOW,
        news_content_cutoff_utc=NOW, collection_frozen_at_utc=run.run_completed_at_utc,
        artifact_created_at_utc=NOW + timedelta(seconds=1),
    )
    snapshot = build_news_query_snapshot(
        run, archive_snapshot=archive, artifact_created_at_utc=NOW + timedelta(seconds=2),
        publisher_aliases=ALIASES,
    )
    assert snapshot.snapshot_hash
    assert set(direct_occurrence_ids_for_symbol(run, "ACME")).isdisjoint(discovery_occurrence_ids_for_propagation(run))


# Mutation caught: treating the existing unbounded Yahoo adapter as a provider-complete source.
def test_yahoo_capability_always_yields_unbounded_failed_receipts_without_query_calls(tmp_path: Path) -> None:
    class YahooProvider:
        capability = _capability(provider="yahoo-unbounded")
        calls = 0

        def preflight(self, *args, **kwargs):
            raise AssertionError("Yahoo preflight must not be used")

        def query(self, *args, **kwargs):
            self.calls += 1
            raise AssertionError("Yahoo query must not be used")

    provider = YahooProvider()
    run = _execute(tmp_path, provider)
    assert provider.calls == 0
    assert {record.error_code for record in run.records} == {"UNBOUNDED_PROVIDER"}
    assert all(record.status is NewsQueryStatus.FAILED for record in run.records)
    verify_news_collection_run_against_inputs(
        run, canonical_universe=_universe(), discovery_catalog=_catalog(),
        **_run_context(
            capability=provider.capability, checkpoint_manifest_hash=run.checkpoint_manifest_hash,
            run_started_at_utc=None, expected_preflight_error_code="UNBOUNDED_PROVIDER",
        ),
    )

    raw = run.to_mapping()
    raw["records"][-1]["error_code"] = "PROVIDER_CAPACITY_INSUFFICIENT"
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    mixed = NewsCollectionRunSnapshotV1.from_mapping(raw)
    with pytest.raises(ValueError, match="Yahoo|UNBOUNDED|preflight|pattern"):
        verify_news_collection_run_against_inputs(
            mixed, canonical_universe=_universe(), discovery_catalog=_catalog(),
            **_run_context(
                capability=provider.capability, checkpoint_manifest_hash=run.checkpoint_manifest_hash,
                run_started_at_utc=None, expected_preflight_error_code="UNBOUNDED_PROVIDER",
            ),
        )


def test_u05_concrete_schema_field_sets_are_exact() -> None:
    assert [field.name for field in fields(ProviderResultBindingV1)] == [
        "provider_result_hash", "provider_result_id", "occurrence_id", "publisher_source_id",
        "publisher_display_name", "publisher_normalized_name",
    ]
    assert [field.name for field in fields(NewsCollectionRunSnapshotV1)] == [
        "schema_version", "run_id", "provider", "provider_capability", "canonical_universe_snapshot_hash",
        "query_catalog_hash", "canonical_symbol_list_hash", "event_discovery_query_catalog_hash",
        "planned_query_count", "terminal_receipt_count", "attempted_query_count",
        "completed_provider_query_count", "request_count", "article_window_started_at_utc",
        "news_content_cutoff_utc", "run_started_at_utc", "run_completed_at_utc", "deadline_utc",
        "checkpoint_manifest_hash", "records", "provider_audit_bundle", "snapshot_hash",
    ]
    assert [field.name for field in fields(NewsCollectionCheckpointV1)] == [
        "schema_version", "run_id", "provider", "capability_snapshot_hash",
        "canonical_universe_snapshot_hash", "query_catalog_hash", "canonical_symbol_list_hash",
        "event_discovery_query_catalog_hash", "publisher_aliases_hash",
        "article_window_started_at_utc", "news_content_cutoff_utc", "deadline_utc",
        "run_started_at_utc", "run_completed_at_utc", "definitions", "page_audits", "records",
        "checkpoint_hash",
    ]
    assert [field.name for field in fields(NewsQuerySnapshotV2)] == [
        "schema_version", "collection_frozen_at_utc", "artifact_created_at_utc",
        "archive_decision_snapshot_hash", "collection_run", "collection_run_snapshot_hash", "snapshot_hash",
    ]
