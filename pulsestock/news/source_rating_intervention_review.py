"""Pure, deterministic artifacts for the first source-rating intervention.

The review packet is deliberately a read-only projection of an immutable
preliminary snapshot, its intervention queue, source profiles, and the local
evidence references already persisted for the period.  This module does not
instantiate providers, call the updater, publish ratings, or inspect the
article archive.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal, ROUND_HALF_EVEN
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from .source_rating_models import (
    EvidenceRecord,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
)
from .source_rating_repository import SourceRatingRepository
from .source_rating_scoring import tier_for_reliability
from .source_rating_updater import (
    InterventionResult,
    SourceInterventionDecision,
)


_PERIOD_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
_MAX_FIRST_PASS_ADJUSTMENT = Decimal("5")
_ZERO_REASON = "No evidence-backed adjustment; retained provisional baseline"
_REVIEW_PROVIDER = "codex-terra"
_REVIEW_EXECUTOR = "codex-terra"
_REVIEW_METHOD = "source-rating-intervention-v1"


def _period(period: str) -> str:
    if not isinstance(period, str) or _PERIOD_RE.fullmatch(period) is None:
        raise ValueError("period must be YYYY-MM")
    return period


def _aware(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _decimal(value: Any, name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except Exception as exc:  # pragma: no cover - Decimal gives several error types
        raise ValueError(f"{name} must be numeric") from exc
    if not number.is_finite():
        raise ValueError(f"{name} must be finite")
    return number


def _score_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN):.2f}"


def _adjustment_text(value: Any) -> str:
    number = _decimal(value, "adjustment")
    return f"{number.quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN):.2f}"


def _canonical_value(value: Any) -> Any:
    """Convert public values to deterministic JSON-compatible structures."""

    if isinstance(value, Mapping):
        return {
            str(key): _canonical_value(value[key])
            for key in sorted(value, key=lambda item: str(item))
        }
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_canonical_value(item) for item in value]
    if isinstance(value, Decimal):
        return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN):.2f}"
    if isinstance(value, datetime):
        return _aware(value, "timestamp").isoformat()
    if isinstance(value, Path):
        return value.as_posix()
    if hasattr(value, "to_mapping"):
        return _canonical_value(value.to_mapping())
    if hasattr(value, "to_json_mapping"):
        return _canonical_value(value.to_json_mapping())
    return value


def write_canonical_json(path: str | Path, value: Any) -> Path:
    """Write UTF-8 canonical JSON using a same-directory fsync/replace."""

    destination = Path(path)
    parent = destination.parent
    parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        _canonical_value(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=f".{destination.name}.", suffix=".tmp", dir=parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary is not None and temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass
    return destination


def _as_repository(repository: SourceRatingRepository | str | Path) -> SourceRatingRepository:
    if isinstance(repository, SourceRatingRepository) or all(
        callable(getattr(repository, name, None))
        for name in ("read_intervention_state", "read_preliminary", "load_profiles", "load_evidence")
    ):
        # The narrow duck-typed form keeps packet construction easy to test
        # while remaining read-only for repository implementations.
        return repository  # type: ignore[return-value]
    return SourceRatingRepository(Path(repository))


def _state_and_snapshot(
    repository: SourceRatingRepository,
    period: str,
) -> tuple[Mapping[str, Any], RatingSnapshot]:
    state = repository.read_intervention_state(period)
    if not isinstance(state, Mapping):
        raise ValueError("intervention state is missing")
    if state.get("period") != period:
        raise ValueError("intervention state period mismatch")
    run_id = state.get("preliminary_run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("preliminary run binding is missing")
    try:
        snapshot = repository.read_preliminary(period, run_id)
    except TypeError:
        # Small read-only fakes commonly expose the repository's period-only
        # convenience form; the production repository accepts an optional run.
        snapshot = repository.read_preliminary(period)
    if snapshot.status != "preliminary":
        raise ValueError("preliminary snapshot is required")
    if snapshot.period != period or snapshot.run_id != run_id:
        raise ValueError("preliminary snapshot binding mismatch")
    state_hash = state.get("preliminary_input_hash")
    if state_hash != snapshot.input_hash:
        raise ValueError("preliminary input hash mismatch")
    state_method = state.get("preliminary_methodology_version")
    if state_method != snapshot.methodology_version:
        raise ValueError("preliminary methodology mismatch")
    return state, snapshot


def _queue(state: Mapping[str, Any], snapshot: RatingSnapshot) -> dict[str, tuple[str, ...]]:
    raw_queue = state.get("queue")
    if not isinstance(raw_queue, Mapping):
        raise ValueError("intervention queue is missing")
    result: dict[str, tuple[str, ...]] = {}
    for source_id, raw_reasons in raw_queue.items():
        source = str(source_id)
        if source not in snapshot.records:
            raise ValueError("intervention queue contains an unknown source")
        if not isinstance(raw_reasons, (list, tuple)):
            raise ValueError("queue reasons must be a sequence")
        result[source] = tuple(
            sorted(
                str(getattr(reason, "code", reason))
                for reason in raw_reasons
            )
        )
    if set(result) != set(snapshot.records):
        raise ValueError("intervention queue source set does not match preliminary")
    return dict(sorted(result.items()))


def _evidence_reference(record: EvidenceRecord) -> str | None:
    reference = record.reference
    if reference is not None and str(reference).strip():
        return str(reference)
    if record.evidence_id and str(record.evidence_id).strip():
        return str(record.evidence_id)
    metadata = record.metadata
    if isinstance(metadata, Mapping):
        metadata_reference = metadata.get("reference")
        if metadata_reference is not None and str(metadata_reference).strip():
            return str(metadata_reference)
    return None


def _evidence_references(
    evidence: Sequence[EvidenceRecord],
) -> dict[str, tuple[str, ...]]:
    grouped: dict[str, set[str]] = {}
    for item in evidence:
        reference = _evidence_reference(item)
        if reference is None:
            continue
        grouped.setdefault(item.source_id, set()).add(reference)
    return {
        source_id: tuple(sorted(values))
        for source_id, values in sorted(grouped.items())
    }


def _fallback_category(profile: SourceProfile) -> bool:
    category = profile.source_category.strip().lower()
    archive = profile.metadata.get("archive", {})
    classifier_rule = archive.get("classifier_rule") if isinstance(archive, Mapping) else None
    return (
        str(classifier_rule).strip().lower() == "fallback"
        or "fallback" in category
        or "unverified" in category
    )


def _priority(
    profiles: Mapping[str, SourceProfile],
    records: Mapping[str, RatingRecord],
    queue: Mapping[str, tuple[str, ...]],
) -> tuple[dict[str, tuple[str, ...]], list[str]]:
    influence_order = sorted(
        records,
        key=lambda source_id: (
            -(records[source_id].influence_score if records[source_id].influence_score is not None else Decimal("-1")),
            source_id,
        ),
    )
    top_ids = set(influence_order[:30])
    reasons: dict[str, list[str]] = {source_id: [] for source_id in records}
    for source_id in records:
        record = records[source_id]
        profile = profiles[source_id]
        if source_id in top_ids:
            reasons[source_id].append("top_influence")
        if str(record.tier or "").upper() == "B":
            reasons[source_id].append("tier_b")
        if (
            _fallback_category(profile)
            and record.influence_score is not None
            and record.influence_score >= Decimal("40")
        ):
            reasons[source_id].append("fallback_category")
        if (
            record.reliability_score is not None
            and record.influence_score is not None
            and abs(record.reliability_score - record.influence_score) >= Decimal("50")
        ):
            reasons[source_id].append("axis_separation")
        severe_or_conflict = any(
            token in reason.lower()
            for reason in queue.get(source_id, ())
            for token in ("severe", "conflict", "contradiction")
        )
        if severe_or_conflict:
            reasons[source_id].append("severe_or_conflict")
    stable_reasons = {
        source_id: tuple(sorted(values))
        for source_id, values in sorted(reasons.items())
    }
    ordered = sorted(
        (source_id for source_id in records if stable_reasons[source_id]),
        key=lambda source_id: (
            -len(stable_reasons[source_id]),
            -(records[source_id].influence_score if records[source_id].influence_score is not None else Decimal("-1")),
            source_id,
        ),
    )
    return stable_reasons, ordered


def build_intervention_review_packet(
    repository: SourceRatingRepository | str | Path,
    period: str,
) -> Mapping[str, Any]:
    """Build a deterministic, read-only review packet for ``period``."""

    period = _period(period)
    repo = _as_repository(repository)
    state, preliminary = _state_and_snapshot(repo, period)
    queue = _queue(state, preliminary)
    profiles = {profile.source_id: profile for profile in repo.load_profiles()}
    missing_profiles = sorted(set(preliminary.records) - set(profiles))
    if missing_profiles:
        raise ValueError(f"source profiles are missing: {missing_profiles}")
    evidence_refs = _evidence_references(repo.load_evidence(period))
    priority_reasons, priority_order = _priority(profiles, preliminary.records, queue)
    items: dict[str, dict[str, Any]] = {}
    for source_id in sorted(preliminary.records):
        record = preliminary.records[source_id]
        profile = profiles[source_id]
        references = evidence_refs.get(source_id, ())
        archive = profile.metadata.get("archive", {})
        items[source_id] = {
            "source_id": source_id,
            "display_name": profile.display_name,
            "category": profile.source_category,
            "queue_reasons": list(queue[source_id]),
            "priority_reasons": list(priority_reasons[source_id]),
            "reliability_score_raw": record.reliability_score_raw,
            "influence_score_raw": record.influence_score_raw,
            "tier": record.tier,
            "confidence": record.confidence,
            "coverage": record.coverage,
            "reliability_dimensions": record.reliability_dimensions,
            "influence_dimensions": record.influence_dimensions,
            "evidence_basis": record.evidence_basis,
            "evidence_references": list(references),
            "archive_statistics": archive if isinstance(archive, Mapping) else {},
        }
        if not references:
            raise ValueError(f"queued source {source_id} has no evidence references")
    packet: dict[str, Any] = {
        "packet_version": "source-rating-intervention-review-v1",
        "period": period,
        "preliminary_run_id": preliminary.run_id,
        "preliminary_input_hash": preliminary.input_hash,
        "methodology_version": preliminary.methodology_version,
        "queue": {source_id: list(queue[source_id]) for source_id in sorted(queue)},
        "priority_source_ids": priority_order,
        "priority_policy": {
            "top_influence_count": 30,
            "tier": "B",
            "fallback_influence_minimum": "40.00",
            "axis_separation_minimum": "50.00",
            "severe_or_conflict_queue_reasons": True,
            "sort": ["descending_priority_count", "descending_influence", "source_id"],
        },
        "items": items,
    }
    return packet


def build_zero_adjustment_template(
    packet: Mapping[str, Any],
    completed_at: datetime,
) -> InterventionResult:
    """Create a complete, active, zero-adjustment result for every queued source."""

    if not isinstance(packet, Mapping):
        raise TypeError("packet must be a mapping")
    completed_at = _aware(completed_at, "completed_at")
    period = _period(str(packet.get("period", "")))
    run_id = str(packet.get("preliminary_run_id", ""))
    input_hash = str(packet.get("preliminary_input_hash", ""))
    methodology = str(packet.get("methodology_version", ""))
    if not run_id or not input_hash or not methodology:
        raise ValueError("packet preliminary binding is required")
    queue = packet.get("queue")
    items = packet.get("items")
    if not isinstance(queue, Mapping) or not isinstance(items, Mapping):
        raise ValueError("packet queue and items are required")
    if set(queue) != set(items):
        raise ValueError("packet queue and item source sets must match")
    decisions: dict[str, SourceInterventionDecision] = {}
    for source_id in sorted(queue):
        item = items[source_id]
        if not isinstance(item, Mapping):
            raise ValueError("packet item must be a mapping")
        references = item.get("evidence_references", ())
        if isinstance(references, (str, bytes)) or not isinstance(references, Sequence):
            raise ValueError(f"evidence references are missing for {source_id}")
        refs = tuple(str(reference) for reference in references if str(reference).strip())
        if not refs:
            raise ValueError(f"evidence references are missing for {source_id}")
        decisions[source_id] = SourceInterventionDecision(
            source_id=source_id,
            reliability_adjustment=Decimal("0"),
            influence_adjustment=Decimal("0"),
            reason=_ZERO_REASON,
            evidence_references=tuple(sorted(set(refs))),
            decided_at=completed_at,
            executor=_REVIEW_EXECUTOR,
            provider=_REVIEW_PROVIDER,
            method_version=_REVIEW_METHOD,
            override_limit=False,
            source_state="active",
        )
    return InterventionResult(
        period=period,
        decisions=decisions,
        completed_at=completed_at,
        provider=_REVIEW_PROVIDER,
        complete=True,
        preliminary_run_id=run_id,
        preliminary_input_hash=input_hash,
        methodology_version=methodology,
    )


def _coerce_snapshot(value: RatingSnapshot | Mapping[str, Any]) -> RatingSnapshot:
    if isinstance(value, RatingSnapshot):
        return value
    if isinstance(value, Mapping):
        return RatingSnapshot.from_mapping(value)
    raise TypeError("preliminary must be a RatingSnapshot or mapping")


def _coerce_result(value: InterventionResult | Mapping[str, Any]) -> InterventionResult:
    if isinstance(value, InterventionResult):
        return value
    if isinstance(value, Mapping):
        return InterventionResult.from_mapping(value)
    raise TypeError("result must be an InterventionResult or mapping")


def _after_score(before: Decimal | None, adjustment: Decimal) -> Decimal | None:
    if before is None:
        return None
    return max(Decimal("0"), min(Decimal("100"), before + adjustment)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )


def _reason_mappings(record: RatingRecord) -> list[Any]:
    return [reason.to_mapping() if hasattr(reason, "to_mapping") else str(reason) for reason in record.intervention_reasons]


def compare_intervention(
    preliminary: RatingSnapshot | Mapping[str, Any],
    result: InterventionResult | Mapping[str, Any],
) -> Mapping[str, Any]:
    """Validate a bounded first-pass result and return a canonical comparison."""

    snapshot = _coerce_snapshot(preliminary)
    intervention = _coerce_result(result)
    if snapshot.status != "preliminary":
        raise ValueError("preliminary snapshot is required")
    if not snapshot.run_id or not snapshot.input_hash or not snapshot.methodology_version:
        raise ValueError("preliminary binding is required")
    if not intervention.complete:
        raise ValueError("intervention result is incomplete")
    if intervention.period != snapshot.period:
        raise ValueError("intervention period mismatch")
    if intervention.preliminary_run_id != snapshot.run_id:
        raise ValueError("intervention preliminary run mismatch")
    if intervention.preliminary_input_hash != snapshot.input_hash:
        raise ValueError("intervention preliminary input mismatch")
    if intervention.methodology_version != snapshot.methodology_version:
        raise ValueError("intervention methodology mismatch")
    if set(intervention.decisions) != set(snapshot.records):
        raise ValueError("intervention decisions must exactly match preliminary sources")

    changed: list[dict[str, Any]] = []
    unchanged: list[dict[str, Any]] = []
    max_absolute = Decimal("0")
    for source_id in sorted(snapshot.records):
        record = snapshot.records[source_id]
        decision = intervention.decisions[source_id]
        if not decision.evidence_references or any(not str(item).strip() for item in decision.evidence_references):
            raise ValueError(f"evidence references are required for {source_id}")
        if decision.override_limit:
            raise ValueError(f"override_limit is not permitted for {source_id}")
        if decision.source_state != "active":
            raise ValueError(f"source_state must be active for {source_id}")
        reliability_adjustment = _decimal(decision.reliability_adjustment, "reliability_adjustment")
        influence_adjustment = _decimal(decision.influence_adjustment, "influence_adjustment")
        if abs(reliability_adjustment) > _MAX_FIRST_PASS_ADJUSTMENT or abs(influence_adjustment) > _MAX_FIRST_PASS_ADJUSTMENT:
            raise ValueError(f"adjustment exceeds first-pass limit for {source_id}")
        if record.reliability_score_raw is None and reliability_adjustment != 0:
            raise ValueError(f"unrated reliability accepts only zero adjustment for {source_id}")
        if record.influence_score_raw is None and influence_adjustment != 0:
            raise ValueError(f"unrated influence accepts only zero adjustment for {source_id}")
        reliability_after = _after_score(record.reliability_score_raw, reliability_adjustment)
        influence_after = _after_score(record.influence_score_raw, influence_adjustment)
        tier_after = tier_for_reliability(reliability_after)
        row = {
            "source_id": source_id,
            "reliability_before": _score_text(record.reliability_score_raw),
            "reliability_after": _score_text(reliability_after),
            "influence_before": _score_text(record.influence_score_raw),
            "influence_after": _score_text(influence_after),
            "reliability_adjustment": _adjustment_text(reliability_adjustment),
            "influence_adjustment": _adjustment_text(influence_adjustment),
            "tier_before": record.tier,
            "tier_after": tier_after,
            "tier_changed": record.tier != tier_after,
            "reason": decision.reason,
            "reasons": _reason_mappings(record),
            "evidence_references": list(sorted(decision.evidence_references)),
            "source_state": decision.source_state,
            "override_limit": decision.override_limit,
        }
        max_absolute = max(max_absolute, abs(reliability_adjustment), abs(influence_adjustment))
        if reliability_adjustment != 0 or influence_adjustment != 0:
            changed.append(row)
        else:
            unchanged.append(row)

    changed.sort(
        key=lambda row: (
            -max(abs(Decimal(row["reliability_adjustment"])), abs(Decimal(row["influence_adjustment"]))),
            row["source_id"],
        )
    )
    unchanged.sort(key=lambda row: row["source_id"])
    return {
        "period": snapshot.period,
        "preliminary_run_id": snapshot.run_id,
        "preliminary_input_hash": snapshot.input_hash,
        "methodology_version": snapshot.methodology_version,
        "provider": intervention.provider,
        "changed": changed,
        "unchanged": unchanged,
        "changed_count": len(changed),
        "unchanged_count": len(unchanged),
        "max_absolute_adjustment": _adjustment_text(max_absolute),
        "complete": intervention.complete,
        "publication": "not_published",
    }


__all__ = [
    "build_intervention_review_packet",
    "build_zero_adjustment_template",
    "compare_intervention",
    "write_canonical_json",
]
