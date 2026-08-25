from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

import pulsestock.research_archive as research_archive
from pulsestock.news.bounded_provider import ProviderNormalizedResultV1
from pulsestock.news.source_rating_archive_catalog import (
    ArchiveArticleOccurrence,
    PublisherIdentity,
)
from pulsestock.research_archive import (
    normalise_company_facts,
    normalise_sec_filings,
    normalise_sec_ticker_map,
    parse_yahoo_chart,
    parse_yahoo_news,
)


T1 = datetime(2026, 8, 24, 9, 0, tzinfo=timezone.utc)
T2 = datetime(2026, 8, 24, 10, 0, tzinfo=timezone.utc)
PUBLISHED = datetime(2026, 8, 24, 8, 0, tzinfo=timezone.utc)


def _append_only_occurrence(
    *,
    title: str = "Initial title",
    ingested_at: datetime = T1,
) -> ArchiveArticleOccurrence:
    return ArchiveArticleOccurrence(
        identity=PublisherIdentity("archive-wire-00000001", "Wire", "wire"),
        publisher="Wire",
        primary_symbol="AAA",
        related_symbols=("AAA", "BBB"),
        title=title,
        link="HTTPS://Example.TEST:443/news/./item?b=2&a=1#fragment",
        published_at_utc=PUBLISHED,
        ingested_at_utc=ingested_at,
    )


def test_append_only_archive_occurrence_id_has_exact_canonical_identity_payload():
    """Catches a hash that omits an identity field or bypasses P00 URL canonicalization."""

    occurrence_id = getattr(research_archive, "archive_occurrence_id", None)
    assert callable(occurrence_id), "archive_occurrence_id must be implemented"

    baseline = occurrence_id("article-1", _append_only_occurrence())
    assert baseline == "95f2395633351ef67110bcb20fdcce801e6e1ee8b4f714fa959dd3b82fa9cac9"
    assert occurrence_id("article-1", _append_only_occurrence(title="Corrected title")) != baseline
    changed_identity = ArchiveArticleOccurrence(
        identity=PublisherIdentity("archive-wire-00000002", "Wire", "wire"),
        publisher="Wire",
        primary_symbol="AAA",
        related_symbols=("AAA", "BBB"),
        title="Initial title",
        link="https://example.test/news/item?a=1&b=2",
        published_at_utc=PUBLISHED,
        ingested_at_utc=T1,
    )
    assert occurrence_id("article-1", changed_identity) != baseline
    assert occurrence_id(
        "article-1",
        replace(
            _append_only_occurrence(),
            identity=PublisherIdentity("archive-wire-00000001", "Different Wire", "wire"),
        ),
    ) != baseline
    assert occurrence_id(
        "article-1",
        replace(
            _append_only_occurrence(),
            identity=PublisherIdentity("archive-wire-00000001", "Wire", "different-wire"),
        ),
    ) != baseline
    assert occurrence_id(
        "article-1",
        replace(_append_only_occurrence(), link="https://example.test/news/item?a=1&b=3"),
    ) != baseline


def test_append_only_archive_journal_preserves_bytes_and_appends_repeat_observation(tmp_path: Path):
    """Catches replacement/sorting of prior journal bytes during a repeat fetch."""

    journal_type = getattr(research_archive, "ArchiveOccurrenceObservationV1", None)
    append_journal = getattr(research_archive, "append_article_observations_jsonl", None)
    occurrence_id = getattr(research_archive, "archive_occurrence_id", None)
    assert journal_type is not None, "ArchiveOccurrenceObservationV1 must be implemented"
    assert callable(append_journal), "append_article_observations_jsonl must be implemented"
    assert callable(occurrence_id), "archive_occurrence_id must be implemented"

    occurrence = _append_only_occurrence()
    stable_id = occurrence_id("article-1", occurrence)
    path = tmp_path / "articles.jsonl"
    first = journal_type("article-1", stable_id, occurrence, T1)
    assert append_journal(path, (first,)) == (first,)
    existing_bytes = path.read_bytes()

    repeat = journal_type("article-1", stable_id, occurrence, T2)
    merged = append_journal(path, (repeat,))
    assert path.read_bytes().startswith(existing_bytes)
    assert len(merged) == 2
    assert [item.occurrence_id for item in merged] == [stable_id, stable_id]
    assert [item.occurrence.ingested_at_utc for item in merged] == [T1, T1]
    assert [item.seen_at_utc for item in merged] == [T1, T2]
    written_rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["seen_at_utc"] for row in written_rows] == ["2026-08-24T09:00:00Z", "2026-08-24T10:00:00Z"]

    bytes_before_content_change = path.read_bytes()
    changed = _append_only_occurrence(title="Corrected title")
    changed_id = occurrence_id("article-1", changed)
    content_version = journal_type("article-1", changed_id, changed, T2)
    merged = append_journal(path, (content_version,))
    assert path.read_bytes().startswith(bytes_before_content_change)
    assert [item.occurrence_id for item in merged] == [stable_id, stable_id, changed_id]
    assert changed_id != stable_id


def test_append_only_archive_journal_rejects_reused_occurrence_id_with_conflicting_identity(tmp_path: Path):
    """Catches a corrupt journal that claims one occurrence ID for two identities."""

    journal_type = getattr(research_archive, "ArchiveOccurrenceObservationV1", None)
    append_journal = getattr(research_archive, "append_article_observations_jsonl", None)
    occurrence_id = getattr(research_archive, "archive_occurrence_id", None)
    assert journal_type is not None, "ArchiveOccurrenceObservationV1 must be implemented"
    assert callable(append_journal), "append_article_observations_jsonl must be implemented"
    assert callable(occurrence_id), "archive_occurrence_id must be implemented"

    original = _append_only_occurrence()
    stable_id = occurrence_id("article-1", original)
    path = tmp_path / "articles.jsonl"
    append_journal(path, (journal_type("article-1", stable_id, original, T1),))
    conflicting = _append_only_occurrence(title="Tampered title")
    with pytest.raises(ValueError, match="occurrence id.*identity"):
        append_journal(path, (journal_type("article-1", stable_id, conflicting, T2),))


def test_append_only_archive_refetch_resolves_first_ingestion_and_separates_unterminated_rows(tmp_path: Path):
    """Catches use of t2 in the identity and invalid JSONL after a no-newline append."""

    journal_type = research_archive.ArchiveOccurrenceObservationV1
    append_journal = research_archive.append_article_observations_jsonl
    occurrence_id = research_archive.archive_occurrence_id
    path = tmp_path / "articles.jsonl"
    first_occurrence = _append_only_occurrence(ingested_at=T1)
    first = journal_type("article-1", occurrence_id("article-1", first_occurrence), first_occurrence, T1)
    append_journal(path, (first,))
    prefix_without_newline = path.read_bytes().removesuffix(b"\n")
    path.write_bytes(prefix_without_newline)

    refetched_occurrence = _append_only_occurrence(ingested_at=T2)
    refetched = journal_type(
        "article-1",
        occurrence_id("article-1", refetched_occurrence),
        refetched_occurrence,
        T2,
    )
    merged = append_journal(path, (refetched,))

    assert path.read_bytes().startswith(prefix_without_newline)
    assert path.read_bytes()[len(prefix_without_newline):].startswith(b"\n")
    assert [row.occurrence_id for row in merged] == [first.occurrence_id, first.occurrence_id]
    assert [row.occurrence.ingested_at_utc for row in merged] == [T1, T1]
    assert [row.seen_at_utc for row in merged] == [T1, T2]
    reread_rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len(reread_rows) == 2


def test_append_only_yahoo_archive_boundary_preserves_prior_bytes_on_refetch(tmp_path: Path):
    """Catches `_collect_yahoo` routing news through destructive legacy `_merge_jsonl`."""

    class FakeYahooClient:
        def get_json(self, url, *, source, params):
            assert url == research_archive.YAHOO_SEARCH_URL
            assert source == "yahoo"
            return {
                "news": [
                    {
                        "uuid": "yahoo-article-1",
                        "title": "Yahoo title",
                        "publisher": "Yahoo Wire",
                        "link": "https://example.test/yahoo?id=1",
                        "providerPublishTime": 1_724_485_600,
                        "relatedTickers": ["AAA", "BBB"],
                    }
                ]
            }

    collector = object.__new__(research_archive.ResearchArchiveCollector)
    collector.client = FakeYahooClient()
    collector.config = {"news_count": 30}
    company_dir = tmp_path / "company"
    collector._collect_yahoo("AAA", company_dir, T1, collect_news=True, collect_intraday=False)
    path = company_dir / "news" / "articles.jsonl"
    first_bytes = path.read_bytes()

    collector._collect_yahoo("AAA", company_dir, T2, collect_news=True, collect_intraday=False)
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert path.read_bytes().startswith(first_bytes)
    assert len(rows) == 2
    assert [row["occurrence_id"] for row in rows] == [rows[0]["occurrence_id"], rows[0]["occurrence_id"]]
    assert [row["occurrence"]["ingested_at_utc"] for row in rows] == ["2026-08-24T09:00:00Z", "2026-08-24T09:00:00Z"]
    assert [row["seen_at_utc"] for row in rows] == ["2026-08-24T09:00:00Z", "2026-08-24T10:00:00Z"]


# Mutation caught: a provider binding that bypasses the archive-owned publisher resolver
# or replaces the first ingestion time on a repeat observation.
def test_append_only_provider_result_boundary_resolves_publisher_and_preserves_first_ingestion(tmp_path: Path):
    published = datetime(2026, 8, 25, 9, 0, tzinfo=timezone.utc)
    first_seen = datetime(2026, 8, 25, 10, 0, tzinfo=timezone.utc)
    second_seen = datetime(2026, 8, 25, 11, 0, tzinfo=timezone.utc)
    result = ProviderNormalizedResultV1(
        provider_result_hash="a" * 64,
        provider_result_id="provider-article-1",
        provider_source_id="raw-provider-source",
        provider_source_name="Fixture Wire",
        title="Fixture title",
        url="https://fixture.invalid/article?a=1&b=2",
        published_at_utc=published,
        content_fingerprint="b" * 64,
    )
    path = tmp_path / "provider-observations.jsonl"

    first = research_archive.append_provider_result_observation(
        path, result, primary_symbol="ACME", observed_at_utc=first_seen,
        publisher_aliases={"Fixture Wire": "Fixture News Service"},
    )
    second = research_archive.append_provider_result_observation(
        path, result, primary_symbol="ACME", observed_at_utc=second_seen,
        publisher_aliases={"Fixture Wire": "Fixture News Service"},
    )

    assert first.occurrence.identity.source_id.startswith("archive-")
    assert first.occurrence.identity.source_id != "raw-provider-source"
    assert first.occurrence.identity.display_name == "Fixture News Service"
    assert second.occurrence_id == first.occurrence_id
    assert second.occurrence.ingested_at_utc == first_seen
    assert second.seen_at_utc == second_seen


# Mutation caught: retrying the exact same append after a crash creates a duplicate sighting row.
def test_exact_provider_observation_reappend_is_noop_but_new_seen_time_appends(tmp_path: Path):
    published = datetime(2026, 8, 25, 9, 0, tzinfo=timezone.utc)
    first_seen = datetime(2026, 8, 25, 10, 0, tzinfo=timezone.utc)
    second_seen = datetime(2026, 8, 25, 11, 0, tzinfo=timezone.utc)
    result = ProviderNormalizedResultV1(
        "a" * 64, "provider-article-1", "raw-provider-source", "Fixture Wire",
        "Fixture title", "https://fixture.invalid/article?a=1&b=2", published, "b" * 64,
    )
    path = tmp_path / "provider-observations.jsonl"

    first = research_archive.append_provider_result_observation(
        path, result, primary_symbol="ACME", observed_at_utc=first_seen,
        publisher_aliases={"Fixture Wire": "Fixture News Service"},
    )
    retry = research_archive.append_provider_result_observation(
        path, result, primary_symbol="ACME", observed_at_utc=first_seen,
        publisher_aliases={"Fixture Wire": "Fixture News Service"},
    )
    research_archive.append_provider_result_observation(
        path, result, primary_symbol="ACME", observed_at_utc=second_seen,
        publisher_aliases={"Fixture Wire": "Fixture News Service"},
    )

    rows = path.read_text(encoding="utf-8").splitlines()
    assert retry == first
    assert len(rows) == 2
    assert [json.loads(row)["seen_at_utc"] for row in rows] == [
        "2026-08-25T10:00:00Z", "2026-08-25T11:00:00Z",
    ]


def test_normalise_sec_ticker_map_uses_padded_cik_and_yahoo_symbol_style():
    payload = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1067983, "ticker": "BRK.B", "title": "Berkshire"},
    }
    result = normalise_sec_ticker_map(payload)
    assert result["AAPL"]["cik"] == "0000320193"
    assert result["BRK-B"]["sec_name"] == "Berkshire"


def test_normalise_sec_filings_expands_columnar_rows():
    payload = {
        "cik": "320193",
        "name": "Apple Inc.",
        "filings": {
            "recent": {
                "accessionNumber": ["0001", "0002"],
                "filingDate": ["2026-01-01", "2026-02-01"],
                "form": ["10-Q", "8-K"],
            }
        },
    }
    result = normalise_sec_filings(payload)
    assert result["accessionNumber"].tolist() == ["0001", "0002"]
    assert result["cik"].iloc[0] == "0000320193"


def test_normalise_company_facts_preserves_filing_availability_date():
    payload = {
        "cik": 320193,
        "entityName": "Apple Inc.",
        "facts": {
            "us-gaap": {
                "Revenue": {
                    "label": "Revenue",
                    "description": "Revenue",
                    "units": {
                        "USD": [
                            {
                                "start": "2025-01-01",
                                "end": "2025-03-31",
                                "val": 100,
                                "filed": "2025-05-01",
                                "form": "10-Q",
                                "accn": "0001",
                            }
                        ]
                    },
                }
            }
        },
    }
    result = normalise_company_facts(payload)
    assert result.loc[0, "filed"] == "2025-05-01"
    assert result.loc[0, "value"] == 100


def test_normalise_company_facts_accepts_values_larger_than_int64():
    payload = {
        "cik": 1,
        "entityName": "Large Value Inc.",
        "facts": {
            "us-gaap": {
                "LargeValue": {
                    "units": {
                        "USD": [
                            {
                                "val": 10**25,
                                "filed": "2026-01-01",
                                "accn": "large-1",
                            }
                        ]
                    }
                }
            }
        },
    }
    result = normalise_company_facts(payload)
    assert result["value"].dtype.name == "float64"
    assert result.loc[0, "value"] == float(10**25)


def test_parse_yahoo_chart_and_news():
    chart = {
        "chart": {
            "error": None,
            "result": [
                {
                    "meta": {"currency": "USD"},
                    "timestamp": [1_700_000_000],
                    "indicators": {
                        "quote": [
                            {
                                "open": [10.0],
                                "high": [11.0],
                                "low": [9.0],
                                "close": [10.5],
                                "volume": [100],
                            }
                        ]
                    },
                }
            ],
        }
    }
    metadata, bars = parse_yahoo_chart(chart, "AAA")
    assert metadata["currency"] == "USD"
    assert bars.loc[0, "Close"] == 10.5

    news = {
        "news": [
            {
                "uuid": "id-1",
                "title": "A title",
                "publisher": "Publisher",
                "link": "https://example.com",
                "providerPublishTime": 1_700_000_000,
                "relatedTickers": ["AAA"],
            }
        ]
    }
    rows = parse_yahoo_news(
        news,
        "AAA",
        datetime.now(timezone.utc).isoformat(),
    )
    assert rows[0]["symbol"] == "AAA"
    assert rows[0]["published_at_utc"] is not None
