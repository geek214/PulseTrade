from __future__ import annotations

from datetime import datetime, timezone
from dataclasses import FrozenInstanceError
from decimal import Decimal
from pathlib import Path

import pytest

from pulsestock.news.source_rating_models import (
    EvidenceRecord,
    InterventionAdjustment,
    RatingConfig,
    RatingRecord,
    RatingSnapshot,
    SourceProfile,
    quantize_score,
)
from pulsestock.news.source_rating_scoring import (
    build_intervention_reasons,
    compute_source_rating,
    tier_for_reliability,
)


def _evidence(**kwargs) -> EvidenceRecord:
    defaults = {
        "evidence_id": "e1",
        "source_id": "source-a",
        "period": "2026-08",
        "observation_base": "public_exact",
        "dimensions": {
            "historical_factual_accuracy": 80,
            "corrections_transparency": 80,
            "sourcing_quality": 80,
            "editorial_standards": 80,
            "ownership_funding_disclosure": 80,
            "editorial_independence": 80,
            "timeliness_update_quality": 80,
            "audience_reach": 40,
            "distribution_breadth": 40,
            "citation_syndication": 40,
            "agenda_setting_pickup": 40,
            "availability_continuity": 40,
            "public_engagement": 40,
        },
    }
    defaults.update(kwargs)
    return EvidenceRecord(**defaults)


def _config(**kwargs) -> RatingConfig:
    return RatingConfig(project_root=Path.cwd(), **kwargs)


def _profile(**kwargs) -> SourceProfile:
    defaults = {"source_id": "source-a", "name": "Source A"}
    defaults.update(kwargs)
    return SourceProfile(**defaults)


_REL_KEYS = (
    "historical_factual_accuracy",
    "corrections_transparency",
    "sourcing_quality",
    "editorial_standards",
    "ownership_funding_disclosure",
    "editorial_independence",
    "timeliness_update_quality",
)
_INF_KEYS = (
    "audience_reach",
    "distribution_breadth",
    "citation_syndication",
    "agenda_setting_pickup",
    "availability_continuity",
    "public_engagement",
)


def _record_dimensions(reliability: Decimal | None, influence: Decimal | None):
    return (
        {key: reliability for key in _REL_KEYS},
        {key: influence for key in _INF_KEYS},
    )


def _queue_record(**kwargs) -> RatingRecord:
    reliability_dimensions, influence_dimensions = _record_dimensions(
        Decimal("90"), Decimal("90")
    )
    defaults = {
        "source_id": "source-a",
        "period": "2026-08",
        "reliability_score": 90,
        "influence_score": 90,
        "confidence": 0.9,
        "coverage": 0.9,
        "tier": "A",
        "periods_observed": 3,
        "reliability_dimensions": reliability_dimensions,
        "influence_dimensions": influence_dimensions,
    }
    if kwargs.get("unrated"):
        defaults.update(
            {
                "reliability_score": None,
                "influence_score": None,
                "tier": None,
                "reliability_dimensions": _record_dimensions(None, None)[0],
                "influence_dimensions": _record_dimensions(None, None)[1],
            }
        )
    defaults.update(kwargs)
    return RatingRecord(**defaults)


def test_config_rejects_bad_weights_and_thresholds():
    with pytest.raises(ValueError):
        RatingConfig(reliability_weights={"unknown": 1.0})
    with pytest.raises(ValueError):
        RatingConfig(reliability_weights={"historical_factual_accuracy": 0.3})
    with pytest.raises(ValueError):
        RatingConfig(evidence_budget=0)
    with pytest.raises(ValueError):
        RatingConfig(evidence_ttl_days=0)
    with pytest.raises(ValueError):
        RatingConfig(axis_gap_threshold=-1)


def test_scores_are_independent_and_no_composite_fields():
    result = compute_source_rating(
        _profile(),
        [_evidence()],
        _config(),
    )
    assert result.reliability_score == 80.0
    assert result.influence_score == 40.0
    assert not hasattr(result, "overall_score")
    assert not hasattr(result, "composite_score")


def test_bounds_missing_and_half_even_rounding():
    with pytest.raises(ValueError):
        _evidence(dimensions={"historical_factual_accuracy": 101})
    with pytest.raises(ValueError):
        _evidence(dimensions={"historical_factual_accuracy": None})
    result = compute_source_rating(
        _profile(),
        [
            _evidence(
                dimensions={
                    "historical_factual_accuracy": 80.125,
                    "corrections_transparency": 80,
                    "sourcing_quality": 80,
                    "editorial_standards": 80,
                    "ownership_funding_disclosure": 80,
                    "editorial_independence": 80,
                    "timeliness_update_quality": 80,
                    "audience_reach": 40,
                    "distribution_breadth": 40,
                    "citation_syndication": 40,
                    "agenda_setting_pickup": 40,
                    "availability_continuity": 40,
                    "public_engagement": 40,
                }
            )
        ],
        _config(),
    )
    assert result.reliability_score == Decimal("80.04")


def test_tiers_have_exact_boundaries_and_unrated():
    assert tier_for_reliability(90) == "A"
    assert tier_for_reliability(80) == "B"
    assert tier_for_reliability(70) == "C"
    assert tier_for_reliability(60) == "D"
    assert tier_for_reliability(59.99) == "E"
    assert tier_for_reliability(None) is None


def test_confidence_factors_and_unrated_dimensions():
    exact = compute_source_rating(_profile(), [_evidence()], _config())
    proxy = compute_source_rating(
        _profile(), [_evidence(observation_base="public_proxy")], _config()
    )
    prior = compute_source_rating(
        _profile(), [_evidence(observation_base="provisional_category_prior")], _config()
    )
    unrated = compute_source_rating(
        _profile(),
        [_evidence(observation_base="unrated", dimensions={})],
        _config(),
    )
    assert exact.confidence == Decimal("1.0000")
    assert proxy.confidence == Decimal("0.8500")
    assert prior.confidence == Decimal("0.6000")
    assert unrated.confidence == Decimal("0.3000")
    assert unrated.reliability_score is None
    assert unrated.influence_score is None


def test_parent_inheritance_and_evidenced_child_modifier():
    parent = compute_source_rating(
        _profile(source_id="parent"),
        [_evidence(source_id="parent")],
        _config(),
    )
    child = compute_source_rating(
        _profile(source_id="child", parent_source_id="parent"),
        [],
        _config(),
        parent_rating=parent,
    )
    assert child.parent_source_id == "parent"
    assert child.inheritance_status == "inherited_no_channel_evidence"
    evidenced = compute_source_rating(
        _profile(source_id="child", parent_source_id="parent", channel="video"),
        [_evidence(source_id="child", dimensions={"historical_factual_accuracy": 5})],
        _config(),
        parent_rating=parent,
    )
    assert evidenced.reliability_dimensions["historical_factual_accuracy"] == 85.0


def test_intervention_reasons_cover_trigger_families():
    config = _config()
    previous_reliability, previous_influence = _record_dimensions(Decimal("50"), Decimal("10"))
    current_reliability, current_influence = _record_dimensions(Decimal("90"), Decimal("30"))
    previous = RatingRecord(
        source_id="source-a",
        period="2026-07",
        reliability_score=50,
        influence_score=10,
        confidence=0.2,
        coverage=0.2,
        tier="E",
        evidence_count=1,
        periods_observed=1,
        reliability_dimensions=previous_reliability,
        influence_dimensions=previous_influence,
    )
    current = RatingRecord(
        source_id="source-a",
        period="2026-08",
        reliability_score=90,
        influence_score=30,
        confidence=0.4,
        coverage=0.4,
        tier="A",
        evidence_count=1,
        periods_observed=1,
        inheritance_status="inherited_no_channel_evidence",
        provisional=True,
        evidence_conflict=40,
        severe_evidence_types=("retraction",),
        reliability_dimensions=current_reliability,
        influence_dimensions=current_influence,
        unrated=False,
    )
    reasons = build_intervention_reasons(current, previous, config)
    assert {reason.code for reason in reasons} >= {
        "low_confidence",
        "low_coverage",
        "provisional_or_unrated",
        "new_source",
        "inherited_child",
        "reliability_delta",
        "tier_crossing",
        "influence_delta",
        "axis_gap",
        "evidence_conflict",
        "severe_evidence",
    }


def test_provisional_queue_switch_is_independent():
    current = _queue_record(provisional=True)
    on_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(provisional_always_queue=True)
        )
    }
    off_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(provisional_always_queue=False)
        )
    }
    assert "provisional_or_unrated" in on_codes
    assert "provisional_or_unrated" not in off_codes


def test_unrated_queue_switch_is_independent():
    current = _queue_record(unrated=True)
    on_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(unrated_always_queue=True)
        )
    }
    off_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(unrated_always_queue=False)
        )
    }
    assert "provisional_or_unrated" in on_codes
    assert "provisional_or_unrated" not in off_codes


def test_inherited_channel_queue_switch_is_independent():
    current = _queue_record(inheritance_status="inherited_no_channel_evidence")
    on_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(inherited_channel_always_queue=True)
        )
    }
    off_codes = {
        reason.code
        for reason in build_intervention_reasons(
            current, None, _config(inherited_channel_always_queue=False)
        )
    }
    assert "inherited_child" in on_codes
    assert "inherited_child" not in off_codes


def test_provisional_and_unrated_together_emit_one_combined_reason():
    current = _queue_record(provisional=True, unrated=True)
    reasons = build_intervention_reasons(
        current,
        None,
        _config(provisional_always_queue=True, unrated_always_queue=True),
    )
    assert [reason.code for reason in reasons].count("provisional_or_unrated") == 1


def test_public_values_are_frozen_and_snapshot_json_is_deterministic():
    none_reliability, none_influence = _record_dimensions(None, None)
    record = RatingRecord(
        source_id="source-a",
        period="2026-08",
        confidence=1,
        reliability_dimensions=none_reliability,
        influence_dimensions=none_influence,
        unrated=True,
    )
    snapshot = RatingSnapshot(
        as_of=datetime(2026, 8, 17, tzinfo=timezone.utc),
        records={"source-a": record},
    )
    with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
        record.source_id = "other"
    payload = snapshot.to_json_mapping()
    assert list(payload) == sorted(payload)
    assert payload["as_of"].endswith("+00:00")
    assert payload["records"]["source-a"]["confidence"] == "1.0000"


def test_half_even_ties_are_decimal_and_json_dimensions_are_fixed_precision():
    assert quantize_score(Decimal("1.005")) == Decimal("1.00")
    assert quantize_score(Decimal("1.015")) == Decimal("1.02")
    evidence = _evidence(
        dimensions={"historical_factual_accuracy": Decimal("80.125")}
    )
    mapping = evidence.to_mapping()
    assert mapping["dimensions"]["historical_factual_accuracy"] == "80.12"
    assert mapping["value"] is None
    restored = EvidenceRecord.from_mapping(mapping)
    assert restored.dimensions["historical_factual_accuracy"] == Decimal("80.12")


def test_profile_missing_dimension_requires_explicit_unrated_basis():
    with pytest.raises(ValueError, match="observation_basis"):
        SourceProfile(
            source_id="source-a",
            reliability_dimensions={"historical_factual_accuracy": None},
        )
    profile = SourceProfile(
        source_id="source-a",
        reliability_dimensions={"historical_factual_accuracy": None},
        observation_basis={"historical_factual_accuracy": "unrated"},
    )
    assert profile.reliability_dimensions["historical_factual_accuracy"] is None


def test_child_parent_identity_is_validated():
    parent = compute_source_rating(_profile(source_id="parent"), [_evidence(source_id="parent")], _config())
    none_reliability, none_influence = _record_dimensions(None, None)
    with pytest.raises(ValueError, match="parent_rating.source_id"):
        compute_source_rating(
            _profile(source_id="child", parent_source_id="parent"),
            [],
            _config(),
            parent_rating=RatingRecord(
                source_id="different",
                reliability_dimensions=none_reliability,
                influence_dimensions=none_influence,
                unrated=True,
            ),
        )


def test_confidence_uses_basis_of_profile_fallback_dimensions():
    reliability = {dimension: Decimal("80") for dimension in (
        "historical_factual_accuracy",
        "corrections_transparency",
        "sourcing_quality",
        "editorial_standards",
        "ownership_funding_disclosure",
        "editorial_independence",
        "timeliness_update_quality",
    )}
    influence = {
        "audience_reach": Decimal("40"),
        "distribution_breadth": Decimal("40"),
        "citation_syndication": Decimal("40"),
        "agenda_setting_pickup": Decimal("40"),
        "availability_continuity": Decimal("40"),
        "public_engagement": Decimal("40"),
    }
    basis = {**{key: "public_exact" for key in reliability}, **{key: "public_proxy" for key in influence}}
    profile = SourceProfile(
        source_id="source-a",
        reliability_dimensions=reliability,
        influence_dimensions=influence,
        observation_basis=basis,
    )
    result = compute_source_rating(
        profile,
        [_evidence(dimensions=reliability)],
        _config(),
    )
    assert result.confidence == Decimal("0.8500")


def test_all_public_json_mappings_round_trip_and_format_numbers():
    config = _config()
    profile = _profile()
    evidence = _evidence()
    adjustment = InterventionAdjustment(
        code="reliability_delta", delta=Decimal("1.005"), details={"score": Decimal("2.005")}
    )
    record = RatingRecord(
        source_id="source-a",
        period="2026-08",
        reliability_score=Decimal("80.125"),
        influence_score=Decimal("40.125"),
        confidence=Decimal("0.85005"),
        coverage=Decimal("0.50005"),
        intervention_reasons=(adjustment,),
        as_of=datetime(2026, 8, 17, tzinfo=timezone.utc),
        reliability_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[0],
        influence_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[1],
        unrated=False,
    )
    snapshot = RatingSnapshot(
        period="2026-08",
        status="final",
        generation="g1",
        methodology_version="v1",
        run_id="run1",
        evaluated_at=datetime(2026, 8, 17, tzinfo=timezone.utc),
        sources={"source-a": record},
    )
    assert config.to_mapping()["reliability_weights"]["historical_factual_accuracy"] == "0.30"
    assert profile.to_mapping()["source_id"] == "source-a"
    assert evidence.to_mapping()["dimensions"]["historical_factual_accuracy"] == "80.00"
    assert adjustment.to_mapping()["delta"] == "1.00"
    record_mapping = record.to_mapping()
    assert record_mapping["reliability_score"] == "80.12"
    assert record_mapping["confidence"] == "0.8500"
    assert record_mapping["reliability_dimensions"]["historical_factual_accuracy"] == "80.00"
    restored_record = RatingRecord.from_mapping(record_mapping)
    assert restored_record.reliability_score == Decimal("80.12")
    snapshot_mapping = snapshot.to_mapping()
    restored_snapshot = RatingSnapshot.from_mapping(snapshot_mapping)
    assert restored_snapshot.sources["source-a"].influence_score == Decimal("40.12")


def test_each_public_model_json_mapping_round_trips_without_loss():
    config = _config(
        root="data/news/source-ratings",
        evidence_root="data/news/evidence",
        severe_evidence_types=("fabrication", "retraction"),
        methodology_version="v2",
    )
    config_roundtrip = RatingConfig.from_mapping(config.to_mapping(), project_root=config.project_root)
    assert config_roundtrip.to_mapping() == config.to_mapping()

    profile = SourceProfile(
        source_id="source-a",
        aliases=("alias-a", "alias-b"),
        domains=("example.com",),
        metadata={"tags": ["wire", "public"]},
    )
    profile_roundtrip = SourceProfile.from_mapping(profile.to_mapping())
    assert profile_roundtrip.to_mapping() == profile.to_mapping()

    evidence = _evidence(
        modifiers={"historical_factual_accuracy": Decimal("-1.005")},
        observed_at=datetime(2026, 8, 17, tzinfo=timezone.utc),
        reference="https://example.test/evidence",
        method_version="v2",
        metadata={"labels": ["public"]},
    )
    evidence_roundtrip = EvidenceRecord.from_mapping(evidence.to_mapping())
    assert evidence.to_mapping()["modifiers"]["historical_factual_accuracy"] == "-1.00"
    assert evidence_roundtrip.to_mapping() == evidence.to_mapping()

    adjustment = InterventionAdjustment(
        code="axis_gap",
        reason="gap",
        delta=Decimal("1.005"),
        details={"labels": ["queue"]},
    )
    adjustment_roundtrip = InterventionAdjustment.from_mapping(adjustment.to_mapping())
    assert adjustment_roundtrip.to_mapping() == adjustment.to_mapping()

    record = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("80.125"),
        influence_score=None,
        confidence=Decimal("0.85005"),
        coverage=Decimal("0.50005"),
        reliability_dimensions=_record_dimensions(Decimal("80"), None)[0],
        influence_dimensions=_record_dimensions(Decimal("80"), None)[1],
        reliability_evidence_basis="public_proxy",
        influence_evidence_basis="unrated",
        methodology_version="v2",
        input_hash="hash",
        intervention_reasons=(adjustment,),
        as_of=datetime(2026, 8, 17, tzinfo=timezone.utc),
        unrated=True,
    )
    record_roundtrip = RatingRecord.from_mapping(record.to_mapping())
    assert record_roundtrip.to_mapping() == record.to_mapping()

    snapshot = RatingSnapshot(
        period="2026-08",
        status="final",
        generation="gen",
        methodology_version="v2",
        run_id="run",
        evaluated_at=datetime(2026, 8, 17, tzinfo=timezone.utc),
        published_at=datetime(2026, 8, 17, 1, tzinfo=timezone.utc),
        input_hash="snapshot-hash",
        sources={"source-a": record},
        metadata={"tags": ["final"]},
    )
    snapshot_roundtrip = RatingSnapshot.from_mapping(snapshot.to_mapping())
    assert snapshot_roundtrip.to_mapping() == snapshot.to_mapping()


def test_rating_record_rejects_inconsistent_unrated_states():
    with pytest.raises(ValueError, match="unrated=True"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions={"historical_factual_accuracy": None},
            unrated=False,
        )
    complete_reliability = {name: Decimal("80") for name in (
        "historical_factual_accuracy",
        "corrections_transparency",
        "sourcing_quality",
        "editorial_standards",
        "ownership_funding_disclosure",
        "editorial_independence",
        "timeliness_update_quality",
    )}
    complete_influence = {name: Decimal("40") for name in (
        "audience_reach",
        "distribution_breadth",
        "citation_syndication",
        "agenda_setting_pickup",
        "availability_continuity",
        "public_engagement",
    )}
    with pytest.raises(ValueError, match="complete axes"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=complete_reliability,
            influence_dimensions=complete_influence,
            unrated=True,
        )

    with pytest.raises(ValueError, match="every required dimension"):
        RatingRecord(source_id="source-a", reliability_dimensions={}, influence_dimensions={}, unrated=True)

    partial_reliability = dict(complete_reliability)
    partial_reliability["historical_factual_accuracy"] = None
    with pytest.raises(ValueError, match="every required dimension"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=partial_reliability,
            influence_dimensions=complete_influence,
            unrated=True,
        )

    with pytest.raises(ValueError, match="unrated=True"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=partial_reliability,
            influence_dimensions=complete_influence,
            unrated=False,
        )

    valid_mixed = RatingRecord(
        source_id="source-a",
        reliability_dimensions=complete_reliability,
        influence_dimensions={name: None for name in complete_influence},
        unrated=True,
    )
    assert valid_mixed.unrated is True


def test_basis_fields_are_whitelisted_and_inherited_children_keep_axis_bases():
    reliability_dimensions, influence_dimensions = _record_dimensions(Decimal("80"), Decimal("40"))
    with pytest.raises(ValueError, match="evidence_basis"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=reliability_dimensions,
            influence_dimensions=influence_dimensions,
            evidence_basis="parent_inheritance",
        )
    with pytest.raises(ValueError, match="reliability_evidence_basis"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=reliability_dimensions,
            influence_dimensions=influence_dimensions,
            reliability_evidence_basis="not-a-basis",
        )
    with pytest.raises(ValueError, match="weakest axis"):
        RatingRecord(
            source_id="source-a",
            reliability_dimensions=reliability_dimensions,
            influence_dimensions=influence_dimensions,
            evidence_basis="public_exact",
            reliability_evidence_basis="public_proxy",
            influence_evidence_basis="provisional_category_prior",
        )

    parent = RatingRecord(
        source_id="parent",
        reliability_score=Decimal("80"),
        influence_score=Decimal("40"),
        reliability_dimensions=reliability_dimensions,
        influence_dimensions=influence_dimensions,
        evidence_basis="provisional_category_prior",
        reliability_evidence_basis="public_proxy",
        influence_evidence_basis="provisional_category_prior",
        unrated=False,
    )
    child = compute_source_rating(
        _profile(source_id="child", parent_source_id="parent"),
        [],
        _config(),
        parent_rating=parent,
    )
    assert child.inheritance_status == "inherited_no_channel_evidence"
    assert child.evidence_basis == "provisional_category_prior"
    assert child.evidence_basis != "parent_inheritance"
    assert child.reliability_evidence_basis == "public_proxy"
    assert child.influence_evidence_basis == "provisional_category_prior"
    assert RatingRecord.from_mapping(child.to_mapping()).to_mapping() == child.to_mapping()


def test_basis_fields_preserve_independent_axis_observations():
    result = compute_source_rating(
        SourceProfile(
            source_id="source-a",
            reliability_dimensions={name: Decimal("80") for name in (
                "historical_factual_accuracy",
                "corrections_transparency",
                "sourcing_quality",
                "editorial_standards",
                "ownership_funding_disclosure",
                "editorial_independence",
                "timeliness_update_quality",
            )},
            influence_dimensions={name: Decimal("40") for name in (
                "audience_reach",
                "distribution_breadth",
                "citation_syndication",
                "agenda_setting_pickup",
                "availability_continuity",
                "public_engagement",
            )},
            observation_basis={
                **{name: "public_exact" for name in (
                    "historical_factual_accuracy",
                    "corrections_transparency",
                    "sourcing_quality",
                    "editorial_standards",
                    "ownership_funding_disclosure",
                    "editorial_independence",
                    "timeliness_update_quality",
                )},
                **{name: "public_proxy" for name in (
                    "audience_reach",
                    "distribution_breadth",
                    "citation_syndication",
                    "agenda_setting_pickup",
                    "availability_continuity",
                    "public_engagement",
                )},
            },
        ),
        [],
        _config(),
    )
    assert result.reliability_evidence_basis == "public_exact"
    assert result.influence_evidence_basis == "public_proxy"
    assert result.evidence_basis == "public_proxy"
    assert RatingRecord.from_mapping(result.to_mapping()).to_mapping() == result.to_mapping()


def test_intervention_threshold_boundaries_are_exact_and_pure():
    config = _config()
    previous = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("80"),
        influence_score=Decimal("40"),
        confidence=Decimal("0.60"),
        coverage=Decimal("0.60"),
        tier="B",
        periods_observed=2,
        reliability_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[0],
        influence_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[1],
    )
    at_threshold = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("85"),
        influence_score=Decimal("55"),
        confidence=Decimal("0.60"),
        coverage=Decimal("0.60"),
        periods_observed=2,
        evidence_conflict=Decimal("30"),
        reliability_dimensions=_record_dimensions(Decimal("85"), Decimal("55"))[0],
        influence_dimensions=_record_dimensions(Decimal("85"), Decimal("55"))[1],
    )
    before = at_threshold.to_mapping()
    reasons = build_intervention_reasons(at_threshold, previous, config)
    codes = {reason.code for reason in reasons}
    assert {"reliability_delta", "influence_delta", "evidence_conflict"} <= codes
    assert at_threshold.to_mapping() == before

    below = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("84.99"),
        influence_score=Decimal("54.99"),
        confidence=Decimal("0.60"),
        coverage=Decimal("0.60"),
        periods_observed=2,
        evidence_conflict=Decimal("29.99"),
        reliability_dimensions=_record_dimensions(Decimal("84.99"), Decimal("54.99"))[0],
        influence_dimensions=_record_dimensions(Decimal("84.99"), Decimal("54.99"))[1],
    )
    below_codes = {reason.code for reason in build_intervention_reasons(below, previous, config)}
    assert "reliability_delta" not in below_codes
    assert "influence_delta" not in below_codes
    assert "evidence_conflict" not in below_codes
    low = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("80"),
        influence_score=Decimal("40"),
        confidence=Decimal("0.5999"),
        coverage=Decimal("0.4999"),
        periods_observed=2,
        reliability_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[0],
        influence_dimensions=_record_dimensions(Decimal("80"), Decimal("40"))[1],
    )
    low_codes = {reason.code for reason in build_intervention_reasons(low, None, config)}
    assert {"low_confidence", "low_coverage"} <= low_codes
    crossing = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("90"),
        influence_score=Decimal("40"),
        confidence=Decimal("0.60"),
        coverage=Decimal("0.60"),
        tier="A",
        periods_observed=2,
        reliability_dimensions=_record_dimensions(Decimal("90"), Decimal("40"))[0],
        influence_dimensions=_record_dimensions(Decimal("90"), Decimal("40"))[1],
    )
    assert "tier_crossing" in {reason.code for reason in build_intervention_reasons(crossing, previous, config)}
    axis_gap = RatingRecord(
        source_id="source-a",
        reliability_score=Decimal("90"),
        influence_score=Decimal("40"),
        confidence=Decimal("0.60"),
        coverage=Decimal("0.60"),
        periods_observed=2,
        reliability_dimensions=_record_dimensions(Decimal("90"), Decimal("40"))[0],
        influence_dimensions=_record_dimensions(Decimal("90"), Decimal("40"))[1],
    )
    assert "axis_gap" in {reason.code for reason in build_intervention_reasons(axis_gap, previous, config)}
