"""Dependency-free shared enum contracts for the news workflow."""

from __future__ import annotations

from enum import Enum


class ActorRole(str, Enum):
    ISSUER = "ISSUER"
    ACQUIRER = "ACQUIRER"
    TARGET = "TARGET"
    VICTIM = "VICTIM"
    COMPETITOR = "COMPETITOR"
    DEFENDANT = "DEFENDANT"
    PLAINTIFF = "PLAINTIFF"
    IMPORTER = "IMPORTER"
    SUPPLIER = "SUPPLIER"
    SUBSTITUTE = "SUBSTITUTE"
    COUNTERPARTY = "COUNTERPARTY"
    PAYER = "PAYER"
    PROVIDER = "PROVIDER"
    CUSTOMER = "CUSTOMER"
    OPERATOR = "OPERATOR"
    STATE_ACTOR = "STATE_ACTOR"
    GOVERNMENT = "GOVERNMENT"
    REGULATOR = "REGULATOR"


class EventDirection(str, Enum):
    POSITIVE = "POSITIVE"
    NEGATIVE = "NEGATIVE"
    NEUTRAL = "NEUTRAL"
    MIXED = "MIXED"
    UNRESOLVED = "UNRESOLVED"


class EntityRelevance(str, Enum):
    DIRECT = "DIRECT"
    RELATED = "RELATED"
    AMBIGUOUS = "AMBIGUOUS"
    UNRELATED = "UNRELATED"


class EventMateriality(str, Enum):
    MATERIAL = "MATERIAL"
    NON_MATERIAL = "NON_MATERIAL"
    UNKNOWN = "UNKNOWN"


class SurpriseStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    NOT_CONFIRMED = "NOT_CONFIRMED"
    UNKNOWN = "UNKNOWN"


class ImpactBasis(str, Enum):
    DIRECT_MENTION = "DIRECT_MENTION"
    TAG_EXPOSURE = "TAG_EXPOSURE"
    ACTOR_EFFECT = "ACTOR_EFFECT"
    VERIFIED_RELATIONSHIP = "VERIFIED_RELATIONSHIP"


class ReviewStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    PENDING = "PENDING"


class SourceRatingStatus(str, Enum):
    FINAL = "FINAL"
    UNPUBLISHED = "UNPUBLISHED"
    UNRATED = "UNRATED"


class NewsEligibility(str, Enum):
    PASS_CATALYST = "PASS_CATALYST"
    PASS_CLEAR = "PASS_CLEAR"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"
    EXCLUDE_EVENT_RISK = "EXCLUDE_EVENT_RISK"
    DATA_INVALID = "DATA_INVALID"


class NewsQueryStatus(str, Enum):
    COMPLETE_WITH_NEWS = "COMPLETE_WITH_NEWS"
    COMPLETE_NO_NEWS = "COMPLETE_NO_NEWS"
    FAILED = "FAILED"
    STALE = "STALE"


__all__ = [
    "ActorRole",
    "EntityRelevance",
    "EventDirection",
    "EventMateriality",
    "ImpactBasis",
    "NewsEligibility",
    "NewsQueryStatus",
    "ReviewStatus",
    "SourceRatingStatus",
    "SurpriseStatus",
]
