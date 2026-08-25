"""Sole owner of V1 workflow identity construction and contextual verification."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
import json
import os
from pathlib import Path

from .workflow_contracts import (
    NEWS_WORKFLOW_MANIFEST_V1_KEYS,
    WORKFLOW_IDENTITY_V1_KEYS,
    NewsWorkflowManifestV1,
)
from .workflow_primitives import canonical_json_bytes, canonical_sha256, file_sha256


_ARTICLE_LOOKBACK_SECONDS = 259200
_QUERY_MAX_AGE_SECONDS = 900
_MARKET_TIMEZONE = "America/New_York"
_REGULAR_SESSION_CLOSE_LOCAL = "16:00:00"
_FEATURE_PIPELINE_VERSION = "h18-feature-pipeline-v1"


def _verify_frozen_ranking_contract(ranking_input_snapshot: object) -> None:
    """Fail closed at the manifest boundary before delegating to U07 replay."""

    expected = {
        "market_timezone": _MARKET_TIMEZONE,
        "regular_session_close_local": _REGULAR_SESSION_CLOSE_LOCAL,
        "feature_pipeline_version": _FEATURE_PIPELINE_VERSION,
    }
    mismatches = [
        name for name, frozen_value in expected.items()
        if getattr(ranking_input_snapshot, name, None) != frozen_value
    ]
    resolved_config = getattr(ranking_input_snapshot, "resolved_config", None)
    config_expected = {
        "horizon_days": 18,
        "with_chronos": False,
        "with_overlays": False,
    }
    mismatches.extend(
        f"resolved_config.{name}"
        for name, frozen_value in config_expected.items()
        if getattr(resolved_config, name, None) != frozen_value
    )
    if mismatches:
        raise ValueError(
            f"workflow manifest ranking contract is not frozen: {mismatches}"
        )


def workflow_identity_payload(manifest: NewsWorkflowManifestV1) -> dict[str, object]:
    """Return the exact non-self-referential V1 workflow identity payload."""

    if not isinstance(manifest, NewsWorkflowManifestV1):
        raise TypeError("manifest must be NewsWorkflowManifestV1")
    mapping = manifest.to_mapping()
    return {key: mapping[key] for key in WORKFLOW_IDENTITY_V1_KEYS}


def _verify_provider_archive_bindings(
    query_snapshot: object,
    archive_snapshot: object,
    canonical_universe_snapshot: object,
) -> None:
    """Replay U05 frozen binding fields without re-resolving publisher aliases.

    The exact-ten V1 bundle does not carry the authoritative alias mapping.
    U05 owns alias resolution; this boundary therefore verifies the frozen
    receipt publisher identity against the frozen archive identity and replays
    every other provider-audit/article/occurrence field available locally.
    """

    from .bounded_provider import (
        NewsQueryDefinitionV1,
        ProviderAuditBundleV1,
        _request_for,
        _verified_result_hash,
        verify_provider_audit_bundle,
    )
    from .event_types import NewsQueryStatus
    from .query_receipts import _parse_utc

    run = query_snapshot.collection_run
    capability = run.provider_capability
    start = run.article_window_started_at_utc
    cutoff = run.news_content_cutoff_utc
    rows_by_symbol = {row.symbol: row for row in canonical_universe_snapshot.rows}
    occurrences = {
        occurrence.occurrence_id: occurrence
        for article in archive_snapshot.articles
        for occurrence in article.occurrences
    }
    bound_occurrence_ids = {
        binding.occurrence_id
        for receipt in run.records
        for binding in receipt.result_bindings
    }
    if not bound_occurrence_ids.issubset(occurrences):
        raise ValueError("archive snapshot omits a bound occurrence")

    pages_by_hash = {
        page.page_audit_hash: page for page in run.provider_audit_bundle.pages
    }
    if len(pages_by_hash) != len(run.provider_audit_bundle.pages):
        raise ValueError("provider audit page hashes must be globally unique")

    for receipt in run.records:
        if receipt.query_kind == "SYMBOL_DIRECT":
            row = rows_by_symbol.get(receipt.symbol)
            if row is None or receipt.query_id != f"SYMBOL_DIRECT:{row.symbol}":
                raise ValueError("direct receipt does not bind a canonical symbol query")
            definition = NewsQueryDefinitionV1(
                query_id=receipt.query_id,
                query_kind=receipt.query_kind,
                symbol=row.symbol,
                issuer_id=row.issuer_id,
                cik=row.cik,
                rule_ids=(),
                query_text=f'"{row.symbol}" AND "{row.issuer_name}"',
                event_discovery_query_catalog_hash=run.event_discovery_query_catalog_hash,
            )
        else:
            # The exact-ten bundle carries the catalog hash but not the U03
            # catalog body.  Reconstruct the exact frozen receipt definition;
            # catalog authorization remains an upstream U05 trust boundary.
            definition = NewsQueryDefinitionV1(
                query_id=receipt.query_id,
                query_kind=receipt.query_kind,
                symbol=None,
                issuer_id=None,
                cik=None,
                rule_ids=receipt.rule_ids,
                query_text=receipt.query_text,
                event_discovery_query_catalog_hash=run.event_discovery_query_catalog_hash,
            )
        if (
            receipt.query_id,
            receipt.query_kind,
            receipt.symbol,
            receipt.rule_ids,
            receipt.query_text,
            receipt.query_definition_hash,
        ) != (
            definition.query_id,
            definition.query_kind,
            definition.symbol,
            definition.rule_ids,
            definition.query_text,
            definition.query_definition_hash,
        ):
            raise ValueError("receipt does not match its reconstructed query definition")

        try:
            receipt_pages = tuple(pages_by_hash[item] for item in receipt.page_audit_hashes)
        except KeyError as exc:
            raise ValueError("receipt does not bind its exact provider audit page") from exc
        if receipt.query_started_at_utc is not None and (
            receipt.completed_at_utc is None
            or run.run_started_at_utc is None
            or not run.run_started_at_utc
            <= receipt.query_started_at_utc
            <= receipt.completed_at_utc
            <= run.run_completed_at_utc
            or (receipt_pages and receipt.query_started_at_utc > receipt_pages[0].requested_at_utc)
            or (receipt_pages and receipt.completed_at_utc < receipt_pages[-1].completed_at_utc)
        ):
            raise ValueError("receipt attempt times fall outside provider page/run bounds")

        receipt_articles: dict[str, Mapping[str, object]] = {}
        receipt_provider_hash_order: list[str] = []
        seen_responses: set[str] = set()
        seen_results: set[str] = set()
        partial_total: int | None = None
        failure_page_seen = False
        for index, page in enumerate(receipt_pages, start=1):
            envelope = page.normalized_response_envelope
            if (
                isinstance(page.page_number, bool)
                or not isinstance(page.page_number, int)
                or not isinstance(page.terminal_page, bool)
                or isinstance(page.http_status, bool)
                or not isinstance(page.http_status, int)
                or not 0 <= page.http_status <= 599
                or page.query_id != receipt.query_id
                or page.page_number != index
                or dict(page.request_without_secret) != _request_for(definition, start, cutoff, index)
                or page.requested_at_utc > page.completed_at_utc
                or run.run_started_at_utc is None
                or page.requested_at_utc < run.run_started_at_utc
                or page.completed_at_utc > run.run_completed_at_utc
            ):
                raise ValueError("provider page falls outside definition/run context")
            if set(envelope) != {"status", "totalResults", "articles"}:
                raise ValueError("provider audit envelope keys are invalid")
            if page.response_sha256 != canonical_sha256(dict(envelope)):
                raise ValueError("provider audit response hash does not match envelope")
            if page.response_sha256 in seen_responses:
                raise ValueError("provider receipt repeats a response")
            seen_responses.add(page.response_sha256)
            articles = envelope["articles"]
            if not isinstance(articles, list):
                raise ValueError("provider audit articles must be a list")
            if envelope["status"] == "FAILED":
                if (
                    failure_page_seen
                    or index != len(receipt_pages)
                    or dict(envelope)
                    != {"status": "FAILED", "totalResults": None, "articles": []}
                    or page.provider_total_results is not None
                    or page.ordered_provider_result_hashes
                    or page.terminal_page
                ):
                    raise ValueError("sanitized provider failure page is contradictory")
                failure_page_seen = True
                continue
            page_total = envelope["totalResults"]
            if (
                failure_page_seen
                or envelope["status"] != "ok"
                or page.http_status != 200
                or isinstance(page_total, bool)
                or not isinstance(page_total, int)
                or page_total < 0
                or page.provider_total_results != page_total
                or len(articles) > 100
            ):
                raise ValueError("provider success page envelope/status/http/total is invalid")
            if partial_total is None:
                partial_total = page_total
            elif partial_total != page_total:
                raise ValueError("provider totalResults changes across pages")
            reconstructed = tuple(
                _verified_result_hash(article, capability.adapter_version, start, cutoff)
                for article in articles
            )
            if (
                reconstructed != page.ordered_provider_result_hashes
                or any(item in seen_results for item in reconstructed)
            ):
                raise ValueError("provider page result hashes/order/uniqueness are invalid")
            seen_results.update(reconstructed)
            for provider_hash, article in zip(
                reconstructed, articles, strict=True
            ):
                receipt_provider_hash_order.append(provider_hash)
                if not isinstance(article, Mapping):
                    raise ValueError("provider audit article is invalid")
                prior = receipt_articles.setdefault(provider_hash, article)
                if dict(prior) != dict(article):
                    raise ValueError("receipt provider result hash has conflicting articles")

        if receipt.status in {
            NewsQueryStatus.COMPLETE_WITH_NEWS,
            NewsQueryStatus.COMPLETE_NO_NEWS,
        }:
            audit_payload = {
                "schema_version": "provider-audit-bundle-v1",
                "origin": capability.origin,
                "capability_snapshot_hash": capability.snapshot_hash,
                "pages": [page.to_mapping() for page in receipt_pages],
            }
            verify_provider_audit_bundle(
                ProviderAuditBundleV1(
                    schema_version="provider-audit-bundle-v1",
                    origin=capability.origin,
                    capability_snapshot_hash=capability.snapshot_hash,
                    pages=receipt_pages,
                    bundle_hash=canonical_sha256(audit_payload),
                ),
                capability,
                definition=definition,
                window_started_at_utc=start,
                content_cutoff_utc=cutoff,
                expected_origin=capability.origin,
            )
            if tuple(receipt_provider_hash_order) != tuple(
                binding.provider_result_hash for binding in receipt.result_bindings
            ):
                raise ValueError("receipt binding order does not match provider results")
            if (
                receipt.provider_total_results != len(receipt_provider_hash_order)
                or receipt.returned_result_count != len(receipt_provider_hash_order)
            ):
                raise ValueError("complete receipt counts do not match provider results")
        elif receipt.status is NewsQueryStatus.FAILED and receipt_pages:
            deadline_continuation = (
                receipt.error_code == "DEADLINE_EXCEEDED"
                and receipt.completed_at_utc is not None
                and receipt.completed_at_utc >= run.deadline_utc
                and not failure_page_seen
            )
            success_pages = receipt_pages[:-1] if failure_page_seen else receipt_pages
            if any(
                len(page.normalized_response_envelope["articles"]) != 100
                or page.terminal_page
                for page in success_pages
            ):
                raise ValueError("failed receipt contains terminal or partial success evidence")
            if not failure_page_seen and not deadline_continuation:
                raise ValueError("failed receipt lacks its terminal failure/deadline evidence")
            if failure_page_seen:
                failure_status = receipt_pages[-1].http_status
                if failure_status == 0:
                    allowed_errors = {
                        "REQUEST_TIMEOUT", "TRANSPORT_ERROR", "HTTP_INVALID",
                        "DEADLINE_EXCEEDED",
                    }
                elif 200 <= failure_status < 300:
                    allowed_errors = {
                        "MALFORMED_RESPONSE", "DEADLINE_EXCEEDED",
                        "DUPLICATE_RESPONSE", "RESULT_CAP_EXHAUSTED",
                        "TOTAL_RESULTS_CHANGED", "EMPTY_INTERMEDIATE_PAGE",
                        "PAGE_GAP", "DUPLICATE_RESULT", "CONTENT_WINDOW_VIOLATION",
                    }
                else:
                    allowed_errors = {
                        f"HTTP_{failure_status}", "DEADLINE_EXCEEDED",
                    }
                if receipt.error_code not in allowed_errors:
                    raise ValueError(
                        "failed receipt error code does not match provider HTTP evidence"
                    )
        elif receipt.status is not NewsQueryStatus.FAILED:
            raise ValueError("receipt status is not valid at the workflow boundary")

        for binding in receipt.result_bindings:
            article = receipt_articles.get(binding.provider_result_hash)
            if article is None:
                raise ValueError("receipt binding omits its exact provider audit article")
            occurrence = occurrences[binding.occurrence_id]
            publisher = occurrence.publisher_identity
            if (
                _verified_result_hash(
                    article,
                    run.provider_capability.adapter_version,
                    run.article_window_started_at_utc,
                    run.news_content_cutoff_utc,
                ) != binding.provider_result_hash
                or article.get("providerResultId") != binding.provider_result_id
                or publisher.source_id != binding.publisher_source_id
                or publisher.display_name != binding.publisher_display_name
                or publisher.normalized_name != binding.publisher_normalized_name
                or article.get("title") != occurrence.title
                or article.get("url") != occurrence.link
                or _parse_utc(
                    article.get("publishedAt"), context="provider publishedAt"
                ) != occurrence.published_at_utc
            ):
                raise ValueError(
                    "provider result/hash/publisher/occurrence binding does not match archive"
                )
            if receipt.query_kind == "SYMBOL_DIRECT" and occurrence.primary_symbol != receipt.symbol:
                raise ValueError("SYMBOL_DIRECT occurrence is not bound to the same symbol")
            if receipt.query_kind == "EVENT_DISCOVERY" and occurrence.primary_symbol is not None:
                raise ValueError(
                    "EVENT_DISCOVERY occurrence cannot establish direct stock relevance"
                )


def _verify_leaf_inputs(
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object,
    archive_snapshot: object, query_snapshot: object, annotation_snapshot: object,
    source_rating_snapshot: object,
    model_artifact_path: str | Path | None = None,
    model_artifact_sha256: str | None = None,
) -> None:
    from pulsestock.ranking_scope import (
        CanonicalRankingScope, RankingInputSnapshot, verify_canonical_ranking_scope,
        verify_ranking_input_snapshot_against_canonical_universe,
    )
    from .decision_evidence import NewsDecisionAnnotationSnapshotV1
    from .query_receipts import NewsQuerySnapshotV2
    from .source_rating_archive_catalog import ArchiveDecisionSnapshotV2, SourceRatingDecisionSnapshotV1
    from .universe_snapshot import CanonicalUniverseSnapshotV1

    expected_types = (
        (canonical_universe_snapshot, CanonicalUniverseSnapshotV1, "canonical_universe_snapshot"),
        (canonical_scope, CanonicalRankingScope, "canonical_scope"),
        (ranking_input_snapshot, RankingInputSnapshot, "ranking_input_snapshot"),
        (archive_snapshot, ArchiveDecisionSnapshotV2, "archive_snapshot"),
        (query_snapshot, NewsQuerySnapshotV2, "query_snapshot"),
        (annotation_snapshot, NewsDecisionAnnotationSnapshotV1, "annotation_snapshot"),
        (source_rating_snapshot, SourceRatingDecisionSnapshotV1, "source_rating_snapshot"),
    )
    for value, expected, name in expected_types:
        if not isinstance(value, expected):
            raise TypeError(f"{name} must be {expected.__name__}")
    _verify_frozen_ranking_contract(ranking_input_snapshot)
    for value, _expected, _name in expected_types:
        if value is not canonical_scope:
            value.from_mapping(json.loads(canonical_json_bytes(value.to_mapping())))
    verify_ranking_input_snapshot_against_canonical_universe(
        ranking_input_snapshot, canonical_universe_snapshot
    )
    verify_canonical_ranking_scope(
        canonical_scope, manifest=None, ranking_input_snapshot=ranking_input_snapshot
    )
    if (model_artifact_path is None) == (model_artifact_sha256 is None):
        raise TypeError("provide exactly one model artifact path or precomputed SHA-256")
    observed_model_sha256 = (
        file_sha256(model_artifact_path)
        if model_artifact_path is not None
        else model_artifact_sha256
    )
    if observed_model_sha256 != ranking_input_snapshot.model_sha256:
        raise ValueError("model raw SHA-256 does not match ranking input")

    run = query_snapshot.collection_run
    if query_snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
        raise ValueError("query snapshot does not bind the archive decision snapshot")
    if query_snapshot.collection_frozen_at_utc != archive_snapshot.collection_frozen_at_utc:
        raise ValueError("query/archive collection freeze does not match")
    if run.canonical_universe_snapshot_hash != canonical_universe_snapshot.snapshot_hash:
        raise ValueError("query run does not bind the canonical universe")
    if run.canonical_symbol_list_hash != canonical_scope.symbol_list_hash:
        raise ValueError("query run does not bind the canonical symbol order")
    if (
        run.article_window_started_at_utc != archive_snapshot.article_window_started_at_utc
        or run.news_content_cutoff_utc != archive_snapshot.news_content_cutoff_utc
        or run.run_completed_at_utc != archive_snapshot.collection_frozen_at_utc
    ):
        raise ValueError("query/archive five-time relation does not match")
    _verify_provider_archive_bindings(
        query_snapshot, archive_snapshot, canonical_universe_snapshot
    )
    if annotation_snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
        raise ValueError("annotation snapshot does not bind archive decision")
    if annotation_snapshot.query_snapshot_hash != query_snapshot.snapshot_hash:
        raise ValueError("annotation snapshot does not bind query snapshot")
    archive_articles = {article.article_key: article for article in archive_snapshot.articles}
    evidence_sources: set[str] = set()
    for annotation in annotation_snapshot.annotations:
        article = archive_articles.get(annotation.article_key)
        if article is None:
            raise ValueError("annotation article is absent from the archive decision snapshot")
        if not article.occurrences:
            raise ValueError("annotation article has no resolvable archive occurrences")
        for occurrence in article.occurrences:
            source_id = occurrence.publisher_identity.source_id
            if not isinstance(source_id, str) or not source_id.strip():
                raise ValueError("annotation article occurrence source_id is not resolvable")
            evidence_sources.add(source_id)
    rating_sources = {record.source_id for record in source_rating_snapshot.records}
    if not evidence_sources.issubset(rating_sources):
        missing = sorted(evidence_sources - rating_sources)
        raise ValueError(
            f"source rating snapshot does not cover referenced annotation evidence sources: {missing}"
        )

    times = (
        archive_snapshot.article_window_started_at_utc,
        archive_snapshot.news_content_cutoff_utc,
        archive_snapshot.collection_frozen_at_utc,
        annotation_snapshot.review_completed_at_utc,
        ranking_input_snapshot.information_cutoff_utc,
    )
    if times != tuple(sorted(times)):
        raise ValueError("workflow global timepoints are not ordered")
    if canonical_universe_snapshot.universe_captured_at_utc > ranking_input_snapshot.information_cutoff_utc:
        raise ValueError("universe capture follows information cutoff")
    if ranking_input_snapshot.information_cutoff_utc != source_rating_snapshot.information_cutoff_utc:
        raise ValueError("ranking and source-rating information cutoffs do not match")
    if annotation_snapshot.review_completed_at_utc > ranking_input_snapshot.information_cutoff_utc:
        raise ValueError("review completion follows information cutoff")
    if ranking_input_snapshot.information_cutoff_utc - archive_snapshot.collection_frozen_at_utc > timedelta(seconds=_QUERY_MAX_AGE_SECONDS):
        raise ValueError("query snapshot is stale at the information cutoff")
    if archive_snapshot.news_content_cutoff_utc - archive_snapshot.article_window_started_at_utc > timedelta(seconds=_ARTICLE_LOOKBACK_SECONDS):
        raise ValueError("archive article window exceeds the frozen lookback")


def _expected_fields(
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object, archive_snapshot: object, query_snapshot: object,
    annotation_snapshot: object, source_rating_snapshot: object,
    news_taxonomy_version: str, ai_selection_prompt_version: str,
    cost_risk_rule_version: str,
) -> dict[str, object]:
    run = query_snapshot.collection_run
    artifact_created = max(
        canonical_universe_snapshot.artifact_created_at_utc,
        archive_snapshot.artifact_created_at_utc,
        query_snapshot.artifact_created_at_utc,
        annotation_snapshot.artifact_created_at_utc,
        source_rating_snapshot.artifact_created_at_utc,
        ranking_input_snapshot.information_cutoff_utc,
    )
    return {
        "schema_version": "news-workflow-manifest-v1",
        "canonical_release": canonical_scope.release_id,
        "canonical_symbols": canonical_scope.canonical_symbols,
        "canonical_manifest_hash": canonical_scope.canonical_manifest_hash,
        "symbol_list_hash": canonical_scope.symbol_list_hash,
        "canonical_universe_snapshot_hash": canonical_scope.canonical_universe_snapshot_hash,
        "universe_captured_at_utc": canonical_scope.observed_at_utc,
        "issuer_projection_hash": canonical_scope.issuer_projection_hash,
        "rankable_symbols": canonical_scope.rankable_symbols,
        "rankable_symbol_list_hash": canonical_scope.rankable_symbol_list_hash,
        "ranking_input_snapshot_hash": ranking_input_snapshot.snapshot_hash,
        "ranking_config_hash": ranking_input_snapshot.ranking_config_hash,
        "archive_decision_snapshot_hash": archive_snapshot.snapshot_hash,
        "archive_article_snapshot_hash": archive_snapshot.article_snapshot_hash,
        "article_window_started_at_utc": archive_snapshot.article_window_started_at_utc,
        "news_content_cutoff_utc": archive_snapshot.news_content_cutoff_utc,
        "collection_frozen_at_utc": archive_snapshot.collection_frozen_at_utc,
        "review_completed_at_utc": annotation_snapshot.review_completed_at_utc,
        "information_cutoff_utc": ranking_input_snapshot.information_cutoff_utc,
        "article_lookback_seconds": _ARTICLE_LOOKBACK_SECONDS,
        "query_max_age_seconds": _QUERY_MAX_AGE_SECONDS,
        "news_query_run_id": run.run_id,
        "news_collection_run_snapshot_hash": run.snapshot_hash,
        "news_query_catalog_hash": run.query_catalog_hash,
        "news_query_snapshot_hash": query_snapshot.snapshot_hash,
        "news_annotation_snapshot_hash": annotation_snapshot.snapshot_hash,
        "source_rating_snapshot_hash": source_rating_snapshot.snapshot_hash,
        "news_taxonomy_version": news_taxonomy_version,
        "human_review_schema_version": annotation_snapshot.annotation_schema_version,
        "ai_selection_prompt_version": ai_selection_prompt_version,
        "cost_risk_rule_version": cost_risk_rule_version,
        "signal_session_date": ranking_input_snapshot.signal_session_date,
        "market_timezone": _MARKET_TIMEZONE,
        "regular_session_close_local": _REGULAR_SESSION_CLOSE_LOCAL,
        "feature_pipeline_version": _FEATURE_PIPELINE_VERSION,
        "model_id": ranking_input_snapshot.model_id,
        "model_sha256": ranking_input_snapshot.model_sha256,
        "source_rating_generation": source_rating_snapshot.generation,
        "execution_enabled": False,
        "execution_mode": "paper",
        "max_positions": 3,
        "model_horizon_days": 18,
        "artifact_created_at_utc": artifact_created,
    }


def build_news_workflow_manifest_v1(
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object, model_artifact_path: str | Path,
    archive_snapshot: object, query_snapshot: object, annotation_snapshot: object,
    source_rating_snapshot: object, news_taxonomy_version: str,
    ai_selection_prompt_version: str, cost_risk_rule_version: str,
) -> NewsWorkflowManifestV1:
    _verify_leaf_inputs(
        canonical_universe_snapshot=canonical_universe_snapshot, canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot, model_artifact_path=model_artifact_path,
        archive_snapshot=archive_snapshot, query_snapshot=query_snapshot,
        annotation_snapshot=annotation_snapshot, source_rating_snapshot=source_rating_snapshot,
    )
    fields = _expected_fields(
        canonical_universe_snapshot=canonical_universe_snapshot, canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot, archive_snapshot=archive_snapshot,
        query_snapshot=query_snapshot, annotation_snapshot=annotation_snapshot,
        source_rating_snapshot=source_rating_snapshot, news_taxonomy_version=news_taxonomy_version,
        ai_selection_prompt_version=ai_selection_prompt_version,
        cost_risk_rule_version=cost_risk_rule_version,
    )
    probe = NewsWorkflowManifestV1(**fields, workflow_id="0" * 64)
    manifest = NewsWorkflowManifestV1(
        **fields, workflow_id=canonical_sha256(workflow_identity_payload(probe))
    )
    verify_news_workflow_inputs_v1(
        manifest, canonical_universe_snapshot=canonical_universe_snapshot,
        canonical_scope=canonical_scope, ranking_input_snapshot=ranking_input_snapshot,
        model_artifact_path=model_artifact_path, archive_snapshot=archive_snapshot,
        query_snapshot=query_snapshot, annotation_snapshot=annotation_snapshot,
        source_rating_snapshot=source_rating_snapshot,
    )
    return manifest


def _verify_news_workflow_inputs_v1(
    manifest: NewsWorkflowManifestV1,
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object,
    archive_snapshot: object, query_snapshot: object, annotation_snapshot: object,
    source_rating_snapshot: object,
    model_artifact_path: str | Path | None = None,
    model_artifact_sha256: str | None = None,
) -> None:
    if not isinstance(manifest, NewsWorkflowManifestV1):
        raise TypeError("manifest must be NewsWorkflowManifestV1")
    NewsWorkflowManifestV1.from_mapping(manifest.to_mapping())
    if manifest.workflow_id != canonical_sha256(workflow_identity_payload(manifest)):
        raise ValueError("workflow_id does not match exact V1 identity payload")
    _verify_leaf_inputs(
        canonical_universe_snapshot=canonical_universe_snapshot, canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot,
        model_artifact_path=model_artifact_path,
        model_artifact_sha256=model_artifact_sha256,
        archive_snapshot=archive_snapshot, query_snapshot=query_snapshot,
        annotation_snapshot=annotation_snapshot, source_rating_snapshot=source_rating_snapshot,
    )
    expected = _expected_fields(
        canonical_universe_snapshot=canonical_universe_snapshot, canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot, archive_snapshot=archive_snapshot,
        query_snapshot=query_snapshot, annotation_snapshot=annotation_snapshot,
        source_rating_snapshot=source_rating_snapshot,
        news_taxonomy_version=manifest.news_taxonomy_version,
        ai_selection_prompt_version=manifest.ai_selection_prompt_version,
        cost_risk_rule_version=manifest.cost_risk_rule_version,
    )
    actual = {key: getattr(manifest, key) for key in expected}
    if actual != expected:
        mismatches = [key for key in expected if actual[key] != expected[key]]
        raise ValueError(f"workflow manifest contextual identities do not match: {mismatches}")
    from pulsestock.ranking_scope import verify_canonical_ranking_scope
    verify_canonical_ranking_scope(
        canonical_scope, manifest=manifest, ranking_input_snapshot=ranking_input_snapshot
    )
    if not manifest.information_cutoff_utc <= manifest.artifact_created_at_utc:
        raise ValueError("information cutoff follows workflow artifact creation")


def verify_news_workflow_inputs_v1(
    manifest: NewsWorkflowManifestV1,
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object, model_artifact_path: str | Path,
    archive_snapshot: object, query_snapshot: object, annotation_snapshot: object,
    source_rating_snapshot: object,
) -> None:
    """Verify the public exact-path V1 workflow contract."""

    _verify_news_workflow_inputs_v1(
        manifest,
        canonical_universe_snapshot=canonical_universe_snapshot,
        canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot,
        model_artifact_path=model_artifact_path,
        archive_snapshot=archive_snapshot,
        query_snapshot=query_snapshot,
        annotation_snapshot=annotation_snapshot,
        source_rating_snapshot=source_rating_snapshot,
    )


def _verify_news_workflow_inputs_v1_with_model_sha256(
    manifest: NewsWorkflowManifestV1,
    *, canonical_universe_snapshot: object, canonical_scope: object,
    ranking_input_snapshot: object, model_artifact_sha256: str,
    archive_snapshot: object, query_snapshot: object, annotation_snapshot: object,
    source_rating_snapshot: object,
) -> None:
    """Verify a replay whose model SHA belongs to the same captured byte epoch."""

    _verify_news_workflow_inputs_v1(
        manifest,
        canonical_universe_snapshot=canonical_universe_snapshot,
        canonical_scope=canonical_scope,
        ranking_input_snapshot=ranking_input_snapshot,
        model_artifact_sha256=model_artifact_sha256,
        archive_snapshot=archive_snapshot,
        query_snapshot=query_snapshot,
        annotation_snapshot=annotation_snapshot,
        source_rating_snapshot=source_rating_snapshot,
    )


def write_news_workflow_manifest(manifest: NewsWorkflowManifestV1, path: str | Path) -> None:
    if not isinstance(manifest, NewsWorkflowManifestV1):
        raise TypeError("manifest must be NewsWorkflowManifestV1")
    if manifest.workflow_id != canonical_sha256(workflow_identity_payload(manifest)):
        raise ValueError("workflow_id does not match exact V1 identity payload")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("xb") as handle:
            handle.write(canonical_json_bytes(manifest.to_mapping()))
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise FileExistsError(f"news workflow manifest already exists: {destination}") from exc


def load_news_workflow_manifest(path: str | Path) -> NewsWorkflowManifestV1:
    source = Path(path)
    try:
        value = json.loads(source.read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"news workflow manifest is unreadable: {source}") from exc
    if not isinstance(value, Mapping):
        raise TypeError("news workflow manifest JSON must be a mapping")
    manifest = NewsWorkflowManifestV1.from_mapping(value)
    if manifest.workflow_id != canonical_sha256(workflow_identity_payload(manifest)):
        raise ValueError("workflow_id does not match exact V1 identity payload")
    return manifest


__all__ = [
    "build_news_workflow_manifest_v1", "load_news_workflow_manifest",
    "verify_news_workflow_inputs_v1", "workflow_identity_payload", "write_news_workflow_manifest",
]
