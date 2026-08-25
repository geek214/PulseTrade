"""Deterministic archive publisher catalog and bootstrap progress state.

This module deliberately owns only archive discovery, publisher identity, and
generated source-profile persistence.  Evidence scoring is performed by later
pipeline stages.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from .event_types import SourceRatingStatus
from .source_rating_models import RatingRecord, RatingSnapshot, SourceProfile, RELIABILITY_DIMENSIONS
from .source_rating_repository import SourceRatingRepository
from .source_rating_updater import ProfileSyncResult, SourceProfileSynchronizer
from .workflow_primitives import (
    canonical_json_bytes,
    canonical_sha256,
    canonicalize_article_url,
    format_utc_z,
    rename_file_without_overwrite,
    validate_exact_keys,
)

if TYPE_CHECKING:
    from pulsestock.research_archive import ArchiveOccurrenceObservationV1


_PERIOD_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_ALLOWED_CONFIG_KEYS = frozenset(
    {
        "archive_root",
        "generated_profile_filename",
        "progress_root",
        "malformed_failure_ratio",
        "source_limit",
        "aliases",
        "category_publishers",
        "category_priors",
        "engagement_priors",
    }
)


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _canonical(value[k]) for k in sorted(value, key=lambda x: str(x))}
    if isinstance(value, (tuple, list)):
        return [_canonical(v) for v in value]
    if isinstance(value, (set, frozenset)):
        return [_canonical(v) for v in sorted(value, key=lambda x: str(x))]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Path):
        return value.as_posix()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")


def _canonical_json_bytes(value: Any) -> bytes:
    return json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def normalise_publisher(value: Any) -> str:
    """Return the stable lookup form used for publisher identity."""

    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip().casefold()
    # Punctuation is a lookup separator.  This intentionally does not remove
    # corporate suffixes or otherwise perform fuzzy matching.
    text = "".join(ch if ch.isalnum() else " " for ch in text)
    return " ".join(text.split())


normalize_publisher = normalise_publisher


def _display_name(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(unicodedata.normalize("NFKC", str(value)).strip().split())


def _slug(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text or "publisher")[:48]


def _decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool):
        raise TypeError(f"{name} must be a decimal")
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be decimal") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def _contained(path: Path, root: Path, *, name: str) -> Path:
    root = Path(root).expanduser().resolve(strict=False)
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve(strict=False)
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"{name} must be inside {root}") from exc
    return candidate


@dataclass(frozen=True)
class PublisherIdentity:
    source_id: str
    display_name: str
    normalized_name: str


def resolve_archive_publisher_identity(
    publisher: Any,
    aliases: Mapping[str, str] | None = None,
) -> PublisherIdentity:
    """Resolve one archive-owned canonical publisher identity deterministically."""

    raw_display = _display_name(publisher)
    normalized = normalise_publisher(raw_display)
    if not normalized:
        raise ValueError("publisher is required")
    normalized_aliases: dict[str, str] = {}
    for raw_alias, raw_target in (aliases or {}).items():
        alias = normalise_publisher(raw_alias)
        target = _display_name(raw_target)
        if not alias or not target:
            raise ValueError("publisher aliases cannot contain blank values")
        normalized_aliases[alias] = target
    canonical_display = normalized_aliases.get(normalized, raw_display)
    canonical_norm = normalise_publisher(canonical_display)
    # Alias chains are resolved deterministically, with a cycle guard.
    seen: set[str] = set()
    while canonical_norm in normalized_aliases and canonical_norm not in seen:
        seen.add(canonical_norm)
        canonical_display = normalized_aliases[canonical_norm]
        canonical_norm = normalise_publisher(canonical_display)
    digest = hashlib.sha256(canonical_norm.encode("utf-8")).hexdigest()[:8]
    return PublisherIdentity(f"archive-{_slug(canonical_display)}-{digest}", canonical_display, canonical_norm)


@dataclass(frozen=True)
class ArchiveRatingConfig:
    archive_root: Path
    generated_profile_filename: str
    progress_root: Path
    malformed_failure_ratio: Decimal
    source_limit: int | None
    aliases: Mapping[str, str]
    category_publishers: Mapping[str, Sequence[str]]
    category_priors: Mapping[str, Sequence[Decimal]]
    engagement_priors: Mapping[str, Decimal]

    def __post_init__(self) -> None:
        object.__setattr__(self, "archive_root", Path(self.archive_root))
        object.__setattr__(self, "progress_root", Path(self.progress_root))
        filename = str(self.generated_profile_filename)
        if not filename or Path(filename).name != filename or filename in {".", ".."} or not filename.lower().endswith(".json"):
            raise ValueError("generated_profile_filename must be a JSON basename")
        object.__setattr__(self, "generated_profile_filename", filename)
        ratio = _decimal(self.malformed_failure_ratio, "malformed_failure_ratio")
        if ratio < 0 or ratio > 1:
            raise ValueError("malformed_failure_ratio must be between 0 and 1")
        object.__setattr__(self, "malformed_failure_ratio", ratio)
        if self.source_limit is not None:
            if isinstance(self.source_limit, bool) or not isinstance(self.source_limit, int) or self.source_limit <= 0:
                raise ValueError("source_limit must be a positive integer or null")
        aliases: dict[str, str] = {}
        if not isinstance(self.aliases, Mapping):
            raise TypeError("aliases must be a mapping")
        for key, value in self.aliases.items():
            norm_key, display = normalise_publisher(key), _display_name(value)
            if not norm_key or not display:
                raise ValueError("aliases cannot contain blank publishers")
            aliases[norm_key] = display
        object.__setattr__(self, "aliases", aliases)
        if not isinstance(self.category_publishers, Mapping) or not isinstance(self.category_priors, Mapping) or not isinstance(self.engagement_priors, Mapping):
            raise TypeError("category configuration must be mappings")
        pubs: dict[str, tuple[str, ...]] = {}
        seen: dict[str, str] = {}
        for category, values in self.category_publishers.items():
            cat = str(category).strip()
            if not cat or isinstance(values, (str, bytes)):
                raise ValueError("category_publishers entries must be non-empty sequences")
            normalized_values: list[str] = []
            for publisher in values:
                norm = normalise_publisher(publisher)
                if not norm:
                    raise ValueError("category publisher names cannot be blank")
                if norm in seen and seen[norm] != cat:
                    raise ValueError(f"publisher appears in multiple categories: {publisher}")
                seen[norm] = cat
                normalized_values.append(norm)
            pubs[cat] = tuple(sorted(set(normalized_values)))
        if set(pubs) != set(self.category_priors) or set(pubs) != set(self.engagement_priors):
            raise ValueError("category publishers, priors, and engagement priors must have identical keys")
        priors: dict[str, tuple[Decimal, ...]] = {}
        for category, values in self.category_priors.items():
            if isinstance(values, (str, bytes)) or len(values) != len(RELIABILITY_DIMENSIONS):
                raise ValueError("category prior vectors must have seven dimensions")
            vector = tuple(_decimal(value, f"category_priors[{category}]") for value in values)
            if any(value < 0 or value > 100 for value in vector):
                raise ValueError("category prior dimensions must be between 0 and 100")
            priors[str(category)] = vector
        engagement = {str(category): _decimal(value, f"engagement_priors[{category}]") for category, value in self.engagement_priors.items()}
        if any(value < 0 or value > 100 for value in engagement.values()):
            raise ValueError("engagement priors must be between 0 and 100")
        object.__setattr__(self, "category_publishers", pubs)
        object.__setattr__(self, "category_priors", priors)
        object.__setattr__(self, "engagement_priors", engagement)

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Any],
        *,
        settings_root: Path | None = None,
        rating_root: Path | None = None,
    ) -> "ArchiveRatingConfig":
        if not isinstance(mapping, Mapping):
            raise TypeError("archive configuration must be a mapping")
        if "news_source_rating_archive" in mapping:
            mapping = mapping["news_source_rating_archive"]
        unknown = set(mapping) - _ALLOWED_CONFIG_KEYS
        missing = _ALLOWED_CONFIG_KEYS - set(mapping)
        if unknown:
            raise ValueError(f"unknown archive configuration keys: {sorted(unknown)}")
        if missing:
            raise ValueError(f"missing archive configuration keys: {sorted(missing)}")
        project = Path(settings_root or ".").absolute()
        rating = Path(rating_root or project).absolute()
        archive_root = _contained(Path(mapping["archive_root"]), project, name="archive_root")
        progress_root = _contained(Path(mapping["progress_root"]), rating, name="progress_root")
        return cls(
            archive_root=archive_root,
            generated_profile_filename=mapping["generated_profile_filename"],
            progress_root=progress_root,
            malformed_failure_ratio=mapping["malformed_failure_ratio"],
            source_limit=mapping["source_limit"],
            aliases=mapping["aliases"],
            category_publishers=mapping["category_publishers"],
            category_priors=mapping["category_priors"],
            engagement_priors=mapping["engagement_priors"],
        )


@dataclass(frozen=True)
class PublisherStats:
    source_id: str
    publisher: str
    category: str
    unique_articles: int
    distinct_symbols: int
    active_dates: Sequence[date]
    article_reuse_counts: Sequence[int]
    earliest_symbol_day_credit: Decimal
    observed_months: Sequence[str]
    first_published_at: datetime | None
    last_published_at: datetime | None
    classifier_rule: str = "fallback"


@dataclass(frozen=True)
class ArchiveArticleOccurrence:
    """One immutable archive row attached to a global article identity."""

    identity: PublisherIdentity
    publisher: str
    primary_symbol: str | None
    related_symbols: tuple[str, ...]
    title: str
    link: str
    published_at_utc: datetime | None
    ingested_at_utc: datetime | None

    @property
    def source_id(self) -> str:
        return self.identity.source_id

    @property
    def symbols(self) -> tuple[str, ...]:
        values = set(self.related_symbols)
        if self.primary_symbol is not None:
            values.add(self.primary_symbol)
        return tuple(sorted(values))


@dataclass(frozen=True)
class ArchiveArticle:
    """All immutable archive occurrences for one globally deduplicated key."""

    article_key: str
    occurrences: tuple[ArchiveArticleOccurrence, ...]


@dataclass
class GlobalArticleAggregate:
    """Archive occurrences for one globally deduplicated article key."""

    article_key: str
    occurrences: list[ArchiveArticleOccurrence] = field(default_factory=list)

    def observe(self, occurrence: ArchiveArticleOccurrence) -> None:
        self.occurrences.append(occurrence)


@dataclass
class PublisherArticleAggregate:
    """Occurrences for one article key within one normalized publisher."""

    article_key: str
    identity: PublisherIdentity
    occurrences: list[ArchiveArticleOccurrence] = field(default_factory=list)

    def observe(self, occurrence: ArchiveArticleOccurrence) -> None:
        self.occurrences.append(occurrence)


@dataclass(frozen=True)
class ArchiveCatalogSnapshot:
    period: str
    profiles: Sequence[SourceProfile]
    publishers: Mapping[str, PublisherStats]
    corpus_started_at: datetime
    corpus_ended_at: datetime
    files_scanned: int
    rows_read: int
    malformed_rows: int
    global_unique_articles: int = 0
    articles: Sequence[ArchiveArticle] = ()

    @property
    def article_snapshot_hash(self) -> str:
        payload = [
            {
                "article_key": article.article_key,
                "occurrences": [
                    {
                        "ingested_at_utc": occurrence.ingested_at_utc,
                        "link": occurrence.link,
                        "primary_symbol": occurrence.primary_symbol,
                        "published_at_utc": occurrence.published_at_utc,
                        "publisher": occurrence.publisher,
                        "related_symbols": occurrence.related_symbols,
                        "source_id": occurrence.source_id,
                        "title": occurrence.title,
                    }
                    for occurrence in article.occurrences
                ],
            }
            for article in self.articles
        ]
        return hashlib.sha256(_canonical_json_bytes(payload)).hexdigest()


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_ARCHIVE_DECISION_SNAPSHOT_KEYS = (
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
)
_SOURCE_RATING_DECISION_SNAPSHOT_KEYS = (
    "schema_version",
    "information_cutoff_utc",
    "artifact_created_at_utc",
    "generation",
    "records",
    "snapshot_hash",
)
_RATING_RECORD_KEYS = (
    "as_of",
    "channel",
    "confidence",
    "contradiction",
    "coverage",
    "evidence_conflict",
    "evidence_count",
    "evidence_basis",
    "reliability_evidence_basis",
    "influence_evidence_basis",
    "influence_adjustment",
    "influence_dimensions",
    "influence_score",
    "influence_score_raw",
    "inheritance_status",
    "intervention_reasons",
    "input_hash",
    "methodology_version",
    "parent_source_id",
    "period",
    "periods_observed",
    "provisional",
    "reliability_dimensions",
    "reliability_adjustment",
    "reliability_score",
    "reliability_score_raw",
    "severe_evidence_types",
    "source_id",
    "tier",
    "rating_tier",
    "unrated",
)


def _required_text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} is required")
    return value.strip()


def _required_sha256(value: object, *, context: str) -> str:
    text = _required_text(value, context=context)
    if _SHA256_RE.fullmatch(text) is None:
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return text


def _utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _parse_utc_z(value: object, *, context: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"{context} must be a UTC Z timestamp")
    try:
        parsed = datetime.fromisoformat(value.removesuffix("Z") + "+00:00")
    except ValueError as exc:
        raise ValueError(f"{context} must be a UTC Z timestamp") from exc
    return _utc(parsed, context=context)


@dataclass(frozen=True)
class ArchiveDecisionPublisher:
    source_id: str
    display_name: str
    normalized_name: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "source_id", _required_text(self.source_id, context="source_id"))
        object.__setattr__(self, "display_name", _required_text(self.display_name, context="display_name"))
        normalized = _required_text(self.normalized_name, context="normalized_name")
        if normalise_publisher(normalized) != normalized:
            raise ValueError("normalized_name must use archive publisher normalization")
        object.__setattr__(self, "normalized_name", normalized)

    def to_mapping(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "display_name": self.display_name,
            "normalized_name": self.normalized_name,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArchiveDecisionPublisher":
        validate_exact_keys(
            value,
            ("source_id", "display_name", "normalized_name"),
            context="archive decision publisher",
        )
        return cls(
            source_id=value["source_id"],
            display_name=value["display_name"],
            normalized_name=value["normalized_name"],
        )


@dataclass(frozen=True)
class ArchiveDecisionOccurrence:
    occurrence_id: str
    publisher_identity: ArchiveDecisionPublisher
    publisher: str
    primary_symbol: str | None
    related_symbols: tuple[str, ...]
    title: str
    link: str
    published_at_utc: datetime
    ingested_at_utc: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "occurrence_id", _required_sha256(self.occurrence_id, context="occurrence_id"))
        if not isinstance(self.publisher_identity, ArchiveDecisionPublisher):
            raise TypeError("publisher_identity must be ArchiveDecisionPublisher")
        object.__setattr__(self, "publisher", _required_text(self.publisher, context="publisher"))
        if self.primary_symbol is not None:
            object.__setattr__(self, "primary_symbol", _required_text(self.primary_symbol, context="primary_symbol"))
        related = tuple(self.related_symbols)
        if any(not isinstance(item, str) or not item.strip() for item in related):
            raise ValueError("related_symbols must contain non-empty strings")
        normalized_related = tuple(sorted(set(item.strip() for item in related)))
        if related != normalized_related:
            raise ValueError("related_symbols must be sorted and unique")
        object.__setattr__(self, "related_symbols", normalized_related)
        object.__setattr__(self, "title", _required_text(self.title, context="title"))
        link = _required_text(self.link, context="link")
        if canonicalize_article_url(link) != link:
            raise ValueError("link must be a canonical article URL")
        object.__setattr__(self, "link", link)
        published = _utc(self.published_at_utc, context="published_at_utc")
        ingested = _utc(self.ingested_at_utc, context="ingested_at_utc")
        if published > ingested:
            raise ValueError("published_at_utc must not follow ingested_at_utc")
        object.__setattr__(self, "published_at_utc", published)
        object.__setattr__(self, "ingested_at_utc", ingested)

    def to_mapping(self) -> dict[str, object]:
        return {
            "occurrence_id": self.occurrence_id,
            "publisher_identity": self.publisher_identity.to_mapping(),
            "publisher": self.publisher,
            "primary_symbol": self.primary_symbol,
            "related_symbols": list(self.related_symbols),
            "title": self.title,
            "link": self.link,
            "published_at_utc": format_utc_z(self.published_at_utc),
            "ingested_at_utc": format_utc_z(self.ingested_at_utc),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArchiveDecisionOccurrence":
        validate_exact_keys(
            value,
            (
                "occurrence_id",
                "publisher_identity",
                "publisher",
                "primary_symbol",
                "related_symbols",
                "title",
                "link",
                "published_at_utc",
                "ingested_at_utc",
            ),
            context="archive decision occurrence",
        )
        publisher_identity = value["publisher_identity"]
        if not isinstance(publisher_identity, Mapping):
            raise TypeError("publisher_identity must be a mapping")
        related = value["related_symbols"]
        if not isinstance(related, list):
            raise TypeError("related_symbols must be a list")
        primary_symbol = value["primary_symbol"]
        if primary_symbol is not None and not isinstance(primary_symbol, str):
            raise TypeError("primary_symbol must be a string or null")
        return cls(
            occurrence_id=value["occurrence_id"],
            publisher_identity=ArchiveDecisionPublisher.from_mapping(publisher_identity),
            publisher=value["publisher"],
            primary_symbol=primary_symbol,
            related_symbols=tuple(related),
            title=value["title"],
            link=value["link"],
            published_at_utc=_parse_utc_z(value["published_at_utc"], context="published_at_utc"),
            ingested_at_utc=_parse_utc_z(value["ingested_at_utc"], context="ingested_at_utc"),
        )


@dataclass(frozen=True)
class ArchiveDecisionArticle:
    article_key: str
    occurrences: tuple[ArchiveDecisionOccurrence, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "article_key", _required_text(self.article_key, context="article_key"))
        occurrences = tuple(self.occurrences)
        if not occurrences or any(not isinstance(item, ArchiveDecisionOccurrence) for item in occurrences):
            raise ValueError("article occurrences must be non-empty ArchiveDecisionOccurrence values")
        if occurrences != tuple(sorted(occurrences, key=lambda item: item.occurrence_id)):
            raise ValueError("article occurrences must be ordered by occurrence_id")
        if len({item.occurrence_id for item in occurrences}) != len(occurrences):
            raise ValueError("article occurrence ids must be unique")
        from pulsestock.research_archive import archive_occurrence_id

        for item in occurrences:
            legacy_occurrence = ArchiveArticleOccurrence(
                identity=PublisherIdentity(
                    item.publisher_identity.source_id,
                    item.publisher_identity.display_name,
                    item.publisher_identity.normalized_name,
                ),
                publisher=item.publisher,
                primary_symbol=item.primary_symbol,
                related_symbols=item.related_symbols,
                title=item.title,
                link=item.link,
                published_at_utc=item.published_at_utc,
                ingested_at_utc=item.ingested_at_utc,
            )
            if archive_occurrence_id(self.article_key, legacy_occurrence) != item.occurrence_id:
                raise ValueError("occurrence id does not match nested occurrence identity")
        object.__setattr__(self, "occurrences", occurrences)

    def to_mapping(self) -> dict[str, object]:
        return {
            "article_key": self.article_key,
            "occurrences": [item.to_mapping() for item in self.occurrences],
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArchiveDecisionArticle":
        validate_exact_keys(value, ("article_key", "occurrences"), context="archive decision article")
        occurrences = value["occurrences"]
        if not isinstance(occurrences, list) or any(not isinstance(item, Mapping) for item in occurrences):
            raise TypeError("archive decision article occurrences must be a list of mappings")
        return cls(
            article_key=value["article_key"],
            occurrences=tuple(ArchiveDecisionOccurrence.from_mapping(item) for item in occurrences),
        )


def _archive_articles_from_observations(
    observations: Sequence["ArchiveOccurrenceObservationV1"],
) -> tuple[ArchiveDecisionArticle, ...]:
    by_article: dict[str, dict[str, ArchiveDecisionOccurrence]] = defaultdict(dict)
    identities: dict[str, Mapping[str, object]] = {}
    for observation in observations:
        occurrence = observation.occurrence
        identity_payload = observation.identity_payload
        prior = identities.setdefault(observation.occurrence_id, identity_payload)
        if prior != identity_payload:
            raise ValueError("occurrence id conflicts with occurrence identity")
        decision_occurrence = ArchiveDecisionOccurrence(
            occurrence_id=observation.occurrence_id,
            publisher_identity=ArchiveDecisionPublisher(
                source_id=occurrence.identity.source_id,
                display_name=occurrence.identity.display_name,
                normalized_name=occurrence.identity.normalized_name,
            ),
            publisher=occurrence.publisher,
            primary_symbol=occurrence.primary_symbol,
            related_symbols=tuple(sorted(set(occurrence.related_symbols))),
            title=occurrence.title,
            link=occurrence.link,
            published_at_utc=occurrence.published_at_utc,
            ingested_at_utc=occurrence.ingested_at_utc,
        )
        prior_occurrence = by_article[observation.article_key].setdefault(
            observation.occurrence_id,
            decision_occurrence,
        )
        if prior_occurrence != decision_occurrence:
            raise ValueError("occurrence id conflicts with decision occurrence")
    return tuple(
        ArchiveDecisionArticle(
            article_key=article_key,
            occurrences=tuple(sorted(occurrences.values(), key=lambda item: item.occurrence_id)),
        )
        for article_key, occurrences in sorted(by_article.items())
    )


@dataclass(frozen=True)
class ArchiveDecisionSnapshotV2:
    schema_version: Literal["archive-decision-snapshot-v2"]
    upstream_observation_set_hash_at_collection_freeze: str
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    collection_frozen_at_utc: datetime
    artifact_created_at_utc: datetime
    cutoff_observations: tuple["ArchiveOccurrenceObservationV1", ...]
    articles: tuple[ArchiveDecisionArticle, ...]
    article_snapshot_hash: str
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "archive-decision-snapshot-v2":
            raise ValueError("unsupported archive decision snapshot schema_version")
        window_start = _utc(self.article_window_started_at_utc, context="article_window_started_at_utc")
        news_cutoff = _utc(self.news_content_cutoff_utc, context="news_content_cutoff_utc")
        collection_freeze = _utc(self.collection_frozen_at_utc, context="collection_frozen_at_utc")
        artifact_created = _utc(self.artifact_created_at_utc, context="artifact_created_at_utc")
        if not window_start <= news_cutoff <= collection_freeze <= artifact_created:
            raise ValueError("archive decision UTC times are not ordered")
        object.__setattr__(self, "article_window_started_at_utc", window_start)
        object.__setattr__(self, "news_content_cutoff_utc", news_cutoff)
        object.__setattr__(self, "collection_frozen_at_utc", collection_freeze)
        object.__setattr__(self, "artifact_created_at_utc", artifact_created)

        from pulsestock.research_archive import ArchiveOccurrenceObservationV1, archive_occurrence_id

        observations = tuple(self.cutoff_observations)
        if any(not isinstance(item, ArchiveOccurrenceObservationV1) for item in observations):
            raise TypeError("cutoff_observations must contain ArchiveOccurrenceObservationV1 values")
        ordered = tuple(sorted(observations, key=lambda item: (item.article_key, item.occurrence_id, item.seen_at_utc)))
        if observations != ordered:
            raise ValueError("cutoff_observations are not in canonical order")
        for observation in observations:
            occurrence = observation.occurrence
            if archive_occurrence_id(observation.article_key, occurrence) != observation.occurrence_id:
                raise ValueError("occurrence id does not match cutoff observation identity")
            published = occurrence.published_at_utc
            ingested = occurrence.ingested_at_utc
            if published is None or ingested is None:
                raise ValueError("cutoff observations require published and ingested times")
            if not window_start <= published <= news_cutoff:
                raise ValueError("cutoff observation published time is outside the article window")
            if published > ingested or ingested > observation.seen_at_utc:
                raise ValueError("cutoff observation times are not ordered")
            if observation.seen_at_utc > collection_freeze:
                raise ValueError("cutoff observation was seen after collection freeze")
        object.__setattr__(self, "cutoff_observations", observations)

        articles = tuple(self.articles)
        if any(not isinstance(item, ArchiveDecisionArticle) for item in articles):
            raise TypeError("articles must contain ArchiveDecisionArticle values")
        if articles != tuple(sorted(articles, key=lambda item: item.article_key)):
            raise ValueError("articles are not in canonical order")
        occurrence_ids = [item.occurrence_id for article in articles for item in article.occurrences]
        if len(occurrence_ids) != len(set(occurrence_ids)):
            raise ValueError("archive decision occurrence ids must be globally unique")
        if articles != _archive_articles_from_observations(observations):
            raise ValueError("archive decision articles do not match cutoff observations")
        object.__setattr__(self, "articles", articles)

        upstream_hash = canonical_sha256([item.to_mapping() for item in observations])
        if _required_sha256(
            self.upstream_observation_set_hash_at_collection_freeze,
            context="upstream_observation_set_hash_at_collection_freeze",
        ) != upstream_hash:
            raise ValueError("upstream observation set hash does not match cutoff observations")
        article_hash = canonical_sha256([item.to_mapping() for item in articles])
        if _required_sha256(self.article_snapshot_hash, context="article_snapshot_hash") != article_hash:
            raise ValueError("article snapshot hash does not match articles")
        snapshot_hash = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if _required_sha256(self.snapshot_hash, context="snapshot_hash") != snapshot_hash:
            raise ValueError("archive decision snapshot hash does not match payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "upstream_observation_set_hash_at_collection_freeze": self.upstream_observation_set_hash_at_collection_freeze,
            "article_window_started_at_utc": format_utc_z(self.article_window_started_at_utc),
            "news_content_cutoff_utc": format_utc_z(self.news_content_cutoff_utc),
            "collection_frozen_at_utc": format_utc_z(self.collection_frozen_at_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "cutoff_observations": [item.to_mapping() for item in self.cutoff_observations],
            "articles": [item.to_mapping() for item in self.articles],
            "article_snapshot_hash": self.article_snapshot_hash,
        }
        if include_snapshot_hash:
            payload["snapshot_hash"] = self.snapshot_hash
        return payload

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArchiveDecisionSnapshotV2":
        validate_exact_keys(value, _ARCHIVE_DECISION_SNAPSHOT_KEYS, context="archive decision snapshot")
        raw_observations = value["cutoff_observations"]
        raw_articles = value["articles"]
        if not isinstance(raw_observations, list) or any(not isinstance(item, Mapping) for item in raw_observations):
            raise TypeError("cutoff_observations must be a list of mappings")
        if not isinstance(raw_articles, list) or any(not isinstance(item, Mapping) for item in raw_articles):
            raise TypeError("articles must be a list of mappings")
        from pulsestock.research_archive import ArchiveOccurrenceObservationV1

        return cls(
            schema_version=value["schema_version"],
            upstream_observation_set_hash_at_collection_freeze=value[
                "upstream_observation_set_hash_at_collection_freeze"
            ],
            article_window_started_at_utc=_parse_utc_z(
                value["article_window_started_at_utc"],
                context="article_window_started_at_utc",
            ),
            news_content_cutoff_utc=_parse_utc_z(value["news_content_cutoff_utc"], context="news_content_cutoff_utc"),
            collection_frozen_at_utc=_parse_utc_z(
                value["collection_frozen_at_utc"],
                context="collection_frozen_at_utc",
            ),
            artifact_created_at_utc=_parse_utc_z(
                value["artifact_created_at_utc"],
                context="artifact_created_at_utc",
            ),
            cutoff_observations=tuple(
                ArchiveOccurrenceObservationV1.from_mapping(item) for item in raw_observations
            ),
            articles=tuple(ArchiveDecisionArticle.from_mapping(item) for item in raw_articles),
            article_snapshot_hash=value["article_snapshot_hash"],
            snapshot_hash=value["snapshot_hash"],
        )


@dataclass(frozen=True)
class SourceRatingDecisionRecord:
    source_id: str
    status: SourceRatingStatus
    rating: RatingRecord | None
    rating_known_at_utc: datetime
    upstream_final_rating_snapshot_hash: str
    __hash__ = None

    def __post_init__(self) -> None:
        source_id = _required_text(self.source_id, context="source_id")
        object.__setattr__(self, "source_id", source_id)
        try:
            status = self.status if isinstance(self.status, SourceRatingStatus) else SourceRatingStatus(self.status)
        except (TypeError, ValueError) as exc:
            raise ValueError("unknown source rating decision status") from exc
        object.__setattr__(self, "status", status)
        if status is SourceRatingStatus.UNPUBLISHED:
            if self.rating is not None:
                raise ValueError("UNPUBLISHED source rating must not contain a rating")
        else:
            if not isinstance(self.rating, RatingRecord):
                raise TypeError("FINAL and UNRATED source ratings require RatingRecord")
            if self.rating.source_id != source_id:
                raise ValueError("source rating record source_id does not match decision source_id")
            if self.rating.provisional:
                raise ValueError("source rating decision cannot contain a provisional rating")
            if status is SourceRatingStatus.UNRATED and not self.rating.unrated:
                raise ValueError("UNRATED status requires an unrated RatingRecord")
            if status is SourceRatingStatus.FINAL and self.rating.unrated:
                raise ValueError("FINAL status cannot contain an unrated RatingRecord")
            object.__setattr__(
                self,
                "rating",
                RatingRecord.from_mapping(self.rating.to_json_mapping()),
            )
        object.__setattr__(self, "rating_known_at_utc", _utc(self.rating_known_at_utc, context="rating_known_at_utc"))
        object.__setattr__(
            self,
            "upstream_final_rating_snapshot_hash",
            _required_sha256(
                self.upstream_final_rating_snapshot_hash,
                context="upstream_final_rating_snapshot_hash",
            ),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "source_id": self.source_id,
            "status": self.status.value,
            "rating": None if self.rating is None else self.rating.to_json_mapping(),
            "rating_known_at_utc": format_utc_z(self.rating_known_at_utc),
            "upstream_final_rating_snapshot_hash": self.upstream_final_rating_snapshot_hash,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "SourceRatingDecisionRecord":
        validate_exact_keys(
            value,
            (
                "source_id",
                "status",
                "rating",
                "rating_known_at_utc",
                "upstream_final_rating_snapshot_hash",
            ),
            context="source rating decision record",
        )
        raw_rating = value["rating"]
        if raw_rating is not None:
            if not isinstance(raw_rating, Mapping):
                raise TypeError("source rating decision rating must be a mapping or null")
            validate_exact_keys(raw_rating, _RATING_RECORD_KEYS, context="source rating decision rating")
            rating = RatingRecord.from_mapping(raw_rating)
        else:
            rating = None
        return cls(
            source_id=value["source_id"],
            status=value["status"],
            rating=rating,
            rating_known_at_utc=_parse_utc_z(value["rating_known_at_utc"], context="rating_known_at_utc"),
            upstream_final_rating_snapshot_hash=value["upstream_final_rating_snapshot_hash"],
        )


@dataclass(frozen=True)
class SourceRatingDecisionSnapshotV1:
    schema_version: Literal["source-rating-decision-snapshot-v1"]
    information_cutoff_utc: datetime
    artifact_created_at_utc: datetime
    generation: str
    records: tuple[SourceRatingDecisionRecord, ...]
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "source-rating-decision-snapshot-v1":
            raise ValueError("unsupported source rating decision snapshot schema_version")
        information_cutoff = _utc(self.information_cutoff_utc, context="information_cutoff_utc")
        artifact_created = _utc(self.artifact_created_at_utc, context="artifact_created_at_utc")
        if information_cutoff > artifact_created:
            raise ValueError("information_cutoff_utc must not follow artifact_created_at_utc")
        object.__setattr__(self, "information_cutoff_utc", information_cutoff)
        object.__setattr__(self, "artifact_created_at_utc", artifact_created)
        object.__setattr__(self, "generation", _required_text(self.generation, context="generation"))
        records = tuple(self.records)
        if any(not isinstance(item, SourceRatingDecisionRecord) for item in records):
            raise TypeError("records must contain SourceRatingDecisionRecord values")
        if records != tuple(sorted(records, key=lambda item: item.source_id)):
            raise ValueError("source rating decision records must be ordered by source_id")
        if len({item.source_id for item in records}) != len(records):
            raise ValueError("source rating decision source ids must be unique")
        if any(item.rating_known_at_utc > information_cutoff for item in records):
            raise ValueError("source rating was known after information cutoff")
        if len({item.upstream_final_rating_snapshot_hash for item in records}) > 1:
            raise ValueError("source rating decisions must bind one upstream final snapshot")
        object.__setattr__(self, "records", records)
        expected_hash = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if _required_sha256(self.snapshot_hash, context="snapshot_hash") != expected_hash:
            raise ValueError("source rating decision snapshot hash does not match payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        payload: dict[str, object] = {
            "schema_version": self.schema_version,
            "information_cutoff_utc": format_utc_z(self.information_cutoff_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "generation": self.generation,
            "records": [item.to_mapping() for item in self.records],
        }
        if include_snapshot_hash:
            payload["snapshot_hash"] = self.snapshot_hash
        return payload

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "SourceRatingDecisionSnapshotV1":
        validate_exact_keys(value, _SOURCE_RATING_DECISION_SNAPSHOT_KEYS, context="source rating decision snapshot")
        raw_records = value["records"]
        if not isinstance(raw_records, list) or any(not isinstance(item, Mapping) for item in raw_records):
            raise TypeError("source rating decision records must be a list of mappings")
        return cls(
            schema_version=value["schema_version"],
            information_cutoff_utc=_parse_utc_z(value["information_cutoff_utc"], context="information_cutoff_utc"),
            artifact_created_at_utc=_parse_utc_z(value["artifact_created_at_utc"], context="artifact_created_at_utc"),
            generation=value["generation"],
            records=tuple(SourceRatingDecisionRecord.from_mapping(item) for item in raw_records),
            snapshot_hash=value["snapshot_hash"],
        )


ArchiveDecisionSnapshot: TypeAlias = ArchiveDecisionSnapshotV2


def build_archive_decision_snapshot(
    observations: Sequence["ArchiveOccurrenceObservationV1"],
    *,
    article_window_started_at_utc: datetime,
    news_content_cutoff_utc: datetime,
    collection_frozen_at_utc: datetime,
    artifact_created_at_utc: datetime,
) -> ArchiveDecisionSnapshot:
    from pulsestock.research_archive import ArchiveOccurrenceObservationV1, archive_occurrence_id

    window_start = _utc(article_window_started_at_utc, context="article_window_started_at_utc")
    news_cutoff = _utc(news_content_cutoff_utc, context="news_content_cutoff_utc")
    collection_freeze = _utc(collection_frozen_at_utc, context="collection_frozen_at_utc")
    artifact_created = _utc(artifact_created_at_utc, context="artifact_created_at_utc")
    if not window_start <= news_cutoff <= collection_freeze <= artifact_created:
        raise ValueError("archive decision UTC times are not ordered")
    if isinstance(observations, (str, bytes)):
        raise TypeError("observations must be a sequence of frozen archive observations")
    selected: list[ArchiveOccurrenceObservationV1] = []
    identities: dict[str, Mapping[str, object]] = {}
    for observation in observations:
        if not isinstance(observation, ArchiveOccurrenceObservationV1):
            raise TypeError("observations must contain frozen ArchiveOccurrenceObservationV1 values")
        occurrence = observation.occurrence
        if archive_occurrence_id(observation.article_key, occurrence) != observation.occurrence_id:
            raise ValueError("occurrence id does not match occurrence identity")
        prior = identities.setdefault(observation.occurrence_id, observation.identity_payload)
        if prior != observation.identity_payload:
            raise ValueError("occurrence id conflicts with occurrence identity")
        published = occurrence.published_at_utc
        ingested = occurrence.ingested_at_utc
        if published is not None and ingested is not None:
            if published > ingested or ingested > observation.seen_at_utc:
                raise ValueError("archive observation times are not ordered")
        if (
            published is None
            or ingested is None
            or not window_start <= published <= news_cutoff
            or ingested > collection_freeze
            or observation.seen_at_utc > collection_freeze
        ):
            continue
        selected.append(observation)
    cutoff_observations = tuple(
        sorted(selected, key=lambda item: (item.article_key, item.occurrence_id, item.seen_at_utc))
    )
    articles = _archive_articles_from_observations(cutoff_observations)
    upstream_hash = canonical_sha256([item.to_mapping() for item in cutoff_observations])
    article_hash = canonical_sha256([item.to_mapping() for item in articles])
    payload = {
        "schema_version": "archive-decision-snapshot-v2",
        "upstream_observation_set_hash_at_collection_freeze": upstream_hash,
        "article_window_started_at_utc": format_utc_z(window_start),
        "news_content_cutoff_utc": format_utc_z(news_cutoff),
        "collection_frozen_at_utc": format_utc_z(collection_freeze),
        "artifact_created_at_utc": format_utc_z(artifact_created),
        "cutoff_observations": [item.to_mapping() for item in cutoff_observations],
        "articles": [item.to_mapping() for item in articles],
        "article_snapshot_hash": article_hash,
    }
    return ArchiveDecisionSnapshotV2(
        schema_version="archive-decision-snapshot-v2",
        upstream_observation_set_hash_at_collection_freeze=upstream_hash,
        article_window_started_at_utc=window_start,
        news_content_cutoff_utc=news_cutoff,
        collection_frozen_at_utc=collection_freeze,
        artifact_created_at_utc=artifact_created,
        cutoff_observations=cutoff_observations,
        articles=articles,
        article_snapshot_hash=article_hash,
        snapshot_hash=canonical_sha256(payload),
    )


def build_source_rating_decision_snapshot(
    final_rating_snapshot: RatingSnapshot,
    *,
    requested_source_ids: Sequence[str],
    information_cutoff_utc: datetime,
    artifact_created_at_utc: datetime,
) -> SourceRatingDecisionSnapshotV1:
    if not isinstance(final_rating_snapshot, RatingSnapshot):
        raise TypeError("final_rating_snapshot must be RatingSnapshot")
    if final_rating_snapshot.status != "final":
        raise ValueError("source rating snapshot must be final")
    known_at = final_rating_snapshot.published_at
    if known_at is None:
        raise ValueError("final source rating snapshot requires published_at")
    known_at = _utc(known_at, context="rating_known_at_utc")
    information_cutoff = _utc(information_cutoff_utc, context="information_cutoff_utc")
    artifact_created = _utc(artifact_created_at_utc, context="artifact_created_at_utc")
    if known_at > information_cutoff:
        raise ValueError("source rating snapshot was published after information cutoff")
    if information_cutoff > artifact_created:
        raise ValueError("information_cutoff_utc must not follow artifact_created_at_utc")
    if isinstance(requested_source_ids, (str, bytes)):
        raise TypeError("requested_source_ids must be a sequence")
    source_ids = tuple(sorted(_required_text(item, context="requested source_id") for item in requested_source_ids))
    if len(source_ids) != len(set(source_ids)):
        raise ValueError("requested source ids must be unique")
    upstream_hash = canonical_sha256(final_rating_snapshot.to_json_mapping())
    records: list[SourceRatingDecisionRecord] = []
    for source_id in source_ids:
        rating = final_rating_snapshot.records.get(source_id)
        if rating is None:
            status = SourceRatingStatus.UNPUBLISHED
        elif rating.provisional:
            raise ValueError("final source rating snapshot contains a preliminary rating")
        elif rating.unrated:
            status = SourceRatingStatus.UNRATED
        else:
            status = SourceRatingStatus.FINAL
        records.append(
            SourceRatingDecisionRecord(
                source_id=source_id,
                status=status,
                rating=rating,
                rating_known_at_utc=known_at,
                upstream_final_rating_snapshot_hash=upstream_hash,
            )
        )
    payload = {
        "schema_version": "source-rating-decision-snapshot-v1",
        "information_cutoff_utc": format_utc_z(information_cutoff),
        "artifact_created_at_utc": format_utc_z(artifact_created),
        "generation": final_rating_snapshot.generation,
        "records": [item.to_mapping() for item in records],
    }
    return SourceRatingDecisionSnapshotV1(
        schema_version="source-rating-decision-snapshot-v1",
        information_cutoff_utc=information_cutoff,
        artifact_created_at_utc=artifact_created,
        generation=final_rating_snapshot.generation,
        records=tuple(records),
        snapshot_hash=canonical_sha256(payload),
    )


def verify_archive_decision_snapshot_against_observations(
    snapshot: ArchiveDecisionSnapshot,
    observations: Sequence["ArchiveOccurrenceObservationV1"],
    *,
    expected_article_window_started_at_utc: datetime,
    expected_news_content_cutoff_utc: datetime,
    expected_collection_frozen_at_utc: datetime,
    expected_artifact_created_at_utc: datetime,
) -> None:
    """Verify an archive artifact against its complete journal and authoritative external times."""

    if not isinstance(snapshot, ArchiveDecisionSnapshotV2):
        raise TypeError("snapshot must be ArchiveDecisionSnapshotV2")
    ArchiveDecisionSnapshotV2.from_mapping(json.loads(canonical_json_bytes(snapshot.to_mapping())))
    expected_window_start = _utc(
        expected_article_window_started_at_utc,
        context="expected_article_window_started_at_utc",
    )
    expected_news_cutoff = _utc(
        expected_news_content_cutoff_utc,
        context="expected_news_content_cutoff_utc",
    )
    expected_collection_freeze = _utc(
        expected_collection_frozen_at_utc,
        context="expected_collection_frozen_at_utc",
    )
    expected_artifact_created = _utc(
        expected_artifact_created_at_utc,
        context="expected_artifact_created_at_utc",
    )
    if (
        snapshot.article_window_started_at_utc,
        snapshot.news_content_cutoff_utc,
        snapshot.collection_frozen_at_utc,
        snapshot.artifact_created_at_utc,
    ) != (
        expected_window_start,
        expected_news_cutoff,
        expected_collection_freeze,
        expected_artifact_created,
    ):
        raise ValueError("archive decision snapshot times do not match expected context")
    rebuilt = build_archive_decision_snapshot(
        observations,
        article_window_started_at_utc=expected_window_start,
        news_content_cutoff_utc=expected_news_cutoff,
        collection_frozen_at_utc=expected_collection_freeze,
        artifact_created_at_utc=expected_artifact_created,
    )
    if canonical_json_bytes(rebuilt.to_mapping()) != canonical_json_bytes(snapshot.to_mapping()):
        raise ValueError("archive decision snapshot does not match original observation journal context")


def verify_source_rating_decision_snapshot_against_inputs(
    snapshot: SourceRatingDecisionSnapshotV1,
    *,
    requested_source_ids: Sequence[str],
    final_rating_snapshot: RatingSnapshot,
    expected_information_cutoff_utc: datetime,
    expected_artifact_created_at_utc: datetime,
) -> None:
    """Verify a rating artifact against exact source inputs and authoritative external times."""

    if not isinstance(snapshot, SourceRatingDecisionSnapshotV1):
        raise TypeError("snapshot must be SourceRatingDecisionSnapshotV1")
    SourceRatingDecisionSnapshotV1.from_mapping(json.loads(canonical_json_bytes(snapshot.to_mapping())))
    expected_information_cutoff = _utc(
        expected_information_cutoff_utc,
        context="expected_information_cutoff_utc",
    )
    expected_artifact_created = _utc(
        expected_artifact_created_at_utc,
        context="expected_artifact_created_at_utc",
    )
    if (
        snapshot.information_cutoff_utc,
        snapshot.artifact_created_at_utc,
    ) != (
        expected_information_cutoff,
        expected_artifact_created,
    ):
        raise ValueError("source rating decision snapshot times do not match expected context")
    rebuilt = build_source_rating_decision_snapshot(
        final_rating_snapshot,
        requested_source_ids=requested_source_ids,
        information_cutoff_utc=expected_information_cutoff,
        artifact_created_at_utc=expected_artifact_created,
    )
    if canonical_json_bytes(rebuilt.to_mapping()) != canonical_json_bytes(snapshot.to_mapping()):
        raise ValueError("source rating decision snapshot does not match requested source or upstream context")


def _write_decision_snapshot(snapshot: object, path: str | Path) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent))
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()))
            handle.flush()
            os.fsync(handle.fileno())
        rename_file_without_overwrite(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def write_archive_decision_snapshot(snapshot: ArchiveDecisionSnapshot, path: str | Path) -> None:
    if not isinstance(snapshot, ArchiveDecisionSnapshotV2):
        raise TypeError("snapshot must be ArchiveDecisionSnapshotV2")
    _write_decision_snapshot(snapshot, path)


def read_archive_decision_snapshot(path: str | Path) -> ArchiveDecisionSnapshot:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise TypeError("archive decision snapshot must be a mapping")
    return ArchiveDecisionSnapshotV2.from_mapping(value)


def write_source_rating_decision_snapshot(snapshot: SourceRatingDecisionSnapshotV1, path: str | Path) -> None:
    if not isinstance(snapshot, SourceRatingDecisionSnapshotV1):
        raise TypeError("snapshot must be SourceRatingDecisionSnapshotV1")
    _write_decision_snapshot(snapshot, path)


def read_source_rating_decision_snapshot(path: str | Path) -> SourceRatingDecisionSnapshotV1:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise TypeError("source rating decision snapshot must be a mapping")
    return SourceRatingDecisionSnapshotV1.from_mapping(value)


class ArchiveBootstrapProgress:
    """Atomic mutable progress JSON for one archive bootstrap run."""

    def __init__(self, root: Path, period: str | None = None) -> None:
        self.root = Path(root)
        self.period = period
        self._last_path: Path | None = None

    def _path(self, fields: Mapping[str, Any]) -> Path:
        if self.root.suffix.lower() == ".json":
            return self.root
        period = fields.get("period") or self.period or "bootstrap"
        return self.root / f"{period}.json"

    def write(self, state: str, **fields: Any) -> None:
        if not isinstance(state, str) or not state.strip():
            raise ValueError("progress state is required")
        payload = dict(fields)
        payload["state"] = state
        payload["pid"] = os.getpid()
        payload["timestamp"] = datetime.now(timezone.utc).isoformat()
        path = self._path(payload)
        self._last_path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(_json_bytes(payload))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            try:
                Path(temporary).unlink()
            except FileNotFoundError:
                pass

    def read(self) -> Mapping[str, Any] | None:
        path = self._last_path or self._path({})
        if not path.exists():
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, Mapping):
            raise ValueError("progress state must be a mapping")
        return dict(value)


class ArchiveCatalogError(RuntimeError):
    pass


class ArchivePublisherCatalog(SourceProfileSynchronizer):
    def __init__(self, config: ArchiveRatingConfig | Mapping[str, Any], repository: SourceRatingRepository, progress: ArchiveBootstrapProgress | Any) -> None:
        if isinstance(config, Mapping):
            project_root = getattr(config, "root", None) or getattr(repository, "root", Path(".")).parent
            config = ArchiveRatingConfig.from_mapping(config, settings_root=project_root, rating_root=getattr(repository, "root", project_root))
        if not isinstance(config, ArchiveRatingConfig):
            raise TypeError("config must be ArchiveRatingConfig")
        self.config = config
        self.repository = repository
        self.progress = progress
        self._snapshot: ArchiveCatalogSnapshot | None = None
        self._aliases = dict(config.aliases)

    def identity_for(self, publisher: Any) -> PublisherIdentity:
        return resolve_archive_publisher_identity(publisher, aliases=self._aliases)

    def category_for(self, publisher: Any) -> str:
        return self.classification_for(publisher)[0]

    def classification_for(self, publisher: Any) -> tuple[str, str]:
        raw_normalized = normalise_publisher(publisher)
        normalized = normalise_publisher(self.identity_for(publisher).display_name)
        for category in sorted(self.config.category_publishers):
            if normalized in self.config.category_publishers[category] or raw_normalized in self.config.category_publishers[category]:
                return category, "exact_override"
        fallback = "financial_analysis_unverified" if "financial_analysis_unverified" in self.config.category_publishers else sorted(self.config.category_publishers)[-1]
        return fallback, "fallback"

    def _progress_write(self, state: str, **fields: Any) -> None:
        if hasattr(self.progress, "write"):
            self.progress.write(state, **fields)

    @staticmethod
    def _parse_datetime(value: Any) -> datetime | None:
        if value is None or str(value).strip() == "":
            return None
        text = str(value).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _symbols(row: Mapping[str, Any]) -> tuple[str, ...]:
        values: list[Any] = []
        if row.get("symbol") is not None:
            values.append(row.get("symbol"))
        related = row.get("related_symbols") or ()
        if isinstance(related, str):
            values.append(related)
        elif isinstance(related, Sequence):
            values.extend(related)
        return tuple(sorted({str(item).strip().upper() for item in values if str(item).strip()}))

    @staticmethod
    def _primary_symbol(row: Mapping[str, Any]) -> str | None:
        value = str(row.get("symbol") or "").strip().upper()
        return value or None

    @staticmethod
    def _related_symbols(row: Mapping[str, Any]) -> tuple[str, ...]:
        related = row.get("related_symbols") or ()
        values = (related,) if isinstance(related, str) else related if isinstance(related, Sequence) else ()
        return tuple(sorted({str(item).strip().upper() for item in values if str(item).strip()}))

    def _files(self) -> tuple[Path, ...]:
        root = self.config.archive_root
        if not root.exists() or not root.is_dir():
            raise ArchiveCatalogError("archive root is missing")
        return tuple(sorted((path for path in root.rglob("articles.jsonl") if path.is_file()), key=lambda p: p.as_posix()))

    def _load_manual_profiles(self) -> tuple[SourceProfile, ...]:
        directory = Path(self.repository.profiles_dir)
        if not directory.exists():
            return ()
        profiles: list[SourceProfile] = []
        for path in sorted(directory.glob("*.json"), key=lambda p: p.name):
            if path.name == self.config.generated_profile_filename:
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            entries = raw if isinstance(raw, list) else (raw,)
            for entry in entries:
                profiles.append(SourceProfile.from_mapping(entry))
        return tuple(sorted(profiles, key=lambda p: p.source_id))

    def _write_profiles(self, profiles: Sequence[SourceProfile]) -> None:
        directory = Path(self.repository.profiles_dir)
        directory.mkdir(parents=True, exist_ok=True)
        destination = directory / self.config.generated_profile_filename
        fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=str(directory))
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(_json_bytes([profile.to_json_mapping() for profile in profiles]))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, destination)
        finally:
            try:
                Path(temporary).unlink()
            except FileNotFoundError:
                pass

    def sync_profiles(self, period: str, *, deadline: datetime) -> ProfileSyncResult:
        if _PERIOD_RE.fullmatch(str(period)) is None:
            raise ArchiveCatalogError("period must be YYYY-MM")
        if not isinstance(deadline, datetime) or deadline.tzinfo is None or deadline.utcoffset() is None:
            raise ValueError("deadline must be timezone-aware")
        deadline_utc = deadline.astimezone(timezone.utc)

        def check_deadline() -> None:
            # Callers commonly pass ``datetime.now(UTC)`` as a best-effort
            # bound; tolerate that sub-millisecond hand-off while rejecting
            # genuinely expired work.
            if (datetime.now(timezone.utc) - deadline_utc).total_seconds() > 0.5:
                raise TimeoutError("archive catalog deadline has passed")

        check_deadline()
        self._progress_write("starting", period=period)
        self._progress_write("scanning", period=period)
        files = self._files()
        rows_read = malformed = 0
        global_articles: dict[str, GlobalArticleAggregate] = {}
        publisher_articles: dict[str, dict[str, PublisherArticleAggregate]] = {}
        grouped: dict[str, dict[str, Any]] = {}
        symbol_days: dict[tuple[str, date], list[tuple[datetime, str]]] = defaultdict(list)
        corpus_times: list[datetime] = []
        for file_index, path in enumerate(files):
            check_deadline()
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeError) as exc:
                raise ArchiveCatalogError(f"could not read archive file {path}") from exc
            for line_index, line in enumerate(lines):
                if line_index % 256 == 0:
                    check_deadline()
                if not line.strip():
                    continue
                rows_read += 1
                try:
                    row = json.loads(line)
                    if not isinstance(row, Mapping):
                        raise ValueError("row must be a mapping")
                except (ValueError, TypeError, json.JSONDecodeError):
                    malformed += 1
                    continue
                publisher_raw = row.get("publisher")
                if not normalise_publisher(publisher_raw):
                    continue
                identity = self.identity_for(publisher_raw)
                article_key = str(row.get("id") or "").strip() or str(row.get("link") or "").strip()
                if not article_key:
                    article_key = hashlib.sha256(_canonical_json_bytes({"publisher": normalise_publisher(publisher_raw), "title": row.get("title"), "published_at_utc": row.get("published_at_utc")})).hexdigest()
                occurrence = ArchiveArticleOccurrence(
                    identity=identity,
                    publisher=_display_name(publisher_raw),
                    primary_symbol=self._primary_symbol(row),
                    related_symbols=self._related_symbols(row),
                    title=str(row.get("title") or "").strip(),
                    link=str(row.get("link") or "").strip(),
                    published_at_utc=self._parse_datetime(row.get("published_at_utc")),
                    ingested_at_utc=self._parse_datetime(row.get("ingested_at_utc")),
                )
                global_item = global_articles.setdefault(article_key, GlobalArticleAggregate(article_key))
                global_item.observe(occurrence)
                publisher_map = publisher_articles.setdefault(identity.normalized_name, {})
                publisher_item = publisher_map.get(article_key)
                if publisher_item is None:
                    publisher_item = PublisherArticleAggregate(article_key, identity)
                    publisher_map[article_key] = publisher_item
                publisher_item.observe(occurrence)
        if rows_read and Decimal(malformed) / Decimal(rows_read) > self.config.malformed_failure_ratio:
            raise ArchiveCatalogError("malformed archive row ratio exceeds configured threshold")
        # Keep global article identity separate from publisher membership.  A
        # shared key contributes one global corpus identity, while each
        # publisher gets its own unique-article/reuse/symbol/date aggregates.
        for article_key in sorted(global_articles):
            global_item = global_articles[article_key]
            for occurrence in global_item.occurrences:
                if occurrence.published_at_utc is not None:
                    corpus_times.append(occurrence.published_at_utc)
            for normalized_name in sorted(publisher_articles):
                publisher_item = publisher_articles[normalized_name].get(article_key)
                if publisher_item is None:
                    continue
                identity = publisher_item.identity
                source = grouped.setdefault(identity.normalized_name, {"identity": identity, "aliases": set(), "symbols": set(), "dates": set(), "reuse": [], "times": [], "classifier_rule": "fallback"})
                source["reuse"].append(len(publisher_item.occurrences))
                for occurrence in publisher_item.occurrences:
                    source["aliases"].add(occurrence.publisher)
                    source["symbols"].update(occurrence.symbols)
                    timestamp = occurrence.published_at_utc
                    if timestamp is not None:
                        source["times"].append(timestamp)
                        day = timestamp.date()
                        source["dates"].add(day)
                        for symbol in occurrence.symbols:
                            symbol_days[(symbol, day)].append((timestamp, identity.source_id))
        if not grouped:
            raise ArchiveCatalogError("archive contains no valid publishers")
        selected_names = sorted(grouped, key=lambda key: (grouped[key]["identity"].display_name.casefold(), grouped[key]["identity"].source_id))
        if self.config.source_limit is not None:
            selected_names = selected_names[: self.config.source_limit]
        credits: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
        for candidates in symbol_days.values():
            earliest = min(timestamp for timestamp, _ in candidates)
            winners = {source_id for timestamp, source_id in candidates if timestamp == earliest}
            share = Decimal("1") / Decimal(len(winners))
            for source_id in winners:
                credits[source_id] += share
        publishers: dict[str, PublisherStats] = {}
        profiles: list[SourceProfile] = []
        for normalized_name in selected_names:
            data = grouped[normalized_name]
            identity: PublisherIdentity = data["identity"]
            category, classifier_rule = self.classification_for(identity.display_name)
            times = sorted(data["times"])
            dates = sorted(data["dates"])
            observed_months = sorted({item.strftime("%Y-%m") for item in dates})
            stats = PublisherStats(identity.source_id, identity.display_name, category, len(data["reuse"]), len(data["symbols"]), tuple(dates), tuple(data["reuse"]), credits[identity.source_id], tuple(observed_months), times[0] if times else None, times[-1] if times else None, classifier_rule)
            publishers[identity.source_id] = stats
            aliases = set(data["aliases"]) | {identity.display_name}
            aliases.update(key for key, value in self._aliases.items() if normalise_publisher(value) == identity.normalized_name)
            profiles.append(SourceProfile(source_id=identity.source_id, parent_source_id=identity.source_id, display_name=identity.display_name, source_category=category, aliases=tuple(sorted(aliases)), observed_periods=(period,), reliability_dimensions={}, influence_dimensions={}, metadata={"archive": {"unique_articles": stats.unique_articles, "distinct_symbols": stats.distinct_symbols, "active_dates": [d.isoformat() for d in stats.active_dates], "article_reuse_counts": list(stats.article_reuse_counts), "observed_months": list(stats.observed_months), "earliest_symbol_day_credit": str(stats.earliest_symbol_day_credit), "first_published_at": stats.first_published_at.isoformat() if stats.first_published_at else None, "last_published_at": stats.last_published_at.isoformat() if stats.last_published_at else None, "classifier_rule": classifier_rule}}))
        manual_ids = {profile.source_id for profile in self._load_manual_profiles()}
        collision = manual_ids.intersection(profile.source_id for profile in profiles)
        if collision:
            raise ArchiveCatalogError(f"generated/manual source-ID collision: {sorted(collision)}")
        self._write_profiles(tuple(sorted(profiles, key=lambda profile: profile.source_id)))
        started = min(corpus_times) if corpus_times else datetime.min.replace(tzinfo=timezone.utc)
        ended = max(corpus_times) if corpus_times else started
        minimum_time = datetime.min.replace(tzinfo=timezone.utc)
        articles = tuple(
            ArchiveArticle(
                article_key=article_key,
                occurrences=tuple(
                    sorted(
                        global_articles[article_key].occurrences,
                        key=lambda item: (
                            item.published_at_utc or minimum_time,
                            item.ingested_at_utc or minimum_time,
                            item.source_id,
                            item.publisher.casefold(),
                            item.primary_symbol or "",
                            item.related_symbols,
                            item.title,
                            item.link,
                        ),
                    )
                ),
            )
            for article_key in sorted(global_articles)
        )
        snapshot = ArchiveCatalogSnapshot(
            period=period,
            profiles=tuple(sorted(profiles, key=lambda p: p.source_id)),
            publishers=dict(sorted(publishers.items())),
            corpus_started_at=started,
            corpus_ended_at=ended,
            files_scanned=len(files),
            rows_read=rows_read,
            malformed_rows=malformed,
            global_unique_articles=len(global_articles),
            articles=articles,
        )
        self._snapshot = snapshot
        self._progress_write("profiles_written", period=period, files_scanned=len(files), rows_read=rows_read, source_count=len(profiles), malformed_rows=malformed, global_unique_articles=len(global_articles))
        return ProfileSyncResult(complete=True, profile_count=len(profiles), failures=(), metadata={"period": period, "files_scanned": len(files), "rows_read": rows_read, "malformed_rows": malformed, "source_count": len(profiles), "global_unique_articles": len(global_articles)})

    def snapshot(self) -> ArchiveCatalogSnapshot:
        if self._snapshot is None:
            raise ArchiveCatalogError("catalog has not been synchronized")
        return self._snapshot


__all__ = [
    "ArchiveArticle",
    "ArchiveArticleOccurrence",
    "ArchiveBootstrapProgress",
    "ArchiveCatalogError",
    "ArchiveCatalogSnapshot",
    "ArchiveDecisionArticle",
    "ArchiveDecisionOccurrence",
    "ArchiveDecisionPublisher",
    "ArchiveDecisionSnapshot",
    "ArchiveDecisionSnapshotV2",
    "ArchivePublisherCatalog",
    "ArchiveRatingConfig",
    "PublisherIdentity",
    "SourceRatingDecisionRecord",
    "SourceRatingDecisionSnapshotV1",
    "build_archive_decision_snapshot",
    "build_source_rating_decision_snapshot",
    "read_archive_decision_snapshot",
    "read_source_rating_decision_snapshot",
    "resolve_archive_publisher_identity",
    "PublisherStats",
    "normalise_publisher",
    "normalize_publisher",
    "verify_archive_decision_snapshot_against_observations",
    "verify_source_rating_decision_snapshot_against_inputs",
    "write_archive_decision_snapshot",
    "write_source_rating_decision_snapshot",
]
