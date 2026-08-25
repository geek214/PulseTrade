"""Strict file-backed reviewed entity/event annotation preparation."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Literal, Mapping, Sequence, TypeAlias
import unicodedata

from pulsestock.news.event_rule_catalog import EventRuleCatalog
from pulsestock.news.event_types import (
    ActorRole,
    EntityRelevance,
    EventDirection,
    EventMateriality,
    SurpriseStatus,
)
from pulsestock.news.query_receipts import NewsQuerySnapshotV2
from pulsestock.news.source_rating_archive_catalog import ArchiveDecisionSnapshot
from pulsestock.news.universe_snapshot import (
    CanonicalUniverseSnapshotV1,
    project_rows_for_issuer,
)
from pulsestock.news.workflow_primitives import (
    canonical_json_bytes,
    canonical_sha256,
    format_utc_z,
    rename_file_without_overwrite,
    validate_exact_keys,
)


_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_HUMAN_REVIEWER = re.compile(r"^human:[a-z0-9][a-z0-9._-]*$")
_PACKET_KEYS = (
    "schema_version",
    "annotation_mode",
    "content_scope",
    "review_schema_version",
    "review_rubric",
    "review_completed_at_utc",
    "artifact_created_at_utc",
    "licensed_excerpts",
    "reviewed_evidence_spans",
    "event_clusters",
    "entity_bindings",
    "annotations",
    "review_approval",
)
_PACKET_EVIDENCE_KEYS = tuple(key for key in _PACKET_KEYS if key != "review_approval")
_CONTENT_SCOPES = {"NEWSAPI_FIELDS_ONLY", "LICENSED_EXCERPT"}
_SPAN_FIELDS = {"title", "description", "content_snippet", "licensed_excerpt"}
_OPERATORS = {"EQ", "IN", "GE", "LE", "BETWEEN"}
_ANNOTATION_MODES = {"human_review", "external_model_candidate"}


class AnnotationInvalidError(ValueError):
    """Raised when a review packet or its authoritative context fails closed."""


def _fail(message: str) -> None:
    raise AnnotationInvalidError(f"ANNOTATION_INVALID: {message}")


def _utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _parse_utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, str) or not value.endswith("Z"):
        raise ValueError(f"{context} must use canonical UTC Z text")
    try:
        parsed = datetime.fromisoformat(value[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError(f"{context} must be an ISO UTC datetime") from exc
    parsed = _utc(parsed, context=context)
    if format_utc_z(parsed) != value:
        raise ValueError(f"{context} must use canonical UTC formatting")
    return parsed


def _text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{context} must be non-empty canonical text")
    return value


def _optional_text(value: object, *, context: str) -> str | None:
    return None if value is None else _text(value, context=context)


def _sha(value: object, *, context: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


def _finite_number(value: object, *, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{context} must be numeric")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{context} must be finite")
    return number


def _typed_operand(value: object, *, context: str) -> str | float:
    if isinstance(value, str):
        return _text(value, context=context)
    return _finite_number(value, context=context)


def _enum(value: object, enum_type: type[Any], *, context: str) -> Any:
    try:
        return value if isinstance(value, enum_type) else enum_type(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context} is unsupported") from exc


def _tuple_of_text(value: Sequence[object], *, context: str, sha: bool = False) -> tuple[str, ...]:
    if isinstance(value, (str, bytes)):
        raise TypeError(f"{context} must be a sequence")
    items = tuple(_sha(item, context=context) if sha else _text(item, context=context) for item in value)
    if not items or len(items) != len(set(items)) or items != tuple(sorted(items)):
        raise ValueError(f"{context} must be non-empty, sorted, and unique")
    return items


def normalize_evidence_text(value: object) -> str:
    """Normalize an authoritative evidence field before applying offsets."""

    text = _text(value, context="evidence field")
    normalized = " ".join(unicodedata.normalize("NFKC", text).split())
    if not normalized:
        raise ValueError("evidence field normalizes to empty text")
    return normalized


def reviewed_evidence_span_sha256(normalized_text: str) -> str:
    return canonical_sha256(normalize_evidence_text(normalized_text))


def _raw_actor_key(value: Mapping[str, object]) -> tuple[str, ...]:
    return (
        str(value.get("actor_entity_id", "")),
        str(value.get("symbol") or ""),
        str(value.get("actor_role", "")),
        str(value.get("actor_selector", "")),
        str(value.get("observed_direction", "")),
        str(value.get("relationship_evidence_id") or ""),
    )


def _raw_object_key(value: Mapping[str, object]) -> tuple[str, str]:
    return (str(value.get("selector", "")), str(value.get("value", "")))


def _raw_attribute_key(value: Mapping[str, object]) -> tuple[str, ...]:
    return (
        str(value.get("dimension", "")),
        str(value.get("operator", "")),
        json.dumps(value.get("value"), sort_keys=True),
        json.dumps(value.get("upper_value"), sort_keys=True),
        str(value.get("unit") or ""),
        str(value.get("object_id") or ""),
        str(value.get("geography") or ""),
        str(value.get("known_at_utc", "")),
        str(value.get("evidence_span_sha256", "")),
    )


def _canonical_packet_evidence(raw: Mapping[str, object]) -> dict[str, object]:
    """Return the order-independent semantic content signed by packet approval."""

    value = {key: deepcopy(raw[key]) for key in _PACKET_EVIDENCE_KEYS}
    list_names = (
        "licensed_excerpts",
        "reviewed_evidence_spans",
        "event_clusters",
        "entity_bindings",
        "annotations",
    )
    if any(not isinstance(value[name], list) for name in list_names):
        _fail("packet semantic collections must be lists")
    if any(not isinstance(item, Mapping) for name in list_names for item in value[name]):
        _fail("packet semantic collection rows must be mappings")

    for excerpt in value["licensed_excerpts"]:
        raw_text = excerpt.get("normalized_text")
        normalized_text = normalize_evidence_text(raw_text)
        if raw_text != normalized_text:
            _fail("licensed excerpt normalized_text must already be canonical before signing")

    value["licensed_excerpts"] = sorted(
        value["licensed_excerpts"],
        key=lambda item: (str(item.get("article_key", "")), str(item.get("occurrence_id", ""))),
    )
    value["reviewed_evidence_spans"] = sorted(
        value["reviewed_evidence_spans"],
        key=lambda item: (
            str(item.get("article_key", "")),
            str(item.get("occurrence_id", "")),
            str(item.get("field", "")),
            item.get("start_offset", -1),
            item.get("end_offset", -1),
            str(item.get("span_sha256", "")),
        ),
    )
    for cluster in value["event_clusters"]:
        members = cluster.get("member_occurrence_ids")
        if not isinstance(members, list):
            _fail("event cluster member_occurrence_ids must be a list")
        cluster["member_occurrence_ids"] = sorted(members)
    value["event_clusters"] = sorted(
        value["event_clusters"], key=lambda item: str(item.get("event_cluster_id", ""))
    )
    value["entity_bindings"] = sorted(
        value["entity_bindings"],
        key=lambda item: (
            str(item.get("article_key", "")),
            str(item.get("occurrence_id", "")),
            str(item.get("symbol", "")),
        ),
    )
    canonical_annotations: list[dict[str, object]] = []
    for item in value["annotations"]:
        annotation = dict(item)
        for name in ("evidence_occurrence_ids", "actors", "objects", "event_attributes"):
            if not isinstance(annotation.get(name), list):
                _fail(f"annotation {name} must be a list")
        if any(not isinstance(actor, Mapping) for actor in annotation["actors"]):
            _fail("annotation actors must contain mappings")
        if any(not isinstance(obj, Mapping) for obj in annotation["objects"]):
            _fail("annotation objects must contain mappings")
        if any(not isinstance(attribute, Mapping) for attribute in annotation["event_attributes"]):
            _fail("annotation event_attributes must contain mappings")
        annotation["evidence_occurrence_ids"] = sorted(annotation["evidence_occurrence_ids"])
        annotation["actors"] = sorted(annotation["actors"], key=_raw_actor_key)
        annotation["objects"] = sorted(annotation["objects"], key=_raw_object_key)
        annotation["event_attributes"] = sorted(annotation["event_attributes"], key=_raw_attribute_key)
        canonical_annotations.append(annotation)
    value["annotations"] = sorted(
        canonical_annotations, key=lambda item: str(item.get("event_instance_id", ""))
    )
    return value


@dataclass(frozen=True)
class ReviewApproval:
    reviewer_id: str
    reviewed_at_utc: datetime
    status: Literal["ACCEPTED", "REJECTED", "PENDING"]
    rubric_hash: str
    evidence_hash: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "reviewer_id", _text(self.reviewer_id, context="reviewer_id"))
        object.__setattr__(self, "reviewed_at_utc", _utc(self.reviewed_at_utc, context="reviewed_at_utc"))
        if self.status not in {"ACCEPTED", "REJECTED", "PENDING"}:
            raise ValueError("review status is unsupported")
        object.__setattr__(self, "rubric_hash", _sha(self.rubric_hash, context="rubric_hash"))
        object.__setattr__(self, "evidence_hash", _sha(self.evidence_hash, context="evidence_hash"))

    def to_mapping(self) -> dict[str, object]:
        return {
            "reviewer_id": self.reviewer_id,
            "reviewed_at_utc": format_utc_z(self.reviewed_at_utc),
            "status": self.status,
            "rubric_hash": self.rubric_hash,
            "evidence_hash": self.evidence_hash,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ReviewApproval":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="review approval")
        return cls(
            reviewer_id=value["reviewer_id"],
            reviewed_at_utc=_parse_utc(value["reviewed_at_utc"], context="reviewed_at_utc"),
            status=value["status"],
            rubric_hash=value["rubric_hash"],
            evidence_hash=value["evidence_hash"],
        )


@dataclass(frozen=True)
class ReviewedEvidenceSpanV1:
    article_key: str
    occurrence_id: str
    field: Literal["title", "description", "content_snippet", "licensed_excerpt"]
    normalized_text: str
    start_offset: int
    end_offset: int
    span_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "article_key", _text(self.article_key, context="article_key"))
        object.__setattr__(self, "occurrence_id", _sha(self.occurrence_id, context="occurrence_id"))
        if self.field not in _SPAN_FIELDS:
            raise ValueError("evidence span field is unsupported")
        normalized = normalize_evidence_text(self.normalized_text)
        if normalized != self.normalized_text:
            raise ValueError("normalized_text is not canonical")
        object.__setattr__(self, "normalized_text", normalized)
        if (
            isinstance(self.start_offset, bool)
            or isinstance(self.end_offset, bool)
            or not isinstance(self.start_offset, int)
            or not isinstance(self.end_offset, int)
            or self.start_offset < 0
            or self.end_offset <= self.start_offset
        ):
            raise ValueError("evidence span offsets are invalid")
        expected = reviewed_evidence_span_sha256(normalized)
        if _sha(self.span_sha256, context="span_sha256") != expected:
            raise ValueError("span_sha256 does not match normalized_text")

    def to_mapping(self) -> dict[str, object]:
        return {
            "article_key": self.article_key,
            "occurrence_id": self.occurrence_id,
            "field": self.field,
            "normalized_text": self.normalized_text,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "span_sha256": self.span_sha256,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ReviewedEvidenceSpanV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="reviewed evidence span")
        return cls(**dict(value))


@dataclass(frozen=True)
class EventAttributeAssertionV1:
    dimension: str
    operator: Literal["EQ", "IN", "GE", "LE", "BETWEEN"]
    value: str | float
    upper_value: str | float | None
    unit: str | None
    object_id: str | None
    geography: str | None
    known_at_utc: datetime
    evidence_span_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "dimension", _text(self.dimension, context="attribute dimension"))
        if self.operator not in _OPERATORS:
            raise ValueError("attribute operator is unsupported")
        value = _typed_operand(self.value, context="attribute value")
        upper = None if self.upper_value is None else _typed_operand(self.upper_value, context="attribute upper_value")
        if self.operator == "BETWEEN":
            if upper is None or type(upper) is not type(value) or upper < value:
                raise ValueError("BETWEEN requires a same-type upper_value not below value")
        elif upper is not None:
            raise ValueError("upper_value is only valid for BETWEEN")
        if self.operator in {"GE", "LE"} and not isinstance(value, float):
            raise ValueError("ordered comparison requires numeric value")
        object.__setattr__(self, "value", value)
        object.__setattr__(self, "upper_value", upper)
        object.__setattr__(self, "unit", _optional_text(self.unit, context="attribute unit"))
        object.__setattr__(self, "object_id", _optional_text(self.object_id, context="attribute object_id"))
        object.__setattr__(self, "geography", _optional_text(self.geography, context="attribute geography"))
        object.__setattr__(self, "known_at_utc", _utc(self.known_at_utc, context="attribute known_at_utc"))
        object.__setattr__(self, "evidence_span_sha256", _sha(self.evidence_span_sha256, context="evidence_span_sha256"))

    def to_mapping(self) -> dict[str, object]:
        return {
            "dimension": self.dimension,
            "operator": self.operator,
            "value": self.value,
            "upper_value": self.upper_value,
            "unit": self.unit,
            "object_id": self.object_id,
            "geography": self.geography,
            "known_at_utc": format_utc_z(self.known_at_utc),
            "evidence_span_sha256": self.evidence_span_sha256,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "EventAttributeAssertionV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="event attribute assertion")
        return cls(
            **{
                **dict(value),
                "known_at_utc": _parse_utc(value["known_at_utc"], context="attribute known_at_utc"),
            }
        )


@dataclass(frozen=True)
class SurpriseEvidenceV1:
    component: str
    actual_value: float
    consensus_value: float
    unit: str
    consensus_observed_at_utc: datetime
    consensus_published_at_utc: datetime | None
    source_artifact_sha256: str
    evidence_span_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "component", _text(self.component, context="surprise component"))
        object.__setattr__(self, "actual_value", _finite_number(self.actual_value, context="actual_value"))
        object.__setattr__(self, "consensus_value", _finite_number(self.consensus_value, context="consensus_value"))
        object.__setattr__(self, "unit", _text(self.unit, context="surprise unit"))
        observed = _utc(self.consensus_observed_at_utc, context="consensus_observed_at_utc")
        published = (
            None
            if self.consensus_published_at_utc is None
            else _utc(self.consensus_published_at_utc, context="consensus_published_at_utc")
        )
        if published is not None and published > observed:
            raise ValueError("consensus_published_at_utc must not follow observation")
        object.__setattr__(self, "consensus_observed_at_utc", observed)
        object.__setattr__(self, "consensus_published_at_utc", published)
        object.__setattr__(self, "source_artifact_sha256", _sha(self.source_artifact_sha256, context="source_artifact_sha256"))
        object.__setattr__(self, "evidence_span_sha256", _sha(self.evidence_span_sha256, context="evidence_span_sha256"))

    def to_mapping(self) -> dict[str, object]:
        return {
            "component": self.component,
            "actual_value": self.actual_value,
            "consensus_value": self.consensus_value,
            "unit": self.unit,
            "consensus_observed_at_utc": format_utc_z(self.consensus_observed_at_utc),
            "consensus_published_at_utc": (
                None if self.consensus_published_at_utc is None else format_utc_z(self.consensus_published_at_utc)
            ),
            "source_artifact_sha256": self.source_artifact_sha256,
            "evidence_span_sha256": self.evidence_span_sha256,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "SurpriseEvidenceV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="surprise evidence")
        return cls(
            **{
                **dict(value),
                "consensus_observed_at_utc": _parse_utc(
                    value["consensus_observed_at_utc"], context="consensus_observed_at_utc"
                ),
                "consensus_published_at_utc": (
                    None
                    if value["consensus_published_at_utc"] is None
                    else _parse_utc(value["consensus_published_at_utc"], context="consensus_published_at_utc")
                ),
            }
        )


@dataclass(frozen=True)
class ArticleEntityBinding:
    article_key: str
    occurrence_id: str
    symbol: str
    issuer_id: str
    cik: str
    relevance: EntityRelevance
    entity_role: str
    basis: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "article_key", _text(self.article_key, context="binding article_key"))
        object.__setattr__(self, "occurrence_id", _sha(self.occurrence_id, context="binding occurrence_id"))
        symbol = _text(self.symbol, context="binding symbol").upper()
        object.__setattr__(self, "symbol", symbol)
        cik = _text(self.cik, context="binding cik")
        if not cik.isdigit() or len(cik) != 10:
            raise ValueError("binding cik must be ten digits")
        issuer_id = _text(self.issuer_id, context="binding issuer_id")
        if issuer_id != f"CIK:{cik}":
            raise ValueError("binding issuer_id and cik conflict")
        object.__setattr__(self, "issuer_id", issuer_id)
        object.__setattr__(self, "cik", cik)
        object.__setattr__(self, "relevance", _enum(self.relevance, EntityRelevance, context="entity relevance"))
        object.__setattr__(self, "entity_role", _text(self.entity_role, context="entity_role"))
        object.__setattr__(self, "basis", _text(self.basis, context="binding basis"))

    def to_mapping(self) -> dict[str, object]:
        return {
            "article_key": self.article_key,
            "occurrence_id": self.occurrence_id,
            "symbol": self.symbol,
            "issuer_id": self.issuer_id,
            "cik": self.cik,
            "relevance": self.relevance.value,
            "entity_role": self.entity_role,
            "basis": self.basis,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ArticleEntityBinding":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="article entity binding")
        return cls(**{**dict(value), "relevance": _enum(value["relevance"], EntityRelevance, context="entity relevance")})


@dataclass(frozen=True)
class EventActor:
    actor_entity_id: str
    symbol: str | None
    actor_selector: str
    actor_role: ActorRole
    observed_direction: EventDirection
    relationship_evidence_id: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "actor_entity_id", _text(self.actor_entity_id, context="actor_entity_id"))
        symbol = None if self.symbol is None else _text(self.symbol, context="actor symbol").upper()
        object.__setattr__(self, "symbol", symbol)
        object.__setattr__(self, "actor_selector", _text(self.actor_selector, context="actor_selector"))
        object.__setattr__(self, "actor_role", _enum(self.actor_role, ActorRole, context="actor_role"))
        object.__setattr__(
            self,
            "observed_direction",
            _enum(self.observed_direction, EventDirection, context="actor observed_direction"),
        )
        object.__setattr__(
            self,
            "relationship_evidence_id",
            _optional_text(self.relationship_evidence_id, context="relationship_evidence_id"),
        )

    def to_mapping(self) -> dict[str, object]:
        return {
            "actor_entity_id": self.actor_entity_id,
            "symbol": self.symbol,
            "actor_selector": self.actor_selector,
            "actor_role": self.actor_role.value,
            "observed_direction": self.observed_direction.value,
            "relationship_evidence_id": self.relationship_evidence_id,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "EventActor":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="event actor")
        return cls(
            **{
                **dict(value),
                "actor_role": _enum(value["actor_role"], ActorRole, context="actor_role"),
                "observed_direction": _enum(
                    value["observed_direction"], EventDirection, context="actor observed_direction"
                ),
            }
        )


@dataclass(frozen=True)
class EventObject:
    selector: str
    value: str
    review_context_only: Literal[True]

    def __post_init__(self) -> None:
        object.__setattr__(self, "selector", _text(self.selector, context="object selector"))
        object.__setattr__(self, "value", _text(self.value, context="object value"))
        if self.review_context_only is not True:
            raise ValueError("event objects must remain review_context_only")

    def to_mapping(self) -> dict[str, object]:
        return {
            "selector": self.selector,
            "value": self.value,
            "review_context_only": self.review_context_only,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "EventObject":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="event object")
        return cls(**dict(value))


@dataclass(frozen=True)
class NewsEventAnnotation:
    event_instance_id: str
    event_cluster_id: str
    article_key: str
    evidence_occurrence_ids: tuple[str, ...]
    rule_id: str
    event_observed_direction: EventDirection
    event_occurred_at_utc: datetime | None
    known_at_utc: datetime
    effective_at_utc: datetime | None
    actors: tuple[EventActor, ...]
    objects: tuple[EventObject, ...]
    materiality: EventMateriality
    surprise_status: SurpriseStatus
    surprise_evidence: SurpriseEvidenceV1 | None
    confirmed: bool
    novel: bool
    event_attributes: tuple[EventAttributeAssertionV1, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "event_instance_id", _sha(self.event_instance_id, context="event_instance_id"))
        object.__setattr__(self, "event_cluster_id", _text(self.event_cluster_id, context="event_cluster_id"))
        object.__setattr__(self, "article_key", _text(self.article_key, context="annotation article_key"))
        object.__setattr__(
            self,
            "evidence_occurrence_ids",
            _tuple_of_text(self.evidence_occurrence_ids, context="evidence_occurrence_ids", sha=True),
        )
        object.__setattr__(self, "rule_id", _text(self.rule_id, context="rule_id"))
        object.__setattr__(
            self,
            "event_observed_direction",
            _enum(self.event_observed_direction, EventDirection, context="event_observed_direction"),
        )
        occurred = None if self.event_occurred_at_utc is None else _utc(self.event_occurred_at_utc, context="event_occurred_at_utc")
        known = _utc(self.known_at_utc, context="known_at_utc")
        effective = None if self.effective_at_utc is None else _utc(self.effective_at_utc, context="effective_at_utc")
        if occurred is None and effective is None:
            raise ValueError("event requires occurred or effective time")
        object.__setattr__(self, "event_occurred_at_utc", occurred)
        object.__setattr__(self, "known_at_utc", known)
        object.__setattr__(self, "effective_at_utc", effective)
        actors = tuple(self.actors)
        objects = tuple(self.objects)
        attributes = tuple(self.event_attributes)
        if not actors or any(not isinstance(item, EventActor) for item in actors):
            raise ValueError("annotations require typed actors")
        if any(not isinstance(item, EventObject) for item in objects):
            raise TypeError("objects must contain EventObject values")
        if any(not isinstance(item, EventAttributeAssertionV1) for item in attributes):
            raise TypeError("event_attributes must contain EventAttributeAssertionV1 values")
        object.__setattr__(self, "actors", actors)
        object.__setattr__(self, "objects", objects)
        object.__setattr__(self, "event_attributes", attributes)
        object.__setattr__(self, "materiality", _enum(self.materiality, EventMateriality, context="materiality"))
        object.__setattr__(self, "surprise_status", _enum(self.surprise_status, SurpriseStatus, context="surprise_status"))
        if self.surprise_evidence is not None and not isinstance(self.surprise_evidence, SurpriseEvidenceV1):
            raise TypeError("surprise_evidence must be SurpriseEvidenceV1 or None")
        if self.surprise_status is SurpriseStatus.CONFIRMED and self.surprise_evidence is None:
            raise ValueError("CONFIRMED surprise requires complete surprise evidence")
        if not isinstance(self.confirmed, bool) or not isinstance(self.novel, bool):
            raise TypeError("confirmed and novel must be booleans")

    def to_mapping(self) -> dict[str, object]:
        return {
            "event_instance_id": self.event_instance_id,
            "event_cluster_id": self.event_cluster_id,
            "article_key": self.article_key,
            "evidence_occurrence_ids": list(self.evidence_occurrence_ids),
            "rule_id": self.rule_id,
            "event_observed_direction": self.event_observed_direction.value,
            "event_occurred_at_utc": (
                None if self.event_occurred_at_utc is None else format_utc_z(self.event_occurred_at_utc)
            ),
            "known_at_utc": format_utc_z(self.known_at_utc),
            "effective_at_utc": None if self.effective_at_utc is None else format_utc_z(self.effective_at_utc),
            "actors": [item.to_mapping() for item in self.actors],
            "objects": [item.to_mapping() for item in self.objects],
            "materiality": self.materiality.value,
            "surprise_status": self.surprise_status.value,
            "surprise_evidence": None if self.surprise_evidence is None else self.surprise_evidence.to_mapping(),
            "confirmed": self.confirmed,
            "novel": self.novel,
            "event_attributes": [item.to_mapping() for item in self.event_attributes],
        }


@dataclass(frozen=True)
class EventClusterRecordV1:
    event_cluster_id: str
    member_occurrence_ids: tuple[str, ...]
    merge_split_basis: str
    approval: ReviewApproval

    def __post_init__(self) -> None:
        object.__setattr__(self, "event_cluster_id", _text(self.event_cluster_id, context="event_cluster_id"))
        object.__setattr__(
            self,
            "member_occurrence_ids",
            _tuple_of_text(self.member_occurrence_ids, context="member_occurrence_ids", sha=True),
        )
        object.__setattr__(self, "merge_split_basis", _text(self.merge_split_basis, context="merge_split_basis"))
        if not isinstance(self.approval, ReviewApproval):
            raise TypeError("cluster approval must be ReviewApproval")

    def core_mapping(self) -> dict[str, object]:
        return {
            "event_cluster_id": self.event_cluster_id,
            "member_occurrence_ids": list(self.member_occurrence_ids),
            "merge_split_basis": self.merge_split_basis,
        }

    def to_mapping(self) -> dict[str, object]:
        return {**self.core_mapping(), "approval": self.approval.to_mapping()}

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "EventClusterRecordV1":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="event cluster record")
        members = value["member_occurrence_ids"]
        approval = value["approval"]
        if not isinstance(members, list) or not isinstance(approval, Mapping):
            raise TypeError("event cluster nested fields are invalid")
        return cls(
            event_cluster_id=value["event_cluster_id"],
            member_occurrence_ids=tuple(members),
            merge_split_basis=value["merge_split_basis"],
            approval=ReviewApproval.from_mapping(approval),
        )


@dataclass(frozen=True)
class NewsEventAnnotationSnapshotV2:
    schema_version: Literal["news-event-annotation-snapshot-v2"]
    annotation_mode: Literal["human_review", "external_model_candidate"]
    review_schema_version: str
    review_approval: ReviewApproval
    review_packet_sha256: str
    reviewed_evidence_spans: tuple[ReviewedEvidenceSpanV1, ...]
    event_clusters: tuple[EventClusterRecordV1, ...]
    canonical_universe_snapshot_hash: str
    archive_decision_snapshot_hash: str
    query_snapshot_hash: str
    review_completed_at_utc: datetime
    artifact_created_at_utc: datetime
    entity_bindings: tuple[ArticleEntityBinding, ...]
    annotations: tuple[NewsEventAnnotation, ...]
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-event-annotation-snapshot-v2":
            raise ValueError("unsupported annotation snapshot schema_version")
        if self.annotation_mode not in _ANNOTATION_MODES:
            raise ValueError("annotation_mode is unsupported")
        object.__setattr__(self, "review_schema_version", _text(self.review_schema_version, context="review_schema_version"))
        if not isinstance(self.review_approval, ReviewApproval):
            raise TypeError("review_approval must be ReviewApproval")
        object.__setattr__(self, "review_packet_sha256", _sha(self.review_packet_sha256, context="review_packet_sha256"))
        for name in (
            "canonical_universe_snapshot_hash",
            "archive_decision_snapshot_hash",
            "query_snapshot_hash",
        ):
            object.__setattr__(self, name, _sha(getattr(self, name), context=name))
        completed = _utc(self.review_completed_at_utc, context="review_completed_at_utc")
        created = _utc(self.artifact_created_at_utc, context="artifact_created_at_utc")
        if self.review_approval.reviewed_at_utc > completed or completed > created:
            raise ValueError("annotation review times are invalid")
        object.__setattr__(self, "review_completed_at_utc", completed)
        object.__setattr__(self, "artifact_created_at_utc", created)
        collections = (
            ("reviewed_evidence_spans", ReviewedEvidenceSpanV1),
            ("event_clusters", EventClusterRecordV1),
            ("entity_bindings", ArticleEntityBinding),
            ("annotations", NewsEventAnnotation),
        )
        for name, item_type in collections:
            items = tuple(getattr(self, name))
            if any(not isinstance(item, item_type) for item in items):
                raise TypeError(f"{name} contains an invalid type")
            object.__setattr__(self, name, items)
        if not self.reviewed_evidence_spans or not self.event_clusters or not self.entity_bindings or not self.annotations:
            raise ValueError("annotation snapshot cannot contain neutral placeholder collections")
        expected = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if _sha(self.snapshot_hash, context="snapshot_hash") != expected:
            raise ValueError("annotation snapshot_hash does not match payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "annotation_mode": self.annotation_mode,
            "review_schema_version": self.review_schema_version,
            "review_approval": self.review_approval.to_mapping(),
            "review_packet_sha256": self.review_packet_sha256,
            "reviewed_evidence_spans": [item.to_mapping() for item in self.reviewed_evidence_spans],
            "event_clusters": [item.to_mapping() for item in self.event_clusters],
            "canonical_universe_snapshot_hash": self.canonical_universe_snapshot_hash,
            "archive_decision_snapshot_hash": self.archive_decision_snapshot_hash,
            "query_snapshot_hash": self.query_snapshot_hash,
            "review_completed_at_utc": format_utc_z(self.review_completed_at_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "entity_bindings": [item.to_mapping() for item in self.entity_bindings],
            "annotations": [item.to_mapping() for item in self.annotations],
        }
        if include_snapshot_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsEventAnnotationSnapshotV2":
        validate_exact_keys(value, tuple(cls.__dataclass_fields__), context="news event annotation snapshot")
        approval = value["review_approval"]
        spans = value["reviewed_evidence_spans"]
        clusters = value["event_clusters"]
        bindings = value["entity_bindings"]
        annotations = value["annotations"]
        if not isinstance(approval, Mapping) or any(
            not isinstance(raw, list) for raw in (spans, clusters, bindings, annotations)
        ):
            raise TypeError("annotation snapshot nested fields are invalid")
        return cls(
            schema_version=value["schema_version"],
            annotation_mode=value["annotation_mode"],
            review_schema_version=value["review_schema_version"],
            review_approval=ReviewApproval.from_mapping(approval),
            review_packet_sha256=value["review_packet_sha256"],
            reviewed_evidence_spans=tuple(ReviewedEvidenceSpanV1.from_mapping(item) for item in spans),
            event_clusters=tuple(EventClusterRecordV1.from_mapping(item) for item in clusters),
            canonical_universe_snapshot_hash=value["canonical_universe_snapshot_hash"],
            archive_decision_snapshot_hash=value["archive_decision_snapshot_hash"],
            query_snapshot_hash=value["query_snapshot_hash"],
            review_completed_at_utc=_parse_utc(value["review_completed_at_utc"], context="review_completed_at_utc"),
            artifact_created_at_utc=_parse_utc(value["artifact_created_at_utc"], context="artifact_created_at_utc"),
            entity_bindings=tuple(ArticleEntityBinding.from_mapping(item) for item in bindings),
            annotations=tuple(_annotation_from_mapping(item) for item in annotations),
            snapshot_hash=value["snapshot_hash"],
        )


# Type aliases intentionally follow all concrete Task 0C types.
AnnotationPacketMapping: TypeAlias = Mapping[str, object]
AnnotationRow: TypeAlias = ArticleEntityBinding | NewsEventAnnotation | EventClusterRecordV1


def _annotation_from_mapping(value: Mapping[str, object]) -> NewsEventAnnotation:
    validate_exact_keys(value, tuple(NewsEventAnnotation.__dataclass_fields__), context="news event annotation")
    occurrence_ids = value["evidence_occurrence_ids"]
    actors = value["actors"]
    objects = value["objects"]
    attributes = value["event_attributes"]
    surprise = value["surprise_evidence"]
    if any(not isinstance(raw, list) for raw in (occurrence_ids, actors, objects, attributes)):
        raise TypeError("annotation nested collections must be lists")
    if surprise is not None and not isinstance(surprise, Mapping):
        raise TypeError("surprise_evidence must be a mapping or null")
    return NewsEventAnnotation(
        event_instance_id=value["event_instance_id"],
        event_cluster_id=value["event_cluster_id"],
        article_key=value["article_key"],
        evidence_occurrence_ids=tuple(occurrence_ids),
        rule_id=value["rule_id"],
        event_observed_direction=_enum(
            value["event_observed_direction"], EventDirection, context="event_observed_direction"
        ),
        event_occurred_at_utc=(
            None
            if value["event_occurred_at_utc"] is None
            else _parse_utc(value["event_occurred_at_utc"], context="event_occurred_at_utc")
        ),
        known_at_utc=_parse_utc(value["known_at_utc"], context="known_at_utc"),
        effective_at_utc=(
            None
            if value["effective_at_utc"] is None
            else _parse_utc(value["effective_at_utc"], context="effective_at_utc")
        ),
        actors=tuple(EventActor.from_mapping(item) for item in actors),
        objects=tuple(EventObject.from_mapping(item) for item in objects),
        materiality=_enum(value["materiality"], EventMateriality, context="materiality"),
        surprise_status=_enum(value["surprise_status"], SurpriseStatus, context="surprise_status"),
        surprise_evidence=None if surprise is None else SurpriseEvidenceV1.from_mapping(surprise),
        confirmed=value["confirmed"],
        novel=value["novel"],
        event_attributes=tuple(EventAttributeAssertionV1.from_mapping(item) for item in attributes),
    )


def _require_accepted_human_approval(
    approval: ReviewApproval,
    *,
    expected_rubric_hash: str,
    expected_evidence_hash: str,
    context: str,
) -> None:
    if approval.status != "ACCEPTED":
        _fail(f"{context} requires ACCEPTED status")
    if _HUMAN_REVIEWER.fullmatch(approval.reviewer_id) is None:
        _fail(f"{context} reviewer_id must be canonical human:<id>, never a model/provider identity")
    if approval.rubric_hash != expected_rubric_hash:
        _fail(f"{context} rubric_hash does not match exact packet rubric")
    if approval.evidence_hash != expected_evidence_hash:
        _fail(f"{context} evidence_hash does not match exact reviewed content")


def _provider_articles(query_snapshot: NewsQuerySnapshotV2) -> dict[str, Mapping[str, object]]:
    articles: dict[str, Mapping[str, object]] = {}
    for page in query_snapshot.collection_run.provider_audit_bundle.pages:
        raw_articles = page.normalized_response_envelope.get("articles")
        if not isinstance(raw_articles, list) or len(raw_articles) != len(page.ordered_provider_result_hashes):
            _fail("query provider audit article ordering is invalid")
        for result_hash, raw_article in zip(page.ordered_provider_result_hashes, raw_articles, strict=True):
            if not isinstance(raw_article, Mapping):
                _fail("query provider audit article is not a mapping")
            prior = articles.setdefault(result_hash, raw_article)
            if dict(prior) != dict(raw_article):
                _fail("one provider result hash maps to conflicting articles")
    return articles


def _authoritative_context(
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
) -> tuple[
    dict[str, tuple[str, object]],
    dict[str, list[tuple[str, str | None]]],
    dict[str, Mapping[str, object]],
    dict[str, set[str]],
]:
    occurrence_map: dict[str, tuple[str, object]] = {}
    for article in archive_snapshot.articles:
        for occurrence in article.occurrences:
            occurrence_map[occurrence.occurrence_id] = (article.article_key, occurrence)
    provider_by_hash = _provider_articles(query_snapshot)
    permissions: dict[str, list[tuple[str, str | None]]] = {}
    provider_by_occurrence: dict[str, Mapping[str, object]] = {}
    provider_hashes_by_occurrence: dict[str, set[str]] = {}
    for receipt in query_snapshot.collection_run.records:
        for binding in receipt.result_bindings:
            permissions.setdefault(binding.occurrence_id, []).append((receipt.query_kind, receipt.symbol))
            provider_hashes_by_occurrence.setdefault(binding.occurrence_id, set()).add(
                binding.provider_result_hash
            )
            provider = provider_by_hash.get(binding.provider_result_hash)
            if provider is None:
                _fail("receipt binding omits its provider result")
            prior = provider_by_occurrence.setdefault(binding.occurrence_id, provider)
            if dict(prior) != dict(provider):
                _fail("one occurrence maps to conflicting provider fields")
    return occurrence_map, permissions, provider_by_occurrence, provider_hashes_by_occurrence


def _licensed_excerpt_map(raw_values: object) -> dict[tuple[str, str], tuple[str, str]]:
    if not isinstance(raw_values, list):
        _fail("licensed_excerpts must be a list")
    result: dict[tuple[str, str], tuple[str, str]] = {}
    keys = ("article_key", "occurrence_id", "normalized_text", "source_artifact_sha256")
    for raw in raw_values:
        if not isinstance(raw, Mapping):
            _fail("licensed excerpt row must be a mapping")
        validate_exact_keys(raw, keys, context="licensed excerpt")
        article_key = _text(raw["article_key"], context="licensed excerpt article_key")
        occurrence_id = _sha(raw["occurrence_id"], context="licensed excerpt occurrence_id")
        text = normalize_evidence_text(raw["normalized_text"])
        if raw["normalized_text"] != text:
            _fail("licensed excerpt normalized_text is not canonical")
        source_hash = _sha(
            raw["source_artifact_sha256"], context="licensed excerpt source_artifact_sha256"
        )
        if (article_key, occurrence_id) in result:
            _fail("licensed excerpt identities must be unique")
        result[(article_key, occurrence_id)] = (text, source_hash)
    return result


def _field_text(
    span: ReviewedEvidenceSpanV1,
    *,
    occurrence: object,
    provider: Mapping[str, object],
    licensed_excerpts: Mapping[tuple[str, str], tuple[str, str]],
) -> str:
    if span.field == "title":
        raw = getattr(occurrence, "title")
    elif span.field == "description":
        raw = provider.get("description")
    elif span.field == "content_snippet":
        raw = provider.get("content")
    else:
        licensed = licensed_excerpts.get((span.article_key, span.occurrence_id))
        raw = None if licensed is None else licensed[0]
    if raw is None:
        _fail(f"evidence span field {span.field} is absent from its exact occurrence")
    return normalize_evidence_text(raw)


def _claim_tokens(value: object) -> tuple[str, ...]:
    if isinstance(value, float):
        text = format(value, ".15g")
    else:
        text = str(value)
    return tuple(re.findall(r"[^\W_]+(?:\.[0-9]+)?", unicodedata.normalize("NFKC", text).casefold()))


def _deduplicated_tokens(values: Sequence[str]) -> tuple[str, ...]:
    result: list[str] = []
    for value in values:
        if value not in result:
            result.append(value)
    return tuple(result)


def _require_ordered_claim_tokens(
    span: ReviewedEvidenceSpanV1,
    required_tokens: Sequence[str],
    *,
    context: str,
) -> None:
    available = _claim_tokens(span.normalized_text)
    cursor = 0
    for required in _deduplicated_tokens(required_tokens):
        try:
            cursor = available.index(required, cursor) + 1
        except ValueError:
            _fail(f"{context} operands do not match its dedicated reviewed evidence span")


def _validate_attribute_claim_span(
    attribute: EventAttributeAssertionV1,
    span: ReviewedEvidenceSpanV1,
) -> None:
    dimension_tokens = list(_claim_tokens(attribute.dimension))
    if len(dimension_tokens) > 1 and dimension_tokens[-1] == "value":
        dimension_tokens.pop()
    required = dimension_tokens + list(_claim_tokens(attribute.value))
    if attribute.upper_value is not None:
        required.extend(_claim_tokens(attribute.upper_value))
    if attribute.unit is not None:
        required.extend(_claim_tokens(attribute.unit))
    if attribute.geography is not None:
        required.extend(_claim_tokens(attribute.geography))
    _require_ordered_claim_tokens(span, required, context="typed attribute claim")


def _validate_surprise_claim_span(
    surprise: SurpriseEvidenceV1,
    span: ReviewedEvidenceSpanV1,
) -> None:
    required = list(_claim_tokens(surprise.component))
    required.extend(("actual", *_claim_tokens(surprise.actual_value)))
    required.extend(("consensus", *_claim_tokens(surprise.consensus_value)))
    required.extend(_claim_tokens(surprise.unit))
    _require_ordered_claim_tokens(span, required, context="surprise claim")


def _project_and_validate_actors(
    raw_actors: object,
    *,
    universe: CanonicalUniverseSnapshotV1,
) -> tuple[EventActor, ...]:
    if not isinstance(raw_actors, list):
        _fail("annotation actors must be a list")
    rows_by_symbol = {row.symbol: row for row in universe.rows}
    projected: list[EventActor] = []
    for raw in raw_actors:
        if not isinstance(raw, Mapping):
            _fail("annotation actor must be a mapping")
        actor = EventActor.from_mapping(raw)
        if actor.actor_entity_id.startswith("CIK:"):
            if actor.symbol is None:
                for row in project_rows_for_issuer(universe, actor.actor_entity_id):
                    projected.append(
                        EventActor(
                            actor_entity_id=actor.actor_entity_id,
                            symbol=row.symbol,
                            actor_selector=actor.actor_selector,
                            actor_role=actor.actor_role,
                            observed_direction=actor.observed_direction,
                            relationship_evidence_id=actor.relationship_evidence_id,
                        )
                    )
            else:
                row = rows_by_symbol.get(actor.symbol)
                if row is None or row.issuer_id != actor.actor_entity_id:
                    _fail("actor symbol does not match its verified issuer/share class")
                projected.append(actor)
        elif actor.symbol is not None:
            _fail("symbol actors require a verified CIK actor_entity_id")
        else:
            projected.append(actor)
    key = lambda item: (
        item.actor_entity_id,
        item.symbol or "",
        item.actor_role.value,
        item.actor_selector,
        item.observed_direction.value,
        item.relationship_evidence_id or "",
    )
    projected = sorted(projected, key=key)
    if not projected or len({key(item) for item in projected}) != len(projected):
        _fail("projected actors must be non-empty and unique")
    return tuple(projected)


def _expected_event_instance_id(annotation: NewsEventAnnotation) -> str:
    return canonical_sha256(
        {
            "event_cluster_id": annotation.event_cluster_id,
            "rule_id": annotation.rule_id,
            "event_occurred_at_utc": (
                None
                if annotation.event_occurred_at_utc is None
                else format_utc_z(annotation.event_occurred_at_utc)
            ),
            "effective_at_utc": (
                None if annotation.effective_at_utc is None else format_utc_z(annotation.effective_at_utc)
            ),
            "actors": [item.to_mapping() for item in annotation.actors],
            "objects": [item.to_mapping() for item in annotation.objects],
        }
    )


def _parse_annotation_with_projection(
    raw: Mapping[str, object],
    *,
    universe: CanonicalUniverseSnapshotV1,
) -> NewsEventAnnotation:
    validate_exact_keys(raw, tuple(NewsEventAnnotation.__dataclass_fields__), context="news event annotation")
    projected = _project_and_validate_actors(raw["actors"], universe=universe)
    raw_objects = raw["objects"]
    raw_attributes = raw["event_attributes"]
    if not isinstance(raw_objects, list) or not isinstance(raw_attributes, list):
        _fail("annotation objects and event_attributes must be lists")
    objects = tuple(sorted((EventObject.from_mapping(item) for item in raw_objects), key=lambda item: (
        item.selector, item.value
    )))
    attributes = tuple(sorted(
        (EventAttributeAssertionV1.from_mapping(item) for item in raw_attributes),
        key=lambda item: canonical_json_bytes(item.to_mapping()),
    ))
    if len({canonical_json_bytes(item.to_mapping()) for item in objects}) != len(objects):
        _fail("event object identities must be unique")
    if len({canonical_json_bytes(item.to_mapping()) for item in attributes}) != len(attributes):
        _fail("event attribute identities must be unique")
    rewritten = dict(raw)
    rewritten["actors"] = [item.to_mapping() for item in projected]
    rewritten["objects"] = [item.to_mapping() for item in objects]
    rewritten["event_attributes"] = [item.to_mapping() for item in attributes]
    annotation = _annotation_from_mapping(rewritten)
    if annotation.event_instance_id != _expected_event_instance_id(annotation):
        _fail("event_instance_id does not match deterministic event identity")
    return annotation


def prepare_news_event_annotation_snapshot(
    packet_path: str | Path,
    *,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    event_catalog: EventRuleCatalog,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    information_cutoff_utc: datetime,
) -> NewsEventAnnotationSnapshotV2:
    """Prepare one accepted human-reviewed V2 snapshot from explicit immutable inputs."""

    try:
        if not isinstance(archive_snapshot, ArchiveDecisionSnapshot):
            _fail("archive_snapshot must use ArchiveDecisionSnapshot")
        if not isinstance(query_snapshot, NewsQuerySnapshotV2):
            _fail("query_snapshot must use NewsQuerySnapshotV2")
        if not isinstance(event_catalog, EventRuleCatalog):
            _fail("event_catalog must use EventRuleCatalog")
        if not isinstance(canonical_universe_snapshot, CanonicalUniverseSnapshotV1):
            _fail("canonical_universe_snapshot must use CanonicalUniverseSnapshotV1")
        cutoff = _utc(information_cutoff_utc, context="information_cutoff_utc")
        path = Path(packet_path)
        if not path.is_file():
            _fail("review packet file is missing")
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise AnnotationInvalidError("ANNOTATION_INVALID: review packet is unreadable") from exc
        if not isinstance(raw, Mapping):
            _fail("review packet root must be a mapping")
        validate_exact_keys(raw, _PACKET_KEYS, context="news event review packet")
        if raw["schema_version"] != "news-event-review-packet-v2":
            _fail("review packet schema_version is unsupported")
        if raw["annotation_mode"] != "human_review":
            _fail("annotation_mode must be human_review; external_model_candidate is REVIEW-only")
        if raw["content_scope"] not in _CONTENT_SCOPES:
            _fail("content_scope must be NEWSAPI_FIELDS_ONLY or LICENSED_EXCERPT")
        review_schema = _text(raw["review_schema_version"], context="review_schema_version")
        rubric = raw["review_rubric"]
        if not isinstance(rubric, Mapping) or not rubric:
            _fail("review_rubric must be an explicit immutable mapping")
        approval_raw = raw["review_approval"]
        if not isinstance(approval_raw, Mapping):
            _fail("review_approval must be a mapping")
        approval = ReviewApproval.from_mapping(approval_raw)
        evidence_payload = _canonical_packet_evidence(raw)
        _require_accepted_human_approval(
            approval,
            expected_rubric_hash=canonical_sha256(dict(rubric)),
            expected_evidence_hash=canonical_sha256(evidence_payload),
            context="review packet",
        )
        canonical_packet = {**evidence_payload, "review_approval": deepcopy(dict(approval_raw))}
        raw = canonical_packet
        review_completed = _parse_utc(raw["review_completed_at_utc"], context="review_completed_at_utc")
        artifact_created = _parse_utc(raw["artifact_created_at_utc"], context="artifact_created_at_utc")
        if not (
            canonical_universe_snapshot.universe_captured_at_utc
            <= archive_snapshot.news_content_cutoff_utc
            <= archive_snapshot.collection_frozen_at_utc
            == query_snapshot.collection_frozen_at_utc
            <= approval.reviewed_at_utc
            <= review_completed
            <= cutoff
            <= artifact_created
        ):
            _fail("authoritative universe/content/collection/review/cutoff/artifact chronology is invalid")
        if query_snapshot.archive_decision_snapshot_hash != archive_snapshot.snapshot_hash:
            _fail("query/archive snapshot hashes do not match")
        if query_snapshot.collection_run.canonical_universe_snapshot_hash != canonical_universe_snapshot.snapshot_hash:
            _fail("query/universe snapshot hashes do not match")
        if query_snapshot.collection_run.event_discovery_query_catalog_hash != event_catalog.event_discovery_query_catalog_hash:
            _fail("query/event catalog hash does not match")

        occurrence_map, permissions, provider_by_occurrence, provider_hashes_by_occurrence = _authoritative_context(
            archive_snapshot, query_snapshot
        )
        licensed = _licensed_excerpt_map(raw["licensed_excerpts"])
        if raw["content_scope"] == "NEWSAPI_FIELDS_ONLY" and licensed:
            _fail("NEWSAPI_FIELDS_ONLY packet cannot claim licensed excerpts")
        for key, (_, source_hash) in licensed.items():
            article_key, occurrence_id = key
            occurrence = occurrence_map.get(occurrence_id)
            if occurrence is None or occurrence[0] != article_key:
                _fail("licensed excerpt does not bind an authoritative archive occurrence")
            provider = provider_by_occurrence.get(occurrence_id)
            if provider is None or provider.get("content") is None:
                _fail("licensed excerpt lacks authoritative provider article content")
            excerpt_text = licensed[key][0]
            authoritative_content = normalize_evidence_text(provider["content"])
            if excerpt_text != authoritative_content:
                _fail("licensed excerpt artifact must equal the full canonical provider article content")
            if source_hash != canonical_sha256(excerpt_text):
                _fail("licensed excerpt source hash must authenticate the normalized excerpt content")

        raw_spans = raw["reviewed_evidence_spans"]
        if not isinstance(raw_spans, list):
            _fail("reviewed_evidence_spans must be a list")
        spans = tuple(ReviewedEvidenceSpanV1.from_mapping(item) for item in raw_spans)
        if not spans:
            _fail("reviewed_evidence_spans cannot be empty")
        span_identity: set[tuple[object, ...]] = set()
        span_hashes: set[str] = set()
        span_index: dict[str, ReviewedEvidenceSpanV1] = {}
        used_licensed_keys: set[tuple[str, str]] = set()
        pairs_with_non_title: set[tuple[str, str]] = set()
        for span in spans:
            identity = (
                span.article_key,
                span.occurrence_id,
                span.field,
                span.start_offset,
                span.end_offset,
            )
            if identity in span_identity or span.span_sha256 in span_hashes:
                _fail("reviewed evidence spans must have unique identities and hashes")
            span_identity.add(identity)
            span_hashes.add(span.span_sha256)
            span_index[span.span_sha256] = span
            context = occurrence_map.get(span.occurrence_id)
            provider = provider_by_occurrence.get(span.occurrence_id)
            if context is None or provider is None or context[0] != span.article_key:
                _fail("evidence span does not bind an exact eligible query occurrence/article")
            if span.field == "licensed_excerpt" and raw["content_scope"] != "LICENSED_EXCERPT":
                _fail("licensed_excerpt evidence requires LICENSED_EXCERPT content_scope")
            if span.field == "licensed_excerpt":
                used_licensed_keys.add((span.article_key, span.occurrence_id))
            full_text = _field_text(
                span,
                occurrence=context[1],
                provider=provider,
                licensed_excerpts=licensed,
            )
            if span.end_offset > len(full_text) or full_text[span.start_offset : span.end_offset] != span.normalized_text:
                _fail("evidence span normalized offsets/text do not match the authoritative article field")
            if span.field != "title":
                pairs_with_non_title.add((span.article_key, span.occurrence_id))
        if set(licensed) != used_licensed_keys:
            _fail("licensed excerpts must each be used by one exact reviewed occurrence span")
        if raw["content_scope"] == "LICENSED_EXCERPT" and not licensed:
            _fail("LICENSED_EXCERPT content_scope requires authoritative licensed evidence")
        spans = tuple(sorted(spans, key=lambda item: (
            item.article_key, item.occurrence_id, item.field, item.start_offset, item.end_offset
        )))

        raw_bindings = raw["entity_bindings"]
        if not isinstance(raw_bindings, list):
            _fail("entity_bindings must be a list")
        bindings = tuple(ArticleEntityBinding.from_mapping(item) for item in raw_bindings)
        if not bindings:
            _fail("entity_bindings cannot be empty")
        rows_by_symbol = {row.symbol: row for row in canonical_universe_snapshot.rows}
        binding_ids: set[tuple[str, str, str]] = set()
        direct_pairs_by_symbol: dict[str, set[tuple[str, str]]] = {}
        direct_pairs_by_issuer: dict[str, set[tuple[str, str]]] = {}
        for binding in bindings:
            identity = (binding.article_key, binding.occurrence_id, binding.symbol)
            if identity in binding_ids:
                _fail("entity binding identities must be unique")
            binding_ids.add(identity)
            row = rows_by_symbol.get(binding.symbol)
            if row is None:
                _fail("entity binding symbol is unknown to the authoritative universe")
            if (row.issuer_id, row.cik) != (binding.issuer_id, binding.cik):
                _fail("entity binding issuer/cik/share-class identity is invalid")
            context = occurrence_map.get(binding.occurrence_id)
            if context is None or context[0] != binding.article_key:
                _fail("entity binding does not address an eligible archive occurrence")
            if (binding.article_key, binding.occurrence_id) not in pairs_with_non_title:
                _fail("entity binding requires non-title reviewed evidence for its exact occurrence")
            receipt_permissions = permissions.get(binding.occurrence_id, [])
            if binding.relevance is EntityRelevance.DIRECT:
                if ("SYMBOL_DIRECT", binding.symbol) not in receipt_permissions:
                    _fail("EVENT_DISCOVERY or another symbol receipt cannot prove direct stock relevance")
                direct_pairs_by_symbol.setdefault(binding.symbol, set()).add(
                    (binding.article_key, binding.occurrence_id)
                )
                direct_pairs_by_issuer.setdefault(binding.issuer_id, set()).add(
                    (binding.article_key, binding.occurrence_id)
                )
        bindings = tuple(sorted(bindings, key=lambda item: (item.article_key, item.occurrence_id, item.symbol)))

        raw_clusters = raw["event_clusters"]
        if not isinstance(raw_clusters, list):
            _fail("event_clusters must be a list")
        clusters = tuple(EventClusterRecordV1.from_mapping(item) for item in raw_clusters)
        cluster_map: dict[str, EventClusterRecordV1] = {}
        rubric_hash = canonical_sha256(dict(rubric))
        for cluster in clusters:
            if cluster.event_cluster_id in cluster_map:
                _fail("event cluster ids must be unique")
            cluster_map[cluster.event_cluster_id] = cluster
            _require_accepted_human_approval(
                cluster.approval,
                expected_rubric_hash=rubric_hash,
                expected_evidence_hash=canonical_sha256(cluster.core_mapping()),
                context="event cluster ledger row",
            )
            if not (
                archive_snapshot.collection_frozen_at_utc
                <= cluster.approval.reviewed_at_utc
                <= approval.reviewed_at_utc
                <= review_completed
                <= cutoff
            ):
                _fail("event cluster approval must not postdate packet approval or cutoff")
            for occurrence_id in cluster.member_occurrence_ids:
                context = occurrence_map.get(occurrence_id)
                if context is None or (context[0], occurrence_id) not in pairs_with_non_title:
                    _fail("event cluster member lacks exact non-title reviewed evidence")
        clusters = tuple(sorted(clusters, key=lambda item: item.event_cluster_id))

        raw_annotations = raw["annotations"]
        if not isinstance(raw_annotations, list):
            _fail("annotations must be a list")
        annotations = tuple(
            _parse_annotation_with_projection(item, universe=canonical_universe_snapshot)
            for item in raw_annotations
        )
        if not annotations:
            _fail("annotations cannot be empty")
        event_ids: set[str] = set()
        for annotation in annotations:
            if annotation.event_instance_id in event_ids:
                _fail("event instance identities must be unique")
            event_ids.add(annotation.event_instance_id)
            cluster = cluster_map.get(annotation.event_cluster_id)
            if cluster is None:
                _fail("annotation event_cluster_id is absent from the approved merge/split ledger")
            rule = event_catalog.rules.get(annotation.rule_id)
            if rule is None:
                _fail("annotation rule_id is absent from the authoritative event catalog")
            allowed_actor_effects = {
                (effect.selector, effect.actor_role)
                for effect in event_catalog.actor_effects.values()
                if effect.rule_id == annotation.rule_id
            }
            for actor in annotation.actors:
                if actor.actor_selector not in rule.actor_selectors:
                    _fail("annotation actor selector is absent from its selected catalog rule")
                if (actor.actor_selector, actor.actor_role) not in allowed_actor_effects:
                    _fail("annotation actor selector/role lacks its selected catalog actor effect")
            if any(obj.selector not in rule.object_selectors for obj in annotation.objects):
                _fail("annotation object selector is absent from its selected catalog rule")
            if any(attribute.dimension not in rule.event_modifiers for attribute in annotation.event_attributes):
                _fail("annotation attribute modifier is absent from its selected catalog rule")
            if annotation.known_at_utc > archive_snapshot.news_content_cutoff_utc:
                _fail("annotation known_at_utc follows the authoritative news content cutoff")
            if annotation.known_at_utc > cutoff or annotation.known_at_utc > review_completed:
                _fail("annotation known_at_utc follows review or information cutoff")
            if (
                annotation.event_occurred_at_utc is not None
                and annotation.event_occurred_at_utc > annotation.known_at_utc
            ):
                _fail("event occurred time follows event known time")
            if not set(annotation.evidence_occurrence_ids).issubset(cluster.member_occurrence_ids):
                _fail("annotation evidence occurrences are absent from its cluster ledger")
            evidence_pairs: set[tuple[str, str]] = set()
            for occurrence_id in annotation.evidence_occurrence_ids:
                context = occurrence_map.get(occurrence_id)
                if context is None:
                    _fail("annotation evidence occurrence is absent from archive/query context")
                published_at = _utc(
                    getattr(context[1], "published_at_utc", None),
                    context="authoritative evidence published_at_utc",
                )
                if published_at > annotation.known_at_utc:
                    _fail("annotation known_at_utc predates authoritative evidence publication")
                evidence_pairs.add((context[0], occurrence_id))
            if not any(article_key == annotation.article_key for article_key, _ in evidence_pairs):
                _fail("annotation article_key does not match its evidence occurrences")
            if not evidence_pairs.issubset(pairs_with_non_title):
                _fail("title-only annotation evidence is insufficient")
            for actor in annotation.actors:
                if actor.symbol is not None:
                    same_symbol = any(
                        pair in direct_pairs_by_symbol.get(actor.symbol, set()) for pair in evidence_pairs
                    )
                    issuer_projection = actor.actor_entity_id.startswith("CIK:") and any(
                        pair in direct_pairs_by_issuer.get(actor.actor_entity_id, set())
                        for pair in evidence_pairs
                    )
                    if not (same_symbol or issuer_projection):
                        _fail("EVENT_DISCOVERY cannot prove a direct symbol actor")
            referenced_span_hashes = {item.evidence_span_sha256 for item in annotation.event_attributes}
            if annotation.surprise_evidence is not None:
                surprise = annotation.surprise_evidence
                referenced_span_hashes.add(surprise.evidence_span_sha256)
                if surprise.consensus_observed_at_utc > annotation.known_at_utc:
                    _fail("surprise consensus was observed after the event known time")
                authoritative_source_hashes = set().union(*(
                    provider_hashes_by_occurrence.get(occurrence_id, set())
                    for occurrence_id in annotation.evidence_occurrence_ids
                ))
                if surprise.source_artifact_sha256 not in authoritative_source_hashes:
                    _fail("surprise source artifact does not bind an authoritative event provider result")
            if not referenced_span_hashes.issubset(span_hashes):
                _fail("typed attribute or surprise evidence references an unknown evidence span")
            for span_hash in referenced_span_hashes:
                span = span_index[span_hash]
                if span.occurrence_id not in annotation.evidence_occurrence_ids:
                    _fail("typed attribute or surprise evidence span is not local to the event occurrence")
            claim_span_hashes = [
                attribute.evidence_span_sha256 for attribute in annotation.event_attributes
            ]
            if annotation.surprise_evidence is not None:
                claim_span_hashes.append(annotation.surprise_evidence.evidence_span_sha256)
            if len(claim_span_hashes) != len(set(claim_span_hashes)):
                _fail("each typed attribute or surprise claim requires a distinct dedicated reviewed span")
            for attribute in annotation.event_attributes:
                source_span = span_index[attribute.evidence_span_sha256]
                _validate_attribute_claim_span(attribute, source_span)
                source_occurrence = occurrence_map[source_span.occurrence_id][1]
                source_published_at = _utc(
                    getattr(source_occurrence, "published_at_utc", None),
                    context="typed evidence published_at_utc",
                )
                if source_published_at > attribute.known_at_utc:
                    _fail("typed attribute known_at_utc predates its evidence publication")
            if annotation.surprise_evidence is not None:
                _validate_surprise_claim_span(
                    annotation.surprise_evidence,
                    span_index[annotation.surprise_evidence.evidence_span_sha256],
                )
            if any(attribute.known_at_utc > annotation.known_at_utc for attribute in annotation.event_attributes):
                _fail("typed attribute known time follows event known time")
        annotations = tuple(sorted(annotations, key=lambda item: item.event_instance_id))

        payload = {
            "schema_version": "news-event-annotation-snapshot-v2",
            "annotation_mode": "human_review",
            "review_schema_version": review_schema,
            "review_approval": approval.to_mapping(),
            "review_packet_sha256": canonical_sha256(canonical_packet),
            "reviewed_evidence_spans": [item.to_mapping() for item in spans],
            "event_clusters": [item.to_mapping() for item in clusters],
            "canonical_universe_snapshot_hash": canonical_universe_snapshot.snapshot_hash,
            "archive_decision_snapshot_hash": archive_snapshot.snapshot_hash,
            "query_snapshot_hash": query_snapshot.snapshot_hash,
            "review_completed_at_utc": format_utc_z(review_completed),
            "artifact_created_at_utc": format_utc_z(artifact_created),
            "entity_bindings": [item.to_mapping() for item in bindings],
            "annotations": [item.to_mapping() for item in annotations],
        }
        return NewsEventAnnotationSnapshotV2(
            schema_version="news-event-annotation-snapshot-v2",
            annotation_mode="human_review",
            review_schema_version=review_schema,
            review_approval=approval,
            review_packet_sha256=payload["review_packet_sha256"],
            reviewed_evidence_spans=spans,
            event_clusters=clusters,
            canonical_universe_snapshot_hash=canonical_universe_snapshot.snapshot_hash,
            archive_decision_snapshot_hash=archive_snapshot.snapshot_hash,
            query_snapshot_hash=query_snapshot.snapshot_hash,
            review_completed_at_utc=review_completed,
            artifact_created_at_utc=artifact_created,
            entity_bindings=bindings,
            annotations=annotations,
            snapshot_hash=canonical_sha256(payload),
        )
    except AnnotationInvalidError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise AnnotationInvalidError(f"ANNOTATION_INVALID: {exc}") from exc


def verify_news_event_annotation_snapshot_against_inputs(
    snapshot: NewsEventAnnotationSnapshotV2,
    *,
    packet_path: str | Path,
    archive_snapshot: ArchiveDecisionSnapshot,
    query_snapshot: NewsQuerySnapshotV2,
    event_catalog: EventRuleCatalog,
    canonical_universe_snapshot: CanonicalUniverseSnapshotV1,
    expected_information_cutoff_utc: datetime,
    expected_collection_frozen_at_utc: datetime,
    expected_review_completed_at_utc: datetime,
    expected_artifact_created_at_utc: datetime,
    expected_archive_snapshot_hash: str,
    expected_query_snapshot_hash: str,
    expected_universe_snapshot_hash: str,
    expected_event_catalog_hash: str,
) -> None:
    """Contextually rebuild the snapshot against all external authoritative inputs."""

    try:
        if not isinstance(snapshot, NewsEventAnnotationSnapshotV2):
            _fail("snapshot must be NewsEventAnnotationSnapshotV2")
        NewsEventAnnotationSnapshotV2.from_mapping(
            json.loads(canonical_json_bytes(snapshot.to_mapping()))
        )
        frozen = _utc(expected_collection_frozen_at_utc, context="expected_collection_frozen_at_utc")
        completed = _utc(expected_review_completed_at_utc, context="expected_review_completed_at_utc")
        created = _utc(expected_artifact_created_at_utc, context="expected_artifact_created_at_utc")
        if archive_snapshot.collection_frozen_at_utc != frozen or query_snapshot.collection_frozen_at_utc != frozen:
            _fail("external collection_frozen_at_utc context does not match inputs")
        if snapshot.review_completed_at_utc != completed or snapshot.artifact_created_at_utc != created:
            _fail("external review/artifact time context does not match snapshot")
        expected_hashes = (
            _sha(expected_archive_snapshot_hash, context="expected_archive_snapshot_hash"),
            _sha(expected_query_snapshot_hash, context="expected_query_snapshot_hash"),
            _sha(expected_universe_snapshot_hash, context="expected_universe_snapshot_hash"),
            _sha(expected_event_catalog_hash, context="expected_event_catalog_hash"),
        )
        actual_hashes = (
            archive_snapshot.snapshot_hash,
            query_snapshot.snapshot_hash,
            canonical_universe_snapshot.snapshot_hash,
            event_catalog.event_rule_catalog_hash,
        )
        if expected_hashes != actual_hashes:
            _fail("external authoritative hash context does not match inputs")
        rebuilt = prepare_news_event_annotation_snapshot(
            packet_path,
            archive_snapshot=archive_snapshot,
            query_snapshot=query_snapshot,
            event_catalog=event_catalog,
            canonical_universe_snapshot=canonical_universe_snapshot,
            information_cutoff_utc=expected_information_cutoff_utc,
        )
        if canonical_json_bytes(rebuilt.to_mapping()) != canonical_json_bytes(snapshot.to_mapping()):
            _fail("snapshot does not match its exact packet and external input context")
    except AnnotationInvalidError:
        raise
    except (TypeError, ValueError) as exc:
        raise AnnotationInvalidError(f"ANNOTATION_INVALID: contextual verification failed: {exc}") from exc


def write_news_event_annotation_snapshot(
    snapshot: NewsEventAnnotationSnapshotV2,
    path: str | Path,
) -> Path:
    """Write one snapshot atomically without replacing an existing path."""

    if not isinstance(snapshot, NewsEventAnnotationSnapshotV2):
        raise TypeError("snapshot must be NewsEventAnnotationSnapshotV2")
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()))
            handle.flush()
            os.fsync(handle.fileno())
        return rename_file_without_overwrite(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def read_news_event_annotation_snapshot(path: str | Path) -> NewsEventAnnotationSnapshotV2:
    """Read only the exact V2 schema and run its intrinsic verifier."""

    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise TypeError("annotation snapshot root must be a mapping")
    return NewsEventAnnotationSnapshotV2.from_mapping(raw)


__all__ = [
    "AnnotationInvalidError",
    "AnnotationPacketMapping",
    "AnnotationRow",
    "ArticleEntityBinding",
    "EventActor",
    "EventAttributeAssertionV1",
    "EventClusterRecordV1",
    "EventObject",
    "NewsEventAnnotation",
    "NewsEventAnnotationSnapshotV2",
    "ReviewApproval",
    "ReviewedEvidenceSpanV1",
    "SurpriseEvidenceV1",
    "normalize_evidence_text",
    "prepare_news_event_annotation_snapshot",
    "read_news_event_annotation_snapshot",
    "reviewed_evidence_span_sha256",
    "verify_news_event_annotation_snapshot_against_inputs",
    "write_news_event_annotation_snapshot",
]
