from __future__ import annotations

from dataclasses import FrozenInstanceError, replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from pulsestock.news.annotation_prepare import (
    AnnotationInvalidError,
    ArticleEntityBinding,
    EventActor,
    EventAttributeAssertionV1,
    EventClusterRecordV1,
    EventObject,
    NewsEventAnnotation,
    NewsEventAnnotationSnapshotV2,
    ReviewApproval,
    ReviewedEvidenceSpanV1,
    SurpriseEvidenceV1,
    prepare_news_event_annotation_snapshot,
    read_news_event_annotation_snapshot,
    verify_news_event_annotation_snapshot_against_inputs,
    write_news_event_annotation_snapshot,
)
from pulsestock.news.bounded_provider import (
    NewsApiEverythingProviderV1,
    ProviderCapabilitySnapshotV1,
)
from pulsestock.news.event_rule_catalog import (
    SYNTHETIC_QUERY_SCHEMA_VERSION,
    EventActorEffect,
    EventDiscoveryQueryCatalogV1,
    EventRule,
    EventRuleCatalog,
    _parse_query,
    build_discovery_queries,
)
from pulsestock.news.event_types import (
    ActorRole,
    EntityRelevance,
    EventDirection,
    EventMateriality,
    SurpriseStatus,
)
from pulsestock.news.query_receipts import (
    build_news_query_snapshot,
    execute_news_collection,
)
from pulsestock.news.source_rating_archive_catalog import build_archive_decision_snapshot
from pulsestock.news.universe_snapshot import CanonicalUniverseRowV1, CanonicalUniverseSnapshotV1
from pulsestock.news.workflow_primitives import canonical_sha256, format_utc_z
from pulsestock.research_archive import ArchiveOccurrenceObservationV1


UTC = timezone.utc
NOW = datetime(2026, 8, 25, 12, 0, tzinfo=UTC)
WINDOW = NOW - timedelta(hours=72)
REVIEWED = NOW + timedelta(minutes=2)
INFORMATION_CUTOFF = NOW + timedelta(minutes=4)
CREATED = NOW + timedelta(minutes=5)
ALIASES = {"Fixture Wire": "Fixture News Service"}
RUBRIC = {
    "version": "synthetic-u06-rubric-v1",
    "criteria": ["entity", "event", "evidence", "time"],
}


def _universe() -> CanonicalUniverseSnapshotV1:
    rows = (
        CanonicalUniverseRowV1(1, "ACME-A", "Acme Holdings", "CIK:0000000001", "0000000001", "verified", "Industrial", True),
        CanonicalUniverseRowV1(2, "ACME-B", "Acme Holdings", "CIK:0000000001", "0000000001", "verified", "Industrial", True),
        CanonicalUniverseRowV1(3, "BETA", "Beta Corp", "CIK:0000000002", "0000000002", "verified", "Technology", True),
    )
    payload = {
        "schema_version": "canonical-universe-snapshot-v1",
        "canonical_release": "synthetic-u06-release",
        "universe_captured_at_utc": NOW - timedelta(minutes=1),
        "artifact_created_at_utc": NOW - timedelta(seconds=30),
        "canonical_manifest_raw_sha256": "a" * 64,
        "canonical_stock_pool_raw_sha256": "b" * 64,
        "ivv_universe_raw_sha256": "c" * 64,
        "ivv_normalized_rows_hash": canonical_sha256([]),
        "rows": rows,
        "symbol_list_hash": canonical_sha256(["ACME-A", "ACME-B", "BETA"]),
        "issuer_projection_hash": canonical_sha256([
            {"issuer_id": "CIK:0000000001", "symbols": ["ACME-A", "ACME-B"]},
            {"issuer_id": "CIK:0000000002", "symbols": ["BETA"]},
        ]),
    }
    return CanonicalUniverseSnapshotV1(**payload, snapshot_hash=canonical_sha256(payload))


def _discovery_catalog() -> EventDiscoveryQueryCatalogV1:
    payload = build_discovery_queries(
        Path(__file__).resolve().parents[1],
        input_origin="SYNTHETIC_TEST",
    )
    return _parse_query(
        payload,
        expected_schema_version=SYNTHETIC_QUERY_SCHEMA_VERSION,
    )


def _event_catalog() -> EventRuleCatalog:
    rule = EventRule(
        rule_id="G001",
        event_class="corporate",
        event_family="earnings",
        event_subtype="earnings_beat",
        trigger_example="synthetic earnings",
        research_direction_prior="positive",
        direction_prior=EventDirection.POSITIVE,
        economic_mechanism="synthetic fixture",
        event_modifiers=("actual_value",),
        stock_exposure_predicates=(),
        actor_selectors=("ISSUER",),
        object_selectors=("earnings_release",),
        research_propagation_scope="direct_only",
        direct_scope="ISSUER",
        relationship_scope="NONE",
        default_horizon="72h",
        evidence_ids=("SYNTHETIC",),
        evidence_grade="A",
        implementation_status="implemented",
        source_dataset="synthetic",
    )
    discovery_rule = EventRule(
        rule_id="R019",
        event_class="macro",
        event_family="geopolitical",
        event_subtype="synthetic_policy",
        trigger_example="synthetic macro policy",
        research_direction_prior="mixed",
        direction_prior=EventDirection.MIXED,
        economic_mechanism="synthetic discovery fixture",
        event_modifiers=("policy_scope",),
        stock_exposure_predicates=(),
        actor_selectors=("REGULATOR", "STATE_ACTOR"),
        object_selectors=("policy_notice",),
        research_propagation_scope="tag_only",
        direct_scope="NONE",
        relationship_scope="NONE",
        default_horizon="72h",
        evidence_ids=("SYNTHETIC",),
        evidence_grade="A",
        implementation_status="implemented",
        source_dataset="synthetic",
    )
    actor_effects = {
        "AE-G001-ISSUER": EventActorEffect(
            actor_effect_id="AE-G001-ISSUER",
            rule_id="G001",
            selector="ISSUER",
            actor_role=ActorRole.ISSUER,
            direction_prior=EventDirection.POSITIVE,
            direction_basis="synthetic",
            activation_policy="REQUIRED",
            event_required_modifiers=("actual_value",),
            stock_exposure_predicates=(),
            selector_group_id="G001-ACTORS",
            selector_cardinality="ONE_OR_MORE",
            relationship_requirement="NONE",
            evidence_ids=("SYNTHETIC",),
            evidence_grade="A",
            automation_policy="AUTO_ELIGIBILITY",
            implementation_status="implemented",
        ),
        "AE-R019-REGULATOR": EventActorEffect(
            actor_effect_id="AE-R019-REGULATOR",
            rule_id="R019",
            selector="REGULATOR",
            actor_role=ActorRole.REGULATOR,
            direction_prior=EventDirection.MIXED,
            direction_basis="synthetic",
            activation_policy="REQUIRED",
            event_required_modifiers=("policy_scope",),
            stock_exposure_predicates=(),
            selector_group_id="R019-ACTORS",
            selector_cardinality="ONE_OR_MORE",
            relationship_requirement="NONE",
            evidence_ids=("SYNTHETIC",),
            evidence_grade="A",
            automation_policy="REVIEW_ONLY",
            implementation_status="implemented",
        ),
        "AE-R019-STATE": EventActorEffect(
            actor_effect_id="AE-R019-STATE",
            rule_id="R019",
            selector="STATE_ACTOR",
            actor_role=ActorRole.STATE_ACTOR,
            direction_prior=EventDirection.MIXED,
            direction_basis="synthetic",
            activation_policy="REQUIRED",
            event_required_modifiers=("policy_scope",),
            stock_exposure_predicates=(),
            selector_group_id="R019-ACTORS",
            selector_cardinality="ONE_OR_MORE",
            relationship_requirement="NONE",
            evidence_ids=("SYNTHETIC",),
            evidence_grade="A",
            automation_policy="REVIEW_ONLY",
            implementation_status="implemented",
        ),
    }
    discovery = _discovery_catalog()
    return EventRuleCatalog(
        version="synthetic-u06-catalog-v1",
        rules={"G001": rule, "R019": discovery_rule},
        effects={},
        actor_effects=actor_effects,
        sources={},
        discovery_queries=discovery,
        context_actor_selectors=frozenset(),
        known_sectors=frozenset({"Industrial", "Technology"}),
        known_industries=frozenset(),
        known_themes=frozenset(),
        known_value_chain_stages=frozenset(),
        event_rule_catalog_hash="1" * 64,
        event_tag_effect_catalog_hash="2" * 64,
        event_actor_effect_catalog_hash="3" * 64,
        event_source_catalog_hash="4" * 64,
        modifier_scope_sha256="5" * 64,
        actor_effect_review_sha256="6" * 64,
        discovery_queries_sha256=discovery.catalog_hash,
        event_discovery_query_catalog_hash=discovery.catalog_hash,
        event_tag_manifest_sha256="7" * 64,
    )


def _capability() -> ProviderCapabilitySnapshotV1:
    evidence = {"fixture": "SYNTHETIC_TEST", "unit": "U06"}
    payload = {
        "schema_version": "provider-capability-snapshot-v1",
        "provider": "newsapi-everything-v1",
        "origin": "SYNTHETIC_TEST",
        "adapter_version": "newsapi-everything-en-query-v1",
        "provider_tier": "synthetic",
        "capability_source_url": "https://fixture.invalid/u06-capability",
        "normalized_capability_evidence": evidence,
        "capability_evidence_sha256": canonical_sha256(evidence),
        "observed_at_utc": NOW,
        "request_timeout_seconds": 1.0,
        "max_run_duration_seconds": 30.0,
        "max_requests_per_run": 100,
        "max_requests_per_day": 100,
        "max_requests_per_month": 1000,
        "max_results_per_query": 100,
        "max_page_size": 100,
        "max_concurrency": 1,
        "minimum_inter_request_seconds": 0.0,
        "p95_request_latency_seconds": 0.1,
        "content_delay_seconds": 0,
        "supports_from_to_window": True,
        "supports_total_results": True,
    }
    return ProviderCapabilitySnapshotV1(**payload, snapshot_hash=canonical_sha256(payload))


class _Response:
    status_code = 200

    def __init__(self, body: object) -> None:
        self._body = body

    def json(self) -> object:
        return self._body


class _Session:
    def get(self, url: str, *, params: dict[str, object], headers: dict[str, str], timeout: float) -> _Response:
        query = str(params["q"])
        articles: list[dict[str, object]] = []
        if query == '"ACME-A" AND "Acme Holdings"':
            articles = [{
                "id": "direct-acme-a",
                "source": {"id": "fixture", "name": "Fixture Wire"},
                "author": "Synthetic",
                "title": "ACME reports synthetic earnings",
                "description": "Synthetic earnings actual 120 versus consensus 100 USD in US",
                "content": "Licensed-safe synthetic NewsAPI content snippet for ACME; content retained.",
                "url": "https://fixture.invalid/direct-acme-a",
                "urlToImage": None,
                "publishedAt": format_utc_z(NOW - timedelta(hours=1)),
            }]
        elif query == _discovery_catalog().definitions[0].query_text:
            articles = [{
                "id": "discovery-event",
                "source": {"id": "fixture", "name": "Fixture Wire"},
                "author": "Synthetic",
                "title": "Synthetic macro event discovered",
                "description": "Synthetic macro event has policy scope GLOBAL and no direct issuer relevance",
                "content": "Synthetic discovery content snippet.",
                "url": "https://fixture.invalid/discovery-event",
                "urlToImage": None,
                "publishedAt": format_utc_z(NOW - timedelta(minutes=30)),
            }]
        return _Response({"status": "ok", "totalResults": len(articles), "articles": articles})


class _Clock:
    def __call__(self) -> datetime:
        return NOW


def _context(tmp_path: Path):
    universe = _universe()
    discovery = _discovery_catalog()
    provider = NewsApiEverythingProviderV1(
        "synthetic-secret-not-a-real-key",
        _capability(),
        session=_Session(),
        clock=_Clock(),
    )
    journal = tmp_path / "synthetic-observations.jsonl"
    run = execute_news_collection(
        provider,
        canonical_universe=universe,
        discovery_catalog=discovery,
        run_id="12345678-1234-4234-9234-1234567890ab",
        staging_directory=tmp_path / "synthetic-stage",
        observation_journal_path=journal,
        publisher_aliases=ALIASES,
        article_window_started_at_utc=WINDOW,
        news_content_cutoff_utc=NOW,
        deadline_utc=NOW + timedelta(minutes=1),
        clock=_Clock(),
    )
    observations = tuple(
        ArchiveOccurrenceObservationV1.from_mapping(json.loads(line))
        for line in journal.read_text(encoding="utf-8").splitlines()
    )
    archive = build_archive_decision_snapshot(
        observations,
        article_window_started_at_utc=WINDOW,
        news_content_cutoff_utc=NOW,
        collection_frozen_at_utc=NOW,
        artifact_created_at_utc=NOW + timedelta(seconds=1),
    )
    query = build_news_query_snapshot(
        run,
        archive_snapshot=archive,
        artifact_created_at_utc=NOW + timedelta(seconds=2),
        publisher_aliases=ALIASES,
    )
    occurrences = {
        occurrence.primary_symbol or "DISCOVERY": (article.article_key, occurrence.occurrence_id)
        for article in archive.articles
        for occurrence in article.occurrences
    }
    return universe, _event_catalog(), archive, query, occurrences


def _approval(
    *,
    evidence_hash: str,
    status: str = "ACCEPTED",
    reviewer: str = "human:synthetic-fixture",
    reviewed_at_utc: datetime = REVIEWED,
) -> dict[str, object]:
    return {
        "reviewer_id": reviewer,
        "reviewed_at_utc": format_utc_z(reviewed_at_utc),
        "status": status,
        "rubric_hash": canonical_sha256(RUBRIC),
        "evidence_hash": evidence_hash,
    }


def _actor_key(actor: dict[str, object]) -> tuple[str, ...]:
    return (
        str(actor["actor_entity_id"]),
        str(actor["symbol"] or ""),
        str(actor["actor_role"]),
        str(actor["actor_selector"]),
        str(actor["observed_direction"]),
        str(actor["relationship_evidence_id"] or ""),
    )


def _object_key(value: dict[str, object]) -> tuple[str, str]:
    return (str(value["selector"]), str(value["value"]))


def _attribute_key(value: dict[str, object]) -> tuple[str, ...]:
    return (
        str(value["dimension"]),
        str(value["operator"]),
        json.dumps(value["value"], sort_keys=True),
        json.dumps(value["upper_value"], sort_keys=True),
        str(value["unit"] or ""),
        str(value["object_id"] or ""),
        str(value["geography"] or ""),
        str(value["known_at_utc"]),
        str(value["evidence_span_sha256"]),
    )


def _canonical_annotation(raw: dict[str, object]) -> dict[str, object]:
    value = json.loads(json.dumps(raw))
    value["evidence_occurrence_ids"] = sorted(value["evidence_occurrence_ids"])
    value["actors"] = sorted(value["actors"], key=_actor_key)
    value["objects"] = sorted(value["objects"], key=_object_key)
    value["event_attributes"] = sorted(value["event_attributes"], key=_attribute_key)
    return value


def _canonical_packet_evidence(raw: dict[str, object]) -> dict[str, object]:
    value = {key: json.loads(json.dumps(item)) for key, item in raw.items() if key != "review_approval"}
    value["licensed_excerpts"] = sorted(
        value["licensed_excerpts"], key=lambda item: (item["article_key"], item["occurrence_id"])
    )
    value["reviewed_evidence_spans"] = sorted(
        value["reviewed_evidence_spans"],
        key=lambda item: (
            item["article_key"], item["occurrence_id"], item["field"],
            item["start_offset"], item["end_offset"], item["span_sha256"],
        ),
    )
    for cluster in value["event_clusters"]:
        cluster["member_occurrence_ids"] = sorted(cluster["member_occurrence_ids"])
    value["event_clusters"] = sorted(value["event_clusters"], key=lambda item: item["event_cluster_id"])
    value["entity_bindings"] = sorted(
        value["entity_bindings"], key=lambda item: (item["article_key"], item["occurrence_id"], item["symbol"])
    )
    value["annotations"] = sorted(
        (_canonical_annotation(item) for item in value["annotations"]),
        key=lambda item: item["event_instance_id"],
    )
    return value


def _rehash_packet(raw: dict[str, object]) -> None:
    raw["review_approval"]["rubric_hash"] = canonical_sha256(raw["review_rubric"])
    raw["review_approval"]["evidence_hash"] = canonical_sha256(_canonical_packet_evidence(raw))


def _canonicalize_packet_in_place(raw: dict[str, object]) -> None:
    canonical = _canonical_packet_evidence(raw)
    approval = raw["review_approval"]
    raw.clear()
    raw.update(canonical)
    raw["review_approval"] = approval
    _rehash_packet(raw)


def _provider_hash_for_occurrence(context, occurrence_id: str) -> str:
    query = context[3]
    return next(
        binding.provider_result_hash
        for receipt in query.collection_run.records
        for binding in receipt.result_bindings
        if binding.occurrence_id == occurrence_id
    )


def _event_instance_id(
    cluster_id: str,
    actors: list[dict[str, object]],
    objects: list[dict[str, object]],
    *,
    rule_id: str = "G001",
    occurred_at_utc: datetime = NOW - timedelta(hours=1),
    effective_at_utc: datetime | None = NOW - timedelta(minutes=50),
) -> str:
    return canonical_sha256({
        "event_cluster_id": cluster_id,
        "rule_id": rule_id,
        "event_occurred_at_utc": format_utc_z(occurred_at_utc),
        "effective_at_utc": None if effective_at_utc is None else format_utc_z(effective_at_utc),
        "actors": sorted(actors, key=_actor_key),
        "objects": sorted(objects, key=_object_key),
    })


def _packet(tmp_path: Path, context, *, issuer_projection: bool = False) -> Path:
    universe, catalog, archive, query, occurrences = context
    article_key, occurrence_id = occurrences["ACME-A"]
    provider_result_hash = _provider_hash_for_occurrence(context, occurrence_id)
    description = "Synthetic earnings actual 120 versus consensus 100 USD in US"
    attribute_text = "actual 120 versus consensus 100 USD in US"
    attribute_start = description.index(attribute_text)
    attribute_span = {
        "article_key": article_key,
        "occurrence_id": occurrence_id,
        "field": "description",
        "normalized_text": attribute_text,
        "start_offset": attribute_start,
        "end_offset": attribute_start + len(attribute_text),
        "span_sha256": canonical_sha256(attribute_text),
    }
    surprise_text = "earnings actual 120 versus consensus 100 USD"
    surprise_start = description.index(surprise_text)
    surprise_span = {
        "article_key": article_key,
        "occurrence_id": occurrence_id,
        "field": "description",
        "normalized_text": surprise_text,
        "start_offset": surprise_start,
        "end_offset": surprise_start + len(surprise_text),
        "span_sha256": canonical_sha256(surprise_text),
    }
    cluster_core = {
        "event_cluster_id": "cluster:synthetic-earnings",
        "member_occurrence_ids": [occurrence_id],
        "merge_split_basis": "One synthetic occurrence; explicit split ledger row",
    }
    cluster = {**cluster_core, "approval": _approval(evidence_hash=canonical_sha256(cluster_core))}
    actors = [{
        "actor_entity_id": "CIK:0000000001",
        "symbol": None if issuer_projection else "ACME-A",
        "actor_selector": "ISSUER",
        "actor_role": "ISSUER",
        "observed_direction": "POSITIVE",
        "relationship_evidence_id": None,
    }]
    output_actors = actors
    if issuer_projection:
        output_actors = [{**actors[0], "symbol": symbol} for symbol in ("ACME-A", "ACME-B")]
    objects = [{"selector": "earnings_release", "value": "synthetic-q2", "review_context_only": True}]
    annotation = {
        "event_instance_id": _event_instance_id(cluster_core["event_cluster_id"], output_actors, objects),
        "event_cluster_id": cluster_core["event_cluster_id"],
        "article_key": article_key,
        "evidence_occurrence_ids": [occurrence_id],
        "rule_id": "G001",
        "event_observed_direction": "POSITIVE",
        "event_occurred_at_utc": format_utc_z(NOW - timedelta(hours=1)),
        "known_at_utc": format_utc_z(NOW - timedelta(minutes=40)),
        "effective_at_utc": format_utc_z(NOW - timedelta(minutes=50)),
        "actors": actors,
        "objects": objects,
        "materiality": "MATERIAL",
        "surprise_status": "CONFIRMED",
        "surprise_evidence": {
            "component": "earnings",
            "actual_value": 120.0,
            "consensus_value": 100.0,
            "unit": "USD",
            "consensus_observed_at_utc": format_utc_z(NOW - timedelta(hours=2)),
            "consensus_published_at_utc": format_utc_z(NOW - timedelta(hours=3)),
            "source_artifact_sha256": provider_result_hash,
            "evidence_span_sha256": surprise_span["span_sha256"],
        },
        "confirmed": True,
        "novel": True,
        "event_attributes": [{
            "dimension": "actual_value",
            "operator": "GE",
            "value": 120.0,
            "upper_value": None,
            "unit": "USD",
            "object_id": "synthetic-q2",
            "geography": "US",
            "known_at_utc": format_utc_z(NOW - timedelta(minutes=40)),
            "evidence_span_sha256": attribute_span["span_sha256"],
        }],
    }
    packet = {
        "schema_version": "news-event-review-packet-v2",
        "annotation_mode": "human_review",
        "content_scope": "NEWSAPI_FIELDS_ONLY",
        "review_schema_version": "synthetic-u06-review-schema-v1",
        "review_rubric": RUBRIC,
        "review_completed_at_utc": format_utc_z(REVIEWED),
        "artifact_created_at_utc": format_utc_z(CREATED),
        "licensed_excerpts": [],
        "reviewed_evidence_spans": [attribute_span, surprise_span],
        "event_clusters": [cluster],
        "entity_bindings": [
            {
                "article_key": article_key,
                "occurrence_id": occurrence_id,
                "symbol": "ACME-A",
                "issuer_id": "CIK:0000000001",
                "cik": "0000000001",
                "relevance": "DIRECT",
                "entity_role": "ISSUER",
                "basis": "Synthetic reviewed evidence",
            },
            {
                "article_key": article_key,
                "occurrence_id": occurrence_id,
                "symbol": "BETA",
                "issuer_id": "CIK:0000000002",
                "cik": "0000000002",
                "relevance": "UNRELATED",
                "entity_role": "MENTIONED_OTHER",
                "basis": "Reviewed as unrelated despite receipt metadata",
            },
        ],
        "annotations": [annotation],
    }
    packet["review_approval"] = _approval(
        evidence_hash=canonical_sha256(_canonical_packet_evidence(packet))
    )
    path = tmp_path / "synthetic-review-packet.json"
    path.write_text(json.dumps(packet, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    return path


def _load_packet(path: Path) -> dict[str, object]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_packet(path: Path, raw: dict[str, object]) -> None:
    path.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")), encoding="utf-8")


def _add_discovery_span(raw: dict[str, object], context) -> tuple[str, str, str]:
    article_key, occurrence_id = context[-1]["DISCOVERY"]
    description = "Synthetic macro event has policy scope GLOBAL and no direct issuer relevance"
    evidence_text = "Synthetic macro event has policy scope GLOBAL"
    start = description.index(evidence_text)
    span_hash = canonical_sha256(evidence_text)
    raw["reviewed_evidence_spans"].append({
        "article_key": article_key,
        "occurrence_id": occurrence_id,
        "field": "description",
        "normalized_text": evidence_text,
        "start_offset": start,
        "end_offset": start + len(evidence_text),
        "span_sha256": span_hash,
    })
    return article_key, occurrence_id, span_hash


def _add_second_event(raw: dict[str, object], context) -> None:
    article_key, occurrence_id, span_hash = _add_discovery_span(raw, context)
    cluster_core = {
        "event_cluster_id": "cluster:synthetic-policy",
        "member_occurrence_ids": [occurrence_id],
        "merge_split_basis": "Independent synthetic discovery event",
    }
    raw["event_clusters"].append({
        **cluster_core,
        "approval": _approval(evidence_hash=canonical_sha256(cluster_core)),
    })
    actors = [
        {
            "actor_entity_id": "state:synthetic",
            "symbol": None,
            "actor_selector": "STATE_ACTOR",
            "actor_role": "STATE_ACTOR",
            "observed_direction": "MIXED",
            "relationship_evidence_id": None,
        },
        {
            "actor_entity_id": "regulator:synthetic",
            "symbol": None,
            "actor_selector": "REGULATOR",
            "actor_role": "REGULATOR",
            "observed_direction": "NEUTRAL",
            "relationship_evidence_id": None,
        },
    ]
    objects = [{"selector": "policy_notice", "value": "synthetic-policy", "review_context_only": True}]
    occurred = NOW - timedelta(minutes=30)
    effective = NOW + timedelta(hours=1)
    raw["annotations"].append({
        "event_instance_id": _event_instance_id(
            cluster_core["event_cluster_id"],
            actors,
            objects,
            rule_id="R019",
            occurred_at_utc=occurred,
            effective_at_utc=effective,
        ),
        "event_cluster_id": cluster_core["event_cluster_id"],
        "article_key": article_key,
        "evidence_occurrence_ids": [occurrence_id],
        "rule_id": "R019",
        "event_observed_direction": "MIXED",
        "event_occurred_at_utc": format_utc_z(occurred),
        "known_at_utc": format_utc_z(NOW - timedelta(minutes=20)),
        "effective_at_utc": format_utc_z(effective),
        "actors": actors,
        "objects": objects,
        "materiality": "UNKNOWN",
        "surprise_status": "UNKNOWN",
        "surprise_evidence": None,
        "confirmed": False,
        "novel": True,
        "event_attributes": [{
            "dimension": "policy_scope",
            "operator": "EQ",
            "value": "GLOBAL",
            "upper_value": None,
            "unit": None,
            "object_id": "synthetic-policy",
            "geography": "GLOBAL",
            "known_at_utc": format_utc_z(NOW - timedelta(minutes=20)),
            "evidence_span_sha256": span_hash,
        }],
    })
    _canonicalize_packet_in_place(raw)


def _licensed_packet(path: Path, context) -> dict[str, object]:
    raw = _load_packet(path)
    article_key, occurrence_id = context[-1]["ACME-A"]
    text = "Licensed-safe synthetic NewsAPI content snippet for ACME; content retained."
    evidence_text = "synthetic NewsAPI content"
    start = text.index(evidence_text)
    raw["content_scope"] = "LICENSED_EXCERPT"
    raw["licensed_excerpts"] = [{
        "article_key": article_key,
        "occurrence_id": occurrence_id,
        "normalized_text": text,
        "source_artifact_sha256": canonical_sha256(text),
    }]
    raw["reviewed_evidence_spans"].append({
        "article_key": article_key,
        "occurrence_id": occurrence_id,
        "field": "licensed_excerpt",
        "normalized_text": evidence_text,
        "start_offset": start,
        "end_offset": start + len(evidence_text),
        "span_sha256": canonical_sha256(evidence_text),
    })
    _canonicalize_packet_in_place(raw)
    return raw


def _refresh_event_id(annotation: dict[str, object]) -> None:
    occurred = datetime.fromisoformat(str(annotation["event_occurred_at_utc"]).replace("Z", "+00:00"))
    effective_raw = annotation["effective_at_utc"]
    effective = (
        None
        if effective_raw is None
        else datetime.fromisoformat(str(effective_raw).replace("Z", "+00:00"))
    )
    annotation["event_instance_id"] = _event_instance_id(
        str(annotation["event_cluster_id"]),
        annotation["actors"],
        annotation["objects"],
        rule_id=str(annotation["rule_id"]),
        occurred_at_utc=occurred,
        effective_at_utc=effective,
    )


def _prepare(packet_path: Path, context):
    universe, catalog, archive, query, _ = context
    return prepare_news_event_annotation_snapshot(
        packet_path,
        archive_snapshot=archive,
        query_snapshot=query,
        event_catalog=catalog,
        canonical_universe_snapshot=universe,
        information_cutoff_utc=INFORMATION_CUTOFF,
    )


# Mutation caught: occurrence metadata silently upgrades a reviewed UNRELATED conclusion to DIRECT.
def test_preparation_preserves_reviewed_relevance_and_binds_complete_evidence(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    snapshot = _prepare(packet, context)

    assert snapshot.schema_version == "news-event-annotation-snapshot-v2"
    assert [binding.relevance for binding in snapshot.entity_bindings] == [
        EntityRelevance.DIRECT,
        EntityRelevance.UNRELATED,
    ]
    assert snapshot.review_approval.reviewer_id == "human:synthetic-fixture"
    assert snapshot.annotations[0].surprise_status is SurpriseStatus.CONFIRMED
    assert snapshot.annotations[0].event_attributes[0].operator == "GE"
    assert snapshot.annotations[0].objects[0].review_context_only is True
    packet_raw = json.loads(packet.read_text(encoding="utf-8"))
    assert snapshot.review_packet_sha256 == canonical_sha256({
        **_canonical_packet_evidence(packet_raw),
        "review_approval": packet_raw["review_approval"],
    })
    with pytest.raises(FrozenInstanceError):
        snapshot.annotations[0].confirmed = False


# Mutation caught: an issuer actor is projected by name or to one arbitrary share class.
def test_issuer_actor_projects_to_all_verified_share_classes_by_issuer_id(tmp_path: Path) -> None:
    context = _context(tmp_path)
    snapshot = _prepare(_packet(tmp_path, context, issuer_projection=True), context)
    assert [(actor.actor_entity_id, actor.symbol) for actor in snapshot.annotations[0].actors] == [
        ("CIK:0000000001", "ACME-A"),
        ("CIK:0000000001", "ACME-B"),
    ]


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda raw: raw["review_approval"].update(status="PENDING"), "ACCEPTED"),
        (lambda raw: raw["review_approval"].update(reviewer_id="model:synthetic"), "human"),
        (lambda raw: raw.update(annotation_mode="external_model_candidate"), "human_review"),
        (lambda raw: raw["review_approval"].update(evidence_hash="f" * 64), "evidence_hash"),
        (lambda raw: raw["review_approval"].update(rubric_hash="e" * 64), "rubric_hash"),
    ],
)
def test_non_human_or_hash_drift_cannot_masquerade_as_completed(
    tmp_path: Path,
    mutate,
    message: str,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = json.loads(packet.read_text(encoding="utf-8"))
    mutate(raw)
    packet.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(AnnotationInvalidError, match=message):
        _prepare(packet, context)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda raw: raw["reviewed_evidence_spans"][0].update(start_offset=0), "offset|text"),
        (lambda raw: raw["reviewed_evidence_spans"][0].update(field="title"), "title|field|text"),
        (lambda raw: raw["entity_bindings"][0].update(symbol="UNKNOWN"), "symbol"),
        (lambda raw: raw["annotations"][0].update(known_at_utc=format_utc_z(INFORMATION_CUTOFF + timedelta(seconds=1))), "known|cutoff"),
        (lambda raw: raw["annotations"][0].update(surprise_evidence=None), "surprise"),
    ],
)
def test_invalid_occurrence_entity_time_or_surprise_fails_closed(tmp_path: Path, mutate, message: str) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = json.loads(packet.read_text(encoding="utf-8"))
    mutate(raw)
    _canonicalize_packet_in_place(raw)
    packet.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(AnnotationInvalidError, match=message):
        _prepare(packet, context)


# Mutation caught: EVENT_DISCOVERY is accepted as same-symbol direct evidence.
def test_event_discovery_receipt_cannot_prove_direct_stock_relevance(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = json.loads(packet.read_text(encoding="utf-8"))
    discovery_article, discovery_occurrence = context[-1]["DISCOVERY"]
    raw["entity_bindings"][0].update(
        article_key=discovery_article,
        occurrence_id=discovery_occurrence,
    )
    discovery_description = "Synthetic macro event has policy scope GLOBAL and no direct issuer relevance"
    discovery_text = "no direct issuer relevance"
    discovery_start = discovery_description.index(discovery_text)
    raw["reviewed_evidence_spans"].append({
        "article_key": discovery_article,
        "occurrence_id": discovery_occurrence,
        "field": "description",
        "normalized_text": discovery_text,
        "start_offset": discovery_start,
        "end_offset": discovery_start + len(discovery_text),
        "span_sha256": canonical_sha256(discovery_text),
    })
    _canonicalize_packet_in_place(raw)
    packet.write_text(json.dumps(raw, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    with pytest.raises(AnnotationInvalidError, match="EVENT_DISCOVERY|direct"):
        _prepare(packet, context)


# Mutation caught: reader accepts extra keys, writer overwrites, or contextual verification trusts a rehashed drift.
def test_strict_io_no_clobber_and_contextual_verification(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    snapshot = _prepare(packet, context)
    destination = tmp_path / "annotation-snapshot.json"
    write_news_event_annotation_snapshot(snapshot, destination)
    assert read_news_event_annotation_snapshot(destination) == snapshot
    with pytest.raises(FileExistsError):
        write_news_event_annotation_snapshot(snapshot, destination)

    universe, catalog, archive, query, _ = context
    verify_news_event_annotation_snapshot_against_inputs(
        snapshot,
        packet_path=packet,
        archive_snapshot=archive,
        query_snapshot=query,
        event_catalog=catalog,
        canonical_universe_snapshot=universe,
        expected_information_cutoff_utc=INFORMATION_CUTOFF,
        expected_collection_frozen_at_utc=NOW,
        expected_review_completed_at_utc=REVIEWED,
        expected_artifact_created_at_utc=CREATED,
        expected_archive_snapshot_hash=archive.snapshot_hash,
        expected_query_snapshot_hash=query.snapshot_hash,
        expected_universe_snapshot_hash=universe.snapshot_hash,
        expected_event_catalog_hash=catalog.event_rule_catalog_hash,
    )

    raw = snapshot.to_mapping()
    raw["annotations"][0]["novel"] = False
    raw["snapshot_hash"] = canonical_sha256({key: value for key, value in raw.items() if key != "snapshot_hash"})
    drift = NewsEventAnnotationSnapshotV2.from_mapping(raw)
    with pytest.raises(AnnotationInvalidError, match="context|packet|match"):
        verify_news_event_annotation_snapshot_against_inputs(
            drift,
            packet_path=packet,
            archive_snapshot=archive,
            query_snapshot=query,
            event_catalog=catalog,
            canonical_universe_snapshot=universe,
            expected_information_cutoff_utc=INFORMATION_CUTOFF,
            expected_collection_frozen_at_utc=NOW,
            expected_review_completed_at_utc=REVIEWED,
            expected_artifact_created_at_utc=CREATED,
            expected_archive_snapshot_hash=archive.snapshot_hash,
            expected_query_snapshot_hash=query.snapshot_hash,
            expected_universe_snapshot_hash=universe.snapshot_hash,
            expected_event_catalog_hash=catalog.event_rule_catalog_hash,
        )

    extra = json.loads(destination.read_text(encoding="utf-8"))
    extra["unexpected"] = True
    malformed = tmp_path / "malformed.json"
    malformed.write_text(json.dumps(extra), encoding="utf-8")
    with pytest.raises((TypeError, ValueError), match="keys|unexpected"):
        read_news_event_annotation_snapshot(malformed)


# P1-1 mutation: globally valid evidence from another occurrence must not satisfy this event.
def test_attribute_and_surprise_spans_must_resolve_to_the_event_occurrence(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    _, _, discovery_span_hash = _add_discovery_span(raw, context)
    raw["annotations"][0]["event_attributes"][0]["evidence_span_sha256"] = discovery_span_hash
    raw["annotations"][0]["surprise_evidence"]["evidence_span_sha256"] = discovery_span_hash
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="event|occurrence|local"):
        _prepare(packet, context)


# P1-2 mutation: semantic collection order must not create another event/snapshot identity.
def test_canonical_order_makes_multi_event_actor_object_and_outer_hashes_order_invariant(tmp_path: Path) -> None:
    context = _context(tmp_path)
    first_path = _packet(tmp_path, context)
    first = _load_packet(first_path)
    _add_second_event(first, context)
    first["annotations"][0]["objects"].append(
        {"selector": "earnings_release", "value": "synthetic-q3", "review_context_only": True}
    )
    _refresh_event_id(first["annotations"][0])
    _canonicalize_packet_in_place(first)
    _write_packet(first_path, first)
    expected = _prepare(first_path, context)

    reordered = json.loads(json.dumps(first))
    for name in (
        "licensed_excerpts", "reviewed_evidence_spans", "event_clusters",
        "entity_bindings", "annotations",
    ):
        reordered[name].reverse()
    for annotation in reordered["annotations"]:
        for name in ("evidence_occurrence_ids", "actors", "objects", "event_attributes"):
            annotation[name].reverse()
    reordered_path = tmp_path / "synthetic-review-packet-reordered.json"
    _write_packet(reordered_path, reordered)
    actual = _prepare(reordered_path, context)

    assert len(actual.annotations) == 2
    assert {actor.actor_role for actor in actual.annotations[1].actors} == {
        ActorRole.REGULATOR,
        ActorRole.STATE_ACTOR,
    }
    assert actual.review_packet_sha256 == expected.review_packet_sha256
    assert actual.snapshot_hash == expected.snapshot_hash


@pytest.mark.parametrize("duplicate_kind", ["binding", "cluster", "object", "attribute", "event"])
def test_duplicate_semantic_identities_fail_closed(tmp_path: Path, duplicate_kind: str) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    if duplicate_kind == "binding":
        raw["entity_bindings"].append(json.loads(json.dumps(raw["entity_bindings"][0])))
    elif duplicate_kind == "cluster":
        raw["event_clusters"].append(json.loads(json.dumps(raw["event_clusters"][0])))
    elif duplicate_kind == "object":
        raw["annotations"][0]["objects"].append(json.loads(json.dumps(raw["annotations"][0]["objects"][0])))
        _refresh_event_id(raw["annotations"][0])
    elif duplicate_kind == "attribute":
        raw["annotations"][0]["event_attributes"].append(
            json.loads(json.dumps(raw["annotations"][0]["event_attributes"][0]))
        )
    else:
        raw["annotations"].append(json.loads(json.dumps(raw["annotations"][0])))
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="unique|duplicate|identit"):
        _prepare(packet, context)


# P1-3 mutation: a final packet signature cannot cover an attestation signed later.
def test_cluster_approval_cannot_postdate_packet_approval(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    raw["review_approval"]["reviewed_at_utc"] = format_utc_z(NOW + timedelta(minutes=1))
    _rehash_packet(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="cluster|approval|packet"):
        _prepare(packet, context)


@pytest.mark.parametrize(
    "mismatch",
    ["actor_selector", "actor_role", "object_selector", "modifier_dimension"],
)
def test_actor_object_and_modifier_must_match_selected_catalog_rule(tmp_path: Path, mismatch: str) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    annotation = raw["annotations"][0]
    if mismatch == "actor_selector":
        annotation["actors"][0]["actor_selector"] = "NOT_IN_CATALOG"
        _refresh_event_id(annotation)
    elif mismatch == "actor_role":
        annotation["actors"][0]["actor_role"] = "REGULATOR"
        _refresh_event_id(annotation)
    elif mismatch == "object_selector":
        annotation["objects"][0]["selector"] = "not_in_catalog"
        _refresh_event_id(annotation)
    else:
        annotation["event_attributes"][0]["dimension"] = "not_in_catalog"
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="catalog|rule|selector|modifier|role"):
        _prepare(packet, context)


def test_licensed_excerpt_requires_used_authoritative_occurrence_source(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    _write_packet(packet, raw)
    snapshot = _prepare(packet, context)
    assert any(span.field == "licensed_excerpt" for span in snapshot.reviewed_evidence_spans)


@pytest.mark.parametrize("failure", ["wrong_source", "unused", "wrong_occurrence"])
def test_licensed_excerpt_provenance_fails_closed(tmp_path: Path, failure: str) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    if failure == "wrong_source":
        raw["licensed_excerpts"][0]["source_artifact_sha256"] = "f" * 64
    elif failure == "unused":
        discovery_article, discovery_occurrence = context[-1]["DISCOVERY"]
        unused_text = "Synthetic discovery content snippet."
        raw["licensed_excerpts"].append({
            "article_key": discovery_article,
            "occurrence_id": discovery_occurrence,
            "normalized_text": unused_text,
            "source_artifact_sha256": canonical_sha256(unused_text),
        })
    else:
        wrong_text = "Wrong occurrence licensed excerpt"
        raw["licensed_excerpts"].append({
            "article_key": "not-in-archive",
            "occurrence_id": "9" * 64,
            "normalized_text": wrong_text,
            "source_artifact_sha256": canonical_sha256(wrong_text),
        })
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="licensed|source|occurrence|unused"):
        _prepare(packet, context)


def test_licensed_excerpt_rejects_inserted_typed_claim_absent_from_authoritative_article(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    occurrence_id = raw["annotations"][0]["evidence_occurrence_ids"][0]
    fabricated = "Licensed source says actual 999 versus consensus 100 USD"
    evidence_text = "actual 999 versus consensus 100 USD"
    span = next(item for item in raw["reviewed_evidence_spans"] if item["field"] == "licensed_excerpt")
    start = fabricated.index(evidence_text)
    raw["licensed_excerpts"][0]["normalized_text"] = fabricated
    # Reusing the genuine occurrence provider hash must not authenticate inserted content.
    raw["licensed_excerpts"][0]["source_artifact_sha256"] = _provider_hash_for_occurrence(
        context, occurrence_id
    )
    span.update({
        "normalized_text": evidence_text,
        "start_offset": start,
        "end_offset": start + len(evidence_text),
        "span_sha256": canonical_sha256(evidence_text),
    })
    annotation = raw["annotations"][0]
    annotation["event_attributes"][0]["value"] = 999.0
    annotation["event_attributes"][0]["evidence_span_sha256"] = span["span_sha256"]
    annotation["surprise_evidence"]["actual_value"] = 999.0
    annotation["surprise_evidence"]["evidence_span_sha256"] = span["span_sha256"]
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="licensed|excerpt|content|authoritative"):
        _prepare(packet, context)


def test_provider_result_hash_cannot_substitute_for_licensed_excerpt_content_hash(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    occurrence_id = raw["licensed_excerpts"][0]["occurrence_id"]
    raw["licensed_excerpts"][0]["source_artifact_sha256"] = _provider_hash_for_occurrence(
        context, occurrence_id
    )
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="licensed|excerpt|content|hash"):
        _prepare(packet, context)


def test_one_token_licensed_substring_cannot_anchor_unrelated_999_typed_claims(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    licensed_span = next(item for item in raw["reviewed_evidence_spans"] if item["field"] == "licensed_excerpt")
    token = "content"
    raw["licensed_excerpts"][0]["normalized_text"] = token
    raw["licensed_excerpts"][0]["source_artifact_sha256"] = canonical_sha256(token)
    licensed_span.update({
        "normalized_text": token,
        "start_offset": 0,
        "end_offset": len(token),
        "span_sha256": canonical_sha256(token),
    })
    annotation = raw["annotations"][0]
    annotation["event_attributes"][0]["value"] = 999.0
    annotation["event_attributes"][0]["evidence_span_sha256"] = licensed_span["span_sha256"]
    annotation["surprise_evidence"]["actual_value"] = 999.0
    annotation["surprise_evidence"]["evidence_span_sha256"] = licensed_span["span_sha256"]
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="licensed|artifact|claim|dedicated|operand"):
        _prepare(packet, context)


@pytest.mark.parametrize("claim_type", ["attribute", "surprise"])
def test_typed_claim_operand_must_match_its_dedicated_reviewed_span(
    tmp_path: Path,
    claim_type: str,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    if claim_type == "attribute":
        raw["annotations"][0]["event_attributes"][0]["value"] = 999.0
    else:
        raw["annotations"][0]["surprise_evidence"]["actual_value"] = 999.0
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="claim|operand|attribute|surprise|span"):
        _prepare(packet, context)


def test_attribute_and_surprise_claims_require_distinct_dedicated_spans(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    attribute_hash = raw["annotations"][0]["event_attributes"][0]["evidence_span_sha256"]
    raw["annotations"][0]["surprise_evidence"]["evidence_span_sha256"] = attribute_hash
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="dedicated|claim|span|unique"):
        _prepare(packet, context)


def test_duplicate_licensed_token_is_disambiguated_by_exact_normalized_offsets(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    artifact_text = raw["licensed_excerpts"][0]["normalized_text"]
    licensed_span = next(item for item in raw["reviewed_evidence_spans"] if item["field"] == "licensed_excerpt")
    token = "content"
    second_start = artifact_text.rindex(token)
    assert second_start != artifact_text.index(token)
    licensed_span.update({
        "normalized_text": token,
        "start_offset": second_start,
        "end_offset": second_start + len(token),
        "span_sha256": canonical_sha256(token),
    })
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    snapshot = _prepare(packet, context)
    selected = next(item for item in snapshot.reviewed_evidence_spans if item.field == "licensed_excerpt")
    assert selected.start_offset == second_start


@pytest.mark.parametrize("variant", ["double_space", "line_ending", "unicode_nfkc"])
def test_noncanonical_licensed_text_never_creates_an_alternate_packet_identity(
    tmp_path: Path,
    variant: str,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _licensed_packet(packet, context)
    canonical_text = raw["licensed_excerpts"][0]["normalized_text"]
    if variant == "double_space":
        mutated = canonical_text.replace("safe synthetic", "safe  synthetic")
    elif variant == "line_ending":
        mutated = canonical_text.replace("safe synthetic", "safe\r\nsynthetic")
    else:
        mutated = canonical_text.replace(
            "Licensed", "\uff2c\uff49\uff43\uff45\uff4e\uff53\uff45\uff44"
        )
    raw["licensed_excerpts"][0]["normalized_text"] = mutated
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="canonical|normalized|licensed"):
        _prepare(packet, context)


def test_surprise_source_artifact_must_bind_event_authoritative_provider_result(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    raw["annotations"][0]["surprise_evidence"]["source_artifact_sha256"] = "f" * 64
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="surprise|source|artifact"):
        _prepare(packet, context)


def test_event_occurred_time_cannot_follow_known_time(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    annotation = raw["annotations"][0]
    annotation["event_occurred_at_utc"] = format_utc_z(NOW - timedelta(minutes=30))
    annotation["known_at_utc"] = format_utc_z(NOW - timedelta(minutes=40))
    _refresh_event_id(annotation)
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="occurred|known"):
        _prepare(packet, context)


def test_event_known_time_cannot_follow_authoritative_news_content_cutoff(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    annotation = raw["annotations"][0]
    late_known = NOW + timedelta(minutes=1)
    annotation["known_at_utc"] = format_utc_z(late_known)
    annotation["event_attributes"][0]["known_at_utc"] = format_utc_z(late_known)
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="known|content|cutoff|frozen"):
        _prepare(packet, context)


def test_event_and_attribute_known_times_cannot_predate_authoritative_article_publication(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    annotation = raw["annotations"][0]
    early_known = NOW - timedelta(minutes=70)
    annotation["event_occurred_at_utc"] = format_utc_z(NOW - timedelta(hours=2))
    annotation["known_at_utc"] = format_utc_z(early_known)
    annotation["event_attributes"][0]["known_at_utc"] = format_utc_z(early_known)
    _refresh_event_id(annotation)
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="known|published|observable|evidence"):
        _prepare(packet, context)


def test_multi_evidence_event_known_time_must_cover_latest_supporting_publication(
    tmp_path: Path,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    _, discovery_occurrence, _ = _add_discovery_span(raw, context)
    cluster = raw["event_clusters"][0]
    cluster["member_occurrence_ids"].append(discovery_occurrence)
    cluster_core = {key: value for key, value in cluster.items() if key != "approval"}
    cluster["approval"] = _approval(evidence_hash=canonical_sha256(cluster_core))
    raw["annotations"][0]["evidence_occurrence_ids"].append(discovery_occurrence)
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)

    with pytest.raises(AnnotationInvalidError, match="known|published|observable|evidence"):
        _prepare(packet, context)


@pytest.mark.parametrize("relevance", ["RELATED", "AMBIGUOUS"])
def test_related_and_ambiguous_relevance_remain_exact_reviewed_conclusions(
    tmp_path: Path,
    relevance: str,
) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    raw["entity_bindings"][1]["relevance"] = relevance
    _canonicalize_packet_in_place(raw)
    _write_packet(packet, raw)
    snapshot = _prepare(packet, context)
    assert snapshot.entity_bindings[1].relevance.value == relevance


def test_missing_event_known_time_is_invalid(tmp_path: Path) -> None:
    context = _context(tmp_path)
    packet = _packet(tmp_path, context)
    raw = _load_packet(packet)
    del raw["annotations"][0]["known_at_utc"]
    _rehash_packet(raw)
    _write_packet(packet, raw)
    with pytest.raises(AnnotationInvalidError, match="known_at_utc|keys"):
        _prepare(packet, context)


def test_exact_concrete_rows_validate_typed_domains() -> None:
    approval = ReviewApproval("human:synthetic-fixture", REVIEWED, "ACCEPTED", "a" * 64, "b" * 64)
    span = ReviewedEvidenceSpanV1("article", "c" * 64, "description", "value", 0, 5, canonical_sha256("value"))
    attribute = EventAttributeAssertionV1("value", "BETWEEN", 1.0, 2.0, "USD", "object", "US", NOW, span.span_sha256)
    surprise = SurpriseEvidenceV1("earnings", 2.0, 1.0, "USD", NOW, NOW, "d" * 64, span.span_sha256)
    binding = ArticleEntityBinding("article", "c" * 64, "ACME-A", "CIK:0000000001", "0000000001", EntityRelevance.DIRECT, "ISSUER", "basis")
    actor = EventActor("CIK:0000000001", "ACME-A", "ISSUER", ActorRole.ISSUER, EventDirection.POSITIVE, None)
    obj = EventObject("release", "q2", True)
    cluster = EventClusterRecordV1("cluster", ("c" * 64,), "split", approval)
    annotation = NewsEventAnnotation(
        "e" * 64, "cluster", "article", ("c" * 64,), "G001", EventDirection.POSITIVE,
        NOW, NOW, NOW, (actor,), (obj,), EventMateriality.MATERIAL,
        SurpriseStatus.CONFIRMED, surprise, True, True, (attribute,),
    )
    assert (approval.status, annotation.actors, cluster.member_occurrence_ids) == ("ACCEPTED", (actor,), ("c" * 64,))
    with pytest.raises(ValueError, match="BETWEEN|upper"):
        replace(attribute, upper_value=None)
