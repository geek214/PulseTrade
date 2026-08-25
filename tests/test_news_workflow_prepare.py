from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import shutil

import pandas as pd
import pytest

from pulsestock.news.annotation_prepare import (
    NewsEventAnnotationSnapshotV2,
    prepare_news_event_annotation_snapshot,
    read_news_event_annotation_snapshot,
    write_news_event_annotation_snapshot,
)
from pulsestock.news.bounded_provider import NewsApiEverythingProviderV1
from pulsestock.news.decision_evidence import (
    NewsDecisionAnnotationSnapshotV1,
    build_news_decision_annotation_snapshot_v1,
    read_news_decision_annotation_snapshot,
    write_news_decision_annotation_snapshot,
)
from pulsestock.news.event_types import (
    SourceRatingStatus,
)
from pulsestock.news.query_receipts import (
    NewsQuerySnapshotV2,
    build_news_query_snapshot,
    execute_news_collection,
    write_news_query_snapshot,
)
from pulsestock.news.source_rating_archive_catalog import (
    SourceRatingDecisionRecord,
    SourceRatingDecisionSnapshotV1,
    build_archive_decision_snapshot,
    write_archive_decision_snapshot,
    write_source_rating_decision_snapshot,
)
from pulsestock.news.universe_snapshot import (
    CanonicalUniverseRowV1,
    CanonicalUniverseSnapshotV1,
    write_canonical_universe_snapshot,
)
from pulsestock.news.workflow_contracts import (
    NewsWorkflowManifestV1,
    WorkflowPreparationRequestV1,
)
from pulsestock.news.workflow_manifest import (
    build_news_workflow_manifest_v1,
    load_news_workflow_manifest,
    verify_news_workflow_inputs_v1,
    workflow_identity_payload,
    write_news_workflow_manifest,
)
from pulsestock.news.workflow_prepare import (
    prepare_news_workflow_inputs,
    read_workflow_input_bundle_manifest,
    verify_workflow_input_bundle,
)
from pulsestock.news.workflow_primitives import canonical_sha256, file_sha256
from pulsestock.ranking_scope import (
    CanonicalRankingScope,
    RankingInputSnapshot,
    build_canonical_ranking_scope,
    verify_canonical_ranking_scope,
    write_ranking_input_snapshot,
)
from pulsestock.research_archive import (
    ArchiveArticleOccurrence,
    ArchiveOccurrenceObservationV1,
    PublisherIdentity,
    archive_occurrence_id,
)

import test_news_annotation_prepare as u06_fixture


UTC = timezone.utc
WINDOW = datetime(2026, 8, 18, 20, 0, tzinfo=UTC)
NEWS_CUTOFF = datetime(2026, 8, 21, 19, 50, tzinfo=UTC)
FROZEN = datetime(2026, 8, 21, 19, 55, tzinfo=UTC)
REVIEWED = datetime(2026, 8, 21, 20, 0, tzinfo=UTC)
INFORMATION_CUTOFF = datetime(2026, 8, 21, 20, 10, tzinfo=UTC)
CREATED = datetime(2026, 8, 21, 20, 11, tzinfo=UTC)
RUN_ID = "12345678-1234-4234-9234-1234567890ab"

MANIFEST_KEYS = (
    "schema_version", "canonical_release", "canonical_symbols", "canonical_manifest_hash",
    "symbol_list_hash", "canonical_universe_snapshot_hash", "universe_captured_at_utc",
    "issuer_projection_hash", "rankable_symbols", "rankable_symbol_list_hash",
    "ranking_input_snapshot_hash", "ranking_config_hash", "archive_decision_snapshot_hash",
    "archive_article_snapshot_hash", "article_window_started_at_utc", "news_content_cutoff_utc",
    "collection_frozen_at_utc", "review_completed_at_utc", "information_cutoff_utc",
    "article_lookback_seconds", "query_max_age_seconds", "news_query_run_id",
    "news_collection_run_snapshot_hash", "news_query_catalog_hash", "news_query_snapshot_hash",
    "news_annotation_snapshot_hash", "source_rating_snapshot_hash", "news_taxonomy_version",
    "human_review_schema_version", "ai_selection_prompt_version", "cost_risk_rule_version",
    "signal_session_date", "market_timezone", "regular_session_close_local",
    "feature_pipeline_version", "model_id", "model_sha256", "source_rating_generation",
    "execution_enabled", "execution_mode", "max_positions", "model_horizon_days",
    "artifact_created_at_utc", "workflow_id",
)
INPUT_KEYS = (
    "workflow_manifest", "canonical_stock_manifest", "canonical_stock_pool", "canonical_universe",
    "ranking_input", "model_artifact", "archive_decision", "news_query", "news_annotation",
    "source_rating",
)


def _ranking_mapping(
    canonical: CanonicalUniverseSnapshotV1,
    model_sha: str,
    *,
    information_cutoff_utc: datetime = INFORMATION_CUTOFF,
    signal_session_date: str = "2026-08-21",
) -> dict[str, object]:
    source_rows = [
        {"universe_rank": row.universe_rank, "symbol": row.symbol, "name": row.issuer_name,
         "sector": row.sector, "weight": float(3 - index)}
        for index, row in enumerate(canonical.rows)
    ]
    universe_rows = [
        {"universe_rank": row.universe_rank, "symbol": row.symbol, "sector": row.sector, "can_buy": True}
        for row in canonical.rows
    ]
    columns = ["feature_a", "feature_b"]
    feature_rows = [
        {"signal_session_date": signal_session_date, "reference_rank": 0, "symbol": "SPY",
         "sector": "Benchmark", "can_buy": False, "canonical_can_buy": False,
         "price_data_status": "COMPLETE", "fundamental_data_status": "COMPLETE",
         "feature_row_complete": True, "feature_values": [1.0, 2.0]},
        *[
            {"signal_session_date": signal_session_date, "reference_rank": row.universe_rank,
             "symbol": row.symbol, "sector": row.sector, "can_buy": True,
             "canonical_can_buy": True, "price_data_status": "COMPLETE",
             "fundamental_data_status": "COMPLETE", "feature_row_complete": True,
             "feature_values": [float(index + 3), float(index + 4)]}
            for index, row in enumerate(canonical.rows)
        ],
    ]
    config = {
        "horizon_days": 18, "regression_weight": 0.5, "probability_weight": 0.5,
        "target_top_quantile": 0.8, "top_primary": 50, "max_sector_weight": 0.4,
        "require_validated_model_for_trade": True, "minimum_validation_rank_ic": 0.0,
        "minimum_validation_net_excess_return": 0.0, "with_chronos": False,
        "with_overlays": False, "research_features_enabled": False, "excluded_symbols": ["BETA"],
    }
    source_manifest = {
        "schema_version": "ranking-source-manifest-v1",
        "canonical_universe_snapshot_hash": canonical.snapshot_hash,
        "price_files": [
            *[
                {"logical_name": f"prices/{row.symbol}.parquet", "source_artifact_id": f"price:{row.symbol}",
                 "raw_sha256": hashlib.sha256(row.symbol.encode("utf-8")).hexdigest()}
                for row in canonical.rows
            ],
            {"logical_name": "prices/SPY.parquet", "source_artifact_id": "price:SPY", "raw_sha256": "3" * 64},
        ],
        "fundamental_files": [], "prepared_fundamental_cache_sha256": "DISABLED",
        "config_source_sha256": "4" * 64,
    }
    source_manifest["manifest_hash"] = canonical_sha256(source_manifest)
    value: dict[str, object] = {
        "schema_version": "ranking-input-snapshot-v1",
        "information_cutoff_utc": information_cutoff_utc.isoformat().replace("+00:00", "Z"),
        "signal_session_date": signal_session_date, "market_timezone": "America/New_York",
        "regular_session_close_local": "16:00:00", "benchmark_symbol": "SPY",
        "canonical_release": canonical.canonical_release,
        "canonical_manifest_hash": canonical.canonical_manifest_raw_sha256,
        "canonical_universe_snapshot_hash": canonical.snapshot_hash,
        "issuer_projection_hash": canonical.issuer_projection_hash,
        "ranking_source_manifest": source_manifest,
        "ranking_source_manifest_hash": source_manifest["manifest_hash"],
        "universe_source_rows_hash": canonical.ivv_normalized_rows_hash,
        "feature_pipeline_version": "h18-feature-pipeline-v1", "feature_columns": columns,
        "feature_columns_hash": canonical_sha256(columns), "model_id": "synthetic-u08-h18",
        "model_sha256": model_sha, "resolved_config": config,
        "ranking_config_hash": canonical_sha256(config), "universe_source_rows": source_rows,
        "universe_rows": universe_rows, "feature_rows": feature_rows,
        "feature_reference_universe_hash": canonical_sha256(feature_rows),
        "scoring_matrix_hash": canonical_sha256({"feature_columns": columns, "rows": feature_rows}),
        "sector_metadata_hash": canonical_sha256(universe_rows),
    }
    value["snapshot_hash"] = canonical_sha256(value)
    return value


def _source_rating(
    source_ids: tuple[str, ...] = ("synthetic-source",),
    *,
    information_cutoff_utc: datetime = INFORMATION_CUTOFF,
    artifact_created_at_utc: datetime = CREATED,
) -> SourceRatingDecisionSnapshotV1:
    records = tuple(
        SourceRatingDecisionRecord(
            source_id, SourceRatingStatus.UNPUBLISHED, None,
            information_cutoff_utc, "a" * 64,
        )
        for source_id in sorted(source_ids)
    )
    payload = {"schema_version": "source-rating-decision-snapshot-v1",
               "information_cutoff_utc": information_cutoff_utc,
               "artifact_created_at_utc": artifact_created_at_utc,
               "generation": "synthetic-u08-generation",
               "records": [record.to_mapping() for record in records]}
    return SourceRatingDecisionSnapshotV1(
        "source-rating-decision-snapshot-v1", information_cutoff_utc,
        artifact_created_at_utc, "synthetic-u08-generation", records,
        canonical_sha256(payload),
    )


def _fixture(tmp_path: Path) -> dict[str, object]:
    project = tmp_path / "synthetic-project"
    release_id = "synthetic-u06-u08-release"
    release_dir = project / "data" / "stocks" / "releases" / release_id
    release_dir.mkdir(parents=True)
    stock_pool_path = release_dir / "stock_pool.parquet"
    pd.DataFrame([
        {"Symbol": "ACME-A", "CanBuy": True, "SecurityType": "Common Stock", "IsOperatingEquity": True,
         "IssuerId": "CIK:0000000001", "CIK": "0000000001", "IdentityStatus": "verified",
         "NasdaqSector": "Industrial", "NasdaqIndustry": "Machinery"},
        {"Symbol": "ACME-B", "CanBuy": True, "SecurityType": "Common Stock", "IsOperatingEquity": True,
         "IssuerId": "CIK:0000000001", "CIK": "0000000001", "IdentityStatus": "verified",
         "NasdaqSector": "Industrial", "NasdaqIndustry": "Machinery"},
        {"Symbol": "BETA", "CanBuy": True, "SecurityType": "Common Stock", "IsOperatingEquity": True,
         "IssuerId": "CIK:0000000002", "CIK": "0000000002", "IdentityStatus": "verified",
         "NasdaqSector": "Technology", "NasdaqIndustry": "Software"},
    ]).to_parquet(stock_pool_path, index=False)
    stock_manifest_path = project / "data" / "stocks" / "stock_manifest.json"
    stock_manifest = {
        "release": {"id": release_id, "directory": f"data/stocks/releases/{release_id}"},
        "observed_at_utc": (u06_fixture.NOW - timedelta(minutes=1)).isoformat().replace("+00:00", "Z"),
        "canonical_artifacts": {"stock_pool": f"data/stocks/releases/{release_id}/stock_pool.parquet"},
        "canonical_artifact_sha256": {"stock_pool": file_sha256(stock_pool_path)},
        "counts": {"stock_pool": 3},
    }
    stock_manifest_path.write_text(json.dumps(stock_manifest), encoding="utf-8")
    rows = (
        CanonicalUniverseRowV1(1, "ACME-A", "Acme Holdings", "CIK:0000000001", "0000000001", "verified", "Industrial", True),
        CanonicalUniverseRowV1(2, "ACME-B", "Acme Holdings", "CIK:0000000001", "0000000001", "verified", "Industrial", True),
        CanonicalUniverseRowV1(3, "BETA", "Beta Corp", "CIK:0000000002", "0000000002", "verified", "Technology", True),
    )
    source_rows = [
        {"universe_rank": 1, "symbol": "ACME-A", "name": "Acme Holdings", "sector": "Industrial", "weight": 3.0},
        {"universe_rank": 2, "symbol": "ACME-B", "name": "Acme Holdings", "sector": "Industrial", "weight": 2.0},
        {"universe_rank": 3, "symbol": "BETA", "name": "Beta Corp", "sector": "Technology", "weight": 1.0},
    ]
    universe_payload = {
        "schema_version": "canonical-universe-snapshot-v1", "canonical_release": release_id,
        "universe_captured_at_utc": u06_fixture.NOW - timedelta(minutes=1),
        "artifact_created_at_utc": u06_fixture.NOW - timedelta(seconds=30),
        "canonical_manifest_raw_sha256": file_sha256(stock_manifest_path),
        "canonical_stock_pool_raw_sha256": file_sha256(stock_pool_path), "ivv_universe_raw_sha256": "b" * 64,
        "ivv_normalized_rows_hash": canonical_sha256(source_rows), "rows": [row.to_mapping() for row in rows],
        "symbol_list_hash": canonical_sha256(["ACME-A", "ACME-B", "BETA"]),
        "issuer_projection_hash": canonical_sha256([
            {"issuer_id": "CIK:0000000001", "symbols": ["ACME-A", "ACME-B"]},
            {"issuer_id": "CIK:0000000002", "symbols": ["BETA"]},
        ]),
    }
    canonical = CanonicalUniverseSnapshotV1(
        **{**universe_payload, "rows": rows, "snapshot_hash": canonical_sha256(universe_payload)}
    )
    model_path = project / "inputs" / "synthetic_model.bin"
    model_path.parent.mkdir(parents=True)
    model_path.write_bytes(b"SYNTHETIC_TEST_MODEL_U08")
    ranking = RankingInputSnapshot.from_mapping(_ranking_mapping(
        canonical, file_sha256(model_path),
        information_cutoff_utc=u06_fixture.INFORMATION_CUTOFF,
        signal_session_date="2026-08-24",
    ))

    discovery = u06_fixture._discovery_catalog()
    provider = NewsApiEverythingProviderV1(
        "synthetic-secret-not-a-real-key", u06_fixture._capability(),
        session=u06_fixture._Session(), clock=u06_fixture._Clock(),
    )
    journal = project / "inputs" / "synthetic-u06-observations.jsonl"
    run = execute_news_collection(
        provider, canonical_universe=canonical, discovery_catalog=discovery,
        run_id=RUN_ID, staging_directory=project / "inputs" / "synthetic-u06-stage",
        observation_journal_path=journal, publisher_aliases=u06_fixture.ALIASES,
        article_window_started_at_utc=u06_fixture.WINDOW,
        news_content_cutoff_utc=u06_fixture.NOW,
        deadline_utc=u06_fixture.NOW + timedelta(minutes=1),
        clock=u06_fixture._Clock(),
    )
    observations = tuple(
        ArchiveOccurrenceObservationV1.from_mapping(json.loads(line))
        for line in journal.read_text(encoding="utf-8").splitlines()
    )
    archive = build_archive_decision_snapshot(
        observations, article_window_started_at_utc=u06_fixture.WINDOW,
        news_content_cutoff_utc=u06_fixture.NOW,
        collection_frozen_at_utc=u06_fixture.NOW,
        artifact_created_at_utc=u06_fixture.NOW + timedelta(seconds=1),
    )
    query = build_news_query_snapshot(
        run, archive_snapshot=archive,
        artifact_created_at_utc=u06_fixture.NOW + timedelta(seconds=2),
        publisher_aliases=u06_fixture.ALIASES,
    )
    occurrences = {
        occurrence.primary_symbol or "DISCOVERY": (article.article_key, occurrence.occurrence_id)
        for article in archive.articles for occurrence in article.occurrences
    }
    u06_context = (canonical, u06_fixture._event_catalog(), archive, query, occurrences)
    review_packet_path = u06_fixture._packet(project / "inputs", u06_context)
    prepared_v2 = prepare_news_event_annotation_snapshot(
        review_packet_path, archive_snapshot=archive, query_snapshot=query,
        event_catalog=u06_context[1], canonical_universe_snapshot=canonical,
        information_cutoff_utc=u06_fixture.INFORMATION_CUTOFF,
    )
    annotation_v2_path = project / "inputs" / "synthetic-u06-annotation-v2.json"
    write_news_event_annotation_snapshot(prepared_v2, annotation_v2_path)
    annotation_v2 = read_news_event_annotation_snapshot(annotation_v2_path)
    annotation_v1 = build_news_decision_annotation_snapshot_v1(
        annotation_v2, archive_snapshot=archive, query_snapshot=query
    )
    referenced_keys = {item.article_key for item in annotation_v1.annotations}
    referenced_sources = tuple(sorted({
        occurrence.publisher_identity.source_id
        for article in archive.articles if article.article_key in referenced_keys
        for occurrence in article.occurrences
    }))
    rating = _source_rating(
        referenced_sources, information_cutoff_utc=u06_fixture.INFORMATION_CUTOFF,
        artifact_created_at_utc=u06_fixture.CREATED,
    )
    scope = build_canonical_ranking_scope(canonical, ranking)
    manifest = build_news_workflow_manifest_v1(
        canonical_universe_snapshot=canonical, canonical_scope=scope,
        ranking_input_snapshot=ranking, model_artifact_path=model_path,
        archive_snapshot=archive, query_snapshot=query, annotation_snapshot=annotation_v1,
        source_rating_snapshot=rating, news_taxonomy_version="synthetic-u08-taxonomy-v1",
        ai_selection_prompt_version="synthetic-u08-prompt-v1",
        cost_risk_rule_version="synthetic-u08-risk-v1",
    )
    paths = {
        "workflow_manifest": project / "inputs" / "workflow_manifest.json",
        "canonical_stock_manifest": stock_manifest_path,
        "canonical_stock_pool": stock_pool_path,
        "canonical_universe": project / "inputs" / "canonical_universe.json",
        "ranking_input": project / "inputs" / "ranking_input.json",
        "model_artifact": model_path,
        "archive_decision": project / "inputs" / "archive_decision.json",
        "news_query": project / "inputs" / "news_query.json",
        "news_annotation": project / "inputs" / "news_annotation.json",
        "source_rating": project / "inputs" / "source_rating.json",
    }
    write_news_workflow_manifest(manifest, paths["workflow_manifest"])
    write_canonical_universe_snapshot(canonical, paths["canonical_universe"])
    write_ranking_input_snapshot(ranking, paths["ranking_input"])
    write_archive_decision_snapshot(archive, paths["archive_decision"])
    write_news_query_snapshot(query, paths["news_query"])
    write_news_decision_annotation_snapshot(annotation_v1, paths["news_annotation"])
    write_source_rating_decision_snapshot(rating, paths["source_rating"])
    request = WorkflowPreparationRequestV1(signal_date="2026-08-24", **{
        f"{key}_path": path for key, path in paths.items()
    })
    return {"project": project, "paths": paths, "request": request, "manifest": manifest,
            "canonical": canonical, "ranking": ranking, "archive": archive, "query": query,
            "annotation_v2": annotation_v2, "annotation_v1": annotation_v1, "rating": rating,
            "scope": scope, "review_packet_path": review_packet_path,
            "annotation_v2_path": annotation_v2_path}


def _bundle_manifest_path(fixture: dict[str, object], output_root: Path) -> Path:
    return output_root / fixture["request"].signal_date / fixture["manifest"].workflow_id / "input_bundle_manifest.json"


def _rewrite_bundle_manifest(path: Path, mutate) -> dict[str, object]:
    mapping = json.loads(path.read_text(encoding="utf-8"))
    mutate(mapping)
    mapping["bundle_hash"] = canonical_sha256({key: value for key, value in mapping.items() if key != "bundle_hash"})
    path.write_text(json.dumps(mapping), encoding="utf-8")
    return mapping


def _snapshot_with_records(
    fixture: dict[str, object], records: tuple[SourceRatingDecisionRecord, ...]
) -> SourceRatingDecisionSnapshotV1:
    original = fixture["rating"]
    payload = {
        "schema_version": original.schema_version,
        "information_cutoff_utc": original.information_cutoff_utc,
        "artifact_created_at_utc": original.artifact_created_at_utc,
        "generation": original.generation,
        "records": [record.to_mapping() for record in records],
    }
    return SourceRatingDecisionSnapshotV1(
        original.schema_version, original.information_cutoff_utc,
        original.artifact_created_at_utc, original.generation, records,
        canonical_sha256(payload),
    )


def _extend_archive_with_unrelated_source(fixture: dict[str, object]):
    occurrence = ArchiveArticleOccurrence(
        identity=PublisherIdentity("unrelated-unrated", "Unrelated Wire", "unrelated wire"),
        publisher="Unrelated Wire", primary_symbol="BETA", related_symbols=(),
        title="Unrelated synthetic article", link="https://fixture.invalid/unrelated-u08",
        published_at_utc=u06_fixture.NOW - timedelta(minutes=20),
        ingested_at_utc=u06_fixture.NOW - timedelta(minutes=15),
    )
    article_key = "unrelated-u08-article"
    observation = ArchiveOccurrenceObservationV1(
        article_key, archive_occurrence_id(article_key, occurrence), occurrence,
        u06_fixture.NOW - timedelta(minutes=10),
    )
    original_archive = fixture["archive"]
    archive = build_archive_decision_snapshot(
        (*original_archive.cutoff_observations, observation),
        article_window_started_at_utc=original_archive.article_window_started_at_utc,
        news_content_cutoff_utc=original_archive.news_content_cutoff_utc,
        collection_frozen_at_utc=original_archive.collection_frozen_at_utc,
        artifact_created_at_utc=original_archive.artifact_created_at_utc,
    )
    query_mapping = fixture["query"].to_mapping()
    query_mapping["archive_decision_snapshot_hash"] = archive.snapshot_hash
    query_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in query_mapping.items() if key != "snapshot_hash"
    })
    query = NewsQuerySnapshotV2.from_mapping(query_mapping)
    annotation_mapping = fixture["annotation_v1"].to_mapping()
    annotation_mapping["archive_decision_snapshot_hash"] = archive.snapshot_hash
    annotation_mapping["query_snapshot_hash"] = query.snapshot_hash
    annotation_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in annotation_mapping.items() if key != "snapshot_hash"
    })
    annotation = NewsDecisionAnnotationSnapshotV1.from_mapping(annotation_mapping)
    return archive, query, annotation


def _build_manifest_with(
    fixture: dict[str, object], *, archive=None, query=None, annotation=None, rating=None,
):
    return build_news_workflow_manifest_v1(
        canonical_universe_snapshot=fixture["canonical"], canonical_scope=fixture["scope"],
        ranking_input_snapshot=fixture["ranking"],
        model_artifact_path=fixture["paths"]["model_artifact"],
        archive_snapshot=archive or fixture["archive"], query_snapshot=query or fixture["query"],
        annotation_snapshot=annotation or fixture["annotation_v1"],
        source_rating_snapshot=rating or fixture["rating"],
        news_taxonomy_version="synthetic-u08-taxonomy-v1",
        ai_selection_prompt_version="synthetic-u08-prompt-v1",
        cost_risk_rule_version="synthetic-u08-risk-v1",
    )


def _roundtrip_forged_v2(
    fixture: dict[str, object], tmp_path: Path, mutate, *, name: str
) -> NewsEventAnnotationSnapshotV2:
    mapping = fixture["annotation_v2"].to_mapping()
    mutate(mapping)
    mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in mapping.items() if key != "snapshot_hash"
    })
    forged = NewsEventAnnotationSnapshotV2.from_mapping(mapping)
    path = tmp_path / f"{name}.json"
    write_news_event_annotation_snapshot(forged, path)
    return read_news_event_annotation_snapshot(path)


def _forge_bound_archive_occurrence(fixture: dict[str, object]):
    bound_occurrence_id = next(
        binding.occurrence_id
        for receipt in fixture["query"].collection_run.records
        for binding in receipt.result_bindings
    )
    observations = []
    for observation in fixture["archive"].cutoff_observations:
        if observation.occurrence_id != bound_occurrence_id:
            observations.append(observation)
            continue
        original = observation.occurrence
        forged = ArchiveArticleOccurrence(
            identity=original.identity, publisher=original.publisher,
            primary_symbol=original.primary_symbol,
            related_symbols=original.related_symbols,
            title=f"{original.title} [FORGED U08 ROUND2]", link=original.link,
            published_at_utc=original.published_at_utc,
            ingested_at_utc=original.ingested_at_utc,
        )
        observations.append(ArchiveOccurrenceObservationV1(
            observation.article_key,
            archive_occurrence_id(observation.article_key, forged),
            forged, observation.seen_at_utc,
        ))
    original_archive = fixture["archive"]
    archive = build_archive_decision_snapshot(
        tuple(observations),
        article_window_started_at_utc=original_archive.article_window_started_at_utc,
        news_content_cutoff_utc=original_archive.news_content_cutoff_utc,
        collection_frozen_at_utc=original_archive.collection_frozen_at_utc,
        artifact_created_at_utc=original_archive.artifact_created_at_utc,
    )
    query_mapping = fixture["query"].to_mapping()
    query_mapping["archive_decision_snapshot_hash"] = archive.snapshot_hash
    query_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in query_mapping.items() if key != "snapshot_hash"
    })
    query = NewsQuerySnapshotV2.from_mapping(query_mapping)
    annotation_mapping = fixture["annotation_v1"].to_mapping()
    annotation_mapping["archive_decision_snapshot_hash"] = archive.snapshot_hash
    annotation_mapping["query_snapshot_hash"] = query.snapshot_hash
    annotation_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in annotation_mapping.items() if key != "snapshot_hash"
    })
    annotation = NewsDecisionAnnotationSnapshotV1.from_mapping(annotation_mapping)
    return archive, query, annotation


def _forge_provider_page_response_sha(fixture: dict[str, object]):
    query_mapping = fixture["query"].to_mapping()
    run_mapping = query_mapping["collection_run"]
    bundle_mapping = run_mapping["provider_audit_bundle"]
    pages = bundle_mapping["pages"]
    assert pages
    pages[0]["response_sha256"] = "f" * 64
    page_hashes_by_query: dict[str, list[str]] = {}
    for page in pages:
        page_hashes_by_query.setdefault(page["query_id"], []).append(canonical_sha256(page))
    for receipt in run_mapping["records"]:
        receipt["page_audit_hashes"] = page_hashes_by_query.get(receipt["query_id"], [])
    bundle_mapping["bundle_hash"] = canonical_sha256({
        key: value for key, value in bundle_mapping.items() if key != "bundle_hash"
    })
    run_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in run_mapping.items() if key != "snapshot_hash"
    })
    query_mapping["collection_run_snapshot_hash"] = run_mapping["snapshot_hash"]
    query_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in query_mapping.items() if key != "snapshot_hash"
    })
    query = NewsQuerySnapshotV2.from_mapping(query_mapping)
    annotation_mapping = fixture["annotation_v1"].to_mapping()
    annotation_mapping["query_snapshot_hash"] = query.snapshot_hash
    annotation_mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in annotation_mapping.items() if key != "snapshot_hash"
    })
    annotation = NewsDecisionAnnotationSnapshotV1.from_mapping(annotation_mapping)
    return query, annotation


def test_v1_manifest_has_exact_ordered_no_default_identity_and_safe_constants(tmp_path):
    fixture = _fixture(tmp_path)
    manifest = fixture["manifest"]

    assert tuple(field.name for field in fields(NewsWorkflowManifestV1)) == MANIFEST_KEYS
    assert all(field.default is field.default_factory for field in fields(NewsWorkflowManifestV1))
    assert tuple(manifest.to_mapping()) == MANIFEST_KEYS
    assert set(workflow_identity_payload(manifest)) == set(MANIFEST_KEYS) - {"workflow_id", "artifact_created_at_utc"}
    assert manifest.workflow_id == canonical_sha256(workflow_identity_payload(manifest))
    assert (manifest.article_lookback_seconds, manifest.query_max_age_seconds) == (259200, 900)
    assert (manifest.execution_enabled, manifest.execution_mode, manifest.max_positions, manifest.model_horizon_days) == (
        False, "paper", 3, 18
    )
    assert load_news_workflow_manifest(fixture["paths"]["workflow_manifest"]) == manifest


def test_v1_manifest_reader_rejects_nonexact_keys_and_self_referential_identity(tmp_path):
    fixture = _fixture(tmp_path)
    mapping = fixture["manifest"].to_mapping()
    mapping["forbidden_bundle_hash"] = "0" * 64
    extra = tmp_path / "extra.json"
    extra.write_text(json.dumps(mapping), encoding="utf-8")
    with pytest.raises(ValueError, match="keys must match exactly"):
        load_news_workflow_manifest(extra)

    mapping = fixture["manifest"].to_mapping()
    mapping["workflow_id"] = canonical_sha256(mapping)
    self_referential = tmp_path / "self-referential.json"
    self_referential.write_text(json.dumps(mapping), encoding="utf-8")
    with pytest.raises(ValueError, match="identity payload"):
        load_news_workflow_manifest(self_referential)


def test_v1_annotation_projection_requires_accepted_v2_and_preserves_only_v1_semantics(tmp_path):
    fixture = _fixture(tmp_path)
    projected = fixture["annotation_v1"]
    source = fixture["annotation_v2"]

    assert isinstance(projected, NewsDecisionAnnotationSnapshotV1)
    assert projected.upstream_review_packet_sha256 == source.review_packet_sha256
    assert projected.upstream_review_approval_hash == canonical_sha256(source.review_approval.to_mapping())
    assert source.review_approval.evidence_hash != source.review_packet_sha256
    assert projected.annotations[0].article_key in {
        article.article_key for article in fixture["archive"].articles
    }
    assert projected.annotations[0].symbol == "ACME-A"
    assert projected.annotations[0].event_type == "G001"
    assert not hasattr(projected.annotations[0], "event_cluster_id")
    assert read_news_decision_annotation_snapshot(fixture["paths"]["news_annotation"]) == projected

    pending_mapping = source.to_mapping()
    pending_mapping["review_approval"]["status"] = "PENDING"
    pending_mapping["snapshot_hash"] = canonical_sha256(
        {key: value for key, value in pending_mapping.items() if key != "snapshot_hash"}
    )
    pending = NewsEventAnnotationSnapshotV2.from_mapping(pending_mapping)
    with pytest.raises(ValueError, match="ACCEPTED|accepted"):
        build_news_decision_annotation_snapshot_v1(
            pending, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
        )

    legacy = tmp_path / "legacy-unversioned-annotation.json"
    legacy.write_text(json.dumps({"annotations": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="keys must match exactly"):
        read_news_decision_annotation_snapshot(legacy)


def test_real_u06_file_roundtrip_projects_distinct_approval_and_packet_hashes(tmp_path):
    fixture = _fixture(tmp_path)
    accepted = read_news_event_annotation_snapshot(fixture["annotation_v2_path"])

    assert accepted.review_approval.status == "ACCEPTED"
    assert accepted.review_approval.evidence_hash != accepted.review_packet_sha256
    projected = build_news_decision_annotation_snapshot_v1(
        accepted, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
    )
    assert projected.upstream_review_packet_sha256 == accepted.review_packet_sha256
    assert projected.upstream_review_approval_hash == canonical_sha256(
        accepted.review_approval.to_mapping()
    )
    assert projected.archive_decision_snapshot_hash == fixture["archive"].snapshot_hash
    assert projected.query_snapshot_hash == fixture["query"].snapshot_hash

    other_archive, other_query, _ = _extend_archive_with_unrelated_source(fixture)
    with pytest.raises(ValueError, match="archive decision identity"):
        build_news_decision_annotation_snapshot_v1(
            accepted, archive_snapshot=other_archive, query_snapshot=fixture["query"]
        )
    with pytest.raises(ValueError, match="query identity|query/archive"):
        build_news_decision_annotation_snapshot_v1(
            accepted, archive_snapshot=fixture["archive"], query_snapshot=other_query
        )


@pytest.mark.parametrize(
    "reviewer_id",
    ["model:forged-reviewer", "provider:forged-reviewer", "external-model:forged", "human:"],
)
def test_v1_projection_rejects_file_roundtripped_noncanonical_human_reviewer(
    tmp_path, reviewer_id
):
    fixture = _fixture(tmp_path)
    forged = _roundtrip_forged_v2(
        fixture, tmp_path,
        lambda mapping: mapping["review_approval"].update(reviewer_id=reviewer_id),
        name=f"forged-reviewer-{reviewer_id.replace(':', '-')}",
    )

    with pytest.raises(ValueError, match="canonical human reviewer"):
        build_news_decision_annotation_snapshot_v1(
            forged, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
        )


@pytest.mark.parametrize("hash_field", ["rubric_hash", "evidence_hash"])
def test_v1_projection_rejects_outer_self_consistent_zero_approval_hash(
    tmp_path, hash_field
):
    fixture = _fixture(tmp_path)
    forged = _roundtrip_forged_v2(
        fixture, tmp_path,
        lambda mapping: mapping["review_approval"].update({hash_field: "0" * 64}),
        name=f"forged-zero-{hash_field}",
    )

    with pytest.raises(ValueError, match="non-zero.*hash"):
        build_news_decision_annotation_snapshot_v1(
            forged, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
        )


def test_v1_projection_rejects_outer_self_consistent_collapsed_fake_hashes(tmp_path):
    fixture = _fixture(tmp_path)

    def collapse_hashes(mapping):
        mapping["review_approval"]["rubric_hash"] = "f" * 64
        mapping["review_approval"]["evidence_hash"] = "f" * 64
        mapping["review_packet_sha256"] = "f" * 64

    forged = _roundtrip_forged_v2(
        fixture, tmp_path, collapse_hashes, name="forged-collapsed-hashes"
    )
    with pytest.raises(ValueError, match="non-zero distinct.*hash"):
        build_news_decision_annotation_snapshot_v1(
            forged, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
        )


def test_v1_projection_replays_review_time_order_even_for_in_memory_tamper(tmp_path):
    fixture = _fixture(tmp_path)
    accepted = fixture["annotation_v2"]
    object.__setattr__(
        accepted.review_approval, "reviewed_at_utc",
        accepted.review_completed_at_utc + timedelta(seconds=1),
    )

    with pytest.raises(ValueError, match="review time order"):
        build_news_decision_annotation_snapshot_v1(
            accepted, archive_snapshot=fixture["archive"], query_snapshot=fixture["query"]
        )


def test_source_rating_coverage_ignores_unreferenced_archive_source(tmp_path):
    fixture = _fixture(tmp_path)
    archive, query, annotation = _extend_archive_with_unrelated_source(fixture)

    assert "unrelated-unrated" not in {record.source_id for record in fixture["rating"].records}
    manifest = _build_manifest_with(
        fixture, archive=archive, query=query, annotation=annotation,
    )
    assert manifest.archive_decision_snapshot_hash == archive.snapshot_hash


def test_source_rating_coverage_rejects_unrated_referenced_article_source(tmp_path):
    fixture = _fixture(tmp_path)
    missing = _snapshot_with_records(fixture, ())

    with pytest.raises(ValueError, match="cover.*evidence source|referenced.*source"):
        _build_manifest_with(fixture, rating=missing)


def test_manifest_rejects_annotation_article_absent_from_archive(tmp_path):
    fixture = _fixture(tmp_path)
    mapping = fixture["annotation_v1"].to_mapping()
    for item in mapping["annotations"]:
        item["article_key"] = "missing-from-archive"
    mapping["snapshot_hash"] = canonical_sha256({
        key: value for key, value in mapping.items() if key != "snapshot_hash"
    })
    annotation = NewsDecisionAnnotationSnapshotV1.from_mapping(mapping)

    with pytest.raises(ValueError, match="annotation article.*archive"):
        _build_manifest_with(fixture, annotation=annotation)


def test_manifest_replays_provider_audit_receipt_binding_against_archive_occurrence(tmp_path):
    fixture = _fixture(tmp_path)
    archive, query, annotation = _forge_bound_archive_occurrence(fixture)

    with pytest.raises(ValueError, match="bound occurrence|provider result.*archive"):
        _build_manifest_with(
            fixture, archive=archive, query=query, annotation=annotation,
        )


def test_manifest_rejects_cascade_rehashed_provider_page_response_sha_tamper(tmp_path):
    fixture = _fixture(tmp_path)
    query, annotation = _forge_provider_page_response_sha(fixture)

    with pytest.raises(ValueError, match="response hash|provider audit"):
        _build_manifest_with(fixture, query=query, annotation=annotation)


@pytest.mark.parametrize(
    ("owner", "field_name", "bad_value"),
    [
        ("ranking", "market_timezone", "UTC"),
        ("ranking", "regular_session_close_local", "15:59:59"),
        ("ranking", "feature_pipeline_version", "synthetic-wrong-feature-pipeline"),
        ("config", "horizon_days", 17),
        ("config", "with_chronos", True),
        ("config", "with_overlays", True),
    ],
)
def test_manifest_boundary_explicitly_rejects_nonfrozen_ranking_contract(
    tmp_path, owner, field_name, bad_value
):
    fixture = _fixture(tmp_path)
    target = fixture["ranking"] if owner == "ranking" else fixture["ranking"].resolved_config
    object.__setattr__(target, field_name, bad_value)

    with pytest.raises(ValueError, match="workflow manifest ranking contract"):
        verify_news_workflow_inputs_v1(
            fixture["manifest"], canonical_universe_snapshot=fixture["canonical"],
            canonical_scope=fixture["scope"], ranking_input_snapshot=fixture["ranking"],
            model_artifact_path=fixture["paths"]["model_artifact"],
            archive_snapshot=fixture["archive"], query_snapshot=fixture["query"],
            annotation_snapshot=fixture["annotation_v1"],
            source_rating_snapshot=fixture["rating"],
        )


def test_canonical_scope_is_ordered_exclusion_projection_and_contextually_binds_manifest(tmp_path):
    fixture = _fixture(tmp_path)
    scope = fixture["scope"]

    assert isinstance(scope, CanonicalRankingScope)
    assert scope.canonical_symbols == ("ACME-A", "ACME-B", "BETA")
    assert scope.rankable_symbols == ("ACME-A", "ACME-B")
    verify_canonical_ranking_scope(scope, manifest=None, ranking_input_snapshot=fixture["ranking"])
    verify_canonical_ranking_scope(scope, manifest=fixture["manifest"], ranking_input_snapshot=fixture["ranking"])

    with pytest.raises(ValueError, match="rankable"):
        verify_canonical_ranking_scope(
            replace(scope, rankable_symbols=("ACME-A", "BETA")),
            manifest=None, ranking_input_snapshot=fixture["ranking"],
        )


def test_exact_ten_bundle_is_whole_directory_immutable_and_replays_after_source_deletion(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    result = prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    final = output_root / "2026-08-24" / fixture["manifest"].workflow_id

    assert tuple(result.input_file_names) == INPUT_KEYS
    assert set(path.name for path in (final / "inputs").iterdir()) == set(result.input_file_names.values())
    assert (final / "input_bundle_manifest.json").is_file()
    for key in INPUT_KEYS:
        copied = final / "inputs" / result.input_file_names[key]
        assert file_sha256(copied) == result.input_sha256[key]

    before = {path.relative_to(final).as_posix(): path.read_bytes() for path in final.rglob("*") if path.is_file()}
    with pytest.raises(FileExistsError):
        prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    after = {path.relative_to(final).as_posix(): path.read_bytes() for path in final.rglob("*") if path.is_file()}
    assert after == before

    shutil.rmtree(fixture["project"])
    restored = read_workflow_input_bundle_manifest(final / "input_bundle_manifest.json")
    assert verify_workflow_input_bundle(final / "input_bundle_manifest.json") == restored


def test_bundle_hash_tamper_is_rejected(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    mapping = json.loads(manifest_path.read_text(encoding="utf-8"))
    mapping["bundle_hash"] = "0" * 64
    manifest_path.write_text(json.dumps(mapping), encoding="utf-8")

    with pytest.raises(ValueError, match="bundle_hash|bundle hash"):
        verify_workflow_input_bundle(manifest_path)


@pytest.mark.parametrize("input_key", INPUT_KEYS)
def test_each_bundle_raw_input_hash_tamper_is_rejected(tmp_path, input_key):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    bundle = prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    target = manifest_path.parent / "inputs" / bundle.input_file_names[input_key]
    target.write_bytes(target.read_bytes() + b"SYNTHETIC_TEST_TAMPER")

    with pytest.raises(ValueError, match=f"raw SHA-256.*{input_key}"):
        verify_workflow_input_bundle(manifest_path)


def test_bundle_replay_rejects_persistent_mutation_after_contextual_verification(
    tmp_path, monkeypatch
):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    bundle = prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    ranking_path = manifest_path.parent / "inputs" / bundle.input_file_names["ranking_input"]
    import pulsestock.news.workflow_prepare as module

    original = module._read_and_verify_sources

    def verify_then_mutate(paths, raw, *, original_manifest_path):
        result = original(paths, raw, original_manifest_path=original_manifest_path)
        ranking_path.write_bytes(ranking_path.read_bytes() + b"SYNTHETIC_POST_CONTEXT_MUTATION")
        return result

    monkeypatch.setattr(module, "_read_and_verify_sources", verify_then_mutate)
    with pytest.raises(ValueError, match="changed during bundle replay"):
        verify_workflow_input_bundle(manifest_path)


def test_bundle_replay_rejects_root_manifest_mutation_during_contextual_read(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    import pulsestock.news.workflow_prepare as module

    original = module._read_and_verify_sources

    def verify_then_mutate(paths, raw, *, original_manifest_path):
        result = original(paths, raw, original_manifest_path=original_manifest_path)
        manifest_path.write_bytes(manifest_path.read_bytes() + b" ")
        return result

    monkeypatch.setattr(module, "_read_and_verify_sources", verify_then_mutate)
    with pytest.raises(ValueError, match="bundle manifest changed during replay"):
        verify_workflow_input_bundle(manifest_path)


def test_bundle_replay_parses_captured_raw_not_temporary_swap_bytes(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    bundle = prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    ranking_path = manifest_path.parent / "inputs" / bundle.input_file_names["ranking_input"]
    valid = ranking_path.read_bytes()
    invalid = b'{"schema_version":"invalid-ranking-captured-raw"}'
    ranking_path.write_bytes(invalid)
    _rewrite_bundle_manifest(
        manifest_path,
        lambda mapping: mapping["input_sha256"].update(
            ranking_input=hashlib.sha256(invalid).hexdigest()
        ),
    )
    import pulsestock.ranking_scope as ranking_module

    original = ranking_module.read_ranking_input_snapshot
    calls = 0

    def swap_valid_only_for_reader(path):
        nonlocal calls
        calls += 1
        ranking_path.write_bytes(valid)
        try:
            return original(path)
        finally:
            ranking_path.write_bytes(invalid)

    monkeypatch.setattr(
        ranking_module, "read_ranking_input_snapshot", swap_valid_only_for_reader
    )
    with pytest.raises(ValueError, match="ranking|keys must match exactly"):
        verify_workflow_input_bundle(manifest_path)
    assert calls == 0


def test_prepare_parses_captured_raw_and_never_publishes_temporary_swap(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    ranking_path = fixture["paths"]["ranking_input"]
    valid = ranking_path.read_bytes()
    invalid = b'{"schema_version":"invalid-ranking-captured-raw"}'
    ranking_path.write_bytes(invalid)
    import pulsestock.ranking_scope as ranking_module

    original = ranking_module.read_ranking_input_snapshot
    calls = 0

    def swap_valid_only_for_reader(path):
        nonlocal calls
        calls += 1
        ranking_path.write_bytes(valid)
        try:
            return original(path)
        finally:
            ranking_path.write_bytes(invalid)

    monkeypatch.setattr(
        ranking_module, "read_ranking_input_snapshot", swap_valid_only_for_reader
    )
    with pytest.raises(ValueError, match="ranking|keys must match exactly"):
        prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    assert calls == 0
    assert not _bundle_manifest_path(fixture, output_root).parent.exists()


@pytest.mark.parametrize("late_location", ["root", "inputs"])
def test_bundle_replay_reenumerates_exact_layout_after_context(
    tmp_path, monkeypatch, late_location
):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    import pulsestock.news.workflow_prepare as module

    original = module._read_and_verify_sources

    def verify_then_add_extra(paths, raw, *, original_manifest_path):
        result = original(paths, raw, original_manifest_path=original_manifest_path)
        parent = manifest_path.parent if late_location == "root" else manifest_path.parent / "inputs"
        (parent / "late-context-extra").write_bytes(b"SYNTHETIC_LATE_EXTRA")
        return result

    monkeypatch.setattr(module, "_read_and_verify_sources", verify_then_add_extra)
    with pytest.raises(ValueError, match="exact root layout|exact ten"):
        verify_workflow_input_bundle(manifest_path)


def test_prepare_rejects_model_raw_sha_drift_without_publishing(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    fixture["paths"]["model_artifact"].write_bytes(b"SYNTHETIC_TEST_MODEL_DRIFT")

    with pytest.raises(ValueError, match="model raw SHA-256"):
        prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    assert not _bundle_manifest_path(fixture, output_root).parent.exists()


@pytest.mark.parametrize("identity_kind", ["workflow", "signal"])
def test_bundle_reader_rejects_wrong_workflow_or_signal_directory_identity(tmp_path, identity_kind):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    original_root = _bundle_manifest_path(fixture, output_root).parent
    if identity_kind == "workflow":
        wrong_root = output_root / fixture["request"].signal_date / ("0" * 64)
    else:
        wrong_root = output_root / "2026-08-23" / fixture["manifest"].workflow_id
    wrong_root.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(original_root, wrong_root)

    with pytest.raises(ValueError, match="directory identity"):
        verify_workflow_input_bundle(wrong_root / "input_bundle_manifest.json")


@pytest.mark.parametrize("extra_kind", ["file", "directory"])
def test_bundle_reader_rejects_extra_file_or_directory(tmp_path, extra_kind):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    extra = manifest_path.parent / "inputs" / "unexpected"
    if extra_kind == "file":
        extra.write_bytes(b"SYNTHETIC_TEST_EXTRA")
    else:
        extra.mkdir()

    with pytest.raises(ValueError, match="exact ten"):
        verify_workflow_input_bundle(manifest_path)


@pytest.mark.parametrize("extra_kind", ["file", "directory"])
def test_bundle_reader_rejects_extra_root_file_or_directory(tmp_path, extra_kind):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    extra = manifest_path.parent / "unexpected-root-entry"
    if extra_kind == "file":
        extra.write_bytes(b"SYNTHETIC_TEST_ROOT_EXTRA")
    else:
        extra.mkdir()

    with pytest.raises(ValueError, match="exact root layout"):
        verify_workflow_input_bundle(manifest_path)


@pytest.mark.parametrize("bad_name", ["../escape.json", "/absolute/escape.json", "input_bundle_manifest.json"])
def test_bundle_reader_rejects_parent_absolute_and_reserved_names_without_symlink_privilege(
    tmp_path, bad_name
):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    _rewrite_bundle_manifest(
        manifest_path,
        lambda mapping: mapping["input_file_names"].update(workflow_manifest=bad_name),
    )

    with pytest.raises(ValueError, match="input name|bundle-local|basename|reserved"):
        verify_workflow_input_bundle(manifest_path)


def test_bundle_reader_rejects_manifest_symlink_when_platform_supports_it(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    real_manifest = _bundle_manifest_path(fixture, output_root)
    link_root = tmp_path / "linked-bundle"
    link_root.mkdir()
    linked_manifest = link_root / "input_bundle_manifest.json"
    try:
        linked_manifest.symlink_to(real_manifest)
    except OSError as exc:
        pytest.skip(f"manifest symlinks are unavailable: {exc}")

    with pytest.raises(ValueError, match="regular file"):
        verify_workflow_input_bundle(linked_manifest)


def test_bundle_reader_rejects_inputs_directory_escape_when_platform_supports_it(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)
    inputs = manifest_path.parent / "inputs"
    external = tmp_path / "external-inputs"
    inputs.rename(external)
    try:
        inputs.symlink_to(external, target_is_directory=True)
    except OSError as exc:
        external.rename(inputs)
        pytest.skip(f"directory symlinks are unavailable: {exc}")

    with pytest.raises(ValueError, match="escapes workflow root|regular directory"):
        verify_workflow_input_bundle(manifest_path)


@pytest.mark.parametrize("schema_mutation", ["wrong-version", "extra-key"])
def test_bundle_reader_enforces_strict_v1_schema(tmp_path, schema_mutation):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = _bundle_manifest_path(fixture, output_root)

    def mutate(mapping):
        if schema_mutation == "wrong-version":
            mapping["schema_version"] = "workflow-input-bundle-v2"
        else:
            mapping["legacy_compatibility"] = True

    _rewrite_bundle_manifest(manifest_path, mutate)
    with pytest.raises(ValueError, match="schema_version|keys must match exactly"):
        read_workflow_input_bundle_manifest(manifest_path)


def test_source_mutation_after_contextual_verification_never_publishes_final(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    import pulsestock.news.workflow_prepare as module

    original = module._read_and_verify_sources

    def verify_then_mutate(paths, raw, *, original_manifest_path):
        result = original(paths, raw, original_manifest_path=original_manifest_path)
        paths["model_artifact"].write_bytes(b"SYNTHETIC_TEST_MUTATED_BEFORE_PUBLISH")
        return result

    monkeypatch.setattr(module, "_read_and_verify_sources", verify_then_mutate)
    with pytest.raises(ValueError, match="changed during contextual verification"):
        prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    assert not _bundle_manifest_path(fixture, output_root).parent.exists()


def test_source_mutation_during_staging_never_publishes_final(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    import pulsestock.news.workflow_prepare as module

    original = module.write_new_immutable_file
    calls = 0

    def copy_then_mutate_source(path, data):
        nonlocal calls
        result = original(path, data)
        calls += 1
        if calls == len(INPUT_KEYS):
            fixture["paths"]["model_artifact"].write_bytes(
                b"SYNTHETIC_TEST_MUTATED_DURING_STAGING"
            )
        return result

    monkeypatch.setattr(module, "write_new_immutable_file", copy_then_mutate_source)
    with pytest.raises(ValueError, match="changed before bundle publication"):
        prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    assert not _bundle_manifest_path(fixture, output_root).parent.exists()


def test_prepare_rejects_duplicate_basename_release_escape_and_noncanonical_path_segments(tmp_path):
    fixture = _fixture(tmp_path)
    duplicate = replace(
        fixture["request"], source_rating_path=fixture["paths"]["news_annotation"]
    )
    with pytest.raises(ValueError, match="duplicate|basename"):
        prepare_news_workflow_inputs(duplicate, output_root=tmp_path / "duplicate")

    with pytest.raises(ValueError, match="YYYY-MM-DD|signal_date"):
        prepare_news_workflow_inputs(
            replace(fixture["request"], signal_date="2026-8-24"), output_root=tmp_path / "date"
        )

    manifest = json.loads(fixture["paths"]["canonical_stock_manifest"].read_text(encoding="utf-8"))
    manifest["canonical_artifacts"]["stock_pool"] = "outside.parquet"
    escaped = fixture["project"] / "data" / "stocks" / "escaped_manifest.json"
    escaped.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(ValueError, match="release directory"):
        prepare_news_workflow_inputs(
            replace(fixture["request"], canonical_stock_manifest_path=escaped),
            output_root=tmp_path / "escape",
        )


def test_bundle_reader_rejects_containment_escape_even_with_rehashed_manifest(tmp_path):
    fixture = _fixture(tmp_path)
    output_root = tmp_path / "bundles"
    prepare_news_workflow_inputs(fixture["request"], output_root=output_root)
    manifest_path = output_root / "2026-08-24" / fixture["manifest"].workflow_id / "input_bundle_manifest.json"
    mapping = json.loads(manifest_path.read_text(encoding="utf-8"))
    mapping["input_file_names"]["workflow_manifest"] = "../workflow_manifest.json"
    mapping["bundle_hash"] = canonical_sha256({key: value for key, value in mapping.items() if key != "bundle_hash"})
    manifest_path.write_text(json.dumps(mapping), encoding="utf-8")

    with pytest.raises(ValueError, match="input name|bundle-local|basename"):
        verify_workflow_input_bundle(manifest_path)


def test_prepare_rejects_symlinked_source_before_opening_it(tmp_path):
    fixture = _fixture(tmp_path)
    link = fixture["project"] / "inputs" / "linked_model.bin"
    try:
        link.symlink_to(fixture["paths"]["model_artifact"])
    except OSError as exc:
        pytest.skip(f"file symlinks are unavailable: {exc}")
    with pytest.raises(ValueError, match="symlink"):
        prepare_news_workflow_inputs(
            replace(fixture["request"], model_artifact_path=link),
            output_root=tmp_path / "symlink",
        )


def test_prepare_interruption_and_two_writer_race_never_publish_partial_or_modify_winner(tmp_path, monkeypatch):
    fixture = _fixture(tmp_path)
    import pulsestock.news.workflow_prepare as module

    original = module.write_new_immutable_file
    calls = 0

    def interrupt(path, data):
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("SYNTHETIC_TEST interruption")
        return original(path, data)

    monkeypatch.setattr(module, "write_new_immutable_file", interrupt)
    interrupted_root = tmp_path / "interrupted"
    with pytest.raises(OSError, match="interruption"):
        prepare_news_workflow_inputs(fixture["request"], output_root=interrupted_root)
    assert not (interrupted_root / "2026-08-24" / fixture["manifest"].workflow_id).exists()

    monkeypatch.setattr(module, "write_new_immutable_file", original)
    race_root = tmp_path / "race"
    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(prepare_news_workflow_inputs, fixture["request"], output_root=race_root) for _ in range(2)]
    outcomes = []
    for future in futures:
        try:
            outcomes.append(("ok", future.result()))
        except FileExistsError as exc:
            outcomes.append(("exists", exc))
    assert [kind for kind, _ in outcomes].count("ok") == 1
    assert [kind for kind, _ in outcomes].count("exists") == 1
    final_manifest = race_root / "2026-08-24" / fixture["manifest"].workflow_id / "input_bundle_manifest.json"
    assert verify_workflow_input_bundle(final_manifest).workflow_id == fixture["manifest"].workflow_id
    assert not list((race_root / "2026-08-24").glob(".*.staging"))
