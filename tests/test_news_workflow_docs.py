"""Behavior-level checks for the scoped news-to-screening document contract."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts" / "check_news_workflow_docs.py"
SPEC = ROOT / "docs" / "superpowers" / "specs" / "2026-08-24-complete-research-workflow-design.md"
PLAN = ROOT / "docs" / "superpowers" / "plans" / "2026-08-24-news-to-screening-connection.md"


V1_KEYS = (
    "workflow_manifest",
    "canonical_stock_manifest",
    "canonical_stock_pool",
    "canonical_universe",
    "ranking_input",
    "model_artifact",
    "archive_decision",
    "news_query",
    "news_annotation",
    "source_rating",
)
V2_KEYS = V1_KEYS + (
    "event_tag_manifest",
    "event_tag_rules",
    "event_tag_effects",
    "event_actor_effects",
    "event_tag_sources",
    "event_discovery_queries",
    "stock_tag_exposure",
    "stock_exposure",
    "verified_relationship",
)


def _run_checker(spec: Path, plan: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(CHECKER),
            "--spec",
            str(spec),
            "--plan",
            str(plan),
        ],
        cwd=ROOT,
        text=True,
        capture_output=True,
        check=False,
    )


def _scoped_contract(*, stale: str | None = None) -> str:
    stale_line = f"\nLegacy active state: {stale}." if stale else ""
    return f"""\
## news_to_top50_scope

The active contract has five ordered times: `universe_captured_at_utc`,
`news_content_cutoff_utc`, `collection_frozen_at_utc`,
`review_completed_at_utc`, and `information_cutoff_utc`; the separate
`artifact_created_at_utc` is not an information-availability time.

Inputs are bound to `CanonicalUniverseSnapshotV1`, `ProviderAuditBundleV1`,
`ReviewApproval`, `SourceRatingDecisionSnapshotV1`, and
`ValidatedRankingCandidateScope`. Collection has both `SYMBOL_DIRECT` and
`EVENT_DISCOVERY` query channels.

The workflow root is `outputs/news_first_workflow/{{signal_date}}/{{workflow_id}}/`;
it contains `workflow_manifest.json`, `inputs/`, and `derived/`.
Eligibility is a JSON artifact: `derived/news_eligibility_snapshot.json`.

V1 exact 10 input keys: `{','.join(V1_KEYS)}`
V2 exact 19 input keys: `{','.join(V2_KEYS)}`

Explicit exclusions for this stage: Top15, Top5, holdings, monitoring, and
execution remain pending and are not implemented here.{stale_line}
"""


def _write_docs(tmp_path: Path, *, scope: str, historical: str = "") -> tuple[Path, Path]:
    spec = tmp_path / "spec.md"
    plan = tmp_path / "plan.md"
    spec.write_text(f"# Spec\n\n{historical}\n\n{scope}\n", encoding="utf-8")
    plan.write_text(f"# Plan\n\n{historical}\n\n{scope}\n", encoding="utf-8")
    return spec, plan


def _write_frozen_plan(
    tmp_path: Path,
    *,
    active_drift: str = "",
    historical: str = "",
    active_omission: str | None = None,
) -> tuple[Path, Path]:
    """Build the pre-scoped connection-plan shape used by Task S0."""
    global_contract = _scoped_contract()
    global_contract = global_contract.replace("## news_to_top50_scope", "## Global Constraints")
    global_contract = global_contract.replace(
        "Explicit exclusions for this stage: Top15, Top5, holdings, monitoring, and\n"
        "execution remain pending and are not implemented here.",
        "本计划只连接新闻资格与条件化 Top50；不扩展到人工 Top15、AI Top5、持仓、监控或执行。",
    )
    for identity in (
        "CanonicalUniverseSnapshotV1",
        "ProviderAuditBundleV1",
        "ReviewApproval",
        "SourceRatingDecisionSnapshotV1",
        "ValidatedRankingCandidateScope",
    ):
        global_contract = global_contract.replace(f"`{identity}`", "")
    global_contract = global_contract.replace(
        "V2 exact 19 input keys: `" + ",".join(V2_KEYS) + "`\n",
        "V2 exact 19 keys; names are owned by Task 7.\n",
    )
    global_contract = global_contract.replace(
        "The workflow root is `outputs/news_first_workflow/{signal_date}/{workflow_id}/`;\n"
        "it contains `workflow_manifest.json`, `inputs/`, and `derived/`.\n",
        "The workflow input bundle is prepared by its owning tasks.\n",
    )
    global_contract = global_contract.replace(
        "Eligibility is a JSON artifact: `derived/news_eligibility_snapshot.json`.\n",
        "Eligibility is finalized by its owning acceptance task.\n",
    )
    architecture = (
        "**Architecture:** shared identities are bound to `CanonicalUniverseSnapshotV1`, "
        "`ProviderAuditBundleV1`, `ReviewApproval`, `SourceRatingDecisionSnapshotV1`, "
        "and `ValidatedRankingCandidateScope`; query channels are `SYMBOL_DIRECT` and "
        "`EVENT_DISCOVERY`.\n"
    )
    baseline = (
        "## 本整改版的权威修复基线\n\n"
        "The canonical active contract requires `CanonicalUniverseSnapshotV1`, "
        "`ProviderAuditBundleV1`, `ReviewApproval`, `SourceRatingDecisionSnapshotV1`, "
        "and `ValidatedRankingCandidateScope`.\n"
    )
    task_s0 = (
        "### Task S0：在任何代码任务前同步 scoped Spec 和主计划\n\n"
        "The checker requires `CanonicalUniverseSnapshotV1`, `ProviderAuditBundleV1`, "
        "`ReviewApproval`, `SourceRatingDecisionSnapshotV1`, and "
        "`ValidatedRankingCandidateScope`, plus `SYMBOL_DIRECT` and `EVENT_DISCOVERY`. "
        "The workflow root has a manifest, `inputs/`, and `derived/`; JSON eligibility "
        "is required.\n"
    )
    task_0d = (
        "### Task 0D：创建不可覆盖的统一 workflow input bundle\n\n"
        "The root manifest is `input_bundle_manifest.json` and sibling `inputs/` is "
        "copied without overwrite.\n"
    )
    task_4 = (
        "### Task 4：使用现有 argparse\n\n"
        "The input bundle root contains `input_bundle_manifest.json`, `inputs/`, and "
        "the sibling `derived/` directory.\n"
    )
    task_7 = (
        "### Task 7：升级多事件 evidence\n\n"
        "V2 mapping exact keys 为 V1 十项再追加 "
        f"`{','.join(V2_KEYS[10:])}`，共 19 项。\n"
    )
    task_9 = (
        "### Task 9：完成全量验收和状态更新\n\n"
        "The final acceptance verifies JSON eligibility and the root derived artifacts.\n"
    )
    omitted = ""
    owner_sections = [global_contract, architecture, baseline, task_s0, task_0d, task_4, task_7, task_9]
    if active_omission in {
        "CanonicalUniverseSnapshotV1",
        "ProviderAuditBundleV1",
        "ReviewApproval",
        "SourceRatingDecisionSnapshotV1",
        "ValidatedRankingCandidateScope",
        "SYMBOL_DIRECT",
        "EVENT_DISCOVERY",
    }:
        marker = f"`{active_omission}`"
        owner_sections = [owner.replace(marker, "") for owner in owner_sections]
        omitted = marker
    elif active_omission == "v1_keys":
        omitted = "V1 exact 10 input keys: `" + ",".join(V1_KEYS) + "`"
        owner_sections = [owner.replace(omitted + "\n", "") for owner in owner_sections]
    elif active_omission == "v2_keys":
        omitted = (
            "V2 exact 19 input keys: `" + ",".join(V2_KEYS) + "`\n"
            "V2 mapping exact keys 为 V1 十项再追加 `" + ",".join(V2_KEYS[10:]) + "`，共 19 项。"
        )
        owner_sections = [
            owner.replace("V2 exact 19 input keys: `" + ",".join(V2_KEYS) + "`\n", "")
            .replace("V2 mapping exact keys 为 V1 十项再追加 `" + ",".join(V2_KEYS[10:]) + "`，共 19 项。\n", "")
            for owner in owner_sections
        ]
    elif active_omission == "root_layout":
        omitted = (
            "The root manifest is `input_bundle_manifest.json`; `inputs/` and `derived/` "
            "are sibling directories."
        )
        owner_sections = [
            owner.replace("The workflow root is `outputs/news_first_workflow/{signal_date}/{workflow_id}/`;\n"
                          "it contains `workflow_manifest.json`, `inputs/`, and `derived/`.\n", "")
            .replace("The root manifest is `input_bundle_manifest.json` and sibling `inputs/` is copied without overwrite.\n", "")
            .replace("The input bundle root contains `input_bundle_manifest.json`, `inputs/`, and the sibling `derived/` directory.\n", "")
            .replace("The root manifest is `input_bundle_manifest.json`; `inputs/` and `derived/` are sibling directories.\n", "")
            for owner in owner_sections
        ]
    elif active_omission == "json_eligibility":
        omitted = "Eligibility is a JSON artifact: `derived/news_eligibility_snapshot.json`.\n"
        owner_sections = [
            owner.replace(omitted, "")
            .replace("JSON eligibility is required.\n", "")
            .replace("The final acceptance verifies JSON eligibility and the root derived artifacts.\n", "")
            for owner in owner_sections
        ]
    active, architecture, baseline, task_s0, task_0d, task_4, task_7, task_9 = owner_sections
    plan = tmp_path / "frozen-plan.md"
    plan.write_text(
        "# Frozen connection plan\n\n"
        f"{architecture}\n{active}{active_drift}\n\n"
        f"{baseline}\n{task_s0}\n{task_0d}\n{task_4}\n{task_7}\n{task_9}\n\n"
        "## Historical context (not an active contract)\n\n"
        f"{historical}\n{omitted}\n\n"
        "### Task S0\n\nThe scoped Spec is checked before implementation.\n",
        encoding="utf-8",
    )
    spec, _ = _write_docs(tmp_path, scope=_scoped_contract())
    return spec, plan


def test_checker_accepts_synchronised_repository_documents():
    result = _run_checker(SPEC, PLAN)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


def test_checker_ignores_explanatory_historical_prose(tmp_path: Path):
    historical = """\
## Historical context (not an active contract)

The superseded design used a single cutoff, an authoritative eligibility CSV,
TAG_SNAPSHOT_INVALID, WRONG_ENTITY, Top15, Top5, holdings, monitoring, and execution.
"""
    spec, plan = _write_docs(tmp_path, scope=_scoped_contract(), historical=historical)

    result = _run_checker(spec, plan)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


@pytest.mark.parametrize(
    "stale",
    [
        "single cutoff is authoritative",
        "authoritative eligibility CSV",
        "TAG_SNAPSHOT_INVALID",
        "WRONG_ENTITY",
    ],
)
def test_checker_rejects_stale_contract_inside_scoped_section(tmp_path: Path, stale: str):
    spec, plan = _write_docs(tmp_path, scope=_scoped_contract(stale=stale))

    result = _run_checker(spec, plan)

    assert result.returncode != 0
    assert "stale active contract" in result.stdout.lower()


def test_checker_rejects_active_downstream_scope(tmp_path: Path):
    scope = _scoped_contract().replace(
        "Explicit exclusions for this stage: Top15, Top5, holdings, monitoring, and\nexecution remain pending and are not implemented here.",
        "The stage must generate Top15, Top5, holdings, monitoring, and execution outputs.",
    )
    spec, plan = _write_docs(tmp_path, scope=scope)

    result = _run_checker(spec, plan)

    assert result.returncode != 0
    assert "excluded" in result.stdout.lower() or "out of scope" in result.stdout.lower()


def test_checker_ignores_historical_prose_in_frozen_plan_shape(tmp_path: Path):
    historical = (
        "The superseded contract used a single cutoff, an authoritative eligibility CSV, "
        "TAG_SNAPSHOT_INVALID, and WRONG_ENTITY."
    )
    spec, plan = _write_frozen_plan(tmp_path, historical=historical)

    result = _run_checker(spec, plan)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "PASS" in result.stdout


@pytest.mark.parametrize(
    "stale",
    [
        "single cutoff is authoritative",
        "authoritative eligibility CSV",
        "TAG_SNAPSHOT_INVALID",
        "WRONG_ENTITY",
    ],
)
def test_checker_rejects_stale_active_contract_in_frozen_plan_shape(tmp_path: Path, stale: str):
    spec, plan = _write_frozen_plan(tmp_path, active_drift=f"\nActive contract drift: {stale}.\n")

    result = _run_checker(spec, plan)

    assert result.returncode != 0
    assert "stale active contract" in result.stdout.lower()


def test_checker_rejects_sixth_information_availability_time(tmp_path: Path):
    scope = _scoped_contract().replace(
        "`review_completed_at_utc`, and `information_cutoff_utc`;",
        "`review_completed_at_utc`, `extra_cutoff_at_utc`, and `information_cutoff_utc`;",
    )
    spec, plan = _write_docs(tmp_path, scope=scope)

    result = _run_checker(spec, plan)

    assert result.returncode != 0
    assert "exactly five" in result.stdout.lower() or "information times" in result.stdout.lower()


@pytest.mark.parametrize(
    "active_omission",
    [
        "CanonicalUniverseSnapshotV1",
        "ProviderAuditBundleV1",
        "ReviewApproval",
        "SourceRatingDecisionSnapshotV1",
        "ValidatedRankingCandidateScope",
        "SYMBOL_DIRECT",
        "EVENT_DISCOVERY",
        "v1_keys",
        "v2_keys",
        "root_layout",
        "json_eligibility",
    ],
)
def test_checker_requires_frozen_plan_requirements_in_active_global_constraints(
    tmp_path: Path,
    active_omission: str,
):
    spec, plan = _write_frozen_plan(tmp_path, active_omission=active_omission)

    result = _run_checker(spec, plan)

    assert result.returncode != 0
