from pathlib import Path

import pandas as pd
import pandas.testing as pdt
import pytest
import yaml

from pulsestock.classification import ClassificationDecision, classify_issuers, classification_review_queue
from pulsestock.taxonomy import load_industry_taxonomy


AS_OF = pd.Timestamp("2026-08-16T00:00:00Z")
TAXONOMY = load_industry_taxonomy(Path("data/taxonomy/industry_taxonomy.yaml"))
SIC_LINEAGE = {
    "SICSourceUri": "https://www.sec.gov/Archives/sic.htm",
    "SICKnownAt": "2026-01-01T00:00:00Z",
    "SICEffectiveFrom": "2025-12-31T00:00:00Z",
}
IVV_LINEAGE = {
    "IVVSourceUri": "https://www.ishares.com/ivv-holdings.csv",
    "IVVKnownAt": "2026-01-01T00:00:00Z",
    "IVVEffectiveFrom": "2025-12-31T00:00:00Z",
}


def _issuers(*rows):
    return pd.DataFrame(rows)


def _securities(*rows):
    return pd.DataFrame(rows)


def _override(industry="PT.IND.SEMI_DESIGN", **extra):
    return {
        "industry_code": industry,
        "confidence": 0.95,
        "status": "active",
        "source_type": "reviewed_override",
        "source_uri": "https://www.sec.gov/Archives/example.htm",
        "known_at": "2026-01-01T00:00:00Z",
        "effective_from": "2025-12-31T00:00:00Z",
        "reason": "Official filing supports the issuer's principal revenue activity.",
        **extra,
    }


def test_reviewed_override_beats_sic_and_ivv_without_activating_reserve_taxonomy():
    """Catches precedence regressions that allow lower-quality candidate evidence to win."""
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:0001045810", "SIC": "4813", "IVVSector": "PT.SEC.UTILITIES"}),
        _securities({"IssuerId": "CIK:0001045810", "Symbol": "NVDA", "IsBenchmark": False}),
        TAXONOMY,
        {"4813": "PT.IND.TELECOM_OPERATORS"},
        {"CIK:0001045810": _override()},
        AS_OF,
    )

    nvda = result.iloc[0]
    assert nvda["IndustryCode"] == "PT.IND.SEMI_DESIGN"
    assert nvda["SectorCode"] == "PT.SEC.IT"
    assert nvda["Status"] == "active"
    assert nvda["SourceType"] == "reviewed_override"
    assert set(TAXONOMY["Status"]) == {"reserve"}


def test_alphabet_share_classes_receive_identical_issuer_decision():
    """Catches per-ticker classification that splits one issuer's share classes."""
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:0001652044"}),
        _securities(
            {"IssuerId": "CIK:0001652044", "Symbol": "GOOG", "IsBenchmark": False},
            {"IssuerId": "CIK:0001652044", "Symbol": "GOOGL", "IsBenchmark": False},
        ),
        TAXONOMY,
        {},
        {"CIK:0001652044": _override("PT.IND.DIGITAL_PLATFORMS_ONLINE_ADVERTISING")},
        AS_OF,
    )

    pdt.assert_series_equal(
        result.loc[result["Symbol"].eq("GOOG")].iloc[0].drop("Symbol"),
        result.loc[result["Symbol"].eq("GOOGL")].iloc[0].drop("Symbol"),
        check_names=False,
    )


def test_future_dated_override_falls_through_without_future_leakage():
    """Catches future filing evidence being used in an earlier point-in-time result."""
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:1", "SIC": "4813", **SIC_LINEAGE}),
        _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
        TAXONOMY,
        {"4813": "PT.IND.TELECOM_OPERATORS"},
        {"CIK:1": _override(known_at="2027-01-01T00:00:00Z")},
        AS_OF,
    )

    assert result.loc[0, ["IndustryCode", "Status", "SourceType"]].tolist() == [
        "PT.IND.TELECOM_OPERATORS", "candidate", "sec_sic"
    ]


def test_audited_then_sic_then_ivv_follow_explicit_precedence_and_candidates_stay_non_active():
    """Catches priority inversion or candidate signals that become active without review."""
    issuers = _issuers(
        {
            "IssuerId": "CIK:A",
            "SIC": "4813",
            "IVVSector": "PT.SEC.UTILITIES",
            **SIC_LINEAGE,
            **IVV_LINEAGE,
            "AuditedIndustryCode": "PT.IND.SEMI_DESIGN",
            "AuditedConfidence": 0.91,
            "AuditedSourceUri": "https://www.sec.gov/Archives/a.htm",
            "AuditedKnownAt": "2026-01-01T00:00:00Z",
            "AuditedEffectiveFrom": "2025-12-31T00:00:00Z",
            "AuditedReason": "Audited segment revenue identifies the principal business.",
        },
        {"IssuerId": "CIK:B", "SIC": "4813", "IVVSector": "PT.SEC.COMMUNICATION_SERVICES", **SIC_LINEAGE, **IVV_LINEAGE},
        {"IssuerId": "CIK:C", "IVVSector": "PT.SEC.UTILITIES", **IVV_LINEAGE},
    )
    result = classify_issuers(
        issuers,
        _securities(
            {"IssuerId": "CIK:A", "Symbol": "AUD", "IsBenchmark": False},
            {"IssuerId": "CIK:B", "Symbol": "SIC", "IsBenchmark": False},
            {"IssuerId": "CIK:C", "Symbol": "IVV", "IsBenchmark": False},
        ),
        TAXONOMY,
        {"4813": "PT.IND.TELECOM_OPERATORS"},
        {},
        AS_OF,
    ).set_index("Symbol")

    assert result.loc["AUD", ["IndustryCode", "Status", "SourceType"]].tolist() == ["PT.IND.SEMI_DESIGN", "active", "audited_segment"]
    assert result.loc["SIC", ["IndustryCode", "Status", "SourceType", "SourceUri"]].tolist() == ["PT.IND.TELECOM_OPERATORS", "candidate", "sec_sic", SIC_LINEAGE["SICSourceUri"]]
    assert result.loc["IVV", ["SectorCode", "IndustryCode", "Status", "SourceType", "SourceUri"]].tolist() == ["PT.SEC.UTILITIES", "", "candidate", "ivv_sector", IVV_LINEAGE["IVVSourceUri"]]
    assert result.loc["SIC", "KnownAt"] == pd.Timestamp(SIC_LINEAGE["SICKnownAt"])
    assert result.loc["IVV", "EffectiveFrom"] == pd.Timestamp(IVV_LINEAGE["IVVEffectiveFrom"])


def test_unmapped_issuer_is_pending_with_blank_industry_never_other():
    """Catches a false-precision fallback such as Other for unmapped issuer evidence."""
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:1", "SIC": "9999"}),
        _securities({"IssuerId": "CIK:1", "Symbol": "UNKNOWN", "IsBenchmark": False}),
        TAXONOMY, {}, {}, AS_OF,
    )

    assert result.loc[0, "Status"] == "UNCLASSIFIED_PENDING_REVIEW"
    assert result.loc[0, "IndustryCode"] == ""
    assert "Other" not in result.loc[0, "Reason"]


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"CIK:1": _override("PT.IND.NOT_REAL")}, "unknown industry"),
        ({"CIK:1": _override(source_uri="")}, "source_uri"),
        ({"CIK:1": _override(sector_code="PT.SEC.UTILITIES")}, "sector"),
        ({"CIK:1": _override(known_at="")}, "known_at"),
        ({"CIK:1": _override(effective_from="")}, "effective_from"),
        ({"CIK:1": _override(source_type="")}, "source_type"),
    ],
)
def test_invalid_active_override_fails_loudly(overrides, match):
    """Catches invalid reviewed evidence silently becoming an active decision."""
    with pytest.raises(ValueError, match=match):
        classify_issuers(
            _issuers({"IssuerId": "CIK:1"}),
            _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
            TAXONOMY, {}, overrides, AS_OF,
        )


def test_contradictory_duplicate_issuer_facts_and_naive_as_of_fail_loudly():
    """Catches unstable fact selection and point-in-time calls without a timezone."""
    securities = _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False})
    with pytest.raises(ValueError, match="conflicting issuer facts"):
        classify_issuers(
            _issuers({"IssuerId": "CIK:1", "SIC": "4813", **SIC_LINEAGE}, {"IssuerId": "CIK:1", "SIC": "9999", **SIC_LINEAGE}),
            securities, TAXONOMY, {"4813": "PT.IND.TELECOM_OPERATORS"}, {}, AS_OF,
        )
    with pytest.raises(ValueError, match="timezone-aware"):
        classify_issuers(_issuers({"IssuerId": "CIK:1"}), securities, TAXONOMY, {}, {}, pd.Timestamp("2026-08-16"))


def test_review_queue_retains_non_active_rows_and_excludes_valid_active_rows():
    """Catches review-queue filtering that loses a candidate or pending row."""
    classifications = pd.DataFrame(
        [
            {"IssuerId": "CIK:3", "Symbol": "PENDING", "Status": "UNCLASSIFIED_PENDING_REVIEW", "Confidence": 0.0},
            {"IssuerId": "CIK:2", "Symbol": "SIC", "Status": "candidate", "Confidence": 0.75},
            {"IssuerId": "CIK:1", "Symbol": "ACTIVE", "Status": "active", "Confidence": 0.95},
            {"IssuerId": "CIK:4", "Symbol": "LOW", "Status": "active", "Confidence": 0.89},
        ]
    )

    queue = classification_review_queue(classifications)

    assert queue["Symbol"].tolist() == ["PENDING", "LOW", "SIC"]


def test_seed_yaml_has_canonical_issuer_keys_and_exact_sec_evidence():
    """Catches a seed edit that loses reviewed issuer identity or its supplied SEC evidence."""
    document = yaml.safe_load(Path("data/taxonomy/issuer_overrides.yaml").read_text(encoding="utf-8"))
    issuers = document["issuers"]
    expected = {
        "CIK:0001045810": ("https://www.sec.gov/Archives/edgar/data/1045810/000104581026000021/nvda-20260125.htm", "2026-02-25T16:42:19Z", "2026-01-25T00:00:00Z"),
        "CIK:0000320193": ("https://www.sec.gov/Archives/edgar/data/320193/000032019325000079/aapl-20250927.htm", "2025-10-31T06:01:26Z", "2025-09-27T00:00:00Z"),
        "CIK:0001652044": ("https://www.sec.gov/Archives/edgar/data/1652044/000165204426000018/goog-20251231.htm", "2026-02-04T21:56:03Z", "2025-12-31T00:00:00Z"),
    }
    lookup = set(TAXONOMY["IndustryCode"])

    assert set(issuers) == set(expected)
    assert all(key.startswith("CIK:") for key in issuers)
    assert all(entry["industry_code"] in lookup for entry in issuers.values())
    for issuer_id, (uri, known_at, effective_from) in expected.items():
        entry = issuers[issuer_id]
        assert (entry["source_uri"], entry["known_at"], entry["effective_from"]) == (uri, known_at, effective_from)


def test_sic_seed_yaml_parses_to_canonical_candidate_industries():
    """Catches a SIC seed target that cannot be resolved by the taxonomy."""
    document = yaml.safe_load(Path("data/taxonomy/sic_industry_mapping.yaml").read_text(encoding="utf-8"))

    assert document["version"] == "1.0.0"
    assert document["mappings"] == {"4813": "PT.IND.TELECOM_OPERATORS"}
    assert set(document["mappings"].values()).issubset(set(TAXONOMY["IndustryCode"]))


def test_repeated_calls_are_frame_equal_and_decision_is_frozen():
    """Catches nondeterministic classification output and mutable audit decisions."""
    kwargs = dict(
        issuers=_issuers({"IssuerId": "CIK:1", "SIC": "4813", **SIC_LINEAGE}),
        securities=_securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
        taxonomy=TAXONOMY,
        sic_map={"4813": "PT.IND.TELECOM_OPERATORS"},
        overrides={}, as_of=AS_OF,
    )
    pdt.assert_frame_equal(classify_issuers(**kwargs), classify_issuers(**kwargs))
    decision = ClassificationDecision("CIK:1", "PT.SEC.IT", "PT.IND.SEMI_DESIGN", 0.95, "active", "reviewed_override", "https://www.sec.gov/a", AS_OF, AS_OF, "reason")
    with pytest.raises(AttributeError):
        decision.status = "candidate"


@pytest.mark.parametrize("future_field", ["SICKnownAt", "SICEffectiveFrom"])
def test_future_sic_lineage_falls_through_to_eligible_ivv_candidate(future_field):
    """Catches SIC candidates that leak a future filing rather than falling through."""
    sic_lineage = {**SIC_LINEAGE, future_field: "2027-01-01T00:00:00Z"}
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:1", "SIC": "4813", "IVVSector": "PT.SEC.COMMUNICATION_SERVICES", **sic_lineage, **IVV_LINEAGE}),
        _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
        TAXONOMY, {"4813": "PT.IND.TELECOM_OPERATORS"}, {}, AS_OF,
    )

    assert result.loc[0, ["Status", "SourceType", "SourceUri"]].tolist() == ["candidate", "ivv_sector", IVV_LINEAGE["IVVSourceUri"]]


@pytest.mark.parametrize("future_field", ["IVVKnownAt", "IVVEffectiveFrom"])
def test_future_ivv_lineage_falls_through_to_pending_review(future_field):
    """Catches IVV candidates that use an unavailable future sector snapshot."""
    ivv_lineage = {**IVV_LINEAGE, future_field: "2027-01-01T00:00:00Z"}
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:1", "IVVSector": "PT.SEC.UTILITIES", **ivv_lineage}),
        _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
        TAXONOMY, {}, {}, AS_OF,
    )

    assert result.loc[0, ["Status", "IndustryCode", "Confidence"]].tolist() == ["UNCLASSIFIED_PENDING_REVIEW", "", 0.0]


def test_partial_audited_evidence_raises_instead_of_falling_through_to_sic():
    """Catches a malformed supplied audited segment being silently ignored."""
    with pytest.raises(ValueError, match="Audited.*complete"):
        classify_issuers(
            _issuers({"IssuerId": "CIK:1", "SIC": "4813", **SIC_LINEAGE, "AuditedIndustryCode": "PT.IND.SEMI_DESIGN"}),
            _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
            TAXONOMY, {"4813": "PT.IND.TELECOM_OPERATORS"}, {}, AS_OF,
        )


def test_mismatched_eligible_sic_and_ivv_sectors_raise_but_matching_sic_wins():
    """Catches contradictory candidate-sector evidence hidden by SIC precedence."""
    with pytest.raises(ValueError, match="contradictory SIC and IVV"):
        classify_issuers(
            _issuers({"IssuerId": "CIK:1", "SIC": "4813", "IVVSector": "PT.SEC.UTILITIES", **SIC_LINEAGE, **IVV_LINEAGE}),
            _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
            TAXONOMY, {"4813": "PT.IND.TELECOM_OPERATORS"}, {}, AS_OF,
        )
    result = classify_issuers(
        _issuers({"IssuerId": "CIK:1", "SIC": "4813", "IVVSector": "PT.SEC.COMMUNICATION_SERVICES", **SIC_LINEAGE, **IVV_LINEAGE}),
        _securities({"IssuerId": "CIK:1", "Symbol": "ACME", "IsBenchmark": False}),
        TAXONOMY, {"4813": "PT.IND.TELECOM_OPERATORS"}, {}, AS_OF,
    )
    assert result.loc[0, "SourceType"] == "sec_sic"


@pytest.mark.parametrize(
    "securities,match",
    [
        (_securities({"IssuerId": "CIK:1", "Symbol": "DUP", "IsBenchmark": False}, {"IssuerId": "CIK:1", "Symbol": "DUP", "IsBenchmark": False}), "duplicate security identity"),
        (_securities({"IssuerId": "CIK:1", "Symbol": "DUP", "IsBenchmark": False}, {"IssuerId": "CIK:2", "Symbol": "dup", "IsBenchmark": False}), "claimed by different issuers"),
    ],
)
def test_duplicate_or_conflicting_security_identity_raises(securities, match):
    """Catches inputs that would otherwise produce non-unique output rows."""
    with pytest.raises(ValueError, match=match):
        classify_issuers(
            _issuers({"IssuerId": "CIK:1"}, {"IssuerId": "CIK:2"}),
            securities, TAXONOMY, {}, {}, AS_OF,
        )
