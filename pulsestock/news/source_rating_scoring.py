"""Pure source-rating computation and intervention queue construction."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from .source_rating_models import (
    ALL_DIMENSIONS,
    INFLUENCE_DIMENSIONS,
    RELIABILITY_DIMENSIONS,
    EvidenceRecord,
    InterventionAdjustment,
    RatingConfig,
    RatingRecord,
    SourceProfile,
    _weakest_basis,
    quantize_confidence,
    quantize_score,
)


_BASE_CONFIDENCE = {
    "public_exact": Decimal("1.00"),
    "public_proxy": Decimal("0.85"),
    "provisional_category_prior": Decimal("0.60"),
    "unrated": Decimal("0.30"),
}


def _weighted_mean(
    values: Mapping[str, Decimal | None],
    weights: Mapping[str, Decimal],
) -> Decimal | None:
    available = [(dimension, value) for dimension, value in values.items() if value is not None]
    if not available:
        return None
    denominator = sum((weights[dimension] for dimension, _ in available), Decimal("0"))
    if denominator <= Decimal("0"):
        return None
    result = sum((value * weights[dimension] for dimension, value in available), Decimal("0")) / denominator
    return quantize_score(result)


def _mean_dimension_values(
    evidence: Sequence[EvidenceRecord],
    dimensions: Sequence[str],
    fallback: Mapping[str, Decimal | None] | None = None,
) -> dict[str, Decimal | None]:
    result: dict[str, Decimal | None] = {}
    fallback = fallback or {}
    for dimension in dimensions:
        observations = [record.dimensions[dimension] for record in evidence if dimension in record.dimensions and record.dimensions[dimension] is not None]
        if observations:
            result[dimension] = quantize_score(sum(observations, Decimal("0")) / Decimal(len(observations)))
        else:
            result[dimension] = quantize_score(fallback.get(dimension)) if dimension in fallback else None
    return result


def _evidence_coverage(
    evidence: Sequence[EvidenceRecord],
    profile: SourceProfile,
    config: RatingConfig,
) -> Decimal:
    """Reliability-weighted independent-evidence coverage in 0..1."""
    target = max(1, int(config.evidence_target))
    counts = {dimension: 0 for dimension in RELIABILITY_DIMENSIONS}
    for item in evidence:
        for dimension in RELIABILITY_DIMENSIONS:
            if dimension in item.dimensions and item.dimensions[dimension] is not None:
                counts[dimension] += 1
    for dimension in RELIABILITY_DIMENSIONS:
        if counts[dimension] == 0 and profile.reliability_dimensions.get(dimension) is not None:
            counts[dimension] = 1
    target_decimal = Decimal(target)
    return quantize_confidence(
        sum(
            (min(Decimal("1"), Decimal(counts[dimension]) / target_decimal) * config.reliability_weights[dimension]
             for dimension in RELIABILITY_DIMENSIONS),
            Decimal("0"),
        )
    )


def _base_factor(evidence: Sequence[EvidenceRecord], profile: SourceProfile | None = None) -> Decimal:
    if not evidence:
        profile_bases = tuple(profile.observation_basis.values()) if profile is not None else ()
        if profile_bases:
            return min(_BASE_CONFIDENCE.get(item, _BASE_CONFIDENCE["unrated"]) for item in profile_bases)
        return _BASE_CONFIDENCE["unrated"]
    # The least authoritative observation governs confidence.  This makes a
    # single provisional or unrated dimension visible to the queue without
    # changing either numeric axis.
    return min(_BASE_CONFIDENCE[item.observation_base] for item in evidence)


def _basis_for_dimensions(
    evidence: Sequence[EvidenceRecord],
    profile: SourceProfile,
    dimensions: Sequence[str],
    parent_rating: RatingRecord | None = None,
) -> tuple[str, ...]:
    """Return bases for the observations actually used on an axis."""
    bases: list[str] = []
    for dimension in dimensions:
        observed = [
            item.observation_base
            for item in evidence
            if item.dimensions.get(dimension) is not None or item.modifiers.get(dimension) is not None
        ]
        if observed:
            bases.extend(observed)
        else:
            fallback_values = (
                profile.reliability_dimensions
                if dimension in RELIABILITY_DIMENSIONS
                else profile.influence_dimensions
            )
            if fallback_values.get(dimension) is not None:
                bases.append(profile.observation_basis.get(dimension, "unrated"))
                continue
            if parent_rating is not None:
                parent_values = (
                    parent_rating.reliability_dimensions
                    if dimension in RELIABILITY_DIMENSIONS
                    else parent_rating.influence_dimensions
                )
                if parent_values.get(dimension) is not None:
                    bases.append(
                        parent_rating.reliability_evidence_basis or parent_rating.evidence_basis
                        if dimension in RELIABILITY_DIMENSIONS
                        else parent_rating.influence_evidence_basis or parent_rating.evidence_basis
                    )
                    continue
            bases.append("unrated")
    return tuple(bases)


def _combined_basis_factor(evidence: Sequence[EvidenceRecord], profile: SourceProfile) -> Decimal:
    bases = _basis_for_dimensions(evidence, profile, RELIABILITY_DIMENSIONS) + _basis_for_dimensions(evidence, profile, INFLUENCE_DIMENSIONS)
    return min((_BASE_CONFIDENCE.get(item, _BASE_CONFIDENCE["unrated"]) for item in bases), default=_BASE_CONFIDENCE["unrated"])


def _period_from_evidence(profile: SourceProfile, evidence: Sequence[EvidenceRecord], parent: RatingRecord | None) -> str:
    if profile.period is not None:
        return profile.period
    if evidence:
        return sorted((record.period for record in evidence))[-1]
    if parent is not None:
        return parent.period
    return date.today().isoformat()


def _clamp_score(value: Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return quantize_score(max(Decimal("0"), min(Decimal("100"), value)))


def _matching_evidence(profile: SourceProfile, evidence: Sequence[EvidenceRecord]) -> list[EvidenceRecord]:
    # Callers may pass a mixed evidence batch.  Records explicitly belonging
    # to another source are ignored; records with the current source id (and
    # records with no id in permissive callers) are considered channel data.
    return [record for record in evidence if record.source_id in (profile.source_id, "", None)]


def compute_source_rating(
    profile: SourceProfile,
    evidence: Iterable[EvidenceRecord] | EvidenceRecord | None,
    config: RatingConfig,
    *,
    parent_rating: RatingRecord | None = None,
) -> RatingRecord:
    """Compute independent reliability and influence axes for one source.

    Scores are weighted over observed dimensions and are never multiplied by
    coverage or confidence.  Missing values stay ``None``; only explicitly
    unrated evidence can provide an all-missing observation.
    """
    if not isinstance(profile, SourceProfile):
        raise TypeError("profile must be a SourceProfile")
    if not isinstance(config, RatingConfig):
        raise TypeError("config must be a RatingConfig")
    if evidence is None:
        records: list[EvidenceRecord] = []
    elif isinstance(evidence, EvidenceRecord):
        records = [evidence]
    elif isinstance(evidence, Mapping):
        if all(isinstance(item, EvidenceRecord) for item in evidence.values()):
            records = list(evidence.values())
        elif all(isinstance(item, Mapping) for item in evidence.values()):
            records = [EvidenceRecord.from_mapping(item) for item in evidence.values()]
        else:
            records = [EvidenceRecord(source_id=profile.source_id, dimensions=evidence)]
    else:
        records = list(evidence)
    if any(not isinstance(item, EvidenceRecord) for item in records):
        raise TypeError("evidence must contain EvidenceRecord values")
    records = _matching_evidence(profile, records)

    parent_id = profile.parent_source_id or profile.source_id
    is_variant = profile.parent_source_id != profile.source_id
    if is_variant:
        if parent_rating is None:
            raise ValueError("child source requires parent_rating")
        if parent_rating.source_id != profile.parent_source_id:
            raise ValueError("parent_rating.source_id must match profile.parent_source_id")
    no_channel_evidence = bool(is_variant and not records)
    if no_channel_evidence and parent_rating is not None:
        # An inherited child is a distinct record, but copies the parent's
        # dimensions and axes exactly.  The parent id remains explicit so
        # downstream queueing can identify the inheritance path.
        inherited_reliability_basis = parent_rating.reliability_evidence_basis
        inherited_influence_basis = parent_rating.influence_evidence_basis
        inherited_axis_bases = tuple(
            basis
            for basis in (inherited_reliability_basis, inherited_influence_basis)
            if basis is not None
        )
        inherited_evidence_basis = _weakest_basis(inherited_axis_bases or (parent_rating.evidence_basis,))
        return RatingRecord(
            source_id=profile.source_id,
            period=_period_from_evidence(profile, records, parent_rating),
            reliability_score=parent_rating.reliability_score,
            influence_score=parent_rating.influence_score,
            confidence=parent_rating.confidence,
            coverage=parent_rating.coverage,
            tier=parent_rating.tier,
            reliability_dimensions=parent_rating.reliability_dimensions,
            influence_dimensions=parent_rating.influence_dimensions,
            evidence_count=0,
            periods_observed=parent_rating.periods_observed,
            parent_source_id=parent_id,
            inheritance_status="inherited_no_channel_evidence",
            provisional=parent_rating.provisional,
            unrated=parent_rating.unrated,
            evidence_conflict=parent_rating.evidence_conflict,
            contradiction=parent_rating.contradiction,
            severe_evidence_types=parent_rating.severe_evidence_types,
            channel=profile.channel,
            evidence_basis=inherited_evidence_basis,
            reliability_evidence_basis=inherited_reliability_basis,
            influence_evidence_basis=inherited_influence_basis,
            methodology_version=config.methodology_version,
            as_of=datetime.now(timezone.utc),
        )

    reliability_values = _mean_dimension_values(records, RELIABILITY_DIMENSIONS, profile.reliability_dimensions)
    influence_values = _mean_dimension_values(records, INFLUENCE_DIMENSIONS, profile.influence_dimensions)

    # Child records are modifiers against the parent, rather than a second
    # independent source.  Explicit ``modifiers`` win; otherwise supplied
    # child dimension values are interpreted as per-dimension deltas.
    if is_variant and parent_rating is not None and records:
        # Start from the parent's complete dimension vector so a channel
        # observation modifies only the dimensions it explicitly names.
        for dimension in RELIABILITY_DIMENSIONS:
            if reliability_values.get(dimension) is None:
                reliability_values[dimension] = parent_rating.reliability_dimensions.get(dimension)
        for dimension in INFLUENCE_DIMENSIONS:
            if influence_values.get(dimension) is None:
                influence_values[dimension] = parent_rating.influence_dimensions.get(dimension)
        for dimension in ALL_DIMENSIONS:
            modifiers: list[Decimal] = []
            for item in records:
                if dimension in item.modifiers:
                    modifiers.append(item.modifiers[dimension])
                elif dimension in item.dimensions and item.dimensions[dimension] is not None:
                    modifiers.append(item.dimensions[dimension])
            if not modifiers:
                continue
            parent_values = (
                parent_rating.reliability_dimensions
                if dimension in RELIABILITY_DIMENSIONS
                else parent_rating.influence_dimensions
            )
            parent_value = parent_values.get(dimension)
            adjusted = None if parent_value is None else parent_value + sum(modifiers, Decimal("0")) / Decimal(len(modifiers))
            if dimension in RELIABILITY_DIMENSIONS:
                reliability_values[dimension] = _clamp_score(adjusted)
            else:
                influence_values[dimension] = _clamp_score(adjusted)

    reliability_score = _weighted_mean(reliability_values, config.reliability_weights)
    influence_score = _weighted_mean(influence_values, config.influence_weights)
    numeric_count = sum(value is not None for value in reliability_values.values()) + sum(value is not None for value in influence_values.values())
    coverage = _evidence_coverage(records, profile, config)
    reliability_bases = _basis_for_dimensions(records, profile, RELIABILITY_DIMENSIONS, parent_rating)
    influence_bases = _basis_for_dimensions(records, profile, INFLUENCE_DIMENSIONS, parent_rating)
    used_bases = reliability_bases + influence_bases
    factor = min((_BASE_CONFIDENCE.get(item, _BASE_CONFIDENCE["unrated"]) for item in used_bases), default=_BASE_CONFIDENCE["unrated"])
    confidence = quantize_confidence(factor)
    provisional = "provisional_category_prior" in used_bases
    unrated = "unrated" in used_bases or (numeric_count == 0)
    conflict_score = max((item.conflict_score for item in records), default=Decimal("0"))
    contradiction = any(item.contradiction for item in records)
    severe_types = tuple(sorted({item.evidence_type for item in records if item.evidence_type and item.evidence_type in config.severe_evidence_types}))
    periods = {item.period for item in records}
    if not periods:
        periods.update(profile.observed_periods)
    if parent_rating is not None and is_variant:
        periods.update({parent_rating.period})
    period = _period_from_evidence(profile, records, parent_rating)

    return RatingRecord(
        source_id=profile.source_id,
        period=period,
        reliability_score=reliability_score,
        influence_score=influence_score,
        confidence=confidence,
        coverage=coverage,
        tier=tier_for_reliability(reliability_score),
        reliability_dimensions=reliability_values,
        influence_dimensions=influence_values,
        evidence_count=len(records),
        periods_observed=len(periods),
        parent_source_id=parent_id,
        inheritance_status=None,
        provisional=provisional,
        unrated=unrated,
        evidence_conflict=conflict_score,
        contradiction=contradiction,
        severe_evidence_types=severe_types,
        channel=profile.channel,
        evidence_basis=_weakest_basis(used_bases),
        reliability_evidence_basis=_weakest_basis(reliability_bases),
        influence_evidence_basis=_weakest_basis(influence_bases),
        methodology_version=config.methodology_version,
        as_of=datetime.now(timezone.utc),
    )


def tier_for_reliability(value: Decimal | float | int | None) -> str | None:
    """Return the A-E tier for the final reliability score."""
    if value is None:
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:
        raise ValueError("reliability must be numeric") from exc
    if not number.is_finite() or number < Decimal("0") or number > Decimal("100"):
        raise ValueError("reliability must be between 0 and 100")
    if number >= Decimal("90"):
        return "A"
    if number >= Decimal("80"):
        return "B"
    if number >= Decimal("70"):
        return "C"
    if number >= Decimal("60"):
        return "D"
    return "E"


def _reason(code: str, message: str, *, severity: str = "warning", details: Mapping[str, Any] | None = None) -> InterventionAdjustment:
    return InterventionAdjustment(code=code, reason=message, severity=severity, details=details)


def build_intervention_reasons(
    result: RatingRecord,
    previous: RatingRecord | None,
    config: RatingConfig,
) -> tuple[InterventionAdjustment, ...]:
    """Build deterministic queue reasons without mutating or adjusting scores."""
    if not isinstance(result, RatingRecord):
        raise TypeError("result must be a RatingRecord")
    if previous is not None and not isinstance(previous, RatingRecord):
        raise TypeError("previous must be a RatingRecord or None")
    if not isinstance(config, RatingConfig):
        raise TypeError("config must be a RatingConfig")

    reasons: list[InterventionAdjustment] = []
    if result.confidence < config.low_confidence_threshold:
        reasons.append(_reason("low_confidence", "confidence below configured threshold", details={"value": result.confidence}))
    if result.coverage < config.low_coverage_threshold:
        reasons.append(_reason("low_coverage", "coverage below configured threshold", details={"value": result.coverage}))
    if (result.provisional and config.provisional_always_queue) or (
        result.unrated and config.unrated_always_queue
    ):
        reasons.append(_reason("provisional_or_unrated", "provisional or unrated evidence is present"))
    if result.periods_observed < config.new_source_periods:
        reasons.append(_reason("new_source", "source has fewer than the configured observed periods"))
    if result.inheritance_status == "inherited_no_channel_evidence" and config.inherited_channel_always_queue:
        reasons.append(_reason("inherited_child", "child source inherited a parent rating without channel evidence"))

    if previous is not None:
        if result.reliability_score is not None and previous.reliability_score is not None:
            delta = result.reliability_score - previous.reliability_score
            if abs(delta) >= config.reliability_delta_threshold:
                reasons.append(_reason("reliability_delta", "reliability changed by the configured threshold", details={"delta": delta}))
        if result.tier is not None and previous.tier is not None and result.tier != previous.tier:
            reasons.append(_reason("tier_crossing", "reliability tier crossed a boundary"))
        if result.influence_score is not None and previous.influence_score is not None:
            delta = result.influence_score - previous.influence_score
            if abs(delta) >= config.influence_delta_threshold:
                reasons.append(_reason("influence_delta", "influence changed by the configured threshold", details={"delta": delta}))

    if result.reliability_score is not None and result.influence_score is not None:
        gap = abs(result.reliability_score - result.influence_score)
        if gap >= config.axis_gap_threshold:
            reasons.append(_reason("axis_gap", "reliability and influence axes diverge", details={"gap": gap}))
    if result.evidence_conflict >= config.evidence_conflict_threshold or result.contradiction:
        reasons.append(_reason("evidence_conflict", "evidence conflict or contradiction exceeds threshold"))
    if result.severe_evidence_types:
        reasons.append(_reason("severe_evidence", "severe evidence type requires intervention", severity="critical", details={"types": result.severe_evidence_types}))
    return tuple(reasons)


__all__ = ["build_intervention_reasons", "compute_source_rating", "tier_for_reliability"]
