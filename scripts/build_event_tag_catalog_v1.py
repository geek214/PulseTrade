"""Generate and validate the deterministic U03 event-tag catalog."""

from __future__ import annotations

import argparse
import csv
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping

try:
    from pulsestock.news.event_rule_catalog import (
        ACTOR_COLUMNS,
        ACTOR_REVIEW_COLUMNS,
        CATALOG_VERSION,
        INPUT_ORIGINS,
        SYNTHETIC_CONTENT_MARKER,
        SYNTHETIC_CATALOG_VERSION,
        EFFECT_COLUMNS,
        FORMAL_MODIFIER_REVIEW_COLUMNS,
        MANIFEST_KEYS,
        RULE_COLUMNS,
        SOURCE_COLUMNS,
        CatalogValidationError,
        build_discovery_queries as _build_discovery_queries,
        build_effect_rows,
        build_rule_rows,
        build_source_rows,
        canonical_json_bytes,
        expected_actor_occurrences,
        file_sha256,
        load_event_rule_catalog,
        publish_catalog_directory,
        validate_actor_review_rows as _validate_actor_review_rows,
        validate_modifier_review_rows as _validate_modifier_review_rows,
        write_event_discovery_queries,
    )
except ModuleNotFoundError:  # pragma: no cover - direct script execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from pulsestock.news.event_rule_catalog import (  # type: ignore[no-redef]
        ACTOR_COLUMNS,
        ACTOR_REVIEW_COLUMNS,
        CATALOG_VERSION,
        INPUT_ORIGINS,
        SYNTHETIC_CONTENT_MARKER,
        SYNTHETIC_CATALOG_VERSION,
        EFFECT_COLUMNS,
        FORMAL_MODIFIER_REVIEW_COLUMNS,
        MANIFEST_KEYS,
        RULE_COLUMNS,
        SOURCE_COLUMNS,
        CatalogValidationError,
        build_discovery_queries as _build_discovery_queries,
        build_effect_rows,
        build_rule_rows,
        build_source_rows,
        canonical_json_bytes,
        expected_actor_occurrences,
        file_sha256,
        load_event_rule_catalog,
        publish_catalog_directory,
        validate_actor_review_rows as _validate_actor_review_rows,
        validate_modifier_review_rows as _validate_modifier_review_rows,
        write_event_discovery_queries,
    )

from pulsestock.news.event_rule_catalog import (
    ACTOR_SELECTOR_TO_ROLES,
    CORPORATE_OVERRIDE_RULES,
    RESEARCH_BASIS_RELATIVE,
    TAXONOMY_RELATIVE,
    canonical_sha256,
)


def _read(path: str | Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    source = Path(path)
    with source.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != columns:
            raise CatalogValidationError(f"{source.name} columns are not exact")
        return [dict(row) for row in reader]


def _write(path: Path, rows: list[Mapping[str, Any]], columns: tuple[str, ...]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows({key: str(row.get(key, "")) for key in columns} for row in rows)


def validate_modifier_review_rows(
    rows: list[Mapping[str, str]],
    *,
    project_root: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    return _validate_modifier_review_rows(
        rows,
        project_root=project_root,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )


def validate_actor_effect_rows(
    rows: list[Mapping[str, str]],
    *,
    project_root: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    return _validate_actor_review_rows(
        rows,
        project_root=project_root,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )


def _load_modifier_review(
    path: str | Path,
    project_root: str | Path,
    *,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    source = Path(path)
    with source.open(encoding="utf-8-sig", newline="") as handle:
        columns = tuple(csv.DictReader(handle).fieldnames or ())
    if columns != FORMAL_MODIFIER_REVIEW_COLUMNS:
        raise CatalogValidationError(
            f"{source.name} is not the exact formal 11-column modifier review schema"
        )
    return validate_modifier_review_rows(
        _read(path, columns),
        project_root=project_root,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )


def _load_actor_review(
    path: str | Path,
    project_root: str | Path,
    *,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    return validate_actor_effect_rows(
        _read(path, ACTOR_REVIEW_COLUMNS),
        project_root=project_root,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )


def build_rule_and_effect_rows(
    project_root: str | Path,
    *,
    modifier_scope_path: str | Path,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    modifier_rows = _load_modifier_review(
        modifier_scope_path,
        project_root,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )
    return (
        build_rule_rows(
            project_root,
            modifier_scope_rows=modifier_rows,
            input_origin=input_origin,
        ),
        build_effect_rows(
            project_root,
            modifier_scope_rows=modifier_rows,
            input_origin=input_origin,
        ),
    )


def _grade(rule_grade: str, evidence_grade: str) -> str:
    order = {"A": 0, "B": 1, "C": 2, "UNSPECIFIED": 3}
    return max((rule_grade, evidence_grade), key=lambda value: order.get(value, 99))


def build_actor_effect_rows(
    project_root: str | Path,
    actor_effect_review_path: str | Path | list[Mapping[str, str]],
    *,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> list[dict[str, str]]:
    if isinstance(actor_effect_review_path, list):
        review_rows = validate_actor_effect_rows(
            actor_effect_review_path,
            project_root=project_root,
            allow_synthetic_test=allow_synthetic_test,
            input_origin=input_origin,
        )
    else:
        review_rows = _load_actor_review(
            actor_effect_review_path,
            project_root,
            allow_synthetic_test=allow_synthetic_test,
            input_origin=input_origin,
        )
    sources = {row["source_id"]: row for row in build_source_rows(project_root)}
    result: list[dict[str, str]] = []
    for row in review_rows:
        role = row["actor_role"]
        actor_effect_id = f"{row['rule_id']}::actor::{row['selector']}::{role}"
        grade = _grade(row["evidence_grade"], max((sources[source]["evidence_grade"] for source in row["evidence_ids"].split(";") if source), default="UNSPECIFIED", key=lambda value: {"A": 0, "B": 1, "C": 2, "UNSPECIFIED": 3}.get(value, 99)))
        policy = row["automation_policy"]
        if grade not in {"A", "B"} and policy != "REVIEW_ONLY":
            raise CatalogValidationError("actor effect with non-ACCEPTED evidence cannot be AUTO_ELIGIBILITY")
        result.append({
            "actor_effect_id": actor_effect_id,
            "rule_id": row["rule_id"],
            "selector": row["selector"],
            "actor_role": role,
            "direction_prior": row["direction_prior"],
            "direction_basis": row["direction_basis"],
            "activation_policy": row["activation_policy"],
            "event_required_modifiers": row["event_required_modifiers"],
            "stock_exposure_predicates": row["stock_exposure_predicates"],
            "selector_group_id": row["selector_group_id"],
            "selector_cardinality": row["selector_cardinality"],
            "relationship_requirement": row["relationship_requirement"],
            "evidence_ids": row["evidence_ids"],
            "evidence_grade": grade,
            "automation_policy": policy,
            "implementation_status": row["implementation_status"],
        })
    result.sort(key=lambda row: row["actor_effect_id"])
    if len(result) != 63 or len({row["actor_effect_id"] for row in result}) != 63:
        raise CatalogValidationError("actor effects must contain 63 unique identities")
    if input_origin == "SYNTHETIC_TEST":
        for row in result:
            row["implementation_status"] = SYNTHETIC_CONTENT_MARKER
    return result


def build_event_discovery_queries(
    project_root: str | Path,
    *,
    recall_corpus: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> dict[str, Any]:
    return _build_discovery_queries(
        project_root,
        recall_corpus=recall_corpus,
        allow_candidate=recall_corpus is None,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )


def write_event_tag_manifest(
    output_dir: str | Path,
    *,
    project_root: str | Path,
    modifier_scope_path: str | Path,
    actor_effect_review_path: str | Path,
    rules: list[Mapping[str, str]],
    effects: list[Mapping[str, str]],
    actor_effects: list[Mapping[str, str]],
    sources: list[Mapping[str, str]],
    discovery_queries_path: str | Path,
    input_origin: str = "REAL_PROVIDER",
) -> Path:
    output = Path(output_dir)
    if input_origin not in INPUT_ORIGINS:
        raise CatalogValidationError("manifest input origin is unknown")
    taxonomy_paths = [Path(project_root) / relative for relative in TAXONOMY_RELATIVE]
    taxonomy_sets = _taxonomy_counts(project_root)
    if taxonomy_sets != (11, 118, 14, 43):
        raise CatalogValidationError("taxonomy counts must be 11/118/14/43")
    referenced = set()
    for row in [*rules, *effects, *actor_effects]:
        referenced.update(value for value in str(row.get("evidence_ids", "")).split(";") if value)
    manifest: dict[str, Any] = {
        "catalog_version": (
            SYNTHETIC_CATALOG_VERSION
            if input_origin == "SYNTHETIC_TEST"
            else CATALOG_VERSION
        ),
        "catalog_release_id": "",
        "rule_count": len(rules),
        "effect_count": len(effects),
        "actor_effect_count": len(actor_effects),
        "source_count": len(sources),
        "referenced_source_count": len(referenced),
        "discovery_query_count": len(json.loads(Path(discovery_queries_path).read_text(encoding="utf-8"))["definitions"]),
        "sector_count": taxonomy_sets[0],
        "industry_count": taxonomy_sets[1],
        "theme_count": taxonomy_sets[2],
        "value_chain_stage_count": taxonomy_sets[3],
        "rules_sha256": file_sha256(output / "event_tag_rules_v1.csv"),
        "effects_sha256": file_sha256(output / "event_tag_effects_v1.csv"),
        "actor_effects_sha256": file_sha256(output / "event_actor_effects_v1.csv"),
        "sources_sha256": file_sha256(output / "event_tag_sources_v1.csv"),
        "modifier_scope_sha256": file_sha256(modifier_scope_path),
        "actor_effect_review_sha256": file_sha256(actor_effect_review_path),
        "discovery_queries_sha256": file_sha256(discovery_queries_path),
        "industry_taxonomy_sha256": file_sha256(taxonomy_paths[0]),
        "theme_taxonomy_sha256": file_sha256(taxonomy_paths[1]),
        "value_chain_taxonomy_sha256": file_sha256(taxonomy_paths[2]),
        "research_inputs": {relative: file_sha256(Path(project_root) / relative) for relative in RESEARCH_BASIS_RELATIVE},
        "taxonomy_inputs": {relative: file_sha256(Path(project_root) / relative) for relative in TAXONOMY_RELATIVE},
    }
    manifest["catalog_release_id"] = canonical_sha256({key: manifest[key] for key in MANIFEST_KEYS if key != "catalog_release_id"})
    target = output / "event_tag_manifest_v1.json"
    target.write_bytes(canonical_json_bytes(manifest))
    return target


def _taxonomy_counts(project_root: str | Path) -> tuple[int, int, int, int]:
    # Keep this small helper independent of the project's broader taxonomy loader.
    import yaml

    root = Path(project_root)
    industry = yaml.safe_load((root / TAXONOMY_RELATIVE[0]).read_text(encoding="utf-8"))
    theme = yaml.safe_load((root / TAXONOMY_RELATIVE[1]).read_text(encoding="utf-8"))
    value_chain = yaml.safe_load((root / TAXONOMY_RELATIVE[2]).read_text(encoding="utf-8"))
    return (
        len(industry["sectors"]),
        sum(len(item["industries"]) for item in industry["sectors"]),
        len(theme["themes"]),
        sum(len(item["stages"]) for item in value_chain["value_chains"]),
    )


def _candidate_recall_payload(query_payload: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "artifact_status": "PENDING",
        "origin": "RESEARCH_DERIVED_CANDIDATE",
        "approved": False,
        "reviewer_id": "",
        "review_status": "PENDING",
        "catalog": dict(query_payload),
    }


def generate_catalog(
    project_root: str | Path,
    *,
    modifier_scope_path: str | Path,
    actor_effect_review_path: str | Path,
    output_dir: str | Path | None = None,
    release_root: str | Path | None = None,
    exclusive_publish: bool = False,
    recall_corpus: str | Path | None = None,
    allow_synthetic_test: bool = False,
    input_origin: str = "REAL_PROVIDER",
) -> Path:
    """Generate a complete catalog into one no-clobber directory."""

    if output_dir is None and release_root is None:
        raise ValueError("output_dir or release_root is required")
    if output_dir is not None and release_root is not None:
        raise ValueError("output_dir and release_root are mutually exclusive")
    if release_root is not None and (allow_synthetic_test or input_origin != "REAL_PROVIDER"):
        raise CatalogValidationError("formal release path rejects synthetic input origin")
    rules, effects = build_rule_and_effect_rows(
        project_root,
        modifier_scope_path=modifier_scope_path,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )
    actor_effects = build_actor_effect_rows(
        project_root,
        actor_effect_review_path,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )
    sources = build_source_rows(project_root)
    query_payload = _build_discovery_queries(
        project_root,
        recall_corpus=recall_corpus,
        allow_candidate=False,
        allow_synthetic_test=allow_synthetic_test,
        input_origin=input_origin,
    )
    if output_dir is not None:
        final = Path(output_dir)
        parent = final.parent
    else:
        root = Path(release_root)
        root.mkdir(parents=True, exist_ok=True)
        final = None
        parent = root
    parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".event-tag-catalog.staging-", dir=parent))
    try:
        _write(stage / "event_tag_rules_v1.csv", rules, RULE_COLUMNS)
        _write(stage / "event_tag_effects_v1.csv", effects, EFFECT_COLUMNS)
        _write(stage / "event_actor_effects_v1.csv", actor_effects, ACTOR_COLUMNS)
        _write(stage / "event_tag_sources_v1.csv", sources, SOURCE_COLUMNS)
        query_path = stage / "event_discovery_queries_v1.json"
        write_event_discovery_queries(query_path, query_payload)
        manifest_path = write_event_tag_manifest(
            stage,
            project_root=project_root,
            modifier_scope_path=modifier_scope_path,
            actor_effect_review_path=actor_effect_review_path,
            rules=rules,
            effects=effects,
            actor_effects=actor_effects,
            sources=sources,
            discovery_queries_path=query_path,
            input_origin=input_origin,
        )
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        target = final if final is not None else Path(release_root) / manifest["catalog_release_id"]
        if exclusive_publish and final is not None:
            raise ValueError("exclusive_publish requires release_root")
        staged_paths = {
            "event_tag_rules": stage / "event_tag_rules_v1.csv",
            "event_tag_effects": stage / "event_tag_effects_v1.csv",
            "event_actor_effects": stage / "event_actor_effects_v1.csv",
            "event_tag_sources": stage / "event_tag_sources_v1.csv",
            "event_discovery_queries": stage / "event_discovery_queries_v1.json",
        }
        # Strictly read back every staged artifact before the directory rename.
        # The staging parent is intentionally not a release basename yet.
        load_event_rule_catalog(
            manifest_path,
            catalog_paths=staged_paths,
            allow_synthetic_test=allow_synthetic_test,
            input_origin=input_origin,
            enforce_release_basename=False,
        )
        for artifact in [*staged_paths.values(), manifest_path]:
            file_descriptor = os.open(str(artifact), os.O_RDWR)
            try:
                os.fsync(file_descriptor)
            finally:
                os.close(file_descriptor)
        try:
            directory_fd = os.open(str(stage), os.O_RDONLY)
        except OSError:
            directory_fd = None
        if directory_fd is not None:
            try:
                try:
                    os.fsync(directory_fd)
                except OSError:
                    # Windows directory handles may not support fsync; file
                    # durability remains enforced below and rename stays
                    # atomic/no-clobber.
                    pass
            finally:
                os.close(directory_fd)
        publish_catalog_directory(stage, target)
        try:
            parent_fd = os.open(str(parent), os.O_RDONLY)
        except OSError:
            parent_fd = None
        if parent_fd is not None:
            try:
                os.fsync(parent_fd)
            except OSError:
                # Windows directory handles may not support fsync even though
                # the individual staged files were durably synchronized.
                pass
            finally:
                os.close(parent_fd)
        return target
    except Exception:
        if stage.exists():
            shutil.rmtree(stage)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", required=True, type=Path)
    parser.add_argument("--modifier-scope", required=True, type=Path)
    parser.add_argument("--actor-effect-review", required=True, type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--release-root", type=Path)
    parser.add_argument("--exclusive-publish", action="store_true")
    parser.add_argument("--recall-corpus", type=Path)
    parser.add_argument("--candidate-discovery-output", type=Path)
    parser.add_argument("--allow-synthetic-test", action="store_true")
    parser.add_argument("--input-origin", choices=("REAL_PROVIDER", "SYNTHETIC_TEST"), default="REAL_PROVIDER")
    args = parser.parse_args(argv)
    if args.candidate_discovery_output:
        payload = _build_discovery_queries(
            args.project_root,
            recall_corpus=None,
            allow_candidate=True,
            allow_synthetic_test=args.allow_synthetic_test,
            input_origin=args.input_origin,
        )
        target = args.candidate_discovery_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(canonical_json_bytes(_candidate_recall_payload(payload)))
        print(f"PENDING discovery recall candidate: {target}")
    if args.output_dir is not None or args.release_root is not None:
        target = generate_catalog(
            args.project_root,
            modifier_scope_path=args.modifier_scope,
            actor_effect_review_path=args.actor_effect_review,
            output_dir=args.output_dir,
            release_root=args.release_root,
            exclusive_publish=args.exclusive_publish,
            recall_corpus=args.recall_corpus,
            allow_synthetic_test=args.allow_synthetic_test,
            input_origin=args.input_origin,
        )
        print(f"generated event tag catalog: {target}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())


__all__ = [
    "build_actor_effect_rows",
    "build_event_discovery_queries",
    "build_rule_and_effect_rows",
    "generate_catalog",
    "load_event_rule_catalog",
    "validate_actor_effect_rows",
    "validate_modifier_review_rows",
    "write_event_tag_manifest",
]
