from __future__ import annotations

import ast
from copy import deepcopy
from datetime import date, timedelta
from pathlib import Path

import pytest

import pulsestock.model_promotion as model_promotion_module
import pulsestock.research_manifest as research_manifest_module
from pulsestock.model_promotion import (
    PromotionState,
    evaluate_paper_gate,
    evaluate_research_gate,
)


VALID_MANIFEST_STATUS = {
    "structure": True,
    "artifact:active_catalog_manifest": True,
    "artifact:canonical_catalog_artifact": True,
    "artifact:ivv_membership_file": True,
    "artifact:model_artifact": True,
    "artifact:price_input:0": True,
    "artifact_hashes": True,
    "experiment_id": True,
    "verified": True,
}


def _research_report() -> dict[str, object]:
    return {
        "ranking_report": {
            "metric_scope": "predictive_cross_section",
            "rank_ic_mean": 0.03,
        },
        "portfolio_report": {
            "metric_scope": "realized_portfolio_path",
            "benchmark_annualized_excess_return": 0.0001,
            "sharpe_ratio": 0.80,
            "maximum_drawdown": -0.20,
            "sector_concentration": 0.40,
            "point_in_time_membership": False,
            "survivorship_bias_warning": True,
        },
        "model_universe_diagnostics": {
            "universe_method": "ivv_intersect_canonical_catalog",
            "intersection_count": 397,
        },
        "execution_evidence": {
            "entry_price_source": "next_session_open",
            "round_trip_cost_bps": 40.0,
            "reconciliation": {
                "cash": True,
                "trades": True,
                "positions": True,
                "nav": True,
            },
        },
        "report_values_reproducible": True,
    }


def _research_config() -> dict[str, object]:
    return {
        "expected_model_universe_size": 397,
        "minimum_blind_rank_ic": 0.03,
        "required_round_trip_cost_bps": 40.0,
        "minimum_annualized_after_cost_sharpe": 0.80,
        "minimum_maximum_drawdown": -0.20,
        "maximum_sector_weight": 0.40,
    }


def test_predictive_rank_ic_alone_fails_with_portfolio_report_missing():
    predictive_only = {
        "ranking_report": {
            "metric_scope": "predictive_cross_section",
            "rank_ic_mean": 1.0,
        }
    }

    decision = evaluate_research_gate(
        predictive_only,
        VALID_MANIFEST_STATUS,
        _research_config(),
    )

    assert decision.passed is False
    assert decision.state == PromotionState.RESEARCH_CANDIDATE
    assert "portfolio_report_missing" in decision.failed_checks


def test_exact_research_boundaries_pass_and_return_research_candidate():
    decision = evaluate_research_gate(
        _research_report(),
        VALID_MANIFEST_STATUS,
        _research_config(),
    )

    assert decision.passed is True
    assert decision.state == PromotionState.RESEARCH_CANDIDATE
    assert decision.failed_checks == ()


def test_research_gate_rejects_nonmapping_config_instead_of_using_defaults():
    decision = evaluate_research_gate(
        _research_report(),
        VALID_MANIFEST_STATUS,
        None,
    )

    assert decision.passed is False
    assert "promotion_config_invalid" in decision.failed_checks


def test_false_per_artifact_manifest_status_cannot_be_hidden_by_aggregate_claims():
    manifest_status = {
        **VALID_MANIFEST_STATUS,
        "artifact:model_artifact": False,
    }

    decision = evaluate_research_gate(
        _research_report(),
        manifest_status,
        _research_config(),
    )

    assert decision.passed is False
    assert "manifest_verification_failed" in decision.failed_checks


def test_aggregate_only_manifest_status_cannot_promote_research():
    aggregate_only = {
        "artifact_hashes": True,
        "experiment_id": True,
        "verified": True,
    }

    decision = evaluate_research_gate(
        _research_report(),
        aggregate_only,
        _research_config(),
    )

    assert decision.passed is False
    assert "manifest_verification_failed" in decision.failed_checks


@pytest.mark.parametrize(
    "mutation",
    [
        "noncanonical_price_zero",
        "integer_key",
        "extra_key",
        "missing_price",
        "gapped_price",
        "signed_price_zero",
        "empty_price_suffix",
        "malformed_artifact_key",
    ],
)
def test_manifest_status_accepts_only_exact_verifier_generated_flat_shape(
    mutation: str,
):
    status: dict[object, object] = dict(VALID_MANIFEST_STATUS)
    if mutation == "noncanonical_price_zero":
        status["artifact:price_input:00"] = status.pop("artifact:price_input:0")
    elif mutation == "integer_key":
        status[1] = True
    elif mutation == "extra_key":
        status["unexpected"] = True
    elif mutation == "missing_price":
        status.pop("artifact:price_input:0")
    elif mutation == "gapped_price":
        status["artifact:price_input:1"] = status.pop("artifact:price_input:0")
    elif mutation == "signed_price_zero":
        status["artifact:price_input:+0"] = status.pop("artifact:price_input:0")
    elif mutation == "empty_price_suffix":
        status["artifact:price_input:"] = status.pop("artifact:price_input:0")
    elif mutation == "malformed_artifact_key":
        status["artifact:other"] = status.pop("artifact:price_input:0")

    decision = evaluate_research_gate(
        _research_report(),
        status,
        _research_config(),
    )

    assert decision.passed is False
    assert "manifest_verification_failed" in decision.failed_checks


def test_manifest_status_allows_exact_contiguous_multiple_price_evidence():
    status = {
        **VALID_MANIFEST_STATUS,
        "artifact:price_input:1": True,
    }

    decision = evaluate_research_gate(
        _research_report(),
        status,
        _research_config(),
    )

    assert decision.passed is True


@pytest.mark.parametrize(
    "section,key,value,expected_check",
    [
        ("ranking_report", "rank_ic_mean", 0.029999, "blind_rank_ic_below_threshold"),
        (
            "portfolio_report",
            "benchmark_annualized_excess_return",
            0.0,
            "portfolio_excess_return_not_positive",
        ),
        ("portfolio_report", "sharpe_ratio", 0.799999, "after_cost_sharpe_below_threshold"),
        ("portfolio_report", "maximum_drawdown", -0.200001, "maximum_drawdown_too_low"),
        ("portfolio_report", "sector_concentration", 0.400001, "sector_weight_above_limit"),
    ],
)
def test_research_thresholds_fail_just_outside_boundary(
    section: str,
    key: str,
    value: float,
    expected_check: str,
):
    report = _research_report()
    report[section][key] = value

    decision = evaluate_research_gate(report, VALID_MANIFEST_STATUS, _research_config())

    assert decision.passed is False
    assert expected_check in decision.failed_checks


@pytest.mark.parametrize("bad_value", [None, float("nan"), float("inf"), "0.8"])
def test_missing_or_nonfinite_research_metric_fails_closed(bad_value: object):
    report = _research_report()
    report["portfolio_report"]["sharpe_ratio"] = bad_value

    decision = evaluate_research_gate(report, VALID_MANIFEST_STATUS, _research_config())

    assert decision.passed is False
    assert "after_cost_sharpe_below_threshold" in decision.failed_checks


@pytest.mark.parametrize(
    "mutation,expected_check",
    [
        (("manifest", "verified", 1), "manifest_verification_failed"),
        (("portfolio_report", "point_in_time_membership", 0), "point_in_time_membership_invalid"),
        (("portfolio_report", "survivorship_bias_warning", 1), "survivorship_bias_warning_missing"),
        (("reconciliation", "cash", 1), "portfolio_reconciliation_failed"),
        (("report", "report_values_reproducible", 1), "report_values_not_reproducible"),
    ],
)
def test_numeric_boolean_claims_fail_closed(mutation, expected_check: str):
    report = _research_report()
    manifest = dict(VALID_MANIFEST_STATUS)
    section, key, value = mutation
    if section == "manifest":
        manifest[key] = value
    elif section == "reconciliation":
        report["execution_evidence"]["reconciliation"][key] = value
    elif section == "report":
        report[key] = value
    else:
        report[section][key] = value

    decision = evaluate_research_gate(report, manifest, _research_config())

    assert decision.passed is False
    assert expected_check in decision.failed_checks


def test_research_inputs_are_not_mutated_and_failed_check_order_is_deterministic():
    report = _research_report()
    report["portfolio_report"].pop("sharpe_ratio")
    report["model_universe_diagnostics"]["intersection_count"] = 1
    manifest = {**VALID_MANIFEST_STATUS, "verified": False}
    config = _research_config()
    before = deepcopy((report, manifest, config))

    first = evaluate_research_gate(report, manifest, config)
    second = evaluate_research_gate(report, manifest, config)

    assert (report, manifest, config) == before
    assert first.failed_checks == second.failed_checks
    assert first.failed_checks == tuple(dict.fromkeys(first.failed_checks))


def _snapshots(
    count: int,
    *,
    start: date = date(2026, 1, 1),
    experiment_id: str = "experiment-abc",
) -> list[dict[str, object]]:
    snapshots = []
    for index in range(count):
        entry = start + timedelta(days=index)
        snapshots.append(
            {
                "signal_date": (entry - timedelta(days=1)).isoformat(),
                "entry_date": entry.isoformat(),
                "due_date": (entry + timedelta(days=30)).isoformat(),
                "experiment_id": experiment_id,
                "horizon_days": 18,
                "settled": True,
                "entry_convention": "next_session_open",
                "qualifying_entry_convention": True,
            }
        )
    return snapshots


def _paper_report(
    count: int = 90,
    *,
    as_of_date: str = "2026-07-01",
    start: date = date(2026, 1, 1),
) -> dict[str, object]:
    return {
        "as_of_date": as_of_date,
        "snapshots": _snapshots(count, start=start),
        "metric_scope": "realized_portfolio_path",
        "portfolio_excess_return_after_realized_costs": 0.0001,
        "sharpe_ratio": 0.50,
        "maximum_drawdown": -0.20,
        "unresolved_alerts": [],
    }


def test_exact_six_calendar_months_and_90_qualifying_snapshots_can_pass():
    decision = evaluate_paper_gate(_paper_report(), {})

    assert decision.passed is True
    assert decision.state == PromotionState.PAPER_QUALIFIED
    assert decision.failed_checks == ()


def test_same_session_signal_and_entry_labels_do_not_count_as_next_session_open():
    report = _paper_report()
    for snapshot in report["snapshots"]:
        snapshot["signal_date"] = snapshot["entry_date"]

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


def test_paper_gate_rejects_nonmapping_config_instead_of_using_defaults():
    decision = evaluate_paper_gate(_paper_report(), None)

    assert decision.passed is False
    assert "promotion_config_invalid" in decision.failed_checks


@pytest.mark.parametrize("configured_horizon", [17, 19, 36])
def test_paper_contract_cannot_be_reconfigured_away_from_exact_18_sessions(
    configured_horizon: int,
):
    report = _paper_report()
    for snapshot in report["snapshots"]:
        snapshot["horizon_days"] = configured_horizon

    decision = evaluate_paper_gate(
        report,
        {"required_horizon_sessions": configured_horizon},
    )

    assert decision.passed is False
    assert decision.state == PromotionState.PAPER_VALIDATING
    assert "promotion_config_invalid" in decision.failed_checks
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


def test_observed_19_session_snapshots_never_count_under_default_contract():
    report = _paper_report()
    for snapshot in report["snapshots"]:
        snapshot["horizon_days"] = 19

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


@pytest.mark.parametrize(
    "report,expected_check",
    [
        (_paper_report(as_of_date="2026-06-01"), "prospective_duration_below_six_months"),
        (_paper_report(count=89), "settled_snapshot_count_below_minimum"),
    ],
)
def test_five_months_or_89_snapshots_remain_paper_validating(report, expected_check: str):
    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert decision.state == PromotionState.PAPER_VALIDATING
    assert expected_check in decision.failed_checks


def test_legacy_and_numeric_settled_snapshots_do_not_count():
    report = _paper_report(count=89)
    legacy = _snapshots(1, start=date(2025, 12, 1))[0]
    legacy["entry_convention"] = "legacy_same_close"
    legacy["qualifying_entry_convention"] = False
    numeric = _snapshots(1, start=date(2025, 12, 2))[0]
    numeric["settled"] = 1
    report["snapshots"] = [legacy, numeric, *report["snapshots"]]

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


def test_relabeling_one_settled_cohort_90_times_counts_once():
    report = _paper_report()
    for index, snapshot in enumerate(report["snapshots"]):
        snapshot["signal_date"] = (date(2025, 12, 31) - timedelta(days=index)).isoformat()
        snapshot["entry_date"] = "2026-01-01"
        snapshot["due_date"] = "2026-01-31"

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


def test_zero_or_negative_settlement_duration_never_counts():
    for due_offset in (0, -1):
        report = _paper_report()
        for snapshot in report["snapshots"]:
            entry = date.fromisoformat(snapshot["entry_date"])
            snapshot["due_date"] = (entry + timedelta(days=due_offset)).isoformat()

        decision = evaluate_paper_gate(report, {})

        assert decision.passed is False
        assert "settled_snapshot_count_below_minimum" in decision.failed_checks


def test_mixed_experiment_ids_cannot_qualify_one_paper_run():
    report = _paper_report()
    for index, snapshot in enumerate(report["snapshots"]):
        snapshot["experiment_id"] = "experiment-a" if index < 45 else "experiment-b"

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "snapshot_experiment_id_invalid" in decision.failed_checks


@pytest.mark.parametrize("experiment_id", [None, "", "   ", 1])
def test_missing_or_malformed_snapshot_experiment_id_fails_closed(experiment_id: object):
    report = _paper_report()
    for snapshot in report["snapshots"]:
        snapshot["experiment_id"] = experiment_id

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert "snapshot_experiment_id_invalid" in decision.failed_checks
    assert "settled_snapshot_count_below_minimum" in decision.failed_checks


@pytest.mark.parametrize(
    "key,value,expected_check",
    [
        (
            "portfolio_excess_return_after_realized_costs",
            0.0,
            "forward_excess_return_not_positive",
        ),
        ("sharpe_ratio", 0.499999, "forward_sharpe_below_threshold"),
        ("maximum_drawdown", -0.200001, "forward_drawdown_too_low"),
        ("unresolved_alerts", ["drift"], "unresolved_forward_alerts"),
    ],
)
def test_paper_metrics_and_alerts_fail_closed(key: str, value: object, expected_check: str):
    report = _paper_report()
    report[key] = value

    decision = evaluate_paper_gate(report, {})

    assert decision.passed is False
    assert decision.state == PromotionState.PAPER_VALIDATING
    assert expected_check in decision.failed_checks


def test_allowed_states_contain_no_live_state():
    assert {state.value for state in PromotionState} == {
        "research_candidate",
        "paper_validating",
        "paper_qualified",
    }
    assert all("live" not in state.value for state in PromotionState)


@pytest.mark.parametrize(
    "start,as_of_date,expected_pass",
    [
        (date(2026, 1, 31), "2026-07-30", False),
        (date(2026, 1, 31), "2026-07-31", True),
        (date(2023, 8, 31), "2024-02-29", True),
    ],
)
def test_six_calendar_month_gate_clamps_month_end_and_leap_year(
    start: date,
    as_of_date: str,
    expected_pass: bool,
):
    decision = evaluate_paper_gate(
        _paper_report(start=start, as_of_date=as_of_date),
        {},
    )

    assert decision.passed is expected_pass
    if not expected_pass:
        assert "prospective_duration_below_six_months" in decision.failed_checks


def test_governance_modules_are_ast_isolated_from_execution_and_automation():
    allowed_imports = {
        research_manifest_module.__name__: {
            "__future__",
            "dataclasses",
            "datetime",
            "hashlib",
            "json",
            "math",
            "pathlib",
            "typing",
        },
        model_promotion_module.__name__: {
            "__future__",
            "calendar",
            "dataclasses",
            "datetime",
            "enum",
            "math",
            "numbers",
            "typing",
        },
    }
    forbidden_names = {
        "AutomatedExecutionEngine",
        "broker",
        "order",
        "live_authorization",
    }

    for module in (research_manifest_module, model_promotion_module):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        imported_roots = {
            node.module.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module
        } | {
            alias.name.split(".")[0]
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        referenced_names = {
            node.id for node in ast.walk(tree) if isinstance(node, ast.Name)
        }
        assert imported_roots == allowed_imports[module.__name__]
        assert forbidden_names.isdisjoint(referenced_names)


def test_paper_inputs_are_not_mutated_and_failed_check_order_is_deterministic():
    report = _paper_report(count=0)
    report["unresolved_alerts"] = ["catalog_hash", "drift"]
    config = {"minimum_settled_snapshots": 90}
    before = deepcopy((report, config))

    first = evaluate_paper_gate(report, config)
    second = evaluate_paper_gate(report, config)

    assert (report, config) == before
    assert first.failed_checks == second.failed_checks
    assert first.failed_checks == tuple(dict.fromkeys(first.failed_checks))
