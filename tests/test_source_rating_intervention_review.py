"""Focused tests for deterministic source-rating intervention review artifacts."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from pulsestock.news.source_rating_intervention_review import (
    build_intervention_review_packet,
    build_zero_adjustment_template,
    compare_intervention,
)
from pulsestock.news.source_rating_models import (
    EvidenceRecord,
    INFLUENCE_DIMENSIONS,
    RELIABILITY_DIMENSIONS,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
)
from pulsestock.news.source_rating_updater import (
    InterventionResult,
    SourceInterventionDecision,
)


NOW = datetime(2026, 8, 31, 12, tzinfo=timezone.utc)


def _record(source_id: str, *, reliability: str = "80", influence: str = "40", tier: str = "B") -> RatingRecord:
    return RatingRecord(
        source_id=source_id,
        period="2026-08",
        reliability_score=reliability,
        reliability_score_raw_value=reliability,
        influence_score=influence,
        influence_score_raw_value=influence,
        confidence="0.6000",
        coverage="0.7500",
        tier=tier,
        reliability_dimensions={key: reliability for key in RELIABILITY_DIMENSIONS},
        influence_dimensions={key: influence for key in INFLUENCE_DIMENSIONS},
        evidence_count=1,
        periods_observed=1,
        evidence_basis="public_exact",
        reliability_evidence_basis="public_exact",
        influence_evidence_basis="public_exact",
        methodology_version="v1",
        input_hash="a" * 64,
        as_of=NOW,
    )


class _Repository:
    def __init__(self, records, profiles, evidence, queue):
        self.snapshot = RatingSnapshot(
            period="2026-08",
            status="preliminary",
            generation="generation-a",
            methodology_version="v1",
            run_id="run-a",
            evaluated_at=NOW,
            input_hash="a" * 64,
            records=records,
        )
        self.profiles = tuple(profiles)
        self.evidence = tuple(evidence)
        self.state = {
            "period": "2026-08",
            "phase": "intervention_pending",
            "preliminary_run_id": "run-a",
            "preliminary_input_hash": "a" * 64,
            "preliminary_methodology_version": "v1",
            "queue": queue,
        }

    def read_intervention_state(self, period):
        return self.state

    def read_preliminary(self, period, run_id=None):
        return self.snapshot

    def load_profiles(self):
        return self.profiles

    def load_evidence(self, period):
        return self.evidence


def _repository(source_count=3):
    records = {}
    profiles = []
    evidence = []
    queue = {}
    for index in range(source_count):
        source_id = f"source-{index:03d}"
        influence = str(100 - index)
        records[source_id] = _record(source_id, reliability="80", influence=influence, tier="B")
        profiles.append(
            SourceProfile(
                source_id=source_id,
                display_name=f"Source {index}",
                source_category="financial_analysis_unverified" if index == 0 else "news_wire",
                metadata={"archive": {"classifier_rule": "fallback", "unique_articles": 1}},
            )
        )
        evidence.append(
            EvidenceRecord(
                evidence_id=f"evidence-{index}",
                source_id=source_id,
                period="2026-08",
                observation_basis="public_exact",
                reference=f"archive://2026-08/{source_id}",
            )
        )
        queue[source_id] = ["provisional_or_unrated"]
    return _Repository(records, profiles, evidence, queue)


def test_review_functions_are_importable():
    assert callable(build_intervention_review_packet)
    assert callable(build_zero_adjustment_template)
    assert callable(compare_intervention)


def test_review_packet_binds_preliminary_queue_profiles_and_evidence(tmp_path: Path):
    packet = build_intervention_review_packet(_repository(), "2026-08")
    assert packet["period"] == "2026-08"
    assert packet["preliminary_run_id"] == "run-a"
    assert packet["preliminary_input_hash"] == "a" * 64
    assert packet["methodology_version"] == "v1"
    assert set(packet["items"]) == set(packet["queue"])
    assert all(packet["items"][key]["evidence_references"] for key in packet["items"])
    assert set(packet["items"]["source-000"]) == {
        "source_id",
        "display_name",
        "category",
        "queue_reasons",
        "priority_reasons",
        "reliability_score_raw",
        "influence_score_raw",
        "tier",
        "confidence",
        "coverage",
        "reliability_dimensions",
        "influence_dimensions",
        "evidence_basis",
        "evidence_references",
        "archive_statistics",
    }


def test_review_packet_rejects_queued_source_without_evidence_references():
    repository = _repository()
    repository.evidence = tuple(
        EvidenceRecord(
            evidence_id="" if item.source_id == "source-001" else item.evidence_id,
            source_id=item.source_id,
            period=item.period,
            observation_basis=item.observation_basis,
            reference=None if item.source_id == "source-001" else item.reference,
        )
        for item in repository.evidence
    )
    with pytest.raises(ValueError, match="evidence references"):
        build_intervention_review_packet(repository, "2026-08")


def test_priority_is_deterministic_and_template_covers_full_queue(tmp_path: Path):
    repository = _repository(source_count=35)
    packet = build_intervention_review_packet(repository, "2026-08")
    result = build_zero_adjustment_template(packet, completed_at=NOW)
    assert packet["priority_policy"]["top_influence_count"] == 30
    assert len(result.decisions) == len(packet["queue"])
    assert all(decision.reliability_adjustment == 0 for decision in result.decisions.values())
    assert all(decision.influence_adjustment == 0 for decision in result.decisions.values())
    assert all(decision.source_state == "active" for decision in result.decisions.values())


def test_priority_source_ids_exclude_non_priority_sources_after_top_thirty():
    repository = _repository(source_count=31)
    records = dict(repository.snapshot.records)
    records["source-030"] = _record("source-030", influence="70", tier="C")
    repository.snapshot = RatingSnapshot(
        period=repository.snapshot.period,
        status=repository.snapshot.status,
        generation=repository.snapshot.generation,
        methodology_version=repository.snapshot.methodology_version,
        run_id=repository.snapshot.run_id,
        evaluated_at=repository.snapshot.evaluated_at,
        input_hash=repository.snapshot.input_hash,
        records=records,
    )
    profiles = list(repository.profiles)
    profiles[-1] = SourceProfile(
        source_id="source-030",
        display_name="Source 30",
        source_category="news_wire",
        metadata={"archive": {"classifier_rule": "exact_override"}},
    )
    repository.profiles = tuple(profiles)
    packet = build_intervention_review_packet(repository, "2026-08")
    nonempty = {
        source_id
        for source_id, item in packet["items"].items()
        if item["priority_reasons"]
    }
    assert set(packet["priority_source_ids"]) == nonempty
    assert "source-030" not in packet["priority_source_ids"]


def test_comparison_reports_only_bounded_audited_changes(tmp_path: Path):
    preliminary = _repository().snapshot
    decision = SourceInterventionDecision(
        source_id="source-000",
        reliability_adjustment="-3",
        influence_adjustment="2",
        reason="bounded correction review",
        evidence_references=("archive://2026-08/source-000",),
        decided_at=NOW,
        executor="codex-terra",
        provider="codex-terra",
        method_version="source-rating-intervention-v1",
        override_limit=False,
        source_state="active",
    )
    # The comparison fixture intentionally uses the requested before values.
    record = _record("source-000", reliability="80.30", influence="44.36", tier="B")
    preliminary = RatingSnapshot(
        period=preliminary.period,
        status="preliminary",
        generation=preliminary.generation,
        methodology_version=preliminary.methodology_version,
        run_id=preliminary.run_id,
        evaluated_at=preliminary.evaluated_at,
        input_hash=preliminary.input_hash,
        records={"source-000": record},
    )
    result = InterventionResult(
        period="2026-08",
        decisions={"source-000": decision},
        completed_at=NOW,
        provider="codex-terra",
        complete=True,
        preliminary_run_id="run-a",
        preliminary_input_hash="a" * 64,
        methodology_version="v1",
    )
    comparison = compare_intervention(preliminary, result)
    row = comparison["changed"][0]
    assert row["reliability_before"] == "80.30"
    assert row["reliability_after"] == "77.30"
    assert row["influence_before"] == "44.36"
    assert row["influence_after"] == "46.36"
    assert comparison["max_absolute_adjustment"] == "3.00"


def test_comparison_rejects_unsafe_first_pass_constraints():
    preliminary = _repository().snapshot
    packet = build_intervention_review_packet(_repository(), "2026-08")
    result = build_zero_adjustment_template(packet, completed_at=NOW)
    decision = result.decisions["source-000"]
    base_record = _repository().snapshot.records["source-000"]
    preliminary = RatingSnapshot(
        period="2026-08",
        status="preliminary",
        generation="generation-a",
        methodology_version="v1",
        run_id="run-a",
        evaluated_at=NOW,
        input_hash="a" * 64,
        records={"source-000": base_record},
    )
    unsafe = InterventionResult(
        period=result.period,
        decisions={
            "source-000": SourceInterventionDecision(
                source_id="source-000",
                reliability_adjustment="6",
                influence_adjustment=decision.influence_adjustment,
                reason=decision.reason,
                evidence_references=decision.evidence_references,
                decided_at=decision.decided_at,
                executor=decision.executor,
                provider=decision.provider,
                method_version=decision.method_version,
                override_limit=False,
                source_state="active",
            )
        },
        completed_at=result.completed_at,
        provider=result.provider,
        complete=True,
        preliminary_run_id=preliminary.run_id,
        preliminary_input_hash=preliminary.input_hash,
        methodology_version=preliminary.methodology_version,
    )
    with pytest.raises(ValueError, match="limit"):
        compare_intervention(preliminary, unsafe)
