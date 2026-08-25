from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from importlib import import_module

import pytest

from pulsestock.news.source_rating_archive_catalog import (
    ArchiveArticle,
    ArchiveArticleOccurrence,
    ArchiveCatalogSnapshot,
    PublisherIdentity,
)
from pulsestock.news.source_rating_models import (
    INFLUENCE_DIMENSIONS,
    RELIABILITY_DIMENSIONS,
    RatingRecord,
    RatingSnapshot,
)


UTC = timezone.utc


def _api():
    return import_module("pulsestock.news.decision_evidence")


def _catalog(*articles: ArchiveArticle) -> ArchiveCatalogSnapshot:
    times = tuple(
        occurrence.published_at_utc
        for article in articles
        for occurrence in article.occurrences
        if occurrence.published_at_utc is not None
    )
    started = min(times, default=datetime.min.replace(tzinfo=UTC))
    ended = max(times, default=started)
    return ArchiveCatalogSnapshot(
        period="2026-08",
        profiles=(),
        publishers={},
        corpus_started_at=started,
        corpus_ended_at=ended,
        files_scanned=1,
        rows_read=sum(len(article.occurrences) for article in articles),
        malformed_rows=0,
        global_unique_articles=len(articles),
        articles=articles,
    )


def _article(
    article_key: str,
    symbol: str,
    *,
    published: datetime,
    ingested: datetime,
) -> ArchiveArticle:
    identity = PublisherIdentity("archive-wire-00000001", "Wire", "wire")
    occurrence = ArchiveArticleOccurrence(
        identity=identity,
        publisher="Wire",
        primary_symbol=symbol,
        related_symbols=(),
        title=f"{symbol} material update",
        link=f"https://example.test/{article_key}",
        published_at_utc=published,
        ingested_at_utc=ingested,
    )
    return ArchiveArticle(article_key=article_key, occurrences=(occurrence,))


def _manifest(
    api,
    symbols: tuple[str, ...],
    cutoff: datetime,
    *,
    catalog_snapshot: ArchiveCatalogSnapshot | None = None,
    **overrides,
):
    catalog_snapshot = catalog_snapshot or _catalog()
    values = {
        "canonical_release": "release-1",
        "canonical_symbols": symbols,
        "canonical_manifest_hash": "a" * 64,
        "symbol_list_hash": api.hash_symbol_list(symbols),
        "archive_article_snapshot_hash": catalog_snapshot.article_snapshot_hash,
        "information_cutoff_utc": cutoff,
        "news_query_run_id": "query-1",
        "news_taxonomy_version": "news-v1",
        "human_review_schema_version": "human-v1",
        "ai_selection_prompt_version": "top5-v1",
        "cost_risk_rule_version": "cost-risk-v1",
        "model_id": "h18-model",
        "model_sha256": "b" * 64,
    }
    values.update(overrides)
    return api.NewsWorkflowManifest(**values)


def _queries(api, symbols: tuple[str, ...], cutoff: datetime, *, with_news=()):
    news = set(with_news)
    return tuple(
        api.SymbolNewsQuery(
            symbol=symbol,
            status=(
                api.NewsQueryStatus.COMPLETE_WITH_NEWS
                if symbol in news
                else api.NewsQueryStatus.COMPLETE_NO_NEWS
            ),
            completed_at_utc=cutoff - timedelta(minutes=1),
        )
        for symbol in symbols
    )


@pytest.mark.parametrize(
    "overrides",
    (
        {"execution_enabled": True},
        {"execution_mode": "live"},
        {"max_positions": 5},
        {"model_horizon_days": 1},
    ),
)
def test_manifest_rejects_boundaries_outside_paper_h18_three_positions(overrides):
    api = _api()
    symbols = ("AAA",)
    with pytest.raises(ValueError):
        _manifest(api, symbols, datetime(2026, 8, 24, 12, tzinfo=UTC), **overrides)


def test_workflow_id_binds_all_downstream_rule_versions():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50))
    baseline = _manifest(api, symbols, cutoff)

    for field in (
        "news_taxonomy_version",
        "human_review_schema_version",
        "ai_selection_prompt_version",
        "cost_risk_rule_version",
    ):
        changed = _manifest(api, symbols, cutoff, **{field: "changed-v2"})
        assert changed.workflow_id != baseline.workflow_id


def test_eligibility_is_order_independent_and_requires_fifty_symbols():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50))
    manifest = _manifest(api, symbols, cutoff)
    queries = _queries(api, symbols, cutoff)

    first = api.build_news_eligibility_snapshot(
        manifest=manifest,
        catalog_snapshot=_catalog(),
        query_records=queries,
    )
    second = api.build_news_eligibility_snapshot(
        manifest=manifest,
        catalog_snapshot=_catalog(),
        query_records=tuple(reversed(queries)),
    )

    assert first.state is api.WorkflowState.NEWS_READY
    assert first.eligible_symbols == symbols
    assert first.snapshot_hash == second.snapshot_hash
    assert all(record.eligibility is api.NewsEligibility.PASS_CLEAR for record in first.records.values())
    assert first.source_rating_status is api.SourceRatingStatus.UNPUBLISHED

    short_symbols = symbols[:-1]
    short = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, short_symbols, cutoff),
        catalog_snapshot=_catalog(),
        query_records=_queries(api, short_symbols, cutoff),
    )
    assert short.state is api.WorkflowState.NEWS_POOL_INSUFFICIENT
    assert len(short.eligible_symbols) == 49


def test_missing_or_stale_query_coverage_fails_closed():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50))
    queries = list(_queries(api, symbols, cutoff)[:-1])
    queries[0] = api.SymbolNewsQuery(
        symbol=symbols[0],
        status=api.NewsQueryStatus.STALE,
        completed_at_utc=cutoff - timedelta(hours=1),
    )

    snapshot = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, symbols, cutoff),
        catalog_snapshot=_catalog(),
        query_records=queries,
    )

    assert snapshot.state is api.WorkflowState.NEWS_INVALID
    assert snapshot.records[symbols[0]].eligibility is api.NewsEligibility.DATA_INVALID
    assert "QUERY_STALE" in snapshot.records[symbols[0]].reason_codes
    assert snapshot.records[symbols[-1]].eligibility is api.NewsEligibility.DATA_INVALID
    assert "QUERY_STATUS_MISSING" in snapshot.records[symbols[-1]].reason_codes


def test_article_not_ingested_by_cutoff_cannot_satisfy_with_news_query():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = ("AAA",) + tuple(f"S{index:03d}" for index in range(49))
    late = _article(
        "late",
        "AAA",
        published=cutoff - timedelta(minutes=5),
        ingested=cutoff + timedelta(seconds=1),
    )

    catalog = _catalog(late)
    snapshot = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, symbols, cutoff, catalog_snapshot=catalog),
        catalog_snapshot=catalog,
        query_records=_queries(api, symbols, cutoff, with_news=("AAA",)),
    )

    assert snapshot.state is api.WorkflowState.NEWS_INVALID
    assert snapshot.records["AAA"].eligibility is api.NewsEligibility.DATA_INVALID
    assert snapshot.records["AAA"].article_keys == ()
    assert "NO_POINT_IN_TIME_ARTICLE" in snapshot.records["AAA"].reason_codes


def test_confirmed_annotations_distinguish_catalyst_risk_and_review():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    clear = tuple(f"S{index:03d}" for index in range(50))
    symbols = clear + ("POS", "NEG", "REV")
    articles = (
        _article("positive", "POS", published=cutoff - timedelta(minutes=20), ingested=cutoff - timedelta(minutes=19)),
        _article("negative", "NEG", published=cutoff - timedelta(minutes=18), ingested=cutoff - timedelta(minutes=17)),
        _article("review", "REV", published=cutoff - timedelta(minutes=16), ingested=cutoff - timedelta(minutes=15)),
    )
    annotations = (
        api.NewsDecisionAnnotation(
            article_key="positive",
            symbol="POS",
            relevance=api.EntityRelevance.DIRECT,
            direction=api.EventDirection.POSITIVE,
            materiality=api.EventMateriality.MATERIAL,
            event_type="GUIDANCE",
            confirmed=True,
            novel=True,
        ),
        api.NewsDecisionAnnotation(
            article_key="negative",
            symbol="NEG",
            relevance=api.EntityRelevance.DIRECT,
            direction=api.EventDirection.NEGATIVE,
            materiality=api.EventMateriality.MATERIAL,
            event_type="LEGAL_REGULATORY",
            confirmed=True,
            novel=True,
        ),
    )

    catalog = _catalog(*articles)
    snapshot = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, symbols, cutoff, catalog_snapshot=catalog),
        catalog_snapshot=catalog,
        query_records=_queries(api, symbols, cutoff, with_news=("POS", "NEG", "REV")),
        annotations=annotations,
    )

    assert snapshot.state is api.WorkflowState.NEWS_READY
    assert snapshot.records["POS"].eligibility is api.NewsEligibility.PASS_CATALYST
    assert snapshot.records["NEG"].eligibility is api.NewsEligibility.EXCLUDE_EVENT_RISK
    assert snapshot.records["REV"].eligibility is api.NewsEligibility.REVIEW_REQUIRED
    positive_evidence = snapshot.records["POS"].evidence[0]
    assert positive_evidence.article_key == "positive"
    assert positive_evidence.relevance is api.EntityRelevance.DIRECT
    assert positive_evidence.direction is api.EventDirection.POSITIVE
    assert positive_evidence.materiality is api.EventMateriality.MATERIAL
    assert positive_evidence.event_type == "GUIDANCE"
    assert positive_evidence.confirmed is True
    assert positive_evidence.novel is True
    unresolved_evidence = snapshot.records["REV"].evidence[0]
    assert unresolved_evidence.article_key == "review"
    assert unresolved_evidence.relevance is api.EntityRelevance.DIRECT
    assert unresolved_evidence.direction is api.EventDirection.UNRESOLVED
    assert unresolved_evidence.materiality is api.EventMateriality.UNKNOWN
    assert unresolved_evidence.event_type == "UNCLASSIFIED"
    assert unresolved_evidence.confirmed is False
    assert unresolved_evidence.novel is False
    assert positive_evidence.source_ids == ("archive-wire-00000001",)
    assert positive_evidence.syndication_source_count == 1
    assert positive_evidence.syndicated is False
    assert snapshot.records["POS"].independent_evidence_count == 1
    assert "POS" in snapshot.eligible_symbols
    assert "NEG" not in snapshot.eligible_symbols
    assert "REV" not in snapshot.eligible_symbols


def test_syndication_is_preserved_without_counting_as_multiple_articles():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50)) + ("AAA",)
    base = _article("shared", "AAA", published=cutoff - timedelta(minutes=8), ingested=cutoff - timedelta(minutes=7))
    second = ArchiveArticleOccurrence(
        identity=PublisherIdentity("archive-wire-00000002", "Second Wire", "second wire"),
        publisher="Second Wire",
        primary_symbol="AAA",
        related_symbols=(),
        title="AAA material update",
        link="https://second.example.test/shared",
        published_at_utc=cutoff - timedelta(minutes=8),
        ingested_at_utc=cutoff - timedelta(minutes=6),
    )
    catalog = _catalog(ArchiveArticle("shared", base.occurrences + (second,)))

    snapshot = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, symbols, cutoff, catalog_snapshot=catalog),
        catalog_snapshot=catalog,
        query_records=_queries(api, symbols, cutoff, with_news=("AAA",)),
    )

    evidence = snapshot.records["AAA"].evidence[0]
    assert snapshot.records["AAA"].article_keys == ("shared",)
    assert evidence.source_ids == ("archive-wire-00000001", "archive-wire-00000002")
    assert evidence.syndication_source_count == 2
    assert evidence.syndicated is True
    assert snapshot.records["AAA"].independent_evidence_count == 1


def test_annotation_for_article_not_bound_to_symbol_is_rejected():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50)) + ("AAA",)
    catalog = _catalog(_article("actual", "AAA", published=cutoff - timedelta(minutes=8), ingested=cutoff - timedelta(minutes=7)))
    wrong = api.NewsDecisionAnnotation(
        article_key="different-entity-article",
        symbol="AAA",
        relevance=api.EntityRelevance.DIRECT,
        direction=api.EventDirection.POSITIVE,
        materiality=api.EventMateriality.MATERIAL,
        event_type="GUIDANCE",
        confirmed=True,
        novel=True,
    )

    with pytest.raises(ValueError, match="not bound"):
        api.build_news_eligibility_snapshot(
            manifest=_manifest(api, symbols, cutoff, catalog_snapshot=catalog),
            catalog_snapshot=catalog,
            query_records=_queries(api, symbols, cutoff, with_news=("AAA",)),
            annotations=(wrong,),
        )


def test_preliminary_rating_snapshot_is_rejected_and_final_generation_is_bound():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50))
    manifest = _manifest(api, symbols, cutoff)
    queries = _queries(api, symbols, cutoff)
    preliminary = RatingSnapshot(
        as_of=cutoff,
        period="2026-08",
        status="preliminary",
        generation="preliminary-1",
        records={},
    )

    with pytest.raises(ValueError, match="final"):
        api.build_news_eligibility_snapshot(
            manifest=manifest,
            catalog_snapshot=_catalog(),
            query_records=queries,
            rating_snapshot=preliminary,
        )

    final = RatingSnapshot(
        as_of=cutoff,
        period="2026-08",
        status="final",
        generation="final-1",
        records={},
    )
    snapshot = api.build_news_eligibility_snapshot(
        manifest=manifest,
        catalog_snapshot=_catalog(),
        query_records=queries,
        rating_snapshot=final,
    )
    assert snapshot.source_rating_status is api.SourceRatingStatus.FINAL
    assert snapshot.source_rating_generation == "final-1"

    future_final = RatingSnapshot(
        as_of=cutoff + timedelta(seconds=1),
        period="2026-08",
        status="final",
        generation="future-final",
        records={},
    )
    with pytest.raises(ValueError, match="cutoff"):
        api.build_news_eligibility_snapshot(
            manifest=manifest,
            catalog_snapshot=_catalog(),
            query_records=queries,
            rating_snapshot=future_final,
        )


def test_catalog_identity_mismatch_fails_the_entire_news_batch():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    symbols = tuple(f"S{index:03d}" for index in range(50))
    catalog = _catalog()
    manifest = _manifest(
        api,
        symbols,
        cutoff,
        catalog_snapshot=catalog,
        archive_article_snapshot_hash="c" * 64,
    )

    snapshot = api.build_news_eligibility_snapshot(
        manifest=manifest,
        catalog_snapshot=catalog,
        query_records=_queries(api, symbols, cutoff),
    )

    assert snapshot.state is api.WorkflowState.NEWS_INVALID
    assert snapshot.eligible_symbols == ()
    assert all(
        record.reason_codes == ("CATALOG_SNAPSHOT_HASH_MISMATCH",)
        for record in snapshot.records.values()
    )


def test_final_source_rating_values_bind_to_article_evidence_only():
    api = _api()
    cutoff = datetime(2026, 8, 24, 12, tzinfo=UTC)
    clear = tuple(f"S{index:03d}" for index in range(50))
    symbols = clear + ("AAA",)
    article = _article(
        "rated",
        "AAA",
        published=cutoff - timedelta(minutes=10),
        ingested=cutoff - timedelta(minutes=9),
    )
    catalog = _catalog(article)
    source_id = article.occurrences[0].source_id
    record = RatingRecord(
        source_id=source_id,
        period="2026-08",
        reliability_score=Decimal("80"),
        influence_score=Decimal("70"),
        confidence=Decimal("0.9"),
        coverage=Decimal("1"),
        tier="A",
        reliability_dimensions={dimension: Decimal("80") for dimension in RELIABILITY_DIMENSIONS},
        influence_dimensions={dimension: Decimal("70") for dimension in INFLUENCE_DIMENSIONS},
        evidence_count=2,
        periods_observed=1,
    )
    ratings = RatingSnapshot(
        as_of=cutoff,
        period="2026-08",
        status="final",
        generation="final-rated",
        records={source_id: record},
    )
    annotation = api.NewsDecisionAnnotation(
        article_key="rated",
        symbol="AAA",
        relevance=api.EntityRelevance.DIRECT,
        direction=api.EventDirection.POSITIVE,
        materiality=api.EventMateriality.MATERIAL,
        event_type="GUIDANCE",
        confirmed=True,
        novel=True,
    )

    snapshot = api.build_news_eligibility_snapshot(
        manifest=_manifest(api, symbols, cutoff, catalog_snapshot=catalog),
        catalog_snapshot=catalog,
        query_records=_queries(api, symbols, cutoff, with_news=("AAA",)),
        annotations=(annotation,),
        rating_snapshot=ratings,
    )

    binding = snapshot.records["AAA"].source_ratings[0]
    assert binding.source_id == source_id
    assert binding.status is api.SourceRatingStatus.FINAL
    assert binding.reliability_score == Decimal("80.00")
    assert binding.influence_score == Decimal("70.00")
    assert binding.confidence == Decimal("0.9000")
    assert binding.tier == "A"


def test_news_package_exposes_the_news_first_contract_boundary():
    from pulsestock import news

    assert news.NewsWorkflowManifest.__module__ == "pulsestock.news.decision_evidence"
    assert news.SourceRatingBinding.__module__ == "pulsestock.news.decision_evidence"
    assert news.NewsArticleEvidence.__module__ == "pulsestock.news.decision_evidence"
    assert news.build_news_eligibility_snapshot.__module__ == "pulsestock.news.decision_evidence"
