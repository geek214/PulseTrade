"""Prepare and replay the exact-ten immutable V1 workflow input bundle."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import uuid

import pandas as pd

from pulsestock.stock_catalog_runtime import _validate_stock_pool
from .workflow_contracts import (
    WORKFLOW_INPUT_KEYS,
    NewsWorkflowManifestV1,
    WorkflowInputBundleManifestV1,
    WorkflowPreparationRequestV1,
)
from .workflow_primitives import (
    canonical_json_bytes, canonical_sha256, rename_directory_without_overwrite,
)


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
_BUNDLE_MANIFEST_NAME = "input_bundle_manifest.json"


def _canonical_date(value: object) -> str:
    if not isinstance(value, str) or _DATE_RE.fullmatch(value) is None:
        raise ValueError("signal_date must be canonical YYYY-MM-DD")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError("signal_date must be canonical YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError("signal_date must be canonical YYYY-MM-DD")
    return value


def _workflow_id(value: object) -> str:
    if not isinstance(value, str) or _SHA_RE.fullmatch(value) is None:
        raise ValueError("workflow_id must be a lowercase SHA-256")
    return value


def _is_link_or_reparse(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        attributes = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attributes & 0x0400)  # Windows FILE_ATTRIBUTE_REPARSE_POINT


def _read_stable_file(path: Path, *, context: str) -> bytes:
    source = Path(path)
    if _is_link_or_reparse(source) or not source.is_file():
        raise ValueError(f"{context} must be a regular file and not a link/reparse point")
    first = source.read_bytes()
    if _is_link_or_reparse(source) or not source.is_file():
        raise ValueError(f"{context} changed while being read")
    second = source.read_bytes()
    if first != second:
        raise ValueError(f"{context} changed while being read")
    return first


def _validate_source_paths(paths: Mapping[str, Path]) -> dict[str, str]:
    names: dict[str, str] = {}
    for key in WORKFLOW_INPUT_KEYS:
        path = Path(paths[key])
        name = path.name
        if (
            not name or name in {".", "..", _BUNDLE_MANIFEST_NAME}
            or Path(name).is_absolute() or "/" in name or "\\" in name
        ):
            raise ValueError(f"{key} input basename is invalid or reserved")
        names[key] = name
    if len(set(names.values())) != len(names):
        raise ValueError("workflow input basenames must be unique")
    for key in WORKFLOW_INPUT_KEYS:
        path = Path(paths[key])
        if _is_link_or_reparse(path):
            raise ValueError(f"{key} input cannot be a symlink")
        if not path.is_file():
            raise ValueError(f"{key} input must be a regular file: {path}")
    return names


def _read_stable_bytes(paths: Mapping[str, Path]) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    for key in WORKFLOW_INPUT_KEYS:
        path = Path(paths[key])
        result[key] = _read_stable_file(path, context=f"{key} input")
    return result


def _mapping_json(data: bytes, *, context: str) -> dict[str, object]:
    try:
        value = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{context} must be valid UTF-8 JSON") from exc
    if not isinstance(value, dict):
        raise TypeError(f"{context} must be a JSON object")
    return value


def _canonical_stock_relation(
    manifest_bytes: bytes,
    stock_pool_path: Path,
    stock_pool_bytes: bytes,
    *,
    original_manifest_path: Path | None,
) -> tuple[str, pd.Timestamp]:
    manifest = _mapping_json(manifest_bytes, context="canonical stock manifest")
    try:
        release = manifest["release"]
        artifacts = manifest["canonical_artifacts"]
        hashes = manifest["canonical_artifact_sha256"]
        counts = manifest["counts"]
        observed_raw = manifest["observed_at_utc"]
        if not all(isinstance(value, Mapping) for value in (release, artifacts, hashes, counts)):
            raise TypeError
        release_id = release["id"]
        release_directory = release["directory"]
        artifact_value = artifacts["stock_pool"]
        expected_hash = hashes["stock_pool"]
    except (KeyError, TypeError) as exc:
        raise ValueError("canonical stock manifest relation fields are invalid") from exc
    if not isinstance(release_id, str) or not release_id.strip() or release_id != release_id.strip():
        raise ValueError("canonical release id is invalid")
    expected_directory = PurePosixPath("data", "stocks", "releases", release_id)
    try:
        declared_directory = PurePosixPath(release_directory)
        declared_artifact = PurePosixPath(artifact_value)
    except TypeError as exc:
        raise ValueError("canonical stock release paths are invalid") from exc
    if (
        declared_directory != expected_directory
        or declared_artifact.is_absolute()
        or ".." in declared_artifact.parts
        or declared_artifact.parent != expected_directory
    ):
        raise ValueError("canonical stock-pool artifact must remain inside its release directory")
    if declared_artifact.name != stock_pool_path.name:
        raise ValueError("explicit stock-pool basename does not match canonical manifest")
    actual_hash = _hash_bytes(stock_pool_bytes)
    if not isinstance(expected_hash, str) or expected_hash != actual_hash:
        raise ValueError("canonical stock-pool SHA-256 does not match the manifest")
    if original_manifest_path is not None:
        parent = original_manifest_path.resolve().parent
        if parent.name != "stocks" or parent.parent.name != "data":
            raise ValueError("canonical stock manifest must be under the project data/stocks path")
        project_root = parent.parent.parent
        expected_source = (project_root / Path(*declared_artifact.parts)).resolve()
        if stock_pool_path.resolve() != expected_source:
            raise ValueError("explicit stock-pool path does not match the declared release artifact")
    try:
        observed = pd.Timestamp(observed_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("canonical stock manifest observed_at_utc is invalid") from exc
    if observed.tzinfo is None:
        raise ValueError("canonical stock manifest observed_at_utc must include a timezone")
    try:
        pool = pd.read_parquet(BytesIO(stock_pool_bytes))
    except Exception as exc:
        raise ValueError("canonical stock-pool artifact is unreadable") from exc
    _validate_stock_pool(pool, manifest, require_buyable=False, require_operating=False)
    return release_id, observed.tz_convert("UTC")


def _hash_bytes(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def _read_and_verify_sources(
    paths: Mapping[str, Path],
    raw: Mapping[str, bytes],
    *,
    original_manifest_path: Path | None,
) -> object:
    from pulsestock.ranking_scope import (
        RankingInputSnapshot, build_canonical_ranking_scope,
    )
    from .decision_evidence import NewsDecisionAnnotationSnapshotV1
    from .query_receipts import NewsQuerySnapshotV2
    from .source_rating_archive_catalog import (
        ArchiveDecisionSnapshotV2, SourceRatingDecisionSnapshotV1,
    )
    from .universe_snapshot import CanonicalUniverseSnapshotV1
    from .workflow_manifest import _verify_news_workflow_inputs_v1_with_model_sha256

    # Every contextual object is reconstructed from the same first stable byte
    # capture.  Paths below are identity/location inputs only; no contextual
    # parser is allowed to reopen bundle content and observe a different epoch.
    manifest = NewsWorkflowManifestV1.from_mapping(
        _mapping_json(raw["workflow_manifest"], context="news workflow manifest")
    )
    canonical = CanonicalUniverseSnapshotV1.from_mapping(
        _mapping_json(raw["canonical_universe"], context="canonical universe snapshot")
    )
    ranking = RankingInputSnapshot.from_mapping(
        _mapping_json(raw["ranking_input"], context="ranking input snapshot")
    )
    archive = ArchiveDecisionSnapshotV2.from_mapping(
        _mapping_json(raw["archive_decision"], context="archive decision snapshot")
    )
    query = NewsQuerySnapshotV2.from_mapping(
        _mapping_json(raw["news_query"], context="news query snapshot")
    )
    annotation = NewsDecisionAnnotationSnapshotV1.from_mapping(
        _mapping_json(raw["news_annotation"], context="news annotation snapshot")
    )
    rating = SourceRatingDecisionSnapshotV1.from_mapping(
        _mapping_json(raw["source_rating"], context="source rating snapshot")
    )
    release_id, _observed = _canonical_stock_relation(
        raw["canonical_stock_manifest"], Path(paths["canonical_stock_pool"]),
        raw["canonical_stock_pool"], original_manifest_path=original_manifest_path,
    )
    if release_id != canonical.canonical_release:
        raise ValueError("canonical raw release does not match Task0U snapshot")
    if _hash_bytes(raw["canonical_stock_manifest"]) != canonical.canonical_manifest_raw_sha256:
        raise ValueError("canonical manifest raw SHA does not match Task0U snapshot")
    if _hash_bytes(raw["canonical_stock_pool"]) != canonical.canonical_stock_pool_raw_sha256:
        raise ValueError("canonical stock-pool raw SHA does not match Task0U snapshot")
    scope = build_canonical_ranking_scope(canonical, ranking)
    _verify_news_workflow_inputs_v1_with_model_sha256(
        manifest, canonical_universe_snapshot=canonical, canonical_scope=scope,
        ranking_input_snapshot=ranking,
        model_artifact_sha256=_hash_bytes(raw["model_artifact"]),
        archive_snapshot=archive, query_snapshot=query, annotation_snapshot=annotation,
        source_rating_snapshot=rating,
    )
    return manifest


def _fsync_directory(path: Path) -> None:
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        if os.name != "nt":
            raise
        # Windows requires backup semantics for directory handles.
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateFileW(
            str(path), 0x80000000, 0x00000001 | 0x00000002, None, 3,
            0x02000000, None,
        )
        if handle == wintypes.HANDLE(-1).value:
            raise OSError(ctypes.get_last_error(), f"cannot open directory for fsync: {path}")
        try:
            if not kernel32.FlushFileBuffers(handle):
                error = ctypes.get_last_error()
                # Some filesystems do not support explicit directory flush;
                # the handle was nevertheless opened with backup semantics.
                if error not in {1, 5, 50}:
                    raise OSError(error, f"cannot fsync directory: {path}")
        finally:
            kernel32.CloseHandle(handle)
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_new_immutable_file(path: Path, data: bytes) -> str:
    """Create one staging file, flush it, and return its raw SHA-256."""

    destination = Path(path)
    if not isinstance(data, bytes):
        raise TypeError("immutable file data must be bytes")
    try:
        with destination.open("xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise FileExistsError(f"immutable staging file already exists: {destination}") from exc
    return _hash_bytes(data)


def prepare_news_workflow_inputs(
    request: WorkflowPreparationRequestV1,
    *,
    output_root: Path,
) -> WorkflowInputBundleManifestV1:
    if not isinstance(request, WorkflowPreparationRequestV1):
        raise TypeError("request must be WorkflowPreparationRequestV1")
    signal_date = _canonical_date(request.signal_date)
    paths = dict(request.input_paths())
    names = _validate_source_paths(paths)
    raw = _read_stable_bytes(paths)
    manifest = _read_and_verify_sources(
        paths, raw, original_manifest_path=paths["canonical_stock_manifest"]
    )
    if _read_stable_bytes(paths) != raw:
        raise ValueError("workflow inputs changed during contextual verification")
    workflow_id = _workflow_id(manifest.workflow_id)
    if signal_date != manifest.signal_session_date:
        raise ValueError("request signal_date does not match workflow signal session")

    root = Path(output_root)
    signal_root = root / signal_date
    final = signal_root / workflow_id
    signal_root.mkdir(parents=True, exist_ok=True)
    if os.path.lexists(final):
        raise FileExistsError(f"workflow input bundle already exists: {final}")
    staging = signal_root / f".{workflow_id}.{uuid.uuid4().hex}.staging"
    staging.mkdir()
    try:
        inputs = staging / "inputs"
        inputs.mkdir()
        copied_hashes: dict[str, str] = {}
        for key in WORKFLOW_INPUT_KEYS:
            copied_hashes[key] = write_new_immutable_file(inputs / names[key], raw[key])
        _fsync_directory(inputs)
        bundle_without_hash = {
            "schema_version": "workflow-input-bundle-v1", "workflow_id": workflow_id,
            "signal_date": signal_date, "artifact_created_at_utc": manifest.artifact_created_at_utc,
            "input_file_names": names, "input_sha256": copied_hashes,
        }
        bundle = WorkflowInputBundleManifestV1(
            **bundle_without_hash, bundle_hash=canonical_sha256(bundle_without_hash)
        )
        write_new_immutable_file(
            staging / _BUNDLE_MANIFEST_NAME, canonical_json_bytes(bundle.to_mapping())
        )
        _fsync_directory(staging)
        if _read_stable_bytes(paths) != raw:
            raise ValueError("workflow inputs changed before bundle publication")
        rename_directory_without_overwrite(staging, final)
        return bundle
    finally:
        if staging.exists():
            resolved_staging = staging.resolve()
            if resolved_staging.parent != signal_root.resolve() or not resolved_staging.name.endswith(".staging"):
                raise RuntimeError("refusing to clean an unexpected staging directory")
            shutil.rmtree(resolved_staging)


def _bundle_paths(
    manifest_path: str | Path,
    bundle: WorkflowInputBundleManifestV1,
) -> dict[str, Path]:
    source = Path(manifest_path)
    if _is_link_or_reparse(source) or not source.is_file() or source.name != _BUNDLE_MANIFEST_NAME:
        raise ValueError("input bundle manifest must be a regular root input_bundle_manifest.json")
    root = source.parent.resolve()
    if root.name != bundle.workflow_id or root.parent.name != bundle.signal_date:
        raise ValueError("input bundle directory identity does not match manifest")
    root_entries = tuple(root.iterdir())
    if (
        len(root_entries) != 2
        or {entry.name for entry in root_entries} != {_BUNDLE_MANIFEST_NAME, "inputs"}
    ):
        raise ValueError("input bundle does not have the exact root layout")
    root_manifest = root / _BUNDLE_MANIFEST_NAME
    inputs_entry = root / "inputs"
    if _is_link_or_reparse(root_manifest) or not root_manifest.is_file():
        raise ValueError("input bundle root manifest must be a regular file and not a link/reparse point")
    if _is_link_or_reparse(inputs_entry) or not inputs_entry.is_dir():
        raise ValueError("input bundle inputs must be a regular directory and not a link/reparse point")
    inputs = inputs_entry.resolve()
    try:
        inputs.relative_to(root)
    except ValueError as exc:
        raise ValueError("input bundle inputs directory escapes workflow root") from exc
    expected_names = set(bundle.input_file_names.values())
    input_entries = tuple(inputs.iterdir())
    if len(input_entries) != len(WORKFLOW_INPUT_KEYS) or {entry.name for entry in input_entries} != expected_names:
        raise ValueError("input bundle does not contain the exact ten files")
    if any(_is_link_or_reparse(entry) or not entry.is_file() for entry in input_entries):
        raise ValueError("input bundle exact ten entries must be regular non-link files")
    paths: dict[str, Path] = {}
    for key in WORKFLOW_INPUT_KEYS:
        name = bundle.input_file_names[key]
        if Path(name).name != name or name in {".", "..", _BUNDLE_MANIFEST_NAME} or "/" in name or "\\" in name:
            raise ValueError(f"bundle-local input name is invalid: {key}")
        candidate = inputs / name
        if _is_link_or_reparse(candidate):
            raise ValueError(f"bundle-local input cannot be a symlink: {key}")
        resolved = candidate.resolve()
        try:
            resolved.relative_to(inputs)
        except ValueError as exc:
            raise ValueError(f"bundle-local input escapes inputs directory: {key}") from exc
        if not resolved.is_file():
            raise ValueError(f"bundle-local input is missing: {key}")
        paths[key] = resolved
    return paths


def _bundle_manifest_from_bytes(data: bytes) -> WorkflowInputBundleManifestV1:
    value = _mapping_json(data, context="workflow input bundle manifest")
    return WorkflowInputBundleManifestV1.from_mapping(value)


def read_workflow_input_bundle_manifest(path: str | Path) -> WorkflowInputBundleManifestV1:
    source = Path(path)
    raw = _read_stable_file(source, context="workflow input bundle manifest")
    return _bundle_manifest_from_bytes(raw)


def verify_workflow_input_bundle(path: str | Path) -> WorkflowInputBundleManifestV1:
    source = Path(path)
    bundle_manifest_raw = _read_stable_file(
        source, context="workflow input bundle manifest"
    )
    bundle = _bundle_manifest_from_bytes(bundle_manifest_raw)
    _canonical_date(bundle.signal_date)
    _workflow_id(bundle.workflow_id)
    paths = _bundle_paths(path, bundle)
    raw = _read_stable_bytes(paths)
    for key in WORKFLOW_INPUT_KEYS:
        if _hash_bytes(raw[key]) != bundle.input_sha256[key]:
            raise ValueError(f"bundle-local raw SHA-256 does not match manifest: {key}")
    manifest = _read_and_verify_sources(paths, raw, original_manifest_path=None)
    if manifest.workflow_id != bundle.workflow_id or manifest.signal_session_date != bundle.signal_date:
        raise ValueError("bundle workflow/session identity does not match workflow manifest")
    if manifest.artifact_created_at_utc != bundle.artifact_created_at_utc:
        raise ValueError("bundle creation identity does not match workflow manifest")
    # Re-enumerate after contextual work so a late root/input entry, link, or
    # replacement cannot hide behind the initial exact-layout inspection.
    final_paths = _bundle_paths(source, bundle)
    if final_paths != paths:
        raise ValueError("bundle-local paths changed during bundle replay")
    if _read_stable_bytes(final_paths) != raw:
        raise ValueError("workflow inputs changed during bundle replay")
    if _read_stable_file(
        source, context="workflow input bundle manifest"
    ) != bundle_manifest_raw:
        raise ValueError("workflow input bundle manifest changed during replay")
    return bundle


__all__ = [
    "prepare_news_workflow_inputs", "read_workflow_input_bundle_manifest",
    "verify_workflow_input_bundle", "write_new_immutable_file",
]
