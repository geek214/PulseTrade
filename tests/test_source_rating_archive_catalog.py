from pathlib import Path
from dataclasses import FrozenInstanceError
from datetime import datetime, timedelta, timezone
import json
import os
from decimal import Decimal

import pytest

import pulsestock.news.source_rating_archive_catalog as archive_catalog
from pulsestock.news.source_rating_archive_catalog import (
    ArchiveBootstrapProgress,
    ArchivePublisherCatalog,
    ArchiveRatingConfig,
)
from pulsestock.news.event_types import SourceRatingStatus
from pulsestock.news.source_rating_models import (
    INFLUENCE_DIMENSIONS,
    RELIABILITY_DIMENSIONS,
    RatingRecord,
    RatingSnapshot,
)
from pulsestock.news.source_rating_repository import SourceRatingRepository
from pulsestock.news.workflow_primitives import canonical_json_bytes, canonical_sha256
from pulsestock.research_archive import (
    ArchiveOccurrenceObservationV1,
    archive_occurrence_id,
)


def _config(tmp_path: Path, *, aliases: dict[str, str] | None = None) -> ArchiveRatingConfig:
    return ArchiveRatingConfig(
        archive_root=tmp_path / "archive",
        generated_profile_filename="archive_publishers.generated.json",
        progress_root=tmp_path / "ratings",
        malformed_failure_ratio=Decimal("0.05"),
        source_limit=None,
        aliases=aliases or {},
        category_publishers={"financial_analysis_unverified": ()},
        category_priors={"financial_analysis_unverified": (Decimal("50"),) * 7},
        engagement_priors={"financial_analysis_unverified": Decimal("50")},
    )


def test_alias_precedes_stable_source_id(tmp_path: Path):
    config = _config(tmp_path, aliases={"barron's": "Barrons.com"})
    catalog = ArchivePublisherCatalog(config, object(), object())
    left = catalog.identity_for("Barron's")
    right = catalog.identity_for("Barrons.com")
    assert left.source_id == right.source_id
    assert left.display_name == "Barrons.com"


def test_resolve_archive_publisher_identity_matches_catalog_alias_resolution(tmp_path: Path):
    """Catches an extracted resolver that changes the catalog's canonical publisher identity."""

    resolver = getattr(archive_catalog, "resolve_archive_publisher_identity", None)
    assert callable(resolver), "resolve_archive_publisher_identity must be implemented"
    expected = ArchivePublisherCatalog(
        _config(tmp_path, aliases={"barron's": "Barrons.com"}),
        object(),
        object(),
    ).identity_for("Barron's")
    assert resolver("Barron's", aliases={"Barron's": "Barrons.com"}) == expected


def _row(
    publisher: str,
    *,
    article_id: str,
    symbol: str = "ABC",
    published: str = "2026-08-01T00:00:00+00:00",
    ingested: str = "2026-08-01T00:01:00+00:00",
    related_symbols: tuple[str, ...] = (),
    title: str = "headline",
    link: str = "https://example.test/story",
) -> dict[str, object]:
    return {
        "publisher": publisher,
        "id": article_id,
        "symbol": symbol,
        "related_symbols": related_symbols,
        "title": title,
        "link": link,
        "published_at_utc": published,
        "ingested_at_utc": ingested,
    }


def _archive(tmp_path: Path, rows: tuple[dict[str, object], ...]) -> Path:
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    path = archive / "articles.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path


def _sync_snapshot(tmp_path: Path, archive: Path):
    config = _config(tmp_path)
    assert archive.is_file()
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    return catalog.snapshot()


def _stats_named(snapshot, publisher: str):
    return next(stats for stats in snapshot.publishers.values() if stats.publisher == publisher)


def _shared_article_snapshot(tmp_path: Path, *, publisher_a_at: str, publisher_b_at: str):
    archive = _archive(
        tmp_path,
        (
            _row("Publisher A", article_id="shared", symbol="AAA", published=publisher_a_at),
            _row("Publisher B", article_id="shared", symbol="AAA", published=publisher_b_at),
        ),
    )
    return _sync_snapshot(tmp_path, archive)


def test_shared_article_key_counts_membership_for_each_publisher(tmp_path: Path):
    archive = _archive(
        tmp_path,
        (
            _row("Publisher A", article_id="shared", symbol="AAA"),
            _row("Publisher B", article_id="shared", symbol="BBB"),
            _row("Publisher B", article_id="shared", symbol="BBB"),
        ),
    )
    snapshot = _sync_snapshot(tmp_path, archive)
    left = _stats_named(snapshot, "Publisher A")
    right = _stats_named(snapshot, "Publisher B")
    assert left.unique_articles == 1
    assert right.unique_articles == 1
    assert left.article_reuse_counts == (1,)
    assert right.article_reuse_counts == (2,)
    assert left.distinct_symbols == 1
    assert right.distinct_symbols == 1


def test_shared_article_earliest_credit_uses_each_publishers_own_rows(tmp_path: Path):
    snapshot = _shared_article_snapshot(
        tmp_path,
        publisher_a_at="2026-07-01T12:00:00Z",
        publisher_b_at="2026-07-01T12:05:00Z",
    )
    assert _stats_named(snapshot, "Publisher A").earliest_symbol_day_credit == Decimal("1")
    assert _stats_named(snapshot, "Publisher B").earliest_symbol_day_credit == Decimal("0")


def test_scan_deduplicates_globally_and_writes_atomic_profile(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "2026" / "news"
    archive.mkdir(parents=True)
    archive_file = archive / "articles.jsonl"
    archive_file.write_text("\n".join(json.dumps(row) for row in (_row("Publisher A", article_id="same"), _row("Publisher B", article_id="same"), _row("Publisher B", article_id="b"))), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    progress = ArchiveBootstrapProgress(config.progress_root / "state", "2026-08")
    catalog = ArchivePublisherCatalog(config, repository, progress)
    result = catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    assert result.profile_count == 2
    snapshot = catalog.snapshot()
    assert snapshot.global_unique_articles == 2
    assert sum(stats.unique_articles for stats in snapshot.publishers.values()) == 3
    assert progress.read()["state"] == "profiles_written"
    assert (repository.profiles_dir / config.generated_profile_filename).exists()


def test_malformed_ratio_failure_preserves_generated_bytes(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    path = archive / "articles.jsonl"
    path.write_text(json.dumps(_row("Publisher A", article_id="a")), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    before = (repository.profiles_dir / config.generated_profile_filename).read_bytes()
    path.write_text("{bad json}\n" + json.dumps(_row("Publisher A", article_id="a")), encoding="utf-8")
    with pytest.raises(RuntimeError):
        catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    assert (repository.profiles_dir / config.generated_profile_filename).read_bytes() == before


def test_normalization_and_slug_hash_are_stable_and_collision_resistant(tmp_path: Path):
    config = _config(tmp_path, aliases={"  Café\u00a0News  ": "Cafe News"})
    catalog = ArchivePublisherCatalog(config, object(), object())
    assert catalog.identity_for(" CAFÉ   NEWS ").source_id == catalog.identity_for("Cafe News").source_id
    assert catalog.identity_for("Cafe News").source_id != catalog.identity_for("Cafe-News Daily").source_id


def test_duplicate_category_rejected(tmp_path: Path):
    with pytest.raises(ValueError, match="multiple categories"):
        _config(tmp_path)._replace if False else ArchiveRatingConfig(
            archive_root=tmp_path / "archive", generated_profile_filename="generated.json", progress_root=tmp_path / "ratings",
            malformed_failure_ratio=Decimal("0.05"), source_limit=None, aliases={},
            category_publishers={"a": ("Same",), "b": ("same",)},
            category_priors={"a": (Decimal("50"),) * 7, "b": (Decimal("50"),) * 7},
            engagement_priors={"a": Decimal("50"), "b": Decimal("50")},
        )


def test_config_path_and_prior_validation(tmp_path: Path):
    section = {
        "archive_root": str(tmp_path.parent / "outside"),
        "generated_profile_filename": "generated.json",
        "progress_root": "state",
        "malformed_failure_ratio": "0.05",
        "source_limit": None,
        "aliases": {},
        "category_publishers": {"x": ()},
        "category_priors": {"x": ["50"] * 7},
        "engagement_priors": {"x": "50"},
    }
    with pytest.raises(ValueError, match="inside"):
        ArchiveRatingConfig.from_mapping(section, settings_root=tmp_path / "project", rating_root=tmp_path / "ratings")
    section["archive_root"] = "archive"
    section["category_priors"]["x"] = ["101"] * 7
    with pytest.raises(ValueError, match="between"):
        ArchiveRatingConfig.from_mapping(section, settings_root=tmp_path, rating_root=tmp_path / "ratings")


def test_incremental_discovery_and_stable_source_limit(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    path = archive / "articles.jsonl"
    path.write_text(json.dumps(_row("Publisher B", article_id="b")), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    assert catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc)).profile_count == 1
    path.write_text("\n".join((json.dumps(_row("Publisher B", article_id="b")), json.dumps(_row("Publisher A", article_id="a")))), encoding="utf-8")
    assert catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc)).profile_count == 2
    limited = ArchiveRatingConfig(**{**config.__dict__, "source_limit": 1})
    limited_catalog = ArchivePublisherCatalog(limited, repository, ArchiveBootstrapProgress(config.progress_root / "state2", "2026-08"))
    assert limited_catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc)).profile_count == 1
    assert limited_catalog.snapshot().profiles[0].display_name == "Publisher A"


def test_manual_source_id_collision_rejected(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    (archive / "articles.jsonl").write_text(json.dumps(_row("Publisher A", article_id="a")), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    repository.ensure_layout()
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    source_id = catalog.identity_for("Publisher A").source_id
    (repository.profiles_dir / "manual.json").write_text(json.dumps({"source_id": source_id, "name": "manual"}), encoding="utf-8")
    with pytest.raises(RuntimeError, match="collision"):
        catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))


def test_progress_has_atomic_canonical_fields_and_timezone(tmp_path: Path):
    progress = ArchiveBootstrapProgress(tmp_path / "state", "2026-08")
    progress.write("scanning", rows_read=1, decimal=Decimal("1.20"))
    value = progress.read()
    assert value and value["state"] == "scanning" and isinstance(value["pid"], int)
    assert datetime.fromisoformat(value["timestamp"]).tzinfo is not None
    assert value["decimal"] == "1.20"


def test_config_rejects_archive_traversal_and_symlink_escape(tmp_path: Path):
    section = {
        "archive_root": "../outside",
        "generated_profile_filename": "generated.json",
        "progress_root": "state",
        "malformed_failure_ratio": "0.05",
        "source_limit": None,
        "aliases": {},
        "category_publishers": {"x": ()},
        "category_priors": {"x": ["50"] * 7},
        "engagement_priors": {"x": "50"},
    }
    with pytest.raises(ValueError, match="inside"):
        ArchiveRatingConfig.from_mapping(section, settings_root=tmp_path / "project", rating_root=tmp_path / "ratings")
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    link = project / "archive-link"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlink privilege unavailable")
    section["archive_root"] = "archive-link"
    with pytest.raises(ValueError, match="inside"):
        ArchiveRatingConfig.from_mapping(section, settings_root=project, rating_root=tmp_path / "ratings")


def test_duplicate_article_occurrences_are_recorded_as_reuse_and_metadata_is_complete(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    rows = (
        _row("Publisher A", article_id="same", symbol="ABC", published="2026-08-01T00:00:00+00:00"),
        _row("Publisher A", article_id="same", symbol="XYZ", published="2026-08-01T00:01:00+00:00"),
    )
    (archive / "articles.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    stats = next(iter(catalog.snapshot().publishers.values()))
    assert stats.article_reuse_counts == (2,)
    profile = catalog.snapshot().profiles[0]
    archive_metadata = profile.metadata["archive"]
    assert archive_metadata["article_reuse_counts"] == (2,)
    assert archive_metadata["first_published_at"] == "2026-08-01T00:00:00+00:00"
    assert archive_metadata["last_published_at"] == "2026-08-01T00:01:00+00:00"


def test_shared_article_key_keeps_both_publishers_and_occurrence_scope(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    rows = (
        _row("Publisher A", article_id="shared", symbol="AAA"),
        _row("Publisher B", article_id="shared", symbol="BBB"),
    )
    (archive / "articles.jsonl").write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc))
    snapshot = catalog.snapshot()
    assert {stats.publisher for stats in snapshot.publishers.values()} == {"Publisher A", "Publisher B"}
    assert {stats.distinct_symbols for stats in snapshot.publishers.values()} == {1, 1}


def test_classifier_uses_exact_configured_names_and_auditable_rule(tmp_path: Path):
    config = _config(tmp_path)
    config = ArchiveRatingConfig(
        **{
            **config.__dict__,
            "category_publishers": {"financial_analysis_unverified": (), "news_wire": ("reuters",)},
            "category_priors": {"financial_analysis_unverified": (Decimal("50"),) * 7, "news_wire": (Decimal("60"),) * 7},
            "engagement_priors": {"financial_analysis_unverified": Decimal("50"), "news_wire": Decimal("60")},
        }
    )
    catalog = ArchivePublisherCatalog(config, object(), object())
    assert catalog.category_for("Reuters") == "news_wire"
    assert catalog.category_for("Reuters Videos") == "financial_analysis_unverified"


def test_catalog_rejects_expired_deadline_before_scanning(tmp_path: Path):
    config = _config(tmp_path)
    archive = config.archive_root / "x" / "news"
    archive.mkdir(parents=True)
    (archive / "articles.jsonl").write_text(json.dumps(_row("Publisher A", article_id="a")), encoding="utf-8")
    repository = SourceRatingRepository(config.progress_root)
    catalog = ArchivePublisherCatalog(config, repository, ArchiveBootstrapProgress(config.progress_root / "state", "2026-08"))
    with pytest.raises(TimeoutError, match="deadline"):
        catalog.sync_profiles("2026-08", deadline=datetime.now(timezone.utc) - timedelta(seconds=1))


def test_catalog_snapshot_exposes_immutable_article_occurrences_with_dual_time(tmp_path: Path):
    archive = _archive(
        tmp_path,
        (
            _row(
                "Publisher A",
                article_id="article-1",
                symbol="AAA",
                related_symbols=("BBB", "AAA"),
                published="2026-08-01T12:00:00Z",
                ingested="2026-08-01T12:02:00Z",
                title="AAA raises guidance",
                link="https://example.test/aaa-guidance",
            ),
        ),
    )

    snapshot = _sync_snapshot(tmp_path, archive)

    assert len(snapshot.articles) == 1
    article = snapshot.articles[0]
    assert article.article_key == "article-1"
    assert len(article.occurrences) == 1
    occurrence = article.occurrences[0]
    assert occurrence.source_id.startswith("archive-publisher-a-")
    assert occurrence.primary_symbol == "AAA"
    assert occurrence.related_symbols == ("AAA", "BBB")
    assert occurrence.symbols == ("AAA", "BBB")
    assert occurrence.title == "AAA raises guidance"
    assert occurrence.link == "https://example.test/aaa-guidance"
    assert occurrence.published_at_utc == datetime(2026, 8, 1, 12, 0, tzinfo=timezone.utc)
    assert occurrence.ingested_at_utc == datetime(2026, 8, 1, 12, 2, tzinfo=timezone.utc)
    assert len(snapshot.article_snapshot_hash) == 64
    with pytest.raises(FrozenInstanceError):
        occurrence.title = "mutated"


def test_article_snapshot_hash_changes_when_decision_evidence_changes(tmp_path: Path):
    left_archive = _archive(
        tmp_path / "left",
        (_row("Publisher A", article_id="article-1", title="first title"),),
    )
    right_archive = _archive(
        tmp_path / "right",
        (_row("Publisher A", article_id="article-1", title="changed title"),),
    )

    left = _sync_snapshot(tmp_path / "left", left_archive)
    right = _sync_snapshot(tmp_path / "right", right_archive)

    assert left.article_snapshot_hash != right.article_snapshot_hash


HISTORICAL_WINDOW_START = datetime(2026, 8, 24, 6, 0, tzinfo=timezone.utc)
HISTORICAL_NEWS_CUTOFF = datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)
HISTORICAL_COLLECTION_FREEZE = datetime(2026, 8, 24, 10, 0, tzinfo=timezone.utc)
HISTORICAL_ARTIFACT_CREATED = datetime(2026, 8, 24, 11, 0, tzinfo=timezone.utc)


def _historical_occurrence(
    *,
    article_key: str,
    published_at: datetime | None,
    ingested_at: datetime | None,
    title: str,
) -> tuple[str, archive_catalog.ArchiveArticleOccurrence]:
    occurrence = archive_catalog.ArchiveArticleOccurrence(
        identity=archive_catalog.PublisherIdentity(
            "archive-wire-00000001",
            "Wire",
            "wire",
        ),
        publisher="Wire",
        primary_symbol="AAA",
        related_symbols=("AAA", "BBB"),
        title=title,
        link=f"https://example.test/{article_key}",
        published_at_utc=published_at,
        ingested_at_utc=ingested_at,
    )
    return archive_occurrence_id(article_key, occurrence), occurrence


def _historical_observation(
    *,
    article_key: str,
    published_at: datetime | None,
    ingested_at: datetime | None,
    seen_at: datetime,
    title: str,
) -> ArchiveOccurrenceObservationV1:
    occurrence_id, occurrence = _historical_occurrence(
        article_key=article_key,
        published_at=published_at,
        ingested_at=ingested_at,
        title=title,
    )
    return ArchiveOccurrenceObservationV1(article_key, occurrence_id, occurrence, seen_at)


def test_historical_cutoff_snapshot_physically_filters_and_replays_after_append():
    """Catches future/out-of-window rows or a mutable whole-catalog hash entering replay identity."""

    builder = getattr(archive_catalog, "build_archive_decision_snapshot", None)
    assert callable(builder), "build_archive_decision_snapshot must be implemented"
    in_window_first = _historical_observation(
        article_key="article-in-window",
        published_at=datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc),
        seen_at=datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc),
        title="In-window article",
    )
    in_window_repeat = ArchiveOccurrenceObservationV1(
        in_window_first.article_key,
        in_window_first.occurrence_id,
        in_window_first.occurrence,
        datetime(2026, 8, 24, 9, 30, tzinfo=timezone.utc),
    )
    excluded = (
        _historical_observation(
            article_key="article-before-window",
            published_at=datetime(2026, 8, 24, 5, 59, tzinfo=timezone.utc),
            ingested_at=datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 8, 1, tzinfo=timezone.utc),
            title="Before window",
        ),
        _historical_observation(
            article_key="article-after-cutoff",
            published_at=datetime(2026, 8, 24, 9, 1, tzinfo=timezone.utc),
            ingested_at=datetime(2026, 8, 24, 9, 2, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 9, 3, tzinfo=timezone.utc),
            title="After cutoff",
        ),
        _historical_observation(
            article_key="article-seen-after-freeze",
            published_at=datetime(2026, 8, 24, 8, 5, tzinfo=timezone.utc),
            ingested_at=datetime(2026, 8, 24, 8, 6, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 10, 1, tzinfo=timezone.utc),
            title="Seen later",
        ),
        _historical_observation(
            article_key="article-null-published",
            published_at=None,
            ingested_at=datetime(2026, 8, 24, 8, 6, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 8, 7, tzinfo=timezone.utc),
            title="Null published",
        ),
        _historical_observation(
            article_key="article-null-ingested",
            published_at=datetime(2026, 8, 24, 8, 8, tzinfo=timezone.utc),
            ingested_at=None,
            seen_at=datetime(2026, 8, 24, 8, 9, tzinfo=timezone.utc),
            title="Null ingested",
        ),
    )
    base_rows = tuple(reversed((in_window_repeat, *excluded, in_window_first)))
    snapshot = builder(
        base_rows,
        article_window_started_at_utc=HISTORICAL_WINDOW_START,
        news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
        collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )

    assert snapshot.schema_version == "archive-decision-snapshot-v2"
    assert [
        (row.article_key, row.occurrence_id, row.seen_at_utc)
        for row in snapshot.cutoff_observations
    ] == [
        ("article-in-window", in_window_first.occurrence_id, datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)),
        ("article-in-window", in_window_first.occurrence_id, datetime(2026, 8, 24, 9, 30, tzinfo=timezone.utc)),
    ]
    assert [article.article_key for article in snapshot.articles] == ["article-in-window"]
    assert [item.occurrence_id for item in snapshot.articles[0].occurrences] == [
        in_window_first.occurrence_id
    ]
    assert set(snapshot.to_mapping()) == {
        "schema_version",
        "upstream_observation_set_hash_at_collection_freeze",
        "article_window_started_at_utc",
        "news_content_cutoff_utc",
        "collection_frozen_at_utc",
        "artifact_created_at_utc",
        "cutoff_observations",
        "articles",
        "article_snapshot_hash",
        "snapshot_hash",
    }
    assert snapshot.upstream_observation_set_hash_at_collection_freeze == "6eb5a5d238a2fa45ac8f54b60925a86cda12da3bc603a68b669d67e6a428d9e5"
    assert snapshot.article_snapshot_hash == "459f1abd5f3eda3bc15b468fa4799b2a5bf372a27863c5baff52d1cc505d3049"
    assert snapshot.snapshot_hash == "6aa67da5368d9e7c47759dfe34fb26487f1a4a11792608fcd9d40f36d2dd9a06"

    later_append = _historical_observation(
        article_key="article-appended-later",
        published_at=datetime(2026, 8, 24, 8, 20, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 24, 10, 2, tzinfo=timezone.utc),
        seen_at=datetime(2026, 8, 24, 10, 3, tzinfo=timezone.utc),
        title="Appended later",
    )
    replay = builder(
        (*base_rows, later_append),
        article_window_started_at_utc=HISTORICAL_WINDOW_START,
        news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
        collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )
    assert replay == snapshot
    assert replay.upstream_observation_set_hash_at_collection_freeze == snapshot.upstream_observation_set_hash_at_collection_freeze
    assert replay.snapshot_hash == snapshot.snapshot_hash


def test_historical_cutoff_archive_round_trip_rejects_nested_tampering(tmp_path: Path):
    """Catches permissive readers that trust nested identities, key sets, or stored hashes."""

    builder = getattr(archive_catalog, "build_archive_decision_snapshot", None)
    writer = getattr(archive_catalog, "write_archive_decision_snapshot", None)
    reader = getattr(archive_catalog, "read_archive_decision_snapshot", None)
    assert callable(builder) and callable(writer) and callable(reader)
    observation = _historical_observation(
        article_key="article-in-window",
        published_at=datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc),
        seen_at=datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc),
        title="In-window article",
    )
    snapshot = builder(
        (observation,),
        article_window_started_at_utc=HISTORICAL_WINDOW_START,
        news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
        collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )
    path = tmp_path / "archive-decision.json"
    writer(snapshot, path)
    assert reader(path) == snapshot

    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["articles"][0]["occurrences"][0]["title"] = "Tampered title"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="identity|hash"):
        reader(path)

    raw = snapshot.to_mapping()
    raw["unexpected"] = True
    path.write_text(json.dumps(raw, default=str), encoding="utf-8")
    with pytest.raises(ValueError, match="keys must match exactly"):
        reader(path)


def test_historical_cutoff_archive_context_rejects_recomputed_omission():
    """Catches a truncated archive artifact whose embedded projection and hashes are internally valid."""

    builder = archive_catalog.build_archive_decision_snapshot
    verifier = getattr(archive_catalog, "verify_archive_decision_snapshot_against_observations", None)
    assert callable(verifier), "archive contextual verifier must be implemented"
    first = _historical_observation(
        article_key="article-first",
        published_at=datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 24, 8, 10, tzinfo=timezone.utc),
        seen_at=datetime(2026, 8, 24, 8, 20, tzinfo=timezone.utc),
        title="First eligible article",
    )
    omitted = _historical_observation(
        article_key="article-omitted",
        published_at=datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc),
        ingested_at=datetime(2026, 8, 24, 8, 40, tzinfo=timezone.utc),
        seen_at=datetime(2026, 8, 24, 8, 50, tzinfo=timezone.utc),
        title="Omitted eligible article",
    )
    truncated = builder(
        (first,),
        article_window_started_at_utc=HISTORICAL_WINDOW_START,
        news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
        collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )
    serialized = json.loads(canonical_json_bytes(truncated.to_mapping()))
    assert archive_catalog.ArchiveDecisionSnapshotV2.from_mapping(serialized) == truncated

    with pytest.raises(ValueError, match="context|observation|journal"):
        verifier(
            truncated,
            (first, omitted),
            expected_article_window_started_at_utc=HISTORICAL_WINDOW_START,
            expected_news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
            expected_collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
            expected_artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )


@pytest.mark.parametrize(
    "tampered_times",
    (
        {"article_window_started_at_utc": datetime(2026, 8, 24, 7, 0, tzinfo=timezone.utc)},
        {"news_content_cutoff_utc": datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc)},
        {"collection_frozen_at_utc": datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)},
        {"artifact_created_at_utc": datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)},
    ),
)
def test_historical_cutoff_archive_context_rejects_intrinsically_rehashed_time_drift(
    tampered_times: dict[str, datetime],
):
    """Catches trusting artifact-owned window/freeze/create times after rows and hashes are rebuilt."""

    journal = (
        _historical_observation(
            article_key="article-early",
            published_at=datetime(2026, 8, 24, 6, 30, tzinfo=timezone.utc),
            ingested_at=datetime(2026, 8, 24, 6, 40, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 6, 50, tzinfo=timezone.utc),
            title="Early eligible article",
        ),
        _historical_observation(
            article_key="article-late",
            published_at=datetime(2026, 8, 24, 8, 30, tzinfo=timezone.utc),
            ingested_at=datetime(2026, 8, 24, 8, 40, tzinfo=timezone.utc),
            seen_at=datetime(2026, 8, 24, 9, 30, tzinfo=timezone.utc),
            title="Late eligible article",
        ),
    )
    attacker_times = {
        "article_window_started_at_utc": HISTORICAL_WINDOW_START,
        "news_content_cutoff_utc": HISTORICAL_NEWS_CUTOFF,
        "collection_frozen_at_utc": HISTORICAL_COLLECTION_FREEZE,
        "artifact_created_at_utc": HISTORICAL_ARTIFACT_CREATED,
        **tampered_times,
    }
    attacker_snapshot = archive_catalog.build_archive_decision_snapshot(journal, **attacker_times)
    serialized = json.loads(canonical_json_bytes(attacker_snapshot.to_mapping()))
    assert archive_catalog.ArchiveDecisionSnapshotV2.from_mapping(serialized) == attacker_snapshot

    with pytest.raises(ValueError, match="time|context|expected"):
        archive_catalog.verify_archive_decision_snapshot_against_observations(
            attacker_snapshot,
            journal,
            expected_article_window_started_at_utc=HISTORICAL_WINDOW_START,
            expected_news_content_cutoff_utc=HISTORICAL_NEWS_CUTOFF,
            expected_collection_frozen_at_utc=HISTORICAL_COLLECTION_FREEZE,
            expected_artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )


def _historical_rating_record(source_id: str, *, unrated: bool = False) -> RatingRecord:
    return RatingRecord(
        source_id=source_id,
        period="2026-08",
        reliability_score=None if unrated else Decimal("80"),
        influence_score=None if unrated else Decimal("40"),
        reliability_dimensions={
            name: None if unrated else Decimal("80") for name in RELIABILITY_DIMENSIONS
        },
        influence_dimensions={
            name: None if unrated else Decimal("40") for name in INFLUENCE_DIMENSIONS
        },
        confidence=Decimal("0.90"),
        coverage=Decimal("0.80"),
        tier=None if unrated else "A",
        evidence_count=2,
        periods_observed=1,
        unrated=unrated,
        as_of=datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc),
    )


def _historical_upstream_rating_snapshot() -> RatingSnapshot:
    return RatingSnapshot(
        period="2026-08",
        status="final",
        generation="rating-generation-7",
        methodology_version="v1",
        run_id="run-7",
        evaluated_at=datetime(2026, 8, 24, 9, 30, tzinfo=timezone.utc),
        published_at=datetime(2026, 8, 24, 9, 45, tzinfo=timezone.utc),
        input_hash="a" * 64,
        records={
            "source-final": _historical_rating_record("source-final"),
            "source-unrated": _historical_rating_record("source-unrated", unrated=True),
        },
        metadata={"fixture": "historical"},
    )


def test_historical_cutoff_source_rating_snapshot_is_final_explicit_and_strict(tmp_path: Path):
    """Catches current-pointer reads, preliminary/late ratings, or implicit missing sources."""

    builder = getattr(archive_catalog, "build_source_rating_decision_snapshot", None)
    writer = getattr(archive_catalog, "write_source_rating_decision_snapshot", None)
    reader = getattr(archive_catalog, "read_source_rating_decision_snapshot", None)
    assert callable(builder) and callable(writer) and callable(reader)
    known_at = datetime(2026, 8, 24, 9, 45, tzinfo=timezone.utc)
    upstream = _historical_upstream_rating_snapshot()
    snapshot = builder(
        upstream,
        requested_source_ids=("source-unrated", "source-missing", "source-final"),
        information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )

    assert snapshot.schema_version == "source-rating-decision-snapshot-v1"
    assert snapshot.generation == "rating-generation-7"
    assert [record.source_id for record in snapshot.records] == [
        "source-final",
        "source-missing",
        "source-unrated",
    ]
    assert [record.status for record in snapshot.records] == [
        SourceRatingStatus.FINAL,
        SourceRatingStatus.UNPUBLISHED,
        SourceRatingStatus.UNRATED,
    ]
    assert snapshot.records[0].rating.to_json_mapping() == upstream.records["source-final"].to_json_mapping()
    assert snapshot.records[1].rating is None
    assert snapshot.records[2].rating.to_json_mapping() == upstream.records["source-unrated"].to_json_mapping()
    assert {record.rating_known_at_utc for record in snapshot.records} == {known_at}
    assert len({record.upstream_final_rating_snapshot_hash for record in snapshot.records}) == 1
    assert snapshot.records[0].upstream_final_rating_snapshot_hash == "c87e6e8bceb016f631f28b9a2ec6997c2c376198202d7686b5a31b937fcf6aa4"
    assert snapshot.snapshot_hash == "ae080c9180b5b5ee839c1197b253e542af810a47c23e09534d490fda975c6f7e"
    assert set(snapshot.to_mapping()) == {
        "schema_version",
        "information_cutoff_utc",
        "artifact_created_at_utc",
        "generation",
        "records",
        "snapshot_hash",
    }
    assert set(snapshot.records[0].to_mapping()) == {
        "source_id",
        "status",
        "rating",
        "rating_known_at_utc",
        "upstream_final_rating_snapshot_hash",
    }

    path = tmp_path / "source-rating-decision.json"
    writer(snapshot, path)
    assert reader(path) == snapshot
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["records"][0]["rating"]["source_id"] = "source-tampered"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="source_id|hash"):
        reader(path)

    preliminary = RatingSnapshot.from_mapping({**upstream.to_json_mapping(), "status": "preliminary"})
    with pytest.raises(ValueError, match="final"):
        builder(
            preliminary,
            requested_source_ids=("source-final",),
            information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
            artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )
    late = RatingSnapshot.from_mapping(
        {**upstream.to_json_mapping(), "published_at": "2026-08-24T10:01:00Z"}
    )
    with pytest.raises(ValueError, match="cutoff"):
        builder(
            late,
            requested_source_ids=("source-final",),
            information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
            artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )


def test_historical_cutoff_source_rating_context_rejects_recomputed_truncation_and_version_drift():
    """Catches a validly rehashed source subset or a different explicit upstream generation."""

    builder = archive_catalog.build_source_rating_decision_snapshot
    verifier = getattr(archive_catalog, "verify_source_rating_decision_snapshot_against_inputs", None)
    assert callable(verifier), "source-rating contextual verifier must be implemented"
    upstream = _historical_upstream_rating_snapshot()
    truncated = builder(
        upstream,
        requested_source_ids=("source-final",),
        information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )
    assert archive_catalog.SourceRatingDecisionSnapshotV1.from_mapping(truncated.to_mapping()) == truncated

    with pytest.raises(ValueError, match="context|source|requested"):
        verifier(
            truncated,
            requested_source_ids=("source-final", "source-unrated", "source-missing"),
            final_rating_snapshot=upstream,
            expected_information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
            expected_artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )

    drifted = RatingSnapshot.from_mapping(
        {**upstream.to_json_mapping(), "generation": "rating-generation-drift"}
    )
    with pytest.raises(ValueError, match="context|upstream|generation|version"):
        verifier(
            truncated,
            requested_source_ids=("source-final",),
            final_rating_snapshot=drifted,
            expected_information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
            expected_artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )


@pytest.mark.parametrize(
    "tampered_times",
    (
        {"information_cutoff_utc": datetime(2026, 8, 24, 9, 50, tzinfo=timezone.utc)},
        {"artifact_created_at_utc": datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)},
    ),
)
def test_historical_cutoff_source_rating_context_rejects_intrinsically_rehashed_time_drift(
    tampered_times: dict[str, datetime],
):
    """Catches trusting artifact-owned information/create times after rating hashes are rebuilt."""

    upstream = _historical_upstream_rating_snapshot()
    attacker_times = {
        "information_cutoff_utc": HISTORICAL_COLLECTION_FREEZE,
        "artifact_created_at_utc": HISTORICAL_ARTIFACT_CREATED,
        **tampered_times,
    }
    attacker_snapshot = archive_catalog.build_source_rating_decision_snapshot(
        upstream,
        requested_source_ids=("source-final", "source-unrated", "source-missing"),
        **attacker_times,
    )
    serialized = json.loads(canonical_json_bytes(attacker_snapshot.to_mapping()))
    assert archive_catalog.SourceRatingDecisionSnapshotV1.from_mapping(serialized) == attacker_snapshot

    with pytest.raises(ValueError, match="time|context|expected"):
        archive_catalog.verify_source_rating_decision_snapshot_against_inputs(
            attacker_snapshot,
            requested_source_ids=("source-final", "source-unrated", "source-missing"),
            final_rating_snapshot=upstream,
            expected_information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
            expected_artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
        )


def test_historical_cutoff_source_rating_reader_rejects_rehashed_provisional_rating(tmp_path: Path):
    """Catches intrinsic acceptance of a provisional nested rating after an attacker recomputes hashes."""

    upstream = _historical_upstream_rating_snapshot()
    snapshot = archive_catalog.build_source_rating_decision_snapshot(
        upstream,
        requested_source_ids=("source-final",),
        information_cutoff_utc=HISTORICAL_COLLECTION_FREEZE,
        artifact_created_at_utc=HISTORICAL_ARTIFACT_CREATED,
    )
    raw = snapshot.to_mapping()
    raw["records"][0]["rating"]["provisional"] = True
    payload = dict(raw)
    payload.pop("snapshot_hash")
    raw["snapshot_hash"] = canonical_sha256(payload)
    path = tmp_path / "provisional-tamper.json"
    path.write_bytes(canonical_json_bytes(raw))

    with pytest.raises(ValueError, match="provisional|preliminary"):
        archive_catalog.read_source_rating_decision_snapshot(path)
