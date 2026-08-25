from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

import pandas as pd

from pulsestock.config import Settings


REQUIRED_STOCK_POOL_COLUMNS = frozenset(
    {
        "Symbol",
        "CanBuy",
        "SecurityType",
        "IsOperatingEquity",
        "IssuerId",
        "CIK",
        "IdentityStatus",
        "NasdaqSector",
        "NasdaqIndustry",
    }
)


@dataclass(frozen=True)
class ActiveStockCatalog:
    release_id: str
    observed_at_utc: pd.Timestamp
    stock_pool: pd.DataFrame
    artifact_path: Path
    artifact_sha256: str
    manifest_path: Path


def _mapping(value: object, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"manifest field '{field}' must be a mapping")
    return value


def _required_text(mapping: dict[str, Any], key: str, field: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"manifest field '{field}' is required")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _resolve_release_artifact(
    project_root: Path,
    manifest: dict[str, Any],
) -> tuple[str, Path, str]:
    release = _mapping(manifest.get("release"), "release")
    release_id = _required_text(release, "id", "release.id")
    release_directory = _required_text(release, "directory", "release.directory")
    expected_release_dir = (
        project_root / "data" / "stocks" / "releases" / release_id
    ).resolve()
    configured_release_dir = (project_root / release_directory).resolve()
    if configured_release_dir != expected_release_dir:
        raise ValueError("manifest release directory does not match its release id")

    artifacts = _mapping(manifest.get("canonical_artifacts"), "canonical_artifacts")
    artifact_value = _required_text(
        artifacts, "stock_pool", "canonical_artifacts.stock_pool"
    )
    artifact_path = Path(artifact_value)
    artifact_path = (
        artifact_path.resolve()
        if artifact_path.is_absolute()
        else (project_root / artifact_path).resolve()
    )
    try:
        artifact_path.relative_to(expected_release_dir)
    except ValueError as exc:
        raise ValueError(
            "canonical stock-pool artifact must remain inside its release directory"
        ) from exc

    hashes = _mapping(
        manifest.get("canonical_artifact_sha256"), "canonical_artifact_sha256"
    )
    expected_hash = _required_text(
        hashes, "stock_pool", "canonical_artifact_sha256.stock_pool"
    ).lower()
    if len(expected_hash) != 64 or any(char not in "0123456789abcdef" for char in expected_hash):
        raise ValueError("manifest canonical stock-pool SHA-256 is invalid")
    return release_id, artifact_path, expected_hash


def _manifest_timestamp(manifest: dict[str, Any]) -> pd.Timestamp:
    observed = _required_text(manifest, "observed_at_utc", "observed_at_utc")
    try:
        timestamp = pd.Timestamp(observed)
    except (TypeError, ValueError) as exc:
        raise ValueError("manifest observed_at_utc is invalid") from exc
    if timestamp.tzinfo is None:
        raise ValueError("manifest observed_at_utc must include a timezone")
    return timestamp


def _validate_stock_pool(
    pool: pd.DataFrame,
    manifest: dict[str, Any],
    *,
    require_buyable: bool,
    require_operating: bool,
) -> pd.DataFrame:
    missing_columns = sorted(REQUIRED_STOCK_POOL_COLUMNS.difference(pool.columns))
    if missing_columns:
        raise ValueError(
            f"canonical stock-pool artifact is missing required columns: {missing_columns}"
        )

    counts = _mapping(manifest.get("counts"), "counts")
    expected_count = counts.get("stock_pool")
    if not isinstance(expected_count, int) or isinstance(expected_count, bool):
        raise ValueError("manifest field 'counts.stock_pool' must be an integer")
    if len(pool) != expected_count:
        raise ValueError(
            "canonical stock-pool count does not match manifest "
            f"(expected {expected_count}, found {len(pool)})"
        )

    if pool["Symbol"].isna().any():
        raise ValueError("canonical stock-pool contains a missing symbol")
    normalized = pool["Symbol"].astype(str).str.strip().str.upper()
    if normalized.eq("").any():
        raise ValueError("canonical stock-pool contains an empty symbol")
    pool = pool.copy()
    pool["Symbol"] = normalized
    if pool["Symbol"].duplicated().any():
        raise ValueError("canonical stock-pool contains duplicate symbols")

    can_buy_values = pool["CanBuy"].map(pd.api.types.is_bool)
    if not can_buy_values.all():
        raise ValueError("canonical stock-pool CanBuy values must be boolean True or False")
    can_buy = pool["CanBuy"].map(bool)
    if require_buyable and not can_buy.all():
        raise ValueError(
            "canonical stock-pool contains non-buyable rows or CanBuy values "
            "other than boolean True"
        )
    operating_values = pool["IsOperatingEquity"].map(pd.api.types.is_bool)
    if not operating_values.all():
        raise ValueError("canonical stock-pool IsOperatingEquity values must be boolean True or False")
    is_operating = pool["IsOperatingEquity"].map(bool)
    if require_operating and not is_operating.all():
        raise ValueError(
            "canonical stock-pool contains non-operating equity rows or "
            "IsOperatingEquity values other than boolean True"
        )
    return pool


def _load_manifest(path: Path, *, context: str) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"{context} not found: {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{context} is invalid JSON: {path}") from exc
    if not isinstance(manifest, dict):
        raise ValueError(f"{context} must be a mapping")
    return manifest


def _load_catalog_from_explicit_paths(
    settings: Settings,
    *,
    manifest_path: Path,
    stock_pool_path: Path,
    require_buyable: bool,
    require_operating: bool,
    verify_hashes: bool,
) -> ActiveStockCatalog:
    manifest = _load_manifest(manifest_path, context="canonical stock-catalog manifest")
    project_root = settings.root.resolve()
    release_id, manifest_stock_pool_path, expected_hash = _resolve_release_artifact(
        project_root, manifest
    )
    if stock_pool_path != manifest_stock_pool_path:
        raise ValueError("explicit stock-pool path does not match canonical manifest")
    observed_at_utc = _manifest_timestamp(manifest)
    if not stock_pool_path.is_file():
        raise FileNotFoundError(
            f"canonical stock-pool artifact not found: {stock_pool_path}"
        )
    actual_hash = _sha256(stock_pool_path)
    if verify_hashes and actual_hash != expected_hash:
        raise ValueError("canonical stock-pool SHA-256 does not match the manifest")
    pool = pd.read_parquet(stock_pool_path)
    pool = _validate_stock_pool(
        pool,
        manifest,
        require_buyable=require_buyable,
        require_operating=require_operating,
    )
    return ActiveStockCatalog(
        release_id=release_id,
        observed_at_utc=observed_at_utc,
        stock_pool=pool,
        artifact_path=stock_pool_path,
        artifact_sha256=actual_hash,
        manifest_path=manifest_path,
    )


def load_stock_catalog_from_manifest(
    settings: Settings,
    manifest_path: str | Path,
    *,
    stock_pool_path: str | Path,
) -> ActiveStockCatalog:
    """Load one explicitly supplied canonical release without consulting an active pointer."""

    raw_manifest_path = Path(manifest_path)
    resolved_manifest_path = (
        raw_manifest_path.resolve()
        if raw_manifest_path.is_absolute()
        else (settings.root / raw_manifest_path).resolve()
    )
    raw_stock_pool_path = Path(stock_pool_path)
    resolved_stock_pool_path = (
        raw_stock_pool_path.resolve()
        if raw_stock_pool_path.is_absolute()
        else (settings.root / raw_stock_pool_path).resolve()
    )
    return _load_catalog_from_explicit_paths(
        settings,
        manifest_path=resolved_manifest_path,
        stock_pool_path=resolved_stock_pool_path,
        require_buyable=False,
        require_operating=False,
        verify_hashes=True,
    )


def load_active_stock_catalog(settings: Settings) -> ActiveStockCatalog:
    """Load and validate the manifest-selected immutable stock-pool release."""
    catalog_settings = settings.section("stock_catalog")
    manifest_value = catalog_settings.get(
        "active_manifest_path", "data/stocks/binance_us_stock_manifest.json"
    )
    if not isinstance(manifest_value, str) or not manifest_value.strip():
        raise ValueError("stock_catalog.active_manifest_path must be a path string")
    manifest_path = settings.path(manifest_value).resolve()
    manifest = _load_manifest(manifest_path, context="active stock-catalog manifest")
    _, artifact_path, _ = _resolve_release_artifact(settings.root.resolve(), manifest)
    return _load_catalog_from_explicit_paths(
        settings,
        manifest_path=manifest_path,
        stock_pool_path=artifact_path,
        require_buyable=True,
        require_operating=bool(catalog_settings.get("require_operating_equity", True)),
        verify_hashes=bool(catalog_settings.get("verify_canonical_hashes", True)),
    )
