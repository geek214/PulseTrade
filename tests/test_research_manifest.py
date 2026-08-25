from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pytest

from pulsestock.research_manifest import (
    IDENTITY_SCHEMA_VERSION,
    ResearchManifest,
    TrackedArtifact,
    build_research_manifest,
    verify_research_manifest,
)


def _inputs(tmp_path: Path) -> dict[str, object]:
    files = {
        "active_catalog_manifest": tmp_path / "active-catalog.json",
        "canonical_catalog_artifact": tmp_path / "stock-pool.parquet",
        "ivv_membership_file": tmp_path / "ivv.csv",
        "model_artifact": tmp_path / "model.joblib",
    }
    prices = [tmp_path / "prices-a.parquet", tmp_path / "prices-b.parquet"]
    for index, path in enumerate([*files.values(), *prices]):
        assert isinstance(path, Path)
        path.write_bytes(f"artifact-{index}".encode("ascii"))
    return {
        **files,
        "canonical_catalog_release": "release-2026-08-23",
        "price_input_artifacts": prices,
        "feature_columns": ["momentum_20", "quality_score"],
        "research_config": {
            "model": {"horizon_days": 18, "weights": [0.6, 0.4]},
            "cost_bps": 40,
        },
        "evaluation_start": "2025-01-02",
        "evaluation_end": "2026-06-30",
    }


def _forge_self_consistent_manifest(
    manifest: ResearchManifest,
    **changes: object,
) -> ResearchManifest:
    tampered = replace(manifest, **changes)
    hashes = {
        artifact.role: artifact.sha256
        for artifact in tampered.artifacts
        if isinstance(artifact, TrackedArtifact)
    }
    payload = {
        "schema": tampered.identity_schema_version,
        "artifacts": [
            {
                "role": artifact.role,
                "identity_name": artifact.identity_name,
                "sha256": hashes[artifact.role],
            }
            for artifact in tampered.artifacts
        ],
        "canonical_catalog_release": tampered.canonical_catalog_release,
        "feature_columns": list(tampered.feature_columns),
        "research_config": tampered.normalized_config,
        "evaluation_start": tampered.evaluation_start,
        "evaluation_end": tampered.evaluation_end,
    }
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return replace(tampered, experiment_id=hashlib.sha256(encoded).hexdigest())


def test_same_immutable_inputs_have_same_id_despite_creation_time_and_mapping_order(
    tmp_path: Path,
):
    first_inputs = _inputs(tmp_path)
    second_inputs = deepcopy(first_inputs)
    second_inputs["research_config"] = {
        "cost_bps": 40,
        "model": {"weights": [0.6, 0.4], "horizon_days": 18},
    }

    first = build_research_manifest(
        **first_inputs,
        created_at_utc=datetime(2026, 8, 23, 1, tzinfo=timezone.utc),
    )
    second = build_research_manifest(
        **second_inputs,
        created_at_utc=datetime(2026, 8, 24, 9, tzinfo=timezone.utc),
    )

    assert first.experiment_id == second.experiment_id
    assert first.created_at_utc != second.created_at_utc


@pytest.mark.parametrize(
    "artifact_key,index",
    [
        ("active_catalog_manifest", None),
        ("canonical_catalog_artifact", None),
        ("ivv_membership_file", None),
        ("model_artifact", None),
        ("price_input_artifacts", 0),
        ("price_input_artifacts", 1),
    ],
)
def test_every_tracked_artifact_byte_change_changes_experiment_id(
    tmp_path: Path,
    artifact_key: str,
    index: int | None,
):
    inputs = _inputs(tmp_path)
    before = build_research_manifest(**inputs)
    value = inputs[artifact_key]
    path = value[index] if index is not None else value
    assert isinstance(path, Path)
    path.write_bytes(path.read_bytes() + b"-changed")

    after = build_research_manifest(**inputs)

    assert before.experiment_id != after.experiment_id


@pytest.mark.parametrize(
    "change",
    [
        {"feature_columns": ["quality_score", "momentum_20"]},
        {"research_config": {"model": {"horizon_days": 19}, "cost_bps": 40}},
        {"evaluation_start": "2025-01-03"},
        {"evaluation_end": "2026-06-29"},
        {"canonical_catalog_release": "release-2026-08-24"},
    ],
)
def test_structured_identity_change_changes_experiment_id(
    tmp_path: Path,
    change: dict[str, object],
):
    inputs = _inputs(tmp_path)
    before = build_research_manifest(**inputs)

    after = build_research_manifest(**{**inputs, **change})

    assert before.experiment_id != after.experiment_id


def test_build_fails_closed_for_missing_or_non_file_artifact(tmp_path: Path):
    inputs = _inputs(tmp_path)
    missing = tmp_path / "missing.parquet"
    with pytest.raises(FileNotFoundError):
        build_research_manifest(**{**inputs, "model_artifact": missing})

    directory = tmp_path / "directory"
    directory.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        build_research_manifest(**{**inputs, "model_artifact": directory})


def test_verification_fails_closed_for_tampered_and_missing_artifacts(tmp_path: Path):
    inputs = _inputs(tmp_path)
    manifest = build_research_manifest(**inputs)
    model_path = inputs["model_artifact"]
    assert isinstance(model_path, Path)
    model_path.write_bytes(b"tampered")

    tampered = verify_research_manifest(manifest)

    assert tampered["artifact:model_artifact"] is False
    assert tampered["artifact_hashes"] is False
    assert tampered["experiment_id"] is False
    assert tampered["verified"] is False
    assert all(type(value) is bool for value in tampered.values())

    model_path.unlink()
    missing = verify_research_manifest(manifest)
    assert missing["artifact:model_artifact"] is False
    assert missing["verified"] is False


def test_verification_rejects_tampered_stored_identity(tmp_path: Path):
    manifest = build_research_manifest(**_inputs(tmp_path))

    status = verify_research_manifest(replace(manifest, experiment_id="0" * 64))

    assert status["artifact_hashes"] is True
    assert status["experiment_id"] is False
    assert status["verified"] is False


def test_build_does_not_mutate_structured_inputs(tmp_path: Path):
    inputs = _inputs(tmp_path)
    features_before = deepcopy(inputs["feature_columns"])
    config_before = deepcopy(inputs["research_config"])
    prices_before = deepcopy(inputs["price_input_artifacts"])

    build_research_manifest(**inputs)

    assert inputs["feature_columns"] == features_before
    assert inputs["research_config"] == config_before
    assert inputs["price_input_artifacts"] == prices_before


def test_legitimate_token_budget_is_retained_and_changes_identity(tmp_path: Path):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{**inputs, "research_config": {"token_budget": 100, "cost_bps": 40}}
    )
    second = build_research_manifest(
        **{**inputs, "research_config": {"token_budget": 999, "cost_bps": 40}}
    )

    assert first.normalized_config["token_budget"] == 100
    assert second.normalized_config["token_budget"] == 999
    assert first.experiment_id != second.experiment_id


def test_actual_credential_fields_are_excluded_without_entering_identity(tmp_path: Path):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                "model": {"token_budget": 100},
                "credentials": {"api_key": "first-secret"},
                "api_token": "first-token",
            },
        }
    )
    second = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                "model": {"token_budget": 100},
                "credentials": {"api_key": "second-secret"},
                "api_token": "second-token",
            },
        }
    )

    assert "credentials" not in first.normalized_config
    assert first.experiment_id == second.experiment_id
    assert "first-secret" not in json.dumps(first.normalized_config)
    assert "first-token" not in json.dumps(first.normalized_config)


def test_absolute_config_input_paths_are_portable_across_machine_roots(tmp_path: Path):
    inputs = _inputs(tmp_path)
    host_a = build_research_manifest(
        **{**inputs, "research_config": {"data_path": r"C:\hostA\data\x.parquet"}}
    )
    host_b = build_research_manifest(
        **{**inputs, "research_config": {"data_path": r"D:\hostB\data\x.parquet"}}
    )

    assert host_a.normalized_config["data_path"] == "x.parquet"
    assert host_a.experiment_id == host_b.experiment_id


def test_config_path_string_and_path_object_have_identical_normalization(tmp_path: Path):
    inputs = _inputs(tmp_path)
    string_value = build_research_manifest(
        **{**inputs, "research_config": {"data_path": r"C:\hostA\data\x.parquet"}}
    )
    path_value = build_research_manifest(
        **{**inputs, "research_config": {"data_path": Path(r"C:\hostA\data\x.parquet")}}
    )

    assert string_value.normalized_config == path_value.normalized_config
    assert string_value.experiment_id == path_value.experiment_id


def test_mutable_results_directory_alias_is_excluded_but_input_path_is_retained(
    tmp_path: Path,
):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                "results_dir": r"C:\runA",
                "data_path": r"C:\hostA\data\x.parquet",
            },
        }
    )
    second = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                "results_dir": r"D:\runB",
                "data_path": r"D:\hostB\data\x.parquet",
            },
        }
    )

    assert "results_dir" not in first.normalized_config
    assert first.normalized_config["data_path"] == "x.parquet"
    assert first.experiment_id == second.experiment_id


@pytest.mark.parametrize(
    "host_a,host_b",
    [
        (r"C:\hostA\data\x.parquet", r"D:\hostB\data\x.parquet"),
        ("/hostA/data/x.parquet", "/hostB/data/x.parquet"),
        (r"\\hostA\share\data\x.parquet", r"\\hostB\share\data\x.parquet"),
    ],
)
def test_absolute_paths_are_value_normalized_for_unrecognized_config_keys(
    tmp_path: Path,
    host_a: str,
    host_b: str,
):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{**inputs, "research_config": {"training_source": host_a}}
    )
    second = build_research_manifest(
        **{**inputs, "research_config": {"training_source": host_b}}
    )

    assert first.normalized_config["training_source"] == "x.parquet"
    assert second.normalized_config["training_source"] == "x.parquet"
    assert first.experiment_id == second.experiment_id


def test_unrecognized_absolute_path_string_and_path_object_share_identity(
    tmp_path: Path,
):
    inputs = _inputs(tmp_path)
    string_value = build_research_manifest(
        **{
            **inputs,
            "research_config": {"training_source": r"C:\hostA\data\x.parquet"},
        }
    )
    path_value = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                "training_source": Path(r"D:\hostB\data\x.parquet")
            },
        }
    )
    different_leaf = build_research_manifest(
        **{
            **inputs,
            "research_config": {"training_source": r"E:\hostC\data\y.parquet"},
        }
    )

    assert string_value.normalized_config == path_value.normalized_config
    assert string_value.experiment_id == path_value.experiment_id
    assert string_value.experiment_id != different_leaf.experiment_id


@pytest.mark.parametrize(
    "locator_key",
    [
        "credential_path",
        "api_key_file",
        "prediction_output_dir",
        "access_token_file",
        "api_token_path",
        "oauth_token_file",
        "token_file",
        "refresh_token_value",
        "bearer_token_value",
    ],
)
def test_composable_credential_and_output_fields_are_excluded(
    tmp_path: Path,
    locator_key: str,
):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                locator_key: r"C:\hostA\private\first.value",
                "token_budget": 100,
                "research_input_mode": "point_in_time",
                "training_source": "fundamentals",
            },
        }
    )
    second = build_research_manifest(
        **{
            **inputs,
            "research_config": {
                locator_key: r"D:\hostB\private\second.value",
                "token_budget": 100,
                "research_input_mode": "point_in_time",
                "training_source": "fundamentals",
            },
        }
    )

    assert locator_key not in first.normalized_config
    assert first.normalized_config["token_budget"] == 100
    assert first.normalized_config["research_input_mode"] == "point_in_time"
    assert first.normalized_config["training_source"] == "fundamentals"
    assert first.experiment_id == second.experiment_id


@pytest.mark.parametrize(
    "key",
    ["token_budget", "tokenizer_file", "research_input_mode", "training_source"],
)
def test_research_semantic_parameters_remain_identity_inputs(tmp_path: Path, key: str):
    inputs = _inputs(tmp_path)
    first = build_research_manifest(
        **{**inputs, "research_config": {key: "first"}}
    )
    second = build_research_manifest(
        **{**inputs, "research_config": {key: "second"}}
    )

    assert first.normalized_config[key] == "first"
    assert second.normalized_config[key] == "second"
    assert first.experiment_id != second.experiment_id


def test_verifier_requires_exact_manifest_container_and_schema(tmp_path: Path):
    manifest = build_research_manifest(**_inputs(tmp_path))
    list_backed = _forge_self_consistent_manifest(
        manifest,
        artifacts=list(manifest.artifacts),
    )
    wrong_schema = _forge_self_consistent_manifest(
        manifest,
        identity_schema_version=IDENTITY_SCHEMA_VERSION + "-tampered",
    )

    for value in (object(), list_backed, wrong_schema):
        status = verify_research_manifest(value)
        assert status["verified"] is False
        assert status["structure"] is False
        assert all(type(item) is bool for item in status.values())


def test_verifier_rejects_malformed_tuple_member_without_raising(tmp_path: Path):
    manifest = build_research_manifest(**_inputs(tmp_path))
    malformed = replace(manifest, artifacts=(object(),))

    status = verify_research_manifest(malformed)

    assert status["verified"] is False
    assert status["structure"] is False
    assert all(type(item) is bool for item in status.values())


def test_verifier_rejects_object_with_explosive_artifacts_attribute_without_raising():
    class ExplosiveManifest:
        @property
        def artifacts(self):
            raise RuntimeError("malformed evidence")

    status = verify_research_manifest(ExplosiveManifest())

    assert status["verified"] is False
    assert status["structure"] is False
    assert all(type(item) is bool for item in status.values())


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_model",
        "missing_prices",
        "noncontiguous_price_roles",
        "duplicate_role_invalid_first",
        "unknown_role",
        "wrong_role_order",
        "mismatched_identity_name",
        "duplicate_identity_name",
        "invalid_sha256",
        "empty_artifacts",
    ],
)
def test_self_consistent_structural_artifact_tampering_never_verifies(
    tmp_path: Path,
    mutation: str,
):
    manifest = build_research_manifest(**_inputs(tmp_path))
    artifacts = list(manifest.artifacts)
    if mutation == "missing_model":
        artifacts = [item for item in artifacts if item.role != "model_artifact"]
    elif mutation == "missing_prices":
        artifacts = [item for item in artifacts if not item.role.startswith("price_input:")]
    elif mutation == "noncontiguous_price_roles":
        artifacts = [
            replace(item, role="price_input:2") if item.role == "price_input:1" else item
            for item in artifacts
        ]
    elif mutation == "duplicate_role_invalid_first":
        model = next(item for item in artifacts if item.role == "model_artifact")
        invalid_first = replace(
            model,
            path=tmp_path / "missing-model.joblib",
            identity_name="missing-model.joblib",
        )
        artifacts.insert(artifacts.index(model), invalid_first)
    elif mutation == "unknown_role":
        artifacts[-1] = replace(artifacts[-1], role="untracked_output")
    elif mutation == "wrong_role_order":
        artifacts[0], artifacts[1] = artifacts[1], artifacts[0]
    elif mutation == "mismatched_identity_name":
        artifacts[0] = replace(artifacts[0], identity_name="different.json")
    elif mutation == "duplicate_identity_name":
        artifacts[1] = replace(artifacts[1], identity_name=artifacts[0].identity_name)
    elif mutation == "invalid_sha256":
        artifacts[0] = replace(artifacts[0], sha256="not-a-sha256")
    elif mutation == "empty_artifacts":
        artifacts = []
    forged = _forge_self_consistent_manifest(manifest, artifacts=tuple(artifacts))

    status = verify_research_manifest(forged)

    assert status["structure"] is False
    assert status["verified"] is False
    assert all(type(item) is bool for item in status.values())


def test_valid_verifier_status_contains_strict_true_mandatory_per_role_evidence(
    tmp_path: Path,
):
    status = verify_research_manifest(build_research_manifest(**_inputs(tmp_path)))

    expected_role_keys = {
        "artifact:active_catalog_manifest",
        "artifact:canonical_catalog_artifact",
        "artifact:ivv_membership_file",
        "artifact:model_artifact",
        "artifact:price_input:0",
        "artifact:price_input:1",
    }
    assert expected_role_keys.issubset(status)
    assert status["structure"] is True
    assert all(type(item) is bool and item is True for item in status.values())
