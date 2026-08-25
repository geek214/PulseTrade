"""TDD contract tests for the bounded U03 event catalog foundation."""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from pulsestock.news.workflow_primitives import (
    NoClobberRenameError,
    canonical_json_bytes,
)
from pulsestock.news.event_rule_catalog import canonical_sha256


ROOT = Path(__file__).resolve().parents[1]
R_MATRIX = ROOT / "exa-results/cross-sector-event-tag-research-2026-08-24/event-sector-matrix.csv"
G_MATRIX = ROOT / "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/event-sector-gap-rules-v2.csv"
R_SOURCES = ROOT / "exa-results/cross-sector-event-tag-research-2026-08-24/source-catalog.csv"
G_SOURCES = ROOT / "exa-results/cross-sector-event-tag-gap-audit-v2-2026-08-24/source-catalog-v2.csv"
TAXONOMY = ROOT / "data/taxonomy"


# These are intentionally explicit review contracts.  The values are part of
# the fixture's reviewed content; tests must not use shape-only or arbitrary
# digest strings as approval evidence.
MODIFIER_REVIEW_RUBRIC = {
    "schema": "event-modifier-scope-review-v1",
    "version": 1,
    "required_fields": [
        "rule_id",
        "effect_id_or_rule",
        "modifier",
        "scope",
        "basis",
        "evidence_ids",
    ],
    "scope_values": ["event", "stock"],
}
ACTOR_REVIEW_RUBRIC = {
    "schema": "event-actor-effect-review-v1",
    "version": 1,
    "required_fields": [
        "occurrence_id",
        "actor_role",
        "direction_prior",
        "activation_policy",
        "selector_group_id",
        "selector_cardinality",
        "relationship_requirement",
    ],
}
RECALL_REVIEW_RUBRIC = {
    "schema": "event-discovery-recall-review-v1",
    "version": 1,
    "positive_required": True,
    "near_negative_required": True,
    "rule_clause_coverage_required": True,
    "near_negative_contract": {
        "required_fields": ["text", "expected_outcome"],
        "expected_outcome": "REVIEW_ONLY",
    },
}
FORMAL_MODIFIER_REVIEW_COLUMNS = (
    "rule_id",
    "effect_id_or_rule",
    "modifier",
    "scope",
    "basis",
    "evidence_ids",
    "reviewer_id",
    "reviewed_at_utc",
    "review_status",
    "rubric_hash",
    "evidence_hash",
)
INVALID_REVIEWER_IDS = (
    "reviewer-human",
    "human:codex-reviewer",
    "human:claude-reviewer",
    "human:gemini-reviewer",
    "human:llama-reviewer",
    "human:mistral-reviewer",
    "human:copilot-reviewer",
    "human:chatgpt-reviewer",
    "human:openai-reviewer",
    "human:anthropic-reviewer",
    "human:google-ai-reviewer",
)


def _modifier_evidence_hash(row: dict[str, str]) -> str:
    return canonical_sha256(
        {
            "schema": MODIFIER_REVIEW_RUBRIC["schema"],
            "rule_id": row["rule_id"],
            "effect_id_or_rule": row["effect_id_or_rule"],
            "modifier": row["modifier"],
            "scope": row["scope"],
            "basis": row["basis"],
            "evidence_ids": row["evidence_ids"],
            "research_sentence": row.get("research_sentence", ""),
            "economic_mechanism": row.get("economic_mechanism", ""),
            "effect_tag": row.get("effect_tag", ""),
            "source_dataset": row.get("source_dataset", ""),
        }
    )


def _actor_evidence_hash(row: dict[str, str]) -> str:
    return canonical_sha256(
        {
            "schema": ACTOR_REVIEW_RUBRIC["schema"],
            "occurrence_id": row["occurrence_id"],
            "rule_id": row["rule_id"],
            "selector": row["selector"],
            "source_kind": row["source_kind"],
            "source_dataset": row["source_dataset"],
            "event_family": row["event_family"],
            "event_subtype": row["event_subtype"],
            "trigger_example": row["trigger_example"],
            "economic_mechanism": row["economic_mechanism"],
            "research_propagation_scope": row["research_propagation_scope"],
            "actor_role": row["actor_role"],
            "direction_prior": row["direction_prior"],
            "direction_basis": row["direction_basis"],
            "activation_policy": row["activation_policy"],
            "event_required_modifiers": row["event_required_modifiers"],
            "stock_exposure_predicates": row["stock_exposure_predicates"],
            "selector_group_id": row["selector_group_id"],
            "selector_cardinality": row["selector_cardinality"],
            "relationship_requirement": row["relationship_requirement"],
            "evidence_ids": row["evidence_ids"],
            "evidence_grade": row["evidence_grade"],
            "implementation_status": row["implementation_status"],
        }
    )


def _recall_hashes(rules: dict[str, dict[str, list[str]]]) -> tuple[str, str, str]:
    reviewed_corpus_sha256 = canonical_sha256({"rules": rules})
    rubric_hash = canonical_sha256(RECALL_REVIEW_RUBRIC)
    evidence_hash = canonical_sha256(
        {
            "schema": RECALL_REVIEW_RUBRIC["schema"],
            "reviewed_corpus_sha256": reviewed_corpus_sha256,
            "rules": rules,
        }
    )
    return reviewed_corpus_sha256, rubric_hash, evidence_hash


def _load_script(name: str, filename: str):
    path = ROOT / "scripts" / filename
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _write_csv(path: Path, rows: list[dict[str, str]], fieldnames: list[str]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _accepted_modifier_review(path: Path) -> Path:
    candidate_rows = _read_csv(path)
    rows: list[dict[str, str]] = []
    for candidate in candidate_rows:
        row = {key: candidate[key] for key in FORMAL_MODIFIER_REVIEW_COLUMNS[:3]}
        row["scope"] = (
            "stock"
            if candidate["modifier"] in {"procurement_backlog", "supply_restoration"}
            else "event"
        )
        row["basis"] = (
            f"SYNTHETIC_TEST explicit reviewed mapping for {candidate['rule_id']}"
        )
        row["evidence_ids"] = candidate["evidence_ids"]
        row["reviewer_id"] = "human:synthetic_test_reviewer"
        row["reviewed_at_utc"] = "2026-01-01T00:00:00Z"
        row["review_status"] = "ACCEPTED"
        row["rubric_hash"] = canonical_sha256(MODIFIER_REVIEW_RUBRIC)
        row["evidence_hash"] = _modifier_evidence_hash(row)
        rows.append(row)
    output = path.with_name("accepted_modifier_scope_v1.csv")
    _write_csv(output, rows, list(FORMAL_MODIFIER_REVIEW_COLUMNS))
    return output


def _accepted_modifier_review_queue(path: Path) -> Path:
    """Return a candidate-schema copy for tamper/queue tests."""
    rows = _read_csv(path)
    for row in rows:
        row["scope"] = "event"
        row["basis"] = "SYNTHETIC_TEST explicit reviewed mapping"
        row["reviewer_id"] = "human:synthetic_test_reviewer"
        row["reviewed_at_utc"] = "2026-01-01T00:00:00Z"
        row["review_status"] = "ACCEPTED"
        row["rubric_hash"] = canonical_sha256(MODIFIER_REVIEW_RUBRIC)
        row["evidence_hash"] = _modifier_evidence_hash(row)
    output = path.with_name("accepted_modifier_scope_queue.csv")
    _write_csv(output, rows, list(rows[0]))
    return output


def _accepted_actor_review(path: Path) -> Path:
    rows = _read_csv(path)
    selector_roles = {
        "ISSUER_ONLY": "ISSUER",
        "ACQUIRER": "ACQUIRER",
        "TARGET": "TARGET",
        "DEFENDANT": "DEFENDANT",
        "PLAINTIFF": "PLAINTIFF",
        "DIRECT_IMPORTERS": "IMPORTER",
        "DIRECT_SUPPLIERS": "SUPPLIER",
        "DOMESTIC_SUBSTITUTES": "SUBSTITUTE",
        "NAMED_COUNTERPARTY": "COUNTERPARTY",
        "NAMED_PAYERS": "PAYER",
        "NAMED_SUPPLIER": "SUPPLIER",
        "PROVIDERS": "PROVIDER",
        "VERIFIED_CUSTOMERS": "CUSTOMER",
        "VICTIM_STOCK": "VICTIM",
        "GENERIC_COMPETITOR": "COMPETITOR",
        "AFFECTED_OPERATOR": "OPERATOR",
        "COMPETITOR_WITH_SPARE_CAPACITY": "COMPETITOR",
    }
    for row in rows:
        if row["selector"] == "VERIFIED_SUPPLIERS_CUSTOMERS":
            row["actor_role"] = "CUSTOMER" if row["source_kind"] == "research_actor_selector" else "SUPPLIER"
        else:
            row["actor_role"] = selector_roles[row["selector"]]
        frozen_direction = {
            ("R047", "VICTIM_STOCK"): "NEGATIVE",
            ("R056", "ISSUER_ONLY"): "POSITIVE",
            ("R056", "GENERIC_COMPETITOR"): "NEGATIVE",
            ("R074", "AFFECTED_OPERATOR"): "NEGATIVE",
            ("R074", "COMPETITOR_WITH_SPARE_CAPACITY"): "POSITIVE",
            ("G007", "TARGET"): "POSITIVE",
            ("G007", "ACQUIRER"): "MIXED",
            ("G066", "DIRECT_IMPORTERS"): "MIXED",
            ("G066", "DOMESTIC_SUBSTITUTES"): "MIXED",
            ("G066", "VERIFIED_SUPPLIERS_CUSTOMERS"): "MIXED",
            ("G068", "NAMED_PAYERS"): "MIXED",
            ("G068", "PROVIDERS"): "MIXED",
        }
        row["direction_prior"] = frozen_direction.get(
            (row["rule_id"], row["selector"]), "POSITIVE"
        )
        row["direction_basis"] = "SYNTHETIC_TEST"
        row["activation_policy"] = "direct_confirmed"
        row["event_required_modifiers"] = ""
        row["stock_exposure_predicates"] = ""
        row["selector_group_id"] = row["rule_id"]
        row["selector_cardinality"] = "optional"
        row["relationship_requirement"] = "named_in_article"
        if row["rule_id"] == "R047":
            row["selector_group_id"] = "R047::victim"
            row["selector_cardinality"] = "required_any"
        elif row["rule_id"] == "R056":
            row["selector_group_id"] = {
                "ISSUER_ONLY": "R056::issuer",
                "GENERIC_COMPETITOR": "R056::competitor",
            }[row["selector"]]
            row["selector_cardinality"] = "required_any"
        elif row["rule_id"] == "R074":
            row["selector_group_id"] = {
                "AFFECTED_OPERATOR": "R074::operator",
                "COMPETITOR_WITH_SPARE_CAPACITY": "R074::competitor",
            }[row["selector"]]
            row["selector_cardinality"] = (
                "optional"
                if row["selector"] == "COMPETITOR_WITH_SPARE_CAPACITY"
                else "required_any"
            )
        if row["rule_id"] == "G007":
            row["selector_group_id"] = "G007::counterparties"
            row["selector_cardinality"] = "required_all"
        elif row["rule_id"] == "G066":
            row["selector_group_id"] = {
                "DIRECT_IMPORTERS": "G066::direct_importers",
                "DOMESTIC_SUBSTITUTES": "G066::domestic_substitutes",
                "VERIFIED_SUPPLIERS_CUSTOMERS": "G066::verified_network",
            }[row["selector"]]
            row["selector_cardinality"] = "required_any"
            if row["selector"] == "VERIFIED_SUPPLIERS_CUSTOMERS":
                row["relationship_requirement"] = "verified_counterparty"
        elif row["rule_id"] == "G068":
            row["selector_group_id"] = f"G068::{row['selector'].lower()}"
            row["selector_cardinality"] = "required_any"
        row["automation_policy"] = "REVIEW_ONLY"
        row["implementation_status"] = "research_prior_only"
        row["reviewer_id"] = "human:synthetic_test_reviewer"
        row["reviewed_at_utc"] = "2026-01-01T00:00:00Z"
        row["review_status"] = "ACCEPTED"
        row["rubric_hash"] = canonical_sha256(ACTOR_REVIEW_RUBRIC)
        row["evidence_hash"] = _actor_evidence_hash(row)
    output = path.with_name("accepted_actor_effect_review.csv")
    _write_csv(output, rows, list(rows[0]))
    return output


def _accepted_recall_corpus(path: Path, candidate: dict) -> Path:
    rules = {
        rule_id: {
            "positive": [
                candidate["rule_clauses"][rule_id][1].split(":", 1)[1].split("|", 1)[0]
            ],
            "near_negative": [
                {"text": "synthetic negative", "expected_outcome": "REVIEW_ONLY"}
            ],
        }
        for rule_id in candidate["rule_clauses"]
    }
    reviewed_corpus_sha256, rubric_hash, evidence_hash = _recall_hashes(rules)
    path.write_text(
        json.dumps(
            {
                "origin": "SYNTHETIC_TEST",
                "reviewer_id": "human:synthetic_test_reviewer",
                "reviewed_at_utc": "2026-01-01T00:00:00Z",
                "review_status": "ACCEPTED",
                "rubric_hash": rubric_hash,
                "evidence_hash": evidence_hash,
                "reviewed_corpus_sha256": reviewed_corpus_sha256,
                "rules": rules,
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    return path


def _build_synthetic_catalog(tmp_path: Path, builder, name: str = "catalog") -> Path:
    modifier_exporter = _load_script("modifier_export_helper", "export_event_modifier_scope_review.py")
    actor_exporter = _load_script("actor_export_helper", "export_event_actor_effect_review.py")
    modifier_queue = tmp_path / f"{name}_modifier_queue.csv"
    actor_queue = tmp_path / f"{name}_actor_queue.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), modifier_queue
    )
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), actor_queue
    )
    modifier_review = _accepted_modifier_review(modifier_queue)
    actor_review = _accepted_actor_review(actor_queue)
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / f"{name}_recall.json", candidate)
    output = tmp_path / name
    builder.generate_catalog(
        ROOT,
        modifier_scope_path=modifier_review,
        actor_effect_review_path=actor_review,
        output_dir=output,
        recall_corpus=recall,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    return output


def _catalog_paths(output: Path) -> dict[str, Path]:
    return {
        "event_tag_rules": output / "event_tag_rules_v1.csv",
        "event_tag_effects": output / "event_tag_effects_v1.csv",
        "event_actor_effects": output / "event_actor_effects_v1.csv",
        "event_tag_sources": output / "event_tag_sources_v1.csv",
        "event_discovery_queries": output / "event_discovery_queries_v1.json",
    }


def _refresh_manifest(output: Path) -> None:
    manifest_path = output / "event_tag_manifest_v1.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    paths = _catalog_paths(output)
    manifest["rules_sha256"] = hashlib.sha256(paths["event_tag_rules"].read_bytes()).hexdigest()
    manifest["effects_sha256"] = hashlib.sha256(paths["event_tag_effects"].read_bytes()).hexdigest()
    manifest["actor_effects_sha256"] = hashlib.sha256(paths["event_actor_effects"].read_bytes()).hexdigest()
    manifest["sources_sha256"] = hashlib.sha256(paths["event_tag_sources"].read_bytes()).hexdigest()
    manifest["discovery_queries_sha256"] = hashlib.sha256(
        paths["event_discovery_queries"].read_bytes()
    ).hexdigest()
    manifest["catalog_release_id"] = canonical_sha256(
        {key: manifest[key] for key in manifest if key != "catalog_release_id"}
    )
    manifest_path.write_bytes(canonical_json_bytes(manifest))


def test_research_inputs_have_the_frozen_source_occurrence_partition() -> None:
    from pulsestock.news.event_rule_catalog import count_research_occurrences

    counts = count_research_occurrences(R_MATRIX, G_MATRIX)

    assert counts == {
        "rules": 152,
        "effects": 522,
        "direct_effects": 240,
        "propagated_effects": 178,
        "value_chain_effects": 104,
        "mapped_selectors": 49,
        "actor_selectors": 44,
        "object_selectors": 5,
        "structural_none": 15,
        "source_occurrences": 586,
        "modifier_occurrences": 669,
    }


def test_modifier_export_is_complete_and_has_no_semantic_defaults(tmp_path: Path) -> None:
    exporter = _load_script("modifier_export", "export_event_modifier_scope_review.py")
    output = tmp_path / "modifier.csv"

    rows = exporter.build_modifier_review_rows(ROOT)
    exporter.write_modifier_review_queue(rows, output)
    actual = _read_csv(output)

    assert len(actual) == 669
    assert len({(r["rule_id"], r["effect_id_or_rule"], r["modifier"]) for r in actual}) == 669
    assert all(r["scope"] == "" for r in actual)
    assert all(r["review_status"] == "" for r in actual)
    assert all(";" not in r["modifier"] for r in actual)
    assert all(r["research_sentence"] and r["economic_mechanism"] for r in actual)


def test_actor_export_is_exactly_63_pending_review_identities(tmp_path: Path) -> None:
    exporter = _load_script("actor_export", "export_event_actor_effect_review.py")
    output = tmp_path / "actor.csv"

    rows = exporter.build_actor_review_rows(ROOT)
    exporter.write_actor_review_queue(rows, output)
    actual = _read_csv(output)

    assert len(actual) == 63
    assert len({r["occurrence_id"] for r in actual}) == 63
    assert {r["source_kind"] for r in actual} == {
        "research_actor_selector",
        "expanded_role",
        "corporate_override_issuer_leg",
    }
    assert all(r["actor_role"] == "" for r in actual)
    assert all(r["direction_prior"] == "" for r in actual)
    assert all(r["review_status"] == "" for r in actual)
    assert all(r["evidence_ids"] for r in actual)


def test_rule_and_effect_writer_has_exact_counts_and_corporate_overrides(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder", "build_event_tag_catalog_v1.py")
    modifier_exporter = _load_script("modifier_export", "export_event_modifier_scope_review.py")
    actor_exporter = _load_script("actor_export", "export_event_actor_effect_review.py")
    modifier_queue = tmp_path / "modifier.csv"
    actor_queue = tmp_path / "actor.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), modifier_queue
    )
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), actor_queue
    )
    modifier_review = _accepted_modifier_review(modifier_queue)
    actor_review = _accepted_actor_review(actor_queue)

    rules, effects = builder.build_rule_and_effect_rows(
        ROOT,
        modifier_scope_path=modifier_review,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )

    assert len(rules) == 152
    assert len(effects) == 522
    assert {row["effect_role"] for row in effects} == {"direct", "propagated", "value_chain"}
    assert sum(row["effect_role"] == "direct" for row in effects) == 240
    assert sum(row["effect_role"] == "propagated" for row in effects) == 178
    assert sum(row["effect_role"] == "value_chain" for row in effects) == 104
    overrides = {row["rule_id"]: row for row in rules if row["rule_id"] in {"R005", "R056", "R082"}}
    assert all(row["event_class"] == "corporate" for row in overrides.values())
    assert all(row["direct_scope"] == "named_actors" for row in overrides.values())
    assert all(row["relationship_scope"] == "none" for row in overrides.values())

    actor_rows = builder.build_actor_effect_rows(
        ROOT,
        actor_review,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    assert len(actor_rows) == 63
    assert len({row["actor_effect_id"] for row in actor_rows}) == 63


def test_review_validator_fails_closed_for_pending_model_and_tampered_rows(tmp_path: Path) -> None:
    modifier_exporter = _load_script("modifier_export", "export_event_modifier_scope_review.py")
    builder = _load_script("catalog_builder", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "modifier.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), queue
    )
    rows = _read_csv(queue)

    with pytest.raises(ValueError, match="scope|review_status|ACCEPTED"):
        builder.validate_modifier_review_rows(rows)

    accepted = _accepted_modifier_review_queue(queue)
    accepted_rows = _read_csv(accepted)
    accepted_rows[0]["reviewer_id"] = "external-model-reviewer"
    with pytest.raises(ValueError, match="reviewer"):
        builder.validate_modifier_review_rows(
            accepted_rows,
            project_root=ROOT,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )

    accepted_rows = _read_csv(accepted)
    accepted_rows.pop()
    with pytest.raises(ValueError, match="coverage|missing"):
        builder.validate_modifier_review_rows(
            accepted_rows,
            project_root=ROOT,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_synthetic_authorization_is_explicit_and_content_bound(tmp_path: Path) -> None:
    actor_exporter = _load_script("actor_export_synthetic_gate", "export_event_actor_effect_review.py")
    builder = _load_script("catalog_builder_synthetic_gate", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "actor.csv"
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), queue
    )
    accepted_queue = _accepted_actor_review(queue)
    filename_marked = tmp_path / "SYNTHETIC_TEST_filename.csv"
    shutil.copyfile(accepted_queue, filename_marked)

    # A filename must never authorize synthetic approval input.
    with pytest.raises(ValueError, match="explicit|origin|synthetic"):
        builder.build_actor_effect_rows(
            ROOT,
            filename_marked,
        )
    # Even explicit test mode is invalid unless the content origin is explicit.
    with pytest.raises(ValueError, match="origin|synthetic"):
        builder.build_actor_effect_rows(
            ROOT,
            accepted_queue,
            allow_synthetic_test=True,
        )


def test_formal_modifier_review_schema_is_exactly_task5_eleven_columns(tmp_path: Path) -> None:
    modifier_exporter = _load_script("modifier_export_formal_schema", "export_event_modifier_scope_review.py")
    builder = _load_script("catalog_builder_formal_schema", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "modifier.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), queue
    )
    formal = _accepted_modifier_review(queue)
    assert tuple(_read_csv(formal)[0]) == FORMAL_MODIFIER_REVIEW_COLUMNS
    rules, effects = builder.build_rule_and_effect_rows(
        ROOT,
        modifier_scope_path=formal,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    assert len(rules) == 152
    assert len(effects) == 522
    with pytest.raises(ValueError, match="formal|11-column|exact"):
        builder.build_rule_and_effect_rows(
            ROOT,
            modifier_scope_path=queue,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_review_hashes_are_recomputed_from_explicit_content(tmp_path: Path) -> None:
    modifier_exporter = _load_script("modifier_export_hashes", "export_event_modifier_scope_review.py")
    builder = _load_script("catalog_builder_hashes", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "modifier.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), queue
    )
    accepted_queue = _accepted_modifier_review_queue(queue)
    rows = _read_csv(accepted_queue)
    rows[0]["basis"] += " tampered"
    with pytest.raises(ValueError, match="evidence_hash|hash|content"):
        builder.validate_modifier_review_rows(
            rows,
            project_root=ROOT,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


@pytest.mark.parametrize(
    "reviewer_id",
    INVALID_REVIEWER_IDS,
)
def test_modifier_approval_requires_canonical_human_reviewer_id(
    tmp_path: Path, reviewer_id: str
) -> None:
    exporter = _load_script("modifier_export_reviewer_gate", "export_event_modifier_scope_review.py")
    builder = _load_script("catalog_builder_reviewer_gate", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "modifier.csv"
    exporter.write_modifier_review_queue(exporter.build_modifier_review_rows(ROOT), queue)
    accepted = _read_csv(_accepted_modifier_review_queue(queue))
    for row in accepted:
        row["reviewer_id"] = reviewer_id
    with pytest.raises(ValueError, match="reviewer|human|identity"):
        builder.validate_modifier_review_rows(
            accepted,
            project_root=ROOT,
            input_origin="REAL_PROVIDER",
        )


@pytest.mark.parametrize(
    "reviewer_id",
    INVALID_REVIEWER_IDS,
)
def test_actor_approval_requires_canonical_human_reviewer_id(
    tmp_path: Path, reviewer_id: str
) -> None:
    exporter = _load_script("actor_export_reviewer_gate", "export_event_actor_effect_review.py")
    builder = _load_script("actor_builder_reviewer_gate", "build_event_tag_catalog_v1.py")
    queue = tmp_path / "actor.csv"
    exporter.write_actor_review_queue(exporter.build_actor_review_rows(ROOT), queue)
    accepted = _read_csv(_accepted_actor_review(queue))
    for row in accepted:
        row["reviewer_id"] = reviewer_id
    with pytest.raises(ValueError, match="reviewer|human|identity"):
        builder.validate_actor_effect_rows(
            accepted,
            project_root=ROOT,
            input_origin="REAL_PROVIDER",
        )


@pytest.mark.parametrize(
    "reviewer_id",
    INVALID_REVIEWER_IDS,
)
def test_recall_approval_requires_canonical_human_reviewer_id(
    tmp_path: Path, reviewer_id: str
) -> None:
    builder = _load_script("catalog_builder_recall_reviewer_gate", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    payload = json.loads(recall.read_text(encoding="utf-8"))
    payload["reviewer_id"] = reviewer_id
    payload["origin"] = "REAL_PROVIDER"
    recall.write_bytes(canonical_json_bytes(payload))
    with pytest.raises(ValueError, match="reviewer|human|identity"):
        builder.build_event_discovery_queries(
            ROOT,
            recall_corpus=recall,
            input_origin="REAL_PROVIDER",
        )


def test_recall_acceptance_requires_full_human_review_approval(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_recall_approval", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    rules = {
        rule_id: {
            "positive": [
                candidate["rule_clauses"][rule_id][1].split(":", 1)[1].split("|", 1)[0]
            ],
            "near_negative": [
                {"text": "synthetic negative", "expected_outcome": "REVIEW_ONLY"}
            ],
        }
        for rule_id in candidate["rule_clauses"]
    }
    incomplete = tmp_path / "accepted_recall_without_approval.json"
    incomplete.write_text(
        json.dumps({"origin": "SYNTHETIC_TEST", "review_status": "ACCEPTED", "rules": rules}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="reviewer|rubric|evidence|approval"):
        builder.build_event_discovery_queries(ROOT, recall_corpus=incomplete)

    complete = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    accepted_payload = json.loads(complete.read_text(encoding="utf-8"))
    first_rule = next(iter(accepted_payload["rules"]))
    accepted_payload["rules"][first_rule]["positive"].append("tampered content")
    complete.write_bytes(canonical_json_bytes(accepted_payload))
    with pytest.raises(ValueError, match="hash|reviewed content|evidence"):
        builder.build_event_discovery_queries(
            ROOT,
            recall_corpus=complete,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_recall_requires_every_positive_example_to_match_its_rule_queries(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder_recall_positive_gate", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    payload = json.loads(recall.read_text(encoding="utf-8"))
    rule_id = next(iter(payload["rules"]))
    payload["rules"][rule_id]["positive"].append("unrelated-positive-token")
    reviewed_corpus_sha256, rubric_hash, evidence_hash = _recall_hashes(payload["rules"])
    payload["reviewed_corpus_sha256"] = reviewed_corpus_sha256
    payload["rubric_hash"] = rubric_hash
    payload["evidence_hash"] = evidence_hash
    recall.write_bytes(canonical_json_bytes(payload))
    with pytest.raises(ValueError, match="positive|recall|query"):
        builder.build_event_discovery_queries(
            ROOT,
            recall_corpus=recall,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_recall_near_negative_contract_forbids_automatic_event_conclusion(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder_recall_negative_gate", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    payload = json.loads(recall.read_text(encoding="utf-8"))
    rule_id = next(iter(payload["rules"]))
    payload["rules"][rule_id]["near_negative"] = [
        {"text": "synthetic negative", "expected_outcome": "REVIEW_ONLY"},
        {"text": "unsafe automatic match", "expected_outcome": "AUTO_ELIGIBILITY"},
    ]
    reviewed_corpus_sha256, rubric_hash, evidence_hash = _recall_hashes(payload["rules"])
    payload["reviewed_corpus_sha256"] = reviewed_corpus_sha256
    payload["rubric_hash"] = rubric_hash
    payload["evidence_hash"] = evidence_hash
    recall.write_bytes(canonical_json_bytes(payload))
    with pytest.raises(ValueError, match="near.?negative|REVIEW|automatic"):
        builder.build_event_discovery_queries(
            ROOT,
            recall_corpus=recall,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_recall_rejects_non_object_rule_entries(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_recall_entry_shape", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    payload = json.loads(recall.read_text(encoding="utf-8"))
    rule_id = next(iter(payload["rules"]))
    payload["rules"][rule_id] = ["not an object"]
    reviewed_corpus_sha256, rubric_hash, evidence_hash = _recall_hashes(payload["rules"])
    payload["reviewed_corpus_sha256"] = reviewed_corpus_sha256
    payload["rubric_hash"] = rubric_hash
    payload["evidence_hash"] = evidence_hash
    recall.write_bytes(canonical_json_bytes(payload))
    with pytest.raises(ValueError, match="rule entry|object"):
        builder.build_event_discovery_queries(
            ROOT,
            recall_corpus=recall,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_r020_combines_rule_event_modifiers_with_effect_stock_predicates(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_r020", "build_event_tag_catalog_v1.py")
    modifier_exporter = _load_script("modifier_export_r020", "export_event_modifier_scope_review.py")
    queue = tmp_path / "modifier.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), queue
    )
    formal = _accepted_modifier_review(queue)
    _, effects = builder.build_rule_and_effect_rows(
        ROOT,
        modifier_scope_path=formal,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    by_id = {row["effect_id"]: row for row in effects}
    aerospace = by_id["R020::propagated::PT.IND.AEROSPACE_DEFENSE"]
    energy = by_id["R020::propagated::PT.SEC.ENERGY"]
    assert aerospace["event_required_modifiers"] == "credibility;sanctions"
    assert aerospace["stock_exposure_predicates"] == "procurement_backlog"
    assert aerospace["direction_prior"] == "NEGATIVE"
    assert aerospace["direction_basis"] == "research_text_override"
    assert aerospace["activation_policy"] == "modifier_confirmed"
    assert aerospace["modifier_basis"] == "effect_specific_reviewed_mapping"
    assert energy["event_required_modifiers"] == "credibility;sanctions"
    assert energy["stock_exposure_predicates"] == "supply_restoration"
    assert energy["direction_prior"] == "NEGATIVE"
    assert energy["direction_basis"] == "research_text_override"
    assert energy["activation_policy"] == "modifier_confirmed"
    assert energy["modifier_basis"] == "effect_specific_reviewed_mapping"


def test_staging_is_strictly_read_back_before_publication(tmp_path: Path, monkeypatch) -> None:
    builder = _load_script("catalog_builder_staging_readback", "build_event_tag_catalog_v1.py")
    original_loader = builder.load_event_rule_catalog
    observed: list[Path] = []

    def recording_loader(manifest_path, *, catalog_paths, **kwargs):
        observed.append(Path(manifest_path).parent)
        return original_loader(manifest_path, catalog_paths=catalog_paths, **kwargs)

    monkeypatch.setattr(builder, "load_event_rule_catalog", recording_loader)
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_readback")
    assert output.is_dir()
    assert observed and all(path.name.startswith(".event-tag-catalog.staging-") for path in observed)


def test_failed_staging_validation_publishes_nothing(tmp_path: Path, monkeypatch) -> None:
    builder = _load_script("catalog_builder_failed_readback", "build_event_tag_catalog_v1.py")

    def reject_staging(*args, **kwargs):
        raise ValueError("strict staging readback rejected")

    monkeypatch.setattr(builder, "load_event_rule_catalog", reject_staging)
    with pytest.raises(ValueError, match="staging readback"):
        # Inputs are not reached semantically because this test replaces the
        # strict staging gate after deterministic artifact construction.
        _build_synthetic_catalog(tmp_path, builder, "catalog_failed_readback")
    assert not (tmp_path / "catalog_failed_readback").exists()
    assert not list(tmp_path.glob(".event-tag-catalog.staging-*"))


def test_loader_requires_bundle_local_files_and_release_basename(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_bundle", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_bundle")
    manifest = output / "event_tag_manifest_v1.json"
    paths = _catalog_paths(output)

    external = tmp_path / "external_bundle"
    external.mkdir()
    external_paths = {}
    for key, path in paths.items():
        copy = external / path.name
        shutil.copyfile(path, copy)
        external_paths[key] = copy
    with pytest.raises(ValueError, match="bundle|beside|local"):
        builder.load_event_rule_catalog(
            manifest,
            catalog_paths=external_paths,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )

    wrong_release = tmp_path / "wrong-release-basename"
    shutil.copytree(output, wrong_release)
    wrong_manifest = wrong_release / manifest.name
    with pytest.raises(ValueError, match="basename|release|catalog_release_id"):
        builder.load_event_rule_catalog(
            wrong_manifest,
            catalog_paths=_catalog_paths(wrong_release),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )


def test_synthetic_catalog_has_distinct_version_and_formal_loader_rejects_it(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder_synthetic_version", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_synthetic_version")
    manifest = json.loads((output / "event_tag_manifest_v1.json").read_text(encoding="utf-8"))
    assert manifest["catalog_version"] == "event-tag-catalog-v1-synthetic-test"
    with pytest.raises(ValueError, match="version|synthetic|formal"):
        builder.load_event_rule_catalog(
            output / "event_tag_manifest_v1.json",
            catalog_paths=_catalog_paths(output),
            enforce_release_basename=False,
        )


def test_synthetic_loader_rejects_formal_version_relabeling(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_synthetic_version_relabel", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_synthetic_version_relabel")
    manifest_path = output / "event_tag_manifest_v1.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["catalog_version"] = "event-tag-catalog-v1"
    manifest_path.write_bytes(canonical_json_bytes(manifest))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="version|synthetic|origin"):
        builder.load_event_rule_catalog(
            manifest_path,
            catalog_paths=_catalog_paths(output),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )


def test_formal_loader_rejects_manifest_only_relabeling_of_synthetic_content(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder_embedded_synthetic_marker", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_embedded_marker")
    manifest_path = output / "event_tag_manifest_v1.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["catalog_version"] = "event-tag-catalog-v1"
    manifest_path.write_bytes(canonical_json_bytes(manifest))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="synthetic|marker|content"):
        builder.load_event_rule_catalog(
            manifest_path,
            catalog_paths=_catalog_paths(output),
            enforce_release_basename=False,
        )


def test_synthetic_bundle_embeds_exact_markers_in_all_generated_rows_and_query_schema(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder_embedded_marker_contract", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_embedded_marker_contract")
    rules = _read_csv(output / "event_tag_rules_v1.csv")
    effects = _read_csv(output / "event_tag_effects_v1.csv")
    actors = _read_csv(output / "event_actor_effects_v1.csv")
    query = json.loads((output / "event_discovery_queries_v1.json").read_text(encoding="utf-8"))
    assert all(row["implementation_status"] == "SYNTHETIC_TEST" for row in rules)
    assert all(row["source_dataset"] == "SYNTHETIC_TEST" for row in rules)
    assert all(row["implementation_status"] == "SYNTHETIC_TEST" for row in effects)
    assert all(row["implementation_status"] == "SYNTHETIC_TEST" for row in actors)
    assert query["schema_version"] == "event-discovery-query-catalog-v1-synthetic-test"


def test_formal_release_path_rejects_synthetic_inputs_even_with_marker_filename(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_formal_synthetic_gate", "build_event_tag_catalog_v1.py")
    modifier_exporter = _load_script("modifier_export_formal_synthetic_gate", "export_event_modifier_scope_review.py")
    actor_exporter = _load_script("actor_export_formal_synthetic_gate", "export_event_actor_effect_review.py")
    modifier_queue = tmp_path / "modifier.csv"
    actor_queue = tmp_path / "actor.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), modifier_queue
    )
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), actor_queue
    )
    modifier_review = _accepted_modifier_review(modifier_queue)
    actor_review = _accepted_actor_review(actor_queue)
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    release_root = tmp_path / "formal_releases"
    with pytest.raises(ValueError, match="formal release|synthetic"):
        builder.generate_catalog(
            ROOT,
            modifier_scope_path=tmp_path / "SYNTHETIC_TEST_modifier_scope.csv",
            actor_effect_review_path=actor_review,
            release_root=release_root,
            recall_corpus=recall,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
        )
    assert not release_root.exists()

def test_loader_recomputes_conservative_grade_and_automation_policy(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_policy", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_policy")
    effects_path = output / "event_tag_effects_v1.csv"
    effects = _read_csv(effects_path)
    effects[0]["automation_policy"] = "AUTO_ELIGIBILITY"
    _write_csv(effects_path, effects, list(effects[0]))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="evidence_grade|automation|policy"):
        builder.load_event_rule_catalog(
            output / "event_tag_manifest_v1.json",
            catalog_paths=_catalog_paths(output),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )


def test_loader_enforces_frozen_actor_semantics_and_exact_queries(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder_invariants", "build_event_tag_catalog_v1.py")
    output = _build_synthetic_catalog(tmp_path, builder, "catalog_invariants")
    actor_path = output / "event_actor_effects_v1.csv"
    actor_rows = _read_csv(actor_path)
    for row in actor_rows:
        if row["rule_id"] == "R047":
            row["direction_prior"] = "POSITIVE"
            break
    else:  # pragma: no cover - fixture must include R047
        raise AssertionError("R047 actor row missing")
    _write_csv(actor_path, actor_rows, list(actor_rows[0]))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="R047|direction|actor"):
        builder.load_event_rule_catalog(
            output / "event_tag_manifest_v1.json",
            catalog_paths=_catalog_paths(output),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )

    output = _build_synthetic_catalog(tmp_path, builder, "catalog_query_rule_set")
    query_path = output / "event_discovery_queries_v1.json"
    query = json.loads(query_path.read_text(encoding="utf-8"))
    removed_rule_id = next(iter(query["rule_query_mapping"]))
    del query["rule_query_mapping"][removed_rule_id]
    del query["rule_clauses"][removed_rule_id]
    query["catalog_hash"] = canonical_sha256(
        {key: query[key] for key in query if key != "catalog_hash"}
    )
    query_path.write_bytes(canonical_json_bytes(query))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="rule set|exact|mapping|clause"):
        builder.load_event_rule_catalog(
            output / "event_tag_manifest_v1.json",
            catalog_paths=_catalog_paths(output),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )

    output = _build_synthetic_catalog(tmp_path, builder, "catalog_query_contract")
    query_path = output / "event_discovery_queries_v1.json"
    query = json.loads(query_path.read_text(encoding="utf-8"))
    query["definitions"][0]["query_text"] = "(tampered query)"
    query_path.write_bytes(canonical_json_bytes(query))
    _refresh_manifest(output)
    with pytest.raises(ValueError, match="query|definition|family|mapping|clause"):
        builder.load_event_rule_catalog(
            output / "event_tag_manifest_v1.json",
            catalog_paths=_catalog_paths(output),
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )


def test_discovery_catalog_has_twelve_queries_and_recall_gate(tmp_path: Path) -> None:
    builder = _load_script("catalog_builder", "build_event_tag_catalog_v1.py")
    candidate = builder.build_event_discovery_queries(ROOT, recall_corpus=None)

    assert candidate["schema_version"] == "event-discovery-query-catalog-v1"
    assert len(candidate["definitions"]) == 12
    assert all(len(row["query_text"].encode("utf-8")) <= 500 for row in candidate["definitions"])
    assert all(candidate["rule_query_mapping"].get(rule_id) for rule_id in candidate["rule_clauses"])

    corpus = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate)
    accepted = builder.build_event_discovery_queries(
        ROOT,
        recall_corpus=corpus,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    assert accepted["recall_corpus_sha256"] == hashlib.sha256(corpus.read_bytes()).hexdigest()
    assert accepted["catalog_hash"]


def test_two_empty_directories_generate_byte_identical_catalogs_and_loader_is_explicit(
    tmp_path: Path,
) -> None:
    builder = _load_script("catalog_builder", "build_event_tag_catalog_v1.py")
    modifier_exporter = _load_script("modifier_export", "export_event_modifier_scope_review.py")
    actor_exporter = _load_script("actor_export", "export_event_actor_effect_review.py")
    modifier_queue = tmp_path / "modifier.csv"
    actor_queue = tmp_path / "actor.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), modifier_queue
    )
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), actor_queue
    )
    modifier_review = _accepted_modifier_review(modifier_queue)
    actor_review = _accepted_actor_review(actor_queue)
    output_a = tmp_path / "catalog_a"
    output_b = tmp_path / "catalog_b"
    candidate_queries = builder.build_event_discovery_queries(ROOT, recall_corpus=None)
    recall_corpus = _accepted_recall_corpus(tmp_path / "accepted_recall.json", candidate_queries)

    builder.generate_catalog(
        ROOT,
        modifier_scope_path=modifier_review,
        actor_effect_review_path=actor_review,
        output_dir=output_a,
        recall_corpus=recall_corpus,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )
    builder.generate_catalog(
        ROOT,
        modifier_scope_path=modifier_review,
        actor_effect_review_path=actor_review,
        output_dir=output_b,
        recall_corpus=recall_corpus,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
    )

    files_a = sorted(p.relative_to(output_a) for p in output_a.iterdir())
    files_b = sorted(p.relative_to(output_b) for p in output_b.iterdir())
    assert files_a == files_b
    assert all((output_a / rel).read_bytes() == (output_b / rel).read_bytes() for rel in files_a)

    manifest = output_a / "event_tag_manifest_v1.json"
    paths = {
        "event_tag_rules": output_a / "event_tag_rules_v1.csv",
        "event_tag_effects": output_a / "event_tag_effects_v1.csv",
        "event_actor_effects": output_a / "event_actor_effects_v1.csv",
        "event_tag_sources": output_a / "event_tag_sources_v1.csv",
        "event_discovery_queries": output_a / "event_discovery_queries_v1.json",
    }
    catalog = builder.load_event_rule_catalog(
        manifest,
        catalog_paths=paths,
        allow_synthetic_test=True,
        input_origin="SYNTHETIC_TEST",
        enforce_release_basename=False,
    )
    assert len(catalog.rules) == 152
    assert len(catalog.effects) == 522
    assert len(catalog.actor_effects) == 63
    assert len(catalog.sources) == 84
    assert len(catalog.discovery_queries.definitions) == 12

    paths["event_tag_effects"].write_bytes(paths["event_tag_effects"].read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA|hash|manifest"):
        builder.load_event_rule_catalog(
            manifest,
            catalog_paths=paths,
            allow_synthetic_test=True,
            input_origin="SYNTHETIC_TEST",
            enforce_release_basename=False,
        )


def test_whole_directory_publish_is_no_clobber(tmp_path: Path) -> None:
    from pulsestock.news.event_rule_catalog import publish_catalog_directory

    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    destination = tmp_path / "release"
    publish_catalog_directory(first, destination)
    with pytest.raises(NoClobberRenameError):
        publish_catalog_directory(second, destination)
    assert destination.is_dir()
    assert second.exists()


def test_concurrent_same_release_writers_have_one_winner_and_identical_bytes(tmp_path: Path) -> None:
    from pulsestock.news.event_rule_catalog import publish_catalog_directory

    first = tmp_path / "stage-first"
    second = tmp_path / "stage-second"
    first.mkdir()
    second.mkdir()
    (first / "payload.bin").write_bytes(b"same-release-bytes")
    (second / "payload.bin").write_bytes(b"same-release-bytes")
    destination = tmp_path / "same-release"

    def publish(stage: Path):
        try:
            return ("won", publish_catalog_directory(stage, destination))
        except NoClobberRenameError:
            return ("lost", None)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, (first, second)))
    assert sorted(result[0] for result in results) == ["lost", "won"]
    assert (destination / "payload.bin").read_bytes() == b"same-release-bytes"


def test_candidate_outputs_are_pending_and_formal_data_news_paths_are_untouched(tmp_path: Path) -> None:
    modifier_exporter = _load_script("modifier_export", "export_event_modifier_scope_review.py")
    actor_exporter = _load_script("actor_export", "export_event_actor_effect_review.py")
    modifier_output = tmp_path / "event_modifier_scope_review.csv"
    actor_output = tmp_path / "event_actor_effect_review_queue.csv"
    modifier_exporter.write_modifier_review_queue(
        modifier_exporter.build_modifier_review_rows(ROOT), modifier_output
    )
    actor_exporter.write_actor_review_queue(
        actor_exporter.build_actor_review_rows(ROOT), actor_output
    )

    assert not (ROOT / "data/news/event_modifier_scope_v1.csv").exists()
    assert not (ROOT / "data/news/event_actor_effect_review_v1.csv").exists()
    assert not (ROOT / "data/news/releases").exists()
    assert modifier_output.exists() and actor_output.exists()
