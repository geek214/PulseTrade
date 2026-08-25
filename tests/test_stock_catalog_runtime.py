from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from pulsestock.config import Settings
from pulsestock.stock_catalog_runtime import (
    load_active_stock_catalog,
    load_stock_catalog_from_manifest,
)


REQUIRED_COLUMNS = [
    "Symbol",
    "CanBuy",
    "SecurityType",
    "IsOperatingEquity",
    "IssuerId",
    "CIK",
    "IdentityStatus",
    "NasdaqSector",
    "NasdaqIndustry",
]


def _pool(*, symbol: str = "AAPL", can_buy: bool = True, operating: bool = True) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Symbol": symbol,
                "CanBuy": can_buy,
                "SecurityType": "COMMON_STOCK",
                "IsOperatingEquity": operating,
                "IssuerId": "CIK:0000320193",
                "CIK": "0000320193",
                "IdentityStatus": "SEC_VERIFIED",
                "NasdaqSector": "Technology",
                "NasdaqIndustry": "Computer Software",
            }
        ]
    )


def _settings(root: Path, **stock_catalog: object) -> Settings:
    return Settings(
        root=root,
        values={
            "stock_catalog": {
                "active_manifest_path": "data/stocks/binance_us_stock_manifest.json",
                "verify_canonical_hashes": True,
                "require_operating_equity": True,
                **stock_catalog,
            }
        },
    )


def _write_release(
    root: Path,
    pool: pd.DataFrame | None = None,
    *,
    canonical_path: str | None = None,
    expected_count: int | None = None,
) -> tuple[Path, Path]:
    release_id = "release-1"
    release_dir = root / "data/stocks/releases" / release_id
    release_dir.mkdir(parents=True)
    artifact = release_dir / "binance_us_stock_pool.parquet"
    (pool if pool is not None else _pool()).to_parquet(artifact, index=False)
    relative_artifact = canonical_path or artifact.relative_to(root).as_posix()
    manifest = {
        "observed_at_utc": "2026-08-16T09:51:42+00:00",
        "counts": {"stock_pool": len(pool) if expected_count is None and pool is not None else expected_count if expected_count is not None else 1},
        "release": {
            "id": release_id,
            "directory": release_dir.relative_to(root).as_posix(),
        },
        "canonical_artifacts": {"stock_pool": relative_artifact},
        "canonical_artifact_sha256": {
            "stock_pool": hashlib.sha256(artifact.read_bytes()).hexdigest()
        },
    }
    manifest_path = root / "data/stocks/binance_us_stock_manifest.json"
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, artifact


def test_loads_manifest_selected_immutable_release_and_normalizes_symbol(tmp_path):
    """Fails if runtime uses a compatibility export instead of the manifest-selected release."""
    manifest_path, artifact = _write_release(tmp_path, _pool(symbol="aapl"))
    compatibility = tmp_path / "data/stocks/binance_us_stock_pool.parquet"
    compatibility.parent.mkdir(parents=True, exist_ok=True)
    _pool(symbol="WRONG").to_parquet(compatibility, index=False)

    catalog = load_active_stock_catalog(_settings(tmp_path))

    assert catalog.release_id == "release-1"
    assert catalog.observed_at_utc == pd.Timestamp("2026-08-16T09:51:42+00:00")
    assert catalog.artifact_path == artifact.resolve()
    assert catalog.manifest_path == manifest_path.resolve()
    assert catalog.stock_pool["Symbol"].tolist() == ["AAPL"]


def test_tampered_canonical_parquet_is_rejected_by_sha256(tmp_path):
    """Fails if changed immutable bytes can be loaded without hash verification."""
    _, artifact = _write_release(tmp_path)
    artifact.write_bytes(artifact.read_bytes() + b"tampered")

    with pytest.raises(ValueError, match="SHA-256"):
        load_active_stock_catalog(_settings(tmp_path))


def test_canonical_path_escaping_release_directory_is_rejected(tmp_path):
    """Fails if a manifest may redirect canonical loading outside its declared release."""
    _write_release(
        tmp_path,
        canonical_path="data/stocks/releases/release-1/../../binance_us_stock_pool.parquet",
    )

    with pytest.raises(ValueError, match="release directory"):
        load_active_stock_catalog(_settings(tmp_path))


def test_duplicate_symbols_are_rejected_after_normalization(tmp_path):
    """Fails if case-variant duplicate tickers enter the canonical pool."""
    pool = pd.concat([_pool(symbol="aapl"), _pool(symbol="AAPL")], ignore_index=True)
    _write_release(tmp_path, pool)

    with pytest.raises(ValueError, match="duplicate"):
        load_active_stock_catalog(_settings(tmp_path))


def test_missing_required_column_is_rejected(tmp_path):
    """Fails if downstream identity fields are absent from the loaded catalog."""
    _write_release(tmp_path, _pool().drop(columns=["IssuerId"]))

    with pytest.raises(ValueError, match="required columns"):
        load_active_stock_catalog(_settings(tmp_path))


def test_manifest_stock_pool_count_mismatch_is_rejected(tmp_path):
    """Fails if the manifest count no longer describes the canonical pool."""
    _write_release(tmp_path, _pool(), expected_count=2)

    with pytest.raises(ValueError, match="count"):
        load_active_stock_catalog(_settings(tmp_path))


def test_valid_na_ticker_survives_as_a_string(tmp_path):
    """Fails if a valid NA ticker is coerced to a null value during loading."""
    _write_release(tmp_path, _pool(symbol="NA"))

    catalog = load_active_stock_catalog(_settings(tmp_path))

    assert catalog.stock_pool.loc[0, "Symbol"] == "NA"
    assert isinstance(catalog.stock_pool.loc[0, "Symbol"], str)


@pytest.mark.parametrize(
    ("can_buy", "operating", "expected_reason"),
    [(False, True, "buyable"), (True, False, "operating")],
)
def test_non_buyable_or_non_operating_rows_fail_closed(
    tmp_path, can_buy, operating, expected_reason
):
    """Fails if an ineligible canonical row can reach runtime consumers."""
    _write_release(tmp_path, _pool(can_buy=can_buy, operating=operating))

    with pytest.raises(ValueError, match=expected_reason):
        load_active_stock_catalog(_settings(tmp_path))


@pytest.mark.parametrize(
    ("column", "value"),
    [("CanBuy", 1), ("IsOperatingEquity", 1.0)],
)
def test_numeric_truthy_eligibility_values_are_rejected(tmp_path, column, value):
    """Fails if numeric truthy values are treated as canonical eligibility booleans."""
    pool = _pool().astype({column: object})
    pool.loc[0, column] = value
    _write_release(tmp_path, pool)

    with pytest.raises(ValueError, match="boolean True"):
        load_active_stock_catalog(_settings(tmp_path))


def test_missing_canonical_artifact_does_not_fall_back_to_compatibility_file(tmp_path):
    """Fails if a root-level compatibility export masks a missing canonical release file."""
    _, artifact = _write_release(tmp_path)
    artifact.unlink()
    compatibility = tmp_path / "data/stocks/binance_us_stock_pool.parquet"
    compatibility.parent.mkdir(parents=True, exist_ok=True)
    _pool(symbol="WRONG").to_parquet(compatibility, index=False)

    with pytest.raises(FileNotFoundError, match="canonical stock-pool artifact"):
        load_active_stock_catalog(_settings(tmp_path))


def test_explicit_loader_uses_only_the_supplied_manifest_and_stock_pool_path(tmp_path):
    """Fails if an explicit replay loader consults the configured active manifest pointer."""
    manifest_path, artifact = _write_release(tmp_path, _pool(symbol="aapl"))
    settings = _settings(tmp_path, active_manifest_path="missing-active-pointer.json")

    catalog = load_stock_catalog_from_manifest(
        settings,
        manifest_path,
        stock_pool_path=artifact,
    )

    assert catalog.stock_pool["Symbol"].tolist() == ["AAPL"]
