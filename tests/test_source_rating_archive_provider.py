from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from dataclasses import replace
from decimal import Decimal

import pytest

from pulsestock.news.source_rating_archive_catalog import (
    ArchiveBootstrapProgress,
    ArchiveCatalogSnapshot,
    ArchiveRatingConfig,
    PublisherStats,
)
from pulsestock.news.source_rating_models import (
    RELIABILITY_DIMENSIONS,
    SourceProfile,
)
from pulsestock.news.source_rating_archive_provider import (
    ArchiveSourceEvidenceProvider,
    agenda_setting_pickup,
    audience_reach,
    availability_continuity,
    citation_syndication,
    distribution_breadth,
)


UTC = timezone.utc


def _config(tmp_path, *, category: str = "financial_analysis") -> ArchiveRatingConfig:
    return ArchiveRatingConfig(
        archive_root=tmp_path / "archive",
        generated_profile_filename="archive.generated.json",
        progress_root=tmp_path / "state",
        malformed_failure_ratio=Decimal("0.05"),
        source_limit=None,
        aliases={},
        category_publishers={category: ()},
        category_priors={category: (Decimal("65"), Decimal("52"), Decimal("62"), Decimal("60"), Decimal("58"), Decimal("52"), Decimal("72"))},
        engagement_priors={category: Decimal("58")},
    )


def _profile(source_id: str = "archive-source-a", category: str = "financial_analysis") -> SourceProfile:
    return SourceProfile(
        source_id=source_id,
        parent_source_id=source_id,
        display_name=source_id,
        source_category=category,
        observed_periods=("2026-08",),
    )


def _stats(
    source_id: str = "archive-source-a",
    *,
    category: str = "financial_analysis",
    unique_articles: int = 4,
    distinct_symbols: int = 2,
    active_dates=(date(2026, 8, 1), date(2026, 8, 2)),
    article_reuse_counts=(1, 2),
    earliest_symbol_day_credit: Decimal = Decimal("1.5"),
    last_published_at: datetime | None = datetime(2026, 8, 2, tzinfo=UTC),
) -> PublisherStats:
    first = datetime(2026, 8, 1, tzinfo=UTC) if active_dates else None
    return PublisherStats(
        source_id=source_id,
        publisher=source_id,
        category=category,
        unique_articles=unique_articles,
        distinct_symbols=distinct_symbols,
        active_dates=tuple(active_dates),
        article_reuse_counts=tuple(article_reuse_counts),
        earliest_symbol_day_credit=earliest_symbol_day_credit,
        observed_months=("2026-08",),
        first_published_at=first,
        last_published_at=last_published_at,
    )


def _snapshot(tmp_path, stats=None, *, started=date(2026, 8, 1), ended=date(2026, 8, 10)) -> ArchiveCatalogSnapshot:
    stats = stats or (_stats(),)
    profiles = tuple(_profile(item.source_id, item.category) for item in stats)
    return ArchiveCatalogSnapshot(
        period="2026-08",
        profiles=profiles,
        publishers={item.source_id: item for item in stats},
        corpus_started_at=datetime.combine(started, datetime.min.time(), tzinfo=UTC),
        corpus_ended_at=datetime.combine(ended, datetime.min.time(), tzinfo=UTC),
        files_scanned=2,
        rows_read=sum(item.unique_articles for item in stats),
        malformed_rows=0,
    )


def test_archive_proxy_formulas_have_decimal_bounds_and_empty_denominators():
    assert audience_reach(0, 0) == Decimal("0")
    assert distribution_breadth(2, 0) == Decimal("0")
    assert citation_syndication((1, 2), 0) == Decimal("0")
    assert agenda_setting_pickup(Decimal("1"), Decimal("0")) == Decimal("0")
    assert availability_continuity((date(2026, 8, 1),), 0) == Decimal("0")
    assert audience_reach(1, 4) == Decimal("43.06765580733930647815960288")
    assert distribution_breadth(1, 3) <= Decimal("100")


def test_archive_provider_caps_reuse_and_shares_earliest_ties():
    assert citation_syndication((100,), 20) == Decimal("100")
    # A symbol/day earliest tie gives each publisher half a point before the
    # batch normalization step.
    assert agenda_setting_pickup(Decimal("0.5"), Decimal("1")) == Decimal("50")


def test_archive_provider_builds_two_deterministic_records_and_progress(tmp_path):
    config = _config(tmp_path)
    snapshot = _snapshot(tmp_path, (_stats(), _stats("archive-source-b", unique_articles=8, distinct_symbols=4, earliest_symbol_day_credit=Decimal("2"))))
    progress = ArchiveBootstrapProgress(config.progress_root, "2026-08")
    provider = ArchiveSourceEvidenceProvider(config, snapshot, progress=progress)
    deadline = datetime.now(UTC) + timedelta(minutes=1)
    first = provider.refresh_public_evidence("2026-08", snapshot.profiles, deadline=deadline, timeout=1, rate_limit=1, cache_policy={"max_staleness_days": 31})
    second = provider.refresh_public_evidence("2026-08", tuple(reversed(snapshot.profiles)), deadline=deadline, timeout=1, rate_limit=1, cache_policy={"max_staleness_days": 31})
    assert len(first.records) == 4
    assert [(item.source_id, item.observation_base) for item in first.records] == [
        ("archive-source-a", "provisional_category_prior"),
        ("archive-source-a", "public_proxy"),
        ("archive-source-b", "provisional_category_prior"),
        ("archive-source-b", "public_proxy"),
    ]
    assert first.to_mapping() == second.to_mapping()
    assert progress.read()["state"] == "evidence_built"
    for source_id in ("archive-source-a", "archive-source-b"):
        assert sum(item.source_id == source_id for item in first.records) == 2


def test_archive_provider_reliability_prior_ignores_volume(tmp_path):
    config = _config(tmp_path)
    snapshot = _snapshot(tmp_path, (_stats(unique_articles=1), _stats("archive-source-b", unique_articles=1000)))
    deadline = datetime.now(UTC) + timedelta(minutes=1)
    result = ArchiveSourceEvidenceProvider(config, snapshot).refresh_public_evidence("2026-08", snapshot.profiles, deadline=deadline, timeout=1, rate_limit=1, cache_policy={"max_staleness_days": 31})
    low_result = result
    high_result = result
    low_prior = next(item for item in low_result.records if item.source_id == "archive-source-a" and item.observation_base == "provisional_category_prior")
    high_prior = next(item for item in high_result.records if item.source_id == "archive-source-b" and item.observation_base == "provisional_category_prior")
    assert tuple(low_prior.dimensions[key] for key in RELIABILITY_DIMENSIONS) == tuple(high_prior.dimensions[key] for key in RELIABILITY_DIMENSIONS)
    assert low_prior.observation_base == "provisional_category_prior"
    low_proxy = next(item for item in low_result.records if item.source_id == "archive-source-a" and item.observation_base == "public_proxy")
    high_proxy = next(item for item in high_result.records if item.source_id == "archive-source-b" and item.observation_base == "public_proxy")
    assert high_proxy.dimensions["audience_reach"] > low_proxy.dimensions["audience_reach"]


def test_archive_provider_rejects_missing_snapshot_profile_and_deadline(tmp_path):
    config = _config(tmp_path)
    profile = _profile()
    with pytest.raises((RuntimeError, ValueError)):
        ArchiveSourceEvidenceProvider(config).refresh_public_evidence("2026-08", (profile,), deadline=datetime.now(UTC) + timedelta(minutes=1), timeout=1, rate_limit=1, cache_policy={})
    snapshot = _snapshot(tmp_path)
    provider = ArchiveSourceEvidenceProvider(config, snapshot)
    with pytest.raises(ValueError, match="profile"):
        provider.refresh_public_evidence("2026-08", (_profile("missing"),), deadline=datetime.now(UTC) + timedelta(minutes=1), timeout=1, rate_limit=1, cache_policy={})
    with pytest.raises(TimeoutError):
        provider.refresh_public_evidence("2026-08", (profile,), deadline=datetime.now(UTC) - timedelta(seconds=1), timeout=1, rate_limit=1, cache_policy={})


def test_archive_provider_rejects_profile_missing_from_snapshot_profiles(tmp_path):
    config = _config(tmp_path)
    snapshot = replace(_snapshot(tmp_path), profiles=())
    provider = ArchiveSourceEvidenceProvider(config, snapshot)
    with pytest.raises(ValueError, match="snapshot profiles"):
        provider.refresh_public_evidence("2026-08", (_profile(),), deadline=datetime.now(UTC) + timedelta(minutes=1), timeout=1, rate_limit=1, cache_policy={"max_staleness_days": 31})


def test_archive_provider_rejects_stale_corpus_before_records_or_progress(tmp_path):
    config = _config(tmp_path)
    snapshot = _snapshot(tmp_path, (_stats(),), ended=date(2020, 1, 1))
    progress = ArchiveBootstrapProgress(config.progress_root, "2026-08")
    provider = ArchiveSourceEvidenceProvider(config, snapshot, progress=progress)
    with pytest.raises(RuntimeError, match="stale"):
        provider.refresh_public_evidence("2026-08", snapshot.profiles, deadline=datetime.now(UTC) + timedelta(minutes=1), timeout=1, rate_limit=1, cache_policy={"max_staleness_days": 1})
    assert progress.read() is None


def test_archive_provider_does_not_advance_progress_for_incomplete_batch(tmp_path):
    config = _config(tmp_path)
    invalid = replace(_stats("archive-source-b"), unique_articles=-1)
    snapshot = _snapshot(tmp_path, (_stats(), invalid))
    progress = ArchiveBootstrapProgress(config.progress_root, "2026-08")
    provider = ArchiveSourceEvidenceProvider(config, snapshot, progress=progress)
    result = provider.refresh_public_evidence(
        "2026-08", snapshot.profiles, deadline=datetime.now(UTC) + timedelta(minutes=1), timeout=1, rate_limit=1,
        cache_policy={"max_staleness_days": 31},
    )
    assert len(result.records) == 2
    assert progress.read() is None
