"""Fail-closed contracts for the news-first selection workflow.

This module consumes the immutable article identities produced by
``ArchivePublisherCatalog``.  It does not collect news, create a second article
identity, publish source ratings, score a model, or submit orders.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
import re
import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from .event_types import (
    ActorRole,
    EntityRelevance,
    EventDirection,
    EventMateriality,
    ImpactBasis,
    NewsEligibility,
    NewsQueryStatus,
    ReviewStatus,
    SourceRatingStatus,
    SurpriseStatus,
)
from .source_rating_archive_catalog import ArchiveCatalogSnapshot
from .source_rating_models import RatingSnapshot
from .workflow_primitives import canonical_json_bytes, canonical_sha256, format_utc_z, validate_exact_keys


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class WorkflowState(str, Enum):
    NEWS_INVALID = "NEWS_INVALID"
    NEWS_POOL_INSUFFICIENT = "NEWS_POOL_INSUFFICIENT"
    NEWS_READY = "NEWS_READY"


def _aware_utc(value: datetime, *, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _normalise_symbol(value: Any) -> str:
    symbol = str(value or "").strip().upper()
    if not symbol:
        raise ValueError("symbol is required")
    return symbol


def _normalise_symbols(values: Sequence[str]) -> tuple[str, ...]:
    symbols = tuple(_normalise_symbol(value) for value in values)
    if len(set(symbols)) != len(symbols):
        raise ValueError("canonical symbols must be unique")
    if not symbols:
        raise ValueError("canonical symbols are required")
    return symbols


def hash_symbol_list(symbols: Sequence[str]) -> str:
    """Hash the exact canonical symbol order used by the workflow."""

    return canonical_sha256(_normalise_symbols(symbols))


@dataclass(frozen=True)
class NewsWorkflowManifest:
    canonical_release: str
    canonical_symbols: tuple[str, ...]
    canonical_manifest_hash: str
    symbol_list_hash: str
    archive_article_snapshot_hash: str
    information_cutoff_utc: datetime
    news_query_run_id: str
    news_taxonomy_version: str
    human_review_schema_version: str
    ai_selection_prompt_version: str
    cost_risk_rule_version: str
    model_id: str
    model_sha256: str
    execution_enabled: bool = False
    execution_mode: str = "paper"
    max_positions: int = 3
    model_horizon_days: int = 18

    def __post_init__(self) -> None:
        symbols = _normalise_symbols(self.canonical_symbols)
        object.__setattr__(self, "canonical_symbols", symbols)
        object.__setattr__(self, "information_cutoff_utc", _aware_utc(self.information_cutoff_utc, name="information_cutoff_utc"))
        for name in (
            "ai_selection_prompt_version",
            "canonical_release",
            "cost_risk_rule_version",
            "human_review_schema_version",
            "model_id",
            "news_query_run_id",
            "news_taxonomy_version",
        ):
            if not str(getattr(self, name)).strip():
                raise ValueError(f"{name} is required")
        for name in (
            "archive_article_snapshot_hash",
            "canonical_manifest_hash",
            "symbol_list_hash",
            "model_sha256",
        ):
            value = str(getattr(self, name)).strip().lower()
            if _SHA256_RE.fullmatch(value) is None:
                raise ValueError(f"{name} must be a lowercase SHA-256")
            object.__setattr__(self, name, value)
        if self.symbol_list_hash != hash_symbol_list(symbols):
            raise ValueError("symbol_list_hash does not match canonical_symbols")
        if self.execution_enabled:
            raise ValueError("news-first milestone must keep execution disabled")
        if self.execution_mode != "paper":
            raise ValueError("news-first milestone must remain in paper mode")
        if isinstance(self.max_positions, bool) or self.max_positions != 3:
            raise ValueError("news-first milestone preserves max_positions=3")
        if isinstance(self.model_horizon_days, bool) or self.model_horizon_days != 18:
            raise ValueError("news-first milestone is fixed to the H18 model")

    @property
    def workflow_id(self) -> str:
        return canonical_sha256(self.to_json_mapping())

    def to_json_mapping(self) -> dict[str, Any]:
        return {
            "archive_article_snapshot_hash": self.archive_article_snapshot_hash,
            "ai_selection_prompt_version": self.ai_selection_prompt_version,
            "canonical_manifest_hash": self.canonical_manifest_hash,
            "canonical_release": self.canonical_release,
            "canonical_symbols": self.canonical_symbols,
            "execution_enabled": self.execution_enabled,
            "execution_mode": self.execution_mode,
            "cost_risk_rule_version": self.cost_risk_rule_version,
            "human_review_schema_version": self.human_review_schema_version,
            "information_cutoff_utc": self.information_cutoff_utc,
            "max_positions": self.max_positions,
            "model_horizon_days": self.model_horizon_days,
            "model_id": self.model_id,
            "model_sha256": self.model_sha256,
            "news_query_run_id": self.news_query_run_id,
            "news_taxonomy_version": self.news_taxonomy_version,
            "symbol_list_hash": self.symbol_list_hash,
        }


@dataclass(frozen=True)
class SymbolNewsQuery:
    symbol: str
    status: NewsQueryStatus
    completed_at_utc: datetime

    def __post_init__(self) -> None:
        object.__setattr__(self, "symbol", _normalise_symbol(self.symbol))
        object.__setattr__(self, "status", NewsQueryStatus(self.status))
        object.__setattr__(self, "completed_at_utc", _aware_utc(self.completed_at_utc, name="completed_at_utc"))


@dataclass(frozen=True)
class NewsDecisionAnnotation:
    article_key: str
    symbol: str
    relevance: EntityRelevance
    direction: EventDirection
    materiality: EventMateriality
    event_type: str
    confirmed: bool
    novel: bool

    def __post_init__(self) -> None:
        if not str(self.article_key).strip():
            raise ValueError("article_key is required")
        object.__setattr__(self, "article_key", str(self.article_key).strip())
        object.__setattr__(self, "symbol", _normalise_symbol(self.symbol))
        object.__setattr__(self, "relevance", EntityRelevance(self.relevance))
        object.__setattr__(self, "direction", EventDirection(self.direction))
        object.__setattr__(self, "materiality", EventMateriality(self.materiality))
        event_type = str(self.event_type or "").strip().upper()
        if not event_type:
            raise ValueError("event_type is required")
        object.__setattr__(self, "event_type", event_type)
        object.__setattr__(self, "confirmed", bool(self.confirmed))
        object.__setattr__(self, "novel", bool(self.novel))

    def to_mapping(self) -> dict[str, object]:
        return {
            "article_key": self.article_key,
            "symbol": self.symbol,
            "relevance": self.relevance.value,
            "direction": self.direction.value,
            "materiality": self.materiality.value,
            "event_type": self.event_type,
            "confirmed": self.confirmed,
            "novel": self.novel,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsDecisionAnnotation":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news decision annotation")
        if not isinstance(value["confirmed"], bool) or not isinstance(value["novel"], bool):
            raise TypeError("annotation confirmed and novel fields must be booleans")
        return cls(**dict(value))


@dataclass(frozen=True)
class NewsDecisionAnnotationSnapshotV1:
    schema_version: Literal["news-annotation-snapshot-v1"]
    annotation_schema_version: str
    archive_decision_snapshot_hash: str
    query_snapshot_hash: str
    upstream_review_packet_sha256: str
    upstream_review_approval_hash: str
    review_completed_at_utc: datetime
    artifact_created_at_utc: datetime
    annotations: tuple[NewsDecisionAnnotation, ...]
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-annotation-snapshot-v1":
            raise ValueError("unsupported news decision annotation schema_version")
        schema = str(self.annotation_schema_version or "").strip()
        if not schema or schema != self.annotation_schema_version:
            raise ValueError("annotation_schema_version is required and canonical")
        for name in (
            "archive_decision_snapshot_hash", "query_snapshot_hash", "upstream_review_packet_sha256",
            "upstream_review_approval_hash", "snapshot_hash",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
                raise ValueError(f"{name} must be a lowercase SHA-256")
        completed = _aware_utc(self.review_completed_at_utc, name="review_completed_at_utc")
        created = _aware_utc(self.artifact_created_at_utc, name="artifact_created_at_utc")
        if completed > created:
            raise ValueError("annotation review completion follows artifact creation")
        object.__setattr__(self, "review_completed_at_utc", completed)
        object.__setattr__(self, "artifact_created_at_utc", created)
        annotations = tuple(self.annotations)
        if any(not isinstance(item, NewsDecisionAnnotation) for item in annotations):
            raise TypeError("annotations must contain NewsDecisionAnnotation values")
        if not annotations:
            raise ValueError("news decision annotation snapshot cannot be empty")
        ordered = tuple(sorted(annotations, key=lambda item: (item.article_key, item.symbol, item.event_type)))
        if annotations != ordered:
            raise ValueError("annotations must be in deterministic article/symbol/event order")
        identities = [(item.article_key, item.symbol) for item in annotations]
        if len(identities) != len(set(identities)):
            raise ValueError("V1 cannot represent multiple event annotations for one article/symbol")
        object.__setattr__(self, "annotations", annotations)
        expected = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if self.snapshot_hash != expected:
            raise ValueError("news decision annotation snapshot_hash does not match payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "annotation_schema_version": self.annotation_schema_version,
            "archive_decision_snapshot_hash": self.archive_decision_snapshot_hash,
            "query_snapshot_hash": self.query_snapshot_hash,
            "upstream_review_packet_sha256": self.upstream_review_packet_sha256,
            "upstream_review_approval_hash": self.upstream_review_approval_hash,
            "review_completed_at_utc": format_utc_z(self.review_completed_at_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "annotations": [item.to_mapping() for item in self.annotations],
        }
        if include_snapshot_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsDecisionAnnotationSnapshotV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news decision annotation snapshot v1")
        raw_annotations = value["annotations"]
        if not isinstance(raw_annotations, list) or any(not isinstance(item, Mapping) for item in raw_annotations):
            raise TypeError("annotations must be a list of mappings")
        def parse_time(raw: object, name: str) -> datetime:
            if not isinstance(raw, str):
                raise TypeError(f"{name} must be a strict UTC Z string")
            try:
                parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(f"{name} is invalid") from exc
            parsed = _aware_utc(parsed, name=name)
            if raw != format_utc_z(parsed):
                raise ValueError(f"{name} must be a strict UTC Z string")
            return parsed
        return cls(
            schema_version=value["schema_version"],
            annotation_schema_version=value["annotation_schema_version"],
            archive_decision_snapshot_hash=value["archive_decision_snapshot_hash"],
            query_snapshot_hash=value["query_snapshot_hash"],
            upstream_review_packet_sha256=value["upstream_review_packet_sha256"],
            upstream_review_approval_hash=value["upstream_review_approval_hash"],
            review_completed_at_utc=parse_time(value["review_completed_at_utc"], "review_completed_at_utc"),
            artifact_created_at_utc=parse_time(value["artifact_created_at_utc"], "artifact_created_at_utc"),
            annotations=tuple(NewsDecisionAnnotation.from_mapping(item) for item in raw_annotations),
            snapshot_hash=value["snapshot_hash"],
        )


def build_news_decision_annotation_snapshot_v1(
    accepted_annotation_snapshot: object,
    *,
    archive_snapshot: object,
    query_snapshot: object,
) -> NewsDecisionAnnotationSnapshotV1:
    """Project one intrinsically valid, human-accepted V2 snapshot to V1.

    Before calling this projector, a formal caller MUST successfully run the
    U06 contextual verifier with the original review packet, event catalog,
    and canonical universe.  The local ``human:`` prefix, review ordering, and
    SHA-256 shape checks below are projection gates only: they do not
    authenticate a reviewer or prove arbitrary hashes were human-generated.
    This boundary can replay only intrinsic V2/archive/query contracts plus
    the local acceptance and archive/query identity relations supplied here.
    """

    from .annotation_prepare import NewsEventAnnotationSnapshotV2
    from .query_receipts import NewsQuerySnapshotV2
    from .source_rating_archive_catalog import ArchiveDecisionSnapshotV2

    if not isinstance(accepted_annotation_snapshot, NewsEventAnnotationSnapshotV2):
        raise TypeError("accepted_annotation_snapshot must be NewsEventAnnotationSnapshotV2")
    if not isinstance(archive_snapshot, ArchiveDecisionSnapshotV2):
        raise TypeError("archive_snapshot must be ArchiveDecisionSnapshotV2")
    if not isinstance(query_snapshot, NewsQuerySnapshotV2):
        raise TypeError("query_snapshot must be NewsQuerySnapshotV2")
    approval = accepted_annotation_snapshot.review_approval
    reviewer_id = approval.reviewer_id
    reviewer_suffix = reviewer_id[len("human:"):] if reviewer_id.startswith("human:") else ""
    if (
        not reviewer_suffix
        or reviewer_suffix != reviewer_suffix.strip()
        or any(character.isspace() for character in reviewer_suffix)
    ):
        raise ValueError("V1 annotation projection requires a canonical human reviewer_id")
    if accepted_annotation_snapshot.annotation_mode != "human_review" or approval.status != "ACCEPTED":
        raise ValueError("V1 annotation projection requires an ACCEPTED human review snapshot")
    if not (
        approval.reviewed_at_utc
        <= accepted_annotation_snapshot.review_completed_at_utc
        <= accepted_annotation_snapshot.artifact_created_at_utc
    ):
        raise ValueError("V1 annotation projection review time order is invalid")
    approval_packet_hashes = (
        approval.rubric_hash,
        approval.evidence_hash,
        accepted_annotation_snapshot.review_packet_sha256,
    )
    if "0" * 64 in approval_packet_hashes or len(set(approval_packet_hashes)) != 3:
        raise ValueError(
            "V1 annotation projection requires non-zero distinct approval and packet hashes"
        )
    NewsEventAnnotationSnapshotV2.from_mapping(
        json.loads(canonical_json_bytes(accepted_annotation_snapshot.to_mapping()))
    )
    ArchiveDecisionSnapshotV2.from_mapping(
        json.loads(canonical_json_bytes(archive_snapshot.to_mapping()))
    )
    NewsQuerySnapshotV2.from_mapping(
        json.loads(canonical_json_bytes(query_snapshot.to_mapping()))
    )
    if accepted_annotation_snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
        raise ValueError("annotation archive decision identity does not match")
    if accepted_annotation_snapshot.query_snapshot_hash != query_snapshot.snapshot_hash:
        raise ValueError("annotation query identity does not match")
    if query_snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
        raise ValueError("query/archive decision relation does not match")

    archive_articles = {article.article_key: article for article in archive_snapshot.articles}
    bindings_by_article: dict[str, list[object]] = {}
    for binding in accepted_annotation_snapshot.entity_bindings:
        article = archive_articles.get(binding.article_key)
        if article is None or binding.occurrence_id not in {item.occurrence_id for item in article.occurrences}:
            raise ValueError("annotation entity binding is not in the archive decision snapshot")
        bindings_by_article.setdefault(binding.article_key, []).append(binding)

    projected: list[NewsDecisionAnnotation] = []
    for event in accepted_annotation_snapshot.annotations:
        actor_directions: dict[str, EventDirection] = {}
        for actor in event.actors:
            if actor.symbol is None:
                continue
            prior = actor_directions.setdefault(actor.symbol, actor.observed_direction)
            if prior is not actor.observed_direction:
                raise ValueError("V1 cannot project conflicting actor directions for one symbol")
        evidence_ids = set(event.evidence_occurrence_ids)
        bindings = [
            binding for binding in bindings_by_article.get(event.article_key, ())
            if binding.occurrence_id in evidence_ids
        ]
        if not bindings:
            raise ValueError("accepted event has no V1-projectable entity binding")
        for binding in bindings:
            projected.append(NewsDecisionAnnotation(
                article_key=event.article_key,
                symbol=binding.symbol,
                relevance=binding.relevance,
                direction=actor_directions.get(binding.symbol, event.event_observed_direction),
                materiality=event.materiality,
                event_type=event.rule_id,
                confirmed=event.confirmed,
                novel=event.novel,
            ))
    projected.sort(key=lambda item: (item.article_key, item.symbol, item.event_type))
    approval_hash = canonical_sha256(approval.to_mapping())
    payload = {
        "schema_version": "news-annotation-snapshot-v1",
        "annotation_schema_version": accepted_annotation_snapshot.review_schema_version,
        "archive_decision_snapshot_hash": archive_snapshot.snapshot_hash,
        "query_snapshot_hash": query_snapshot.snapshot_hash,
        "upstream_review_packet_sha256": accepted_annotation_snapshot.review_packet_sha256,
        "upstream_review_approval_hash": approval_hash,
        "review_completed_at_utc": format_utc_z(accepted_annotation_snapshot.review_completed_at_utc),
        "artifact_created_at_utc": format_utc_z(accepted_annotation_snapshot.artifact_created_at_utc),
        "annotations": [item.to_mapping() for item in projected],
    }
    return NewsDecisionAnnotationSnapshotV1(
        schema_version="news-annotation-snapshot-v1",
        annotation_schema_version=accepted_annotation_snapshot.review_schema_version,
        archive_decision_snapshot_hash=archive_snapshot.snapshot_hash,
        query_snapshot_hash=query_snapshot.snapshot_hash,
        upstream_review_packet_sha256=accepted_annotation_snapshot.review_packet_sha256,
        upstream_review_approval_hash=approval_hash,
        review_completed_at_utc=accepted_annotation_snapshot.review_completed_at_utc,
        artifact_created_at_utc=accepted_annotation_snapshot.artifact_created_at_utc,
        annotations=tuple(projected), snapshot_hash=canonical_sha256(payload),
    )


def write_news_decision_annotation_snapshot(
    snapshot: NewsDecisionAnnotationSnapshotV1,
    path: str | Path,
) -> None:
    if not isinstance(snapshot, NewsDecisionAnnotationSnapshotV1):
        raise TypeError("snapshot must be NewsDecisionAnnotationSnapshotV1")
    NewsDecisionAnnotationSnapshotV1.from_mapping(snapshot.to_mapping())
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("xb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()))
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise FileExistsError(f"news decision annotation snapshot already exists: {destination}") from exc


def read_news_decision_annotation_snapshot(path: str | Path) -> NewsDecisionAnnotationSnapshotV1:
    source = Path(path)
    try:
        value = json.loads(source.read_bytes())
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"news decision annotation snapshot is unreadable: {source}") from exc
    if not isinstance(value, Mapping):
        raise TypeError("news decision annotation snapshot JSON must be a mapping")
    return NewsDecisionAnnotationSnapshotV1.from_mapping(value)


@dataclass(frozen=True)
class NewsDecisionConfig:
    minimum_pool_size: int = 50
    article_lookback: timedelta = timedelta(hours=72)
    query_max_age: timedelta = timedelta(minutes=15)

    def __post_init__(self) -> None:
        if isinstance(self.minimum_pool_size, bool) or self.minimum_pool_size < 50:
            raise ValueError("minimum_pool_size must be at least 50")
        if self.article_lookback <= timedelta(0):
            raise ValueError("article_lookback must be positive")
        if self.query_max_age <= timedelta(0):
            raise ValueError("query_max_age must be positive")


@dataclass(frozen=True)
class SourceRatingBinding:
    source_id: str
    status: SourceRatingStatus
    reliability_score: Decimal | None = None
    influence_score: Decimal | None = None
    confidence: Decimal | None = None
    tier: str | None = None


@dataclass(frozen=True)
class NewsArticleEvidence:
    article_key: str
    relevance: EntityRelevance
    direction: EventDirection
    materiality: EventMateriality
    event_type: str
    confirmed: bool
    novel: bool
    source_ids: tuple[str, ...]
    syndication_source_count: int
    syndicated: bool


@dataclass(frozen=True)
class NewsEligibilityRecord:
    symbol: str
    query_status: NewsQueryStatus | None
    eligibility: NewsEligibility
    article_keys: tuple[str, ...]
    reason_codes: tuple[str, ...]
    source_ratings: tuple[SourceRatingBinding, ...] = ()
    evidence: tuple[NewsArticleEvidence, ...] = ()

    @property
    def independent_evidence_count(self) -> int:
        """Count globally deduplicated article clusters, not syndication copies."""

        return len(self.evidence)


@dataclass(frozen=True)
class NewsEligibilitySnapshot:
    workflow_id: str
    state: WorkflowState
    records: Mapping[str, NewsEligibilityRecord]
    eligible_symbols: tuple[str, ...]
    source_rating_status: SourceRatingStatus
    source_rating_generation: str
    snapshot_hash: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "records", MappingProxyType(dict(self.records)))


def _query_map(records: Sequence[SymbolNewsQuery], allowed: set[str]) -> dict[str, SymbolNewsQuery]:
    result: dict[str, SymbolNewsQuery] = {}
    for record in records:
        if not isinstance(record, SymbolNewsQuery):
            raise TypeError("query_records must contain SymbolNewsQuery values")
        if record.symbol not in allowed:
            raise ValueError(f"query record is outside canonical symbols: {record.symbol}")
        if record.symbol in result:
            raise ValueError(f"duplicate query record: {record.symbol}")
        result[record.symbol] = record
    return result


def _annotation_map(
    annotations: Sequence[NewsDecisionAnnotation],
    allowed: set[str],
) -> dict[tuple[str, str], NewsDecisionAnnotation]:
    result: dict[tuple[str, str], NewsDecisionAnnotation] = {}
    for annotation in annotations:
        if not isinstance(annotation, NewsDecisionAnnotation):
            raise TypeError("annotations must contain NewsDecisionAnnotation values")
        if annotation.symbol not in allowed:
            raise ValueError(f"annotation is outside canonical symbols: {annotation.symbol}")
        key = (annotation.article_key, annotation.symbol)
        if key in result:
            raise ValueError(f"duplicate annotation: {annotation.article_key}/{annotation.symbol}")
        result[key] = annotation
    return result


def _articles_by_symbol(
    snapshot: ArchiveCatalogSnapshot,
    symbols: set[str],
    cutoff: datetime,
    lookback: timedelta,
) -> tuple[
    dict[str, tuple[str, ...]],
    dict[str, tuple[str, ...]],
    dict[str, dict[str, EntityRelevance]],
    dict[str, dict[str, tuple[str, ...]]],
]:
    lower = cutoff - lookback
    found: dict[str, set[str]] = {symbol: set() for symbol in symbols}
    sources: dict[str, set[str]] = {symbol: set() for symbol in symbols}
    relevance: dict[str, dict[str, EntityRelevance]] = {symbol: {} for symbol in symbols}
    article_sources: dict[str, dict[str, set[str]]] = {symbol: {} for symbol in symbols}
    for article in snapshot.articles:
        for occurrence in article.occurrences:
            published = occurrence.published_at_utc
            ingested = occurrence.ingested_at_utc
            if published is None or ingested is None:
                continue
            published = _aware_utc(published, name="published_at_utc")
            ingested = _aware_utc(ingested, name="ingested_at_utc")
            if published < lower or published > cutoff or ingested > cutoff:
                continue
            for symbol in occurrence.symbols:
                if symbol in found:
                    found[symbol].add(article.article_key)
                    sources[symbol].add(occurrence.source_id)
                    article_sources[symbol].setdefault(article.article_key, set()).add(occurrence.source_id)
                    current = relevance[symbol].get(article.article_key)
                    observed = (
                        EntityRelevance.DIRECT
                        if symbol == occurrence.primary_symbol
                        else EntityRelevance.RELATED
                    )
                    if current is not EntityRelevance.DIRECT:
                        relevance[symbol][article.article_key] = observed
    return (
        {symbol: tuple(sorted(keys)) for symbol, keys in found.items()},
        {symbol: tuple(sorted(values)) for symbol, values in sources.items()},
        relevance,
        {
            symbol: {
                article_key: tuple(sorted(values))
                for article_key, values in source_map.items()
            }
            for symbol, source_map in article_sources.items()
        },
    )


def _source_rating_bindings(
    source_ids: Sequence[str],
    rating_snapshot: RatingSnapshot | None,
) -> tuple[SourceRatingBinding, ...]:
    bindings: list[SourceRatingBinding] = []
    for source_id in source_ids:
        if rating_snapshot is None:
            bindings.append(SourceRatingBinding(source_id, SourceRatingStatus.UNPUBLISHED))
            continue
        record = rating_snapshot.records.get(source_id)
        if record is None:
            bindings.append(SourceRatingBinding(source_id, SourceRatingStatus.UNRATED))
            continue
        bindings.append(
            SourceRatingBinding(
                source_id=source_id,
                status=SourceRatingStatus.FINAL,
                reliability_score=record.reliability_score,
                influence_score=record.influence_score,
                confidence=record.confidence,
                tier=record.tier,
            )
        )
    return tuple(bindings)


def _article_evidence(
    symbol: str,
    article_keys: tuple[str, ...],
    annotations: Mapping[tuple[str, str], NewsDecisionAnnotation],
    inferred_relevance: Mapping[str, EntityRelevance],
    source_ids_by_article: Mapping[str, tuple[str, ...]],
) -> tuple[NewsArticleEvidence, ...]:
    evidence: list[NewsArticleEvidence] = []
    for article_key in article_keys:
        annotation = annotations.get((article_key, symbol))
        source_ids = source_ids_by_article[article_key]
        if annotation is None:
            evidence.append(
                NewsArticleEvidence(
                    article_key=article_key,
                    relevance=inferred_relevance[article_key],
                    direction=EventDirection.UNRESOLVED,
                    materiality=EventMateriality.UNKNOWN,
                    event_type="UNCLASSIFIED",
                    confirmed=False,
                    novel=False,
                    source_ids=source_ids,
                    syndication_source_count=len(source_ids),
                    syndicated=len(source_ids) > 1,
                )
            )
            continue
        evidence.append(
            NewsArticleEvidence(
                article_key=annotation.article_key,
                relevance=annotation.relevance,
                direction=annotation.direction,
                materiality=annotation.materiality,
                event_type=annotation.event_type,
                confirmed=annotation.confirmed,
                novel=annotation.novel,
                source_ids=source_ids,
                syndication_source_count=len(source_ids),
                syndicated=len(source_ids) > 1,
            )
        )
    return tuple(evidence)


def _classify(evidence: Sequence[NewsArticleEvidence]) -> tuple[NewsEligibility, tuple[str, ...]]:
    relevant = tuple(item for item in evidence if item.relevance is not EntityRelevance.UNRELATED)
    if any(
        item.confirmed
        and item.relevance is EntityRelevance.DIRECT
        and item.materiality is EventMateriality.MATERIAL
        and item.direction is EventDirection.NEGATIVE
        for item in relevant
    ):
        return NewsEligibility.EXCLUDE_EVENT_RISK, ("CONFIRMED_DIRECT_MATERIAL_NEGATIVE_EVENT",)
    if any(
        item.confirmed
        and item.relevance is EntityRelevance.DIRECT
        and item.materiality is EventMateriality.MATERIAL
        and item.direction is EventDirection.POSITIVE
        and item.novel
        for item in relevant
    ):
        return NewsEligibility.PASS_CATALYST, ("CONFIRMED_DIRECT_NOVEL_POSITIVE_CATALYST",)
    if any(
        not item.confirmed
        or item.relevance in {EntityRelevance.RELATED, EntityRelevance.AMBIGUOUS}
        or item.materiality is EventMateriality.UNKNOWN
        or item.direction in {EventDirection.MIXED, EventDirection.UNRESOLVED}
        for item in relevant
    ):
        return NewsEligibility.REVIEW_REQUIRED, ("NEWS_ANNOTATION_REQUIRED",)
    return NewsEligibility.PASS_CLEAR, ("NO_CONFIRMED_MATERIAL_EVENT_RISK",)


def build_news_eligibility_snapshot(
    *,
    manifest: NewsWorkflowManifest,
    catalog_snapshot: ArchiveCatalogSnapshot,
    query_records: Sequence[SymbolNewsQuery],
    annotations: Sequence[NewsDecisionAnnotation] = (),
    rating_snapshot: RatingSnapshot | None = None,
    config: NewsDecisionConfig | None = None,
) -> NewsEligibilitySnapshot:
    """Build a deterministic, fail-closed news eligibility snapshot."""

    if not isinstance(manifest, NewsWorkflowManifest):
        raise TypeError("manifest must be NewsWorkflowManifest")
    if not isinstance(catalog_snapshot, ArchiveCatalogSnapshot):
        raise TypeError("catalog_snapshot must be ArchiveCatalogSnapshot")
    config = config or NewsDecisionConfig()
    if not isinstance(config, NewsDecisionConfig):
        raise TypeError("config must be NewsDecisionConfig")
    if rating_snapshot is None:
        rating_status = SourceRatingStatus.UNPUBLISHED
        rating_generation = "UNPUBLISHED"
    else:
        if not isinstance(rating_snapshot, RatingSnapshot) or rating_snapshot.status != "final":
            raise ValueError("only a final source rating snapshot may be consumed")
        if rating_snapshot.as_of > manifest.information_cutoff_utc:
            raise ValueError("source rating snapshot is later than the information cutoff")
        if (
            rating_snapshot.published_at is not None
            and rating_snapshot.published_at > manifest.information_cutoff_utc
        ):
            raise ValueError("source rating publication is later than the information cutoff")
        rating_status = SourceRatingStatus.FINAL
        rating_generation = rating_snapshot.generation

    symbols = manifest.canonical_symbols
    allowed = set(symbols)
    queries = _query_map(query_records, allowed)
    annotation_index = _annotation_map(annotations, allowed)
    if catalog_snapshot.article_snapshot_hash != manifest.archive_article_snapshot_hash:
        records = {
            symbol: NewsEligibilityRecord(
                symbol=symbol,
                query_status=queries[symbol].status if symbol in queries else None,
                eligibility=NewsEligibility.DATA_INVALID,
                article_keys=(),
                reason_codes=("CATALOG_SNAPSHOT_HASH_MISMATCH",),
            )
            for symbol in symbols
        }
        payload = {
            "eligible_symbols": (),
            "records": {
                symbol: {
                    "article_keys": (),
                    "eligibility": NewsEligibility.DATA_INVALID,
                    "query_status": records[symbol].query_status,
                    "reason_codes": records[symbol].reason_codes,
                }
                for symbol in symbols
            },
            "source_rating_generation": rating_generation,
            "source_rating_status": rating_status,
            "state": WorkflowState.NEWS_INVALID,
            "workflow_id": manifest.workflow_id,
        }
        return NewsEligibilitySnapshot(
            workflow_id=manifest.workflow_id,
            state=WorkflowState.NEWS_INVALID,
            records=records,
            eligible_symbols=(),
            source_rating_status=rating_status,
            source_rating_generation=rating_generation,
            snapshot_hash=canonical_sha256(payload),
        )
    articles, source_ids, inferred_relevance, article_sources = _articles_by_symbol(
        catalog_snapshot,
        allowed,
        manifest.information_cutoff_utc,
        config.article_lookback,
    )
    for article_key, symbol in annotation_index:
        if article_key not in article_sources[symbol]:
            raise ValueError(f"annotation is not bound to point-in-time article evidence: {article_key}/{symbol}")
    source_bindings = {
        symbol: _source_rating_bindings(source_ids[symbol], rating_snapshot)
        for symbol in symbols
    }
    article_evidence = {
        symbol: _article_evidence(
            symbol,
            articles[symbol],
            annotation_index,
            inferred_relevance[symbol],
            article_sources[symbol],
        )
        for symbol in symbols
    }
    records: dict[str, NewsEligibilityRecord] = {}
    invalid = False
    for symbol in symbols:
        query = queries.get(symbol)
        article_keys = articles[symbol]
        if query is None:
            invalid = True
            records[symbol] = NewsEligibilityRecord(
                symbol,
                None,
                NewsEligibility.DATA_INVALID,
                article_keys,
                ("QUERY_STATUS_MISSING",),
                source_bindings[symbol],
                article_evidence[symbol],
            )
            continue
        if query.status in {NewsQueryStatus.FAILED, NewsQueryStatus.STALE}:
            invalid = True
            records[symbol] = NewsEligibilityRecord(
                symbol,
                query.status,
                NewsEligibility.DATA_INVALID,
                article_keys,
                (f"QUERY_{query.status.value}",),
                source_bindings[symbol],
                article_evidence[symbol],
            )
            continue
        if (
            query.completed_at_utc > manifest.information_cutoff_utc
            or manifest.information_cutoff_utc - query.completed_at_utc > config.query_max_age
        ):
            invalid = True
            records[symbol] = NewsEligibilityRecord(
                symbol,
                query.status,
                NewsEligibility.DATA_INVALID,
                article_keys,
                ("QUERY_COMPLETION_TIME_INVALID",),
                source_bindings[symbol],
                article_evidence[symbol],
            )
            continue
        if query.status is NewsQueryStatus.COMPLETE_WITH_NEWS and not article_keys:
            invalid = True
            records[symbol] = NewsEligibilityRecord(
                symbol,
                query.status,
                NewsEligibility.DATA_INVALID,
                (),
                ("NO_POINT_IN_TIME_ARTICLE",),
                source_bindings[symbol],
                article_evidence[symbol],
            )
            continue
        if query.status is NewsQueryStatus.COMPLETE_NO_NEWS and article_keys:
            invalid = True
            records[symbol] = NewsEligibilityRecord(
                symbol,
                query.status,
                NewsEligibility.DATA_INVALID,
                article_keys,
                ("QUERY_NEWS_MISMATCH",),
                source_bindings[symbol],
                article_evidence[symbol],
            )
            continue
        if query.status is NewsQueryStatus.COMPLETE_NO_NEWS:
            eligibility = NewsEligibility.PASS_CLEAR
            reasons = ("QUERY_COMPLETE_NO_NEWS",)
        else:
            eligibility, reasons = _classify(article_evidence[symbol])
        records[symbol] = NewsEligibilityRecord(
            symbol,
            query.status,
            eligibility,
            article_keys,
            reasons,
            source_bindings[symbol],
            article_evidence[symbol],
        )

    eligible = tuple(
        symbol
        for symbol in symbols
        if records[symbol].eligibility in {NewsEligibility.PASS_CATALYST, NewsEligibility.PASS_CLEAR}
    )
    if invalid:
        state = WorkflowState.NEWS_INVALID
    elif len(eligible) < config.minimum_pool_size:
        state = WorkflowState.NEWS_POOL_INSUFFICIENT
    else:
        state = WorkflowState.NEWS_READY
    payload = {
        "eligible_symbols": eligible,
        "records": {
            symbol: {
                "article_keys": records[symbol].article_keys,
                "eligibility": records[symbol].eligibility,
                "evidence": records[symbol].evidence,
                "query_status": records[symbol].query_status,
                "reason_codes": records[symbol].reason_codes,
                "source_ratings": records[symbol].source_ratings,
            }
            for symbol in symbols
        },
        "source_rating_generation": rating_generation,
        "source_rating_status": rating_status,
        "state": state,
        "workflow_id": manifest.workflow_id,
    }
    return NewsEligibilitySnapshot(
        workflow_id=manifest.workflow_id,
        state=state,
        records=records,
        eligible_symbols=eligible,
        source_rating_status=rating_status,
        source_rating_generation=rating_generation,
        snapshot_hash=canonical_sha256(payload),
    )


__all__ = [
    "EntityRelevance",
    "EventDirection",
    "EventMateriality",
    "NewsArticleEvidence",
    "NewsDecisionAnnotation",
    "NewsDecisionAnnotationSnapshotV1",
    "NewsDecisionConfig",
    "NewsEligibility",
    "NewsEligibilityRecord",
    "NewsEligibilitySnapshot",
    "NewsQueryStatus",
    "NewsWorkflowManifest",
    "SourceRatingStatus",
    "SourceRatingBinding",
    "SymbolNewsQuery",
    "WorkflowState",
    "build_news_eligibility_snapshot",
    "build_news_decision_annotation_snapshot_v1",
    "hash_symbol_list",
    "read_news_decision_annotation_snapshot",
    "write_news_decision_annotation_snapshot",
]
