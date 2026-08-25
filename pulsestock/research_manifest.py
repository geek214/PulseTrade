from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping, Sequence


IDENTITY_SCHEMA_VERSION = "pulsestock-research-manifest-v1"

_SECRET_CONFIG_KEYS = frozenset(
    {
        "access_key",
        "access_token",
        "api_key",
        "auth_token",
        "client_secret",
        "credential",
        "credentials",
        "password",
        "private_key",
        "secret",
        "secret_key",
        "secrets",
        "token",
    }
)
_SECRET_CONFIG_SUFFIXES = (
    "_access_key",
    "_access_token",
    "_api_key",
    "_auth_token",
    "_client_secret",
    "_credential",
    "_password",
    "_private_key",
    "_secret",
    "_token",
)
_MUTABLE_OUTPUT_KEYS = frozenset(
    {
        "cache_dir",
        "created_at",
        "created_at_utc",
        "generated_at",
        "log_dir",
        "output_dir",
        "output_path",
        "report_time",
        "reports_dir",
        "result_dir",
        "result_path",
        "results_dir",
        "results_path",
        "temp_dir",
        "updated_at",
    }
)
_CONFIG_LOCATOR_TOKENS = frozenset(
    {"dir", "directory", "file", "location", "path", "root", "uri", "url"}
)
_CREDENTIAL_TOKENS = frozenset(
    {"credential", "credentials", "password", "secret", "secrets"}
)
_TOKEN_LOCATOR_TOKENS = frozenset({"dir", "directory", "file", "path"})
_TOKEN_AUTH_CONTEXT_TOKENS = frozenset(
    {"access", "api", "auth", "bearer", "oauth", "refresh"}
)
_OUTPUT_TOKENS = frozenset(
    {"cache", "caches", "log", "logs", "output", "outputs", "report", "reports", "result", "results", "temp", "tmp"}
)

_FIXED_ARTIFACT_ROLES = (
    "active_catalog_manifest",
    "canonical_catalog_artifact",
    "ivv_membership_file",
    "model_artifact",
)


@dataclass(frozen=True)
class TrackedArtifact:
    role: str
    path: Path
    identity_name: str
    sha256: str


@dataclass(frozen=True)
class ResearchManifest:
    experiment_id: str
    artifacts: tuple[TrackedArtifact, ...]
    canonical_catalog_release: str
    feature_columns: tuple[str, ...]
    normalized_config: dict[str, Any]
    evaluation_start: str
    evaluation_end: str
    created_at_utc: str
    excluded_config_fields: tuple[str, ...]
    identity_schema_version: str = IDENTITY_SCHEMA_VERSION


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        raise ValueError(f"tracked artifact is unreadable: {path}") from exc
    return digest.hexdigest()


def _tracked_path(value: object, role: str) -> Path:
    if not isinstance(value, (str, Path)):
        raise ValueError(f"tracked artifact '{role}' must be a path")
    path = Path(value).expanduser().resolve()
    if not path.exists():
        raise FileNotFoundError(f"tracked artifact '{role}' not found: {path}")
    if not path.is_file():
        raise ValueError(f"tracked artifact '{role}' must be a regular file: {path}")
    return path


def _portable_artifact_name(path: Path) -> str:
    # The verified bytes and the artifact role establish identity.  Keeping only
    # the leaf name prevents a checkout root or drive letter from becoming
    # machine-specific identity noise.
    return path.name


def _artifact(value: object, role: str) -> TrackedArtifact:
    path = _tracked_path(value, role)
    return TrackedArtifact(
        role=role,
        path=path,
        identity_name=_portable_artifact_name(path),
        sha256=_sha256_file(path),
    )


def _excluded_config_key(key: str) -> bool:
    normalized = key.strip().lower()
    tokens = frozenset(
        token for token in normalized.replace("-", "_").split("_") if token
    )
    has_locator = bool(tokens & _CONFIG_LOCATOR_TOKENS)
    credential_locator = has_locator and (
        bool(tokens & _CREDENTIAL_TOKENS)
        or {"api", "key"}.issubset(tokens)
        or {"access", "key"}.issubset(tokens)
        or {"private", "key"}.issubset(tokens)
        or {"auth", "token"}.issubset(tokens)
    )
    token_credential = "token" in tokens and (
        bool(tokens & _TOKEN_LOCATOR_TOKENS)
        or bool(tokens & _TOKEN_AUTH_CONTEXT_TOKENS)
    )
    mutable_output_locator = has_locator and bool(tokens & _OUTPUT_TOKENS)
    return (
        normalized in _MUTABLE_OUTPUT_KEYS
        or normalized in _SECRET_CONFIG_KEYS
        or any(normalized.endswith(suffix) for suffix in _SECRET_CONFIG_SUFFIXES)
        or credential_locator
        or token_credential
        or mutable_output_locator
    )


def _path_config_key(key: str) -> bool:
    normalized = key.strip().lower()
    return normalized in {"path", "file", "directory"} or normalized.endswith(
        ("_path", "_file", "_dir", "_directory")
    )


def _portable_config_path(value: str | Path) -> str:
    text = str(value)
    windows = PureWindowsPath(text)
    posix = PurePosixPath(text)
    if windows.is_absolute():
        return windows.name
    if posix.is_absolute():
        return posix.name
    return windows.as_posix() if "\\" in text else posix.as_posix()


def _is_absolute_config_path(value: str) -> bool:
    return PureWindowsPath(value).is_absolute() or PurePosixPath(value).is_absolute()


def _canonical_value(
    value: object,
    *,
    field: str,
    excluded: list[str],
    path_value: bool = False,
) -> Any:
    if value is None or type(value) is bool or isinstance(value, int):
        return value
    if isinstance(value, Path):
        return _portable_config_path(value)
    if isinstance(value, str):
        return (
            _portable_config_path(value)
            if path_value or _is_absolute_config_path(value)
            else value
        )
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field} contains a non-finite number")
        return 0.0 if value == 0.0 else value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError(f"{field} contains a timezone-naive datetime")
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for raw_key in sorted(value, key=lambda item: str(item)):
            if not isinstance(raw_key, str) or not raw_key.strip():
                raise ValueError(f"{field} mapping keys must be nonempty strings")
            child_field = f"{field}.{raw_key}"
            if _excluded_config_key(raw_key):
                excluded.append(child_field)
                continue
            result[raw_key] = _canonical_value(
                value[raw_key],
                field=child_field,
                excluded=excluded,
                path_value=_path_config_key(raw_key),
            )
        return result
    if isinstance(value, (list, tuple)):
        return [
            _canonical_value(
                item,
                field=f"{field}[{index}]",
                excluded=excluded,
                path_value=path_value,
            )
            for index, item in enumerate(value)
        ]
    raise ValueError(f"{field} contains unsupported value type {type(value).__name__}")


def _date_bound(value: object, field: str) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise ValueError(f"{field} must be an ISO calendar date") from exc
    raise ValueError(f"{field} must be an ISO calendar date")


def _audit_time(value: object | None) -> str:
    if value is None:
        timestamp = datetime.now(timezone.utc)
    elif isinstance(value, datetime):
        timestamp = value
    elif isinstance(value, str):
        try:
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("created_at_utc must be an ISO datetime") from exc
    else:
        raise ValueError("created_at_utc must be an ISO datetime")
    if timestamp.tzinfo is None:
        raise ValueError("created_at_utc must include a timezone")
    return timestamp.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _identity_payload(
    manifest: ResearchManifest,
    artifact_hashes: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    hashes = artifact_hashes or {item.role: item.sha256 for item in manifest.artifacts}
    return {
        "schema": manifest.identity_schema_version,
        "artifacts": [
            {
                "role": item.role,
                "identity_name": item.identity_name,
                "sha256": hashes[item.role],
            }
            for item in manifest.artifacts
        ],
        "canonical_catalog_release": manifest.canonical_catalog_release,
        "feature_columns": list(manifest.feature_columns),
        "research_config": manifest.normalized_config,
        "evaluation_start": manifest.evaluation_start,
        "evaluation_end": manifest.evaluation_end,
    }


def _payload_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_research_manifest(
    *,
    active_catalog_manifest: str | Path,
    canonical_catalog_release: str,
    canonical_catalog_artifact: str | Path,
    ivv_membership_file: str | Path,
    price_input_artifacts: Sequence[str | Path],
    model_artifact: str | Path,
    feature_columns: Sequence[str],
    research_config: Mapping[str, Any],
    evaluation_start: str | date | datetime,
    evaluation_end: str | date | datetime,
    created_at_utc: str | datetime | None = None,
) -> ResearchManifest:
    """Build a byte-addressed, machine-portable research experiment manifest."""
    if not isinstance(canonical_catalog_release, str) or not canonical_catalog_release.strip():
        raise ValueError("canonical_catalog_release must be a nonempty string")
    if isinstance(price_input_artifacts, (str, bytes, Path)) or not isinstance(
        price_input_artifacts, Sequence
    ) or not price_input_artifacts:
        raise ValueError("price_input_artifacts must be a nonempty sequence of paths")
    if isinstance(feature_columns, (str, bytes)) or not isinstance(feature_columns, Sequence):
        raise ValueError("feature_columns must be an ordered sequence of names")
    normalized_features = tuple(feature_columns)
    if not normalized_features or any(
        not isinstance(item, str) or not item.strip() for item in normalized_features
    ):
        raise ValueError("feature_columns must contain nonempty strings")
    if len(set(normalized_features)) != len(normalized_features):
        raise ValueError("feature_columns must not contain duplicates")
    if not isinstance(research_config, Mapping):
        raise ValueError("research_config must be a mapping")

    artifacts = [
        _artifact(active_catalog_manifest, "active_catalog_manifest"),
        _artifact(canonical_catalog_artifact, "canonical_catalog_artifact"),
        _artifact(ivv_membership_file, "ivv_membership_file"),
        _artifact(model_artifact, "model_artifact"),
    ]
    price_records = [
        _artifact(path, f"price_input:{index}")
        for index, path in enumerate(tuple(price_input_artifacts))
    ]
    price_records.sort(key=lambda item: (item.identity_name, item.sha256))
    if len({(item.identity_name, item.sha256) for item in price_records}) != len(price_records):
        raise ValueError("price_input_artifacts contains duplicate immutable inputs")
    price_records = [
        TrackedArtifact(
            role=f"price_input:{index}",
            path=item.path,
            identity_name=item.identity_name,
            sha256=item.sha256,
        )
        for index, item in enumerate(price_records)
    ]
    artifacts.extend(price_records)
    identity_names = [item.identity_name for item in artifacts]
    if len(set(identity_names)) != len(identity_names):
        raise ValueError("tracked artifacts must have unique portable names")

    excluded: list[str] = []
    normalized_config = _canonical_value(
        research_config,
        field="research_config",
        excluded=excluded,
    )
    assert isinstance(normalized_config, dict)
    start = _date_bound(evaluation_start, "evaluation_start")
    end = _date_bound(evaluation_end, "evaluation_end")
    if end < start:
        raise ValueError("evaluation_end must not precede evaluation_start")

    provisional = ResearchManifest(
        experiment_id="",
        artifacts=tuple(artifacts),
        canonical_catalog_release=canonical_catalog_release.strip(),
        feature_columns=normalized_features,
        normalized_config=normalized_config,
        evaluation_start=start,
        evaluation_end=end,
        created_at_utc=_audit_time(created_at_utc),
        excluded_config_fields=tuple(sorted(excluded)),
    )
    return ResearchManifest(
        **{
            **provisional.__dict__,
            "experiment_id": _payload_sha256(_identity_payload(provisional)),
        }
    )


def _valid_sha256(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(character in "0123456789abcdef" for character in value)
    )


def _status_template(manifest: object) -> dict[str, bool]:
    keys = {f"artifact:{role}" for role in _FIXED_ARTIFACT_ROLES}
    keys.add("artifact:price_input:0")
    try:
        artifacts = getattr(manifest, "artifacts", None)
    except Exception:
        artifacts = None
    if isinstance(artifacts, tuple):
        for artifact in artifacts:
            if not isinstance(artifact, TrackedArtifact) or not isinstance(
                artifact.role, str
            ):
                continue
            prefix = "price_input:"
            if artifact.role.startswith(prefix) and artifact.role[len(prefix) :].isdigit():
                keys.add(f"artifact:{artifact.role}")
    status = {key: False for key in sorted(keys)}
    status.update(
        {
            "structure": False,
            "artifact_hashes": False,
            "experiment_id": False,
            "verified": False,
        }
    )
    return status


def _manifest_structure_valid(manifest: object) -> bool:
    if type(manifest) is not ResearchManifest or type(manifest.artifacts) is not tuple:
        return False
    artifacts = manifest.artifacts
    if len(artifacts) <= len(_FIXED_ARTIFACT_ROLES) or not all(
        type(item) is TrackedArtifact for item in artifacts
    ):
        return False
    price_count = len(artifacts) - len(_FIXED_ARTIFACT_ROLES)
    expected_roles = (*_FIXED_ARTIFACT_ROLES, *(f"price_input:{index}" for index in range(price_count)))
    roles = tuple(item.role for item in artifacts)
    if roles != expected_roles or len(set(roles)) != len(roles):
        return False
    identity_names = tuple(item.identity_name for item in artifacts)
    if len(set(identity_names)) != len(identity_names):
        return False
    for artifact in artifacts:
        if not (
            isinstance(artifact.path, Path)
            and isinstance(artifact.identity_name, str)
            and artifact.identity_name
            and artifact.identity_name == _portable_artifact_name(artifact.path)
            and _valid_sha256(artifact.sha256)
        ):
            return False
    if manifest.identity_schema_version != IDENTITY_SCHEMA_VERSION:
        return False
    if not _valid_sha256(manifest.experiment_id):
        return False
    if not isinstance(manifest.canonical_catalog_release, str) or not manifest.canonical_catalog_release.strip():
        return False
    if type(manifest.feature_columns) is not tuple or not manifest.feature_columns:
        return False
    if any(
        not isinstance(item, str) or not item.strip()
        for item in manifest.feature_columns
    ) or len(set(manifest.feature_columns)) != len(manifest.feature_columns):
        return False
    if type(manifest.normalized_config) is not dict:
        return False
    try:
        excluded: list[str] = []
        canonical_config = _canonical_value(
            manifest.normalized_config,
            field="research_config",
            excluded=excluded,
        )
        if excluded or canonical_config != manifest.normalized_config:
            return False
        start = _date_bound(manifest.evaluation_start, "evaluation_start")
        end = _date_bound(manifest.evaluation_end, "evaluation_end")
        if start != manifest.evaluation_start or end != manifest.evaluation_end or end < start:
            return False
        if _audit_time(manifest.created_at_utc) != manifest.created_at_utc:
            return False
    except (TypeError, ValueError):
        return False
    return (
        type(manifest.excluded_config_fields) is tuple
        and all(isinstance(item, str) and item for item in manifest.excluded_config_fields)
        and tuple(sorted(set(manifest.excluded_config_fields)))
        == manifest.excluded_config_fields
    )


def verify_research_manifest(manifest: object) -> dict[str, bool]:
    """Re-hash a structurally complete manifest and return strict Booleans."""
    status = _status_template(manifest)
    try:
        structure_valid = _manifest_structure_valid(manifest)
        status["structure"] = bool(structure_valid)
        if not structure_valid:
            return status

        assert isinstance(manifest, ResearchManifest)
        actual_hashes: dict[str, str] = {}
        role_keys: list[str] = []
        for artifact in manifest.artifacts:
            key = f"artifact:{artifact.role}"
            role_keys.append(key)
            actual = ""
            if artifact.path.is_file():
                try:
                    actual = _sha256_file(artifact.path)
                except ValueError:
                    actual = ""
            if actual:
                actual_hashes[artifact.role] = actual
            status[key] = bool(actual and actual == artifact.sha256)

        hashes_valid = all(status[key] is True for key in role_keys)
        identity_valid = bool(
            hashes_valid
            and _payload_sha256(_identity_payload(manifest, actual_hashes))
            == manifest.experiment_id
        )
        status["artifact_hashes"] = bool(hashes_valid)
        status["experiment_id"] = bool(identity_valid)
        status["verified"] = bool(hashes_valid and identity_valid)
        return status
    except Exception:
        # Verification is a governance boundary: malformed in-memory evidence
        # is an invalid claim, never an exception path that callers can bypass.
        return {key: False for key in status}
