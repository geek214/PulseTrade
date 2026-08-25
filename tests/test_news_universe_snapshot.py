from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

import pandas as pd
import pytest

from pulsestock.config import Settings
from pulsestock.news.universe_snapshot import (
    build_canonical_universe_snapshot,
    project_rows_for_issuer,
    read_canonical_universe_snapshot,
    verify_canonical_universe_snapshot_against_inputs,
    write_canonical_universe_snapshot,
)


CAPTURED_AT = datetime(2026, 8, 24, 14, 0, tzinfo=timezone.utc)
CREATED_AT = CAPTURED_AT + timedelta(minutes=1)


def _settings(root: Path) -> Settings:
    return Settings(
        root=root,
        values={
            "stock_catalog": {
                "active_manifest_path": "must-not-be-read.json",
                "verify_canonical_hashes": True,
                "require_operating_equity": True,
            }
        },
    )


def _stock_row(
    symbol: str,
    *,
    issuer_id: str | None = None,
    cik: str | None = None,
    issuer_name: str | None = None,
    identity_status: str = "SEC_VERIFIED",
    can_buy: bool = True,
    operating: bool = True,
) -> dict[str, object]:
    number = int("".join(character for character in symbol if character.isdigit()) or "1")
    normalized_cik = cik if cik is not None else f"{number:010d}"
    return {
        "Symbol": symbol,
        "CanBuy": can_buy,
        "SecurityType": "COMMON_STOCK",
        "IsOperatingEquity": operating,
        "IssuerId": issuer_id if issuer_id is not None else f"CIK:{normalized_cik}",
        "CIK": normalized_cik,
        "IssuerName": issuer_name if issuer_name is not None else f"Issuer {symbol}",
        "IdentityStatus": identity_status,
        "NasdaqSector": "Technology",
        "NasdaqIndustry": "Software",
    }


def _write_inputs(
    root: Path,
    pool: pd.DataFrame,
    ivv: pd.DataFrame,
) -> tuple[Path, Path, Path]:
    release_id = "release-verified"
    release_dir = root / "data/stocks/releases" / release_id
    release_dir.mkdir(parents=True)
    stock_pool_path = release_dir / "stock_pool.parquet"
    pool.to_parquet(stock_pool_path, index=False)
    ivv_path = root / "inputs/ivv.csv"
    ivv_path.parent.mkdir(parents=True)
    ivv.to_csv(ivv_path, index=False)
    manifest = {
        "observed_at_utc": "2026-08-24T13:59:00+00:00",
        "counts": {"stock_pool": len(pool)},
        "release": {
            "id": release_id,
            "directory": release_dir.relative_to(root).as_posix(),
        },
        "canonical_artifacts": {
            "stock_pool": stock_pool_path.relative_to(root).as_posix(),
        },
        "canonical_artifact_sha256": {
            "stock_pool": hashlib.sha256(stock_pool_path.read_bytes()).hexdigest(),
        },
    }
    manifest_path = root / "inputs/canonical-manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path, stock_pool_path, ivv_path


def _baseline_frames() -> tuple[pd.DataFrame, pd.DataFrame]:
    ivv = pd.DataFrame(
        [
            {
                "UniverseRank": rank,
                "Symbol": f"S{rank:03d}",
                "Name": f"IVV {rank}",
                "Sector": "Technology",
                "Weight": 1.0,
            }
            for rank in range(1, 401)
        ]
    )
    pool = pd.DataFrame(
        [
            _stock_row(
                f"S{rank:03d}",
                can_buy=rank < 398,
                operating=rank < 398,
            )
            for rank in range(1, 401)
        ]
    )
    return pool, ivv


def _build(root: Path, pool: pd.DataFrame, ivv: pd.DataFrame):
    manifest_path, stock_pool_path, ivv_path = _write_inputs(root, pool, ivv)
    return (
        build_canonical_universe_snapshot(
            _settings(root),
            canonical_manifest_path=manifest_path,
            canonical_stock_pool_path=stock_pool_path,
            ivv_universe_path=ivv_path,
            universe_captured_at_utc=CAPTURED_AT,
            artifact_created_at_utc=CREATED_AT,
        ),
        manifest_path,
        stock_pool_path,
        ivv_path,
    )


def test_freezes_ordered_400_to_397_active_intersection_and_round_trips(tmp_path):
    """Fails if a non-IVV or inactive canonical row enters the frozen universe."""
    pool, ivv = _baseline_frames()

    snapshot, manifest_path, stock_pool_path, ivv_path = _build(tmp_path, pool, ivv)

    assert snapshot.schema_version == "canonical-universe-snapshot-v1"
    assert snapshot.canonical_release == "release-verified"
    assert len(snapshot.rows) == 397
    assert [row.symbol for row in snapshot.rows[:3]] == ["S001", "S002", "S003"]
    assert snapshot.rows[-1].symbol == "S397"
    assert all(row.identity_status == "verified" for row in snapshot.rows)
    assert len({row.symbol for row in snapshot.rows}) == 397
    assert all(len(value) == 64 for value in (
        snapshot.canonical_manifest_raw_sha256,
        snapshot.canonical_stock_pool_raw_sha256,
        snapshot.ivv_universe_raw_sha256,
        snapshot.ivv_normalized_rows_hash,
        snapshot.symbol_list_hash,
        snapshot.issuer_projection_hash,
        snapshot.snapshot_hash,
    ))
    output_path = tmp_path / "snapshot.json"
    write_canonical_universe_snapshot(snapshot, output_path)
    assert read_canonical_universe_snapshot(output_path) == snapshot
    verify_canonical_universe_snapshot_against_inputs(
        snapshot,
        _settings(tmp_path),
        canonical_manifest_path=manifest_path,
        canonical_stock_pool_path=stock_pool_path,
        ivv_universe_path=ivv_path,
        expected_universe_captured_at_utc=CAPTURED_AT,
        expected_artifact_created_at_utc=CREATED_AT,
    )


@pytest.mark.parametrize("tamper_target", ["manifest", "stock_pool", "ivv"])
def test_rejects_tampered_explicit_raw_inputs_instead_of_replaying_from_a_pointer(tmp_path, tamper_target):
    """Fails if raw manifest, pool, or IVV mutations escape the snapshot's hash-bound replay."""
    pool, ivv = _baseline_frames()
    snapshot, manifest_path, stock_pool_path, ivv_path = _build(tmp_path, pool, ivv)
    if tamper_target == "manifest":
        manifest_path.write_text(manifest_path.read_text(encoding="utf-8") + " ", encoding="utf-8")
    elif tamper_target == "stock_pool":
        stock_pool_path.write_bytes(stock_pool_path.read_bytes() + b"tampered")
    else:
        ivv_path.write_text(ivv_path.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    with pytest.raises((ValueError, FileNotFoundError), match="(SHA-256|snapshot|manifest|stock-pool)"):
        verify_canonical_universe_snapshot_against_inputs(
            snapshot,
            _settings(tmp_path),
            canonical_manifest_path=manifest_path,
            canonical_stock_pool_path=stock_pool_path,
            ivv_universe_path=ivv_path,
            expected_universe_captured_at_utc=CAPTURED_AT,
            expected_artifact_created_at_utc=CREATED_AT,
        )


@pytest.mark.parametrize(
    "mutate,reason",
    [
        (lambda frame: frame.drop(columns=["IssuerId"]), "required columns"),
        (lambda frame: frame.assign(CIK=""), "CIK"),
        (lambda frame: frame.assign(IdentityStatus="UNVERIFIED"), "verified"),
    ],
)
def test_rejects_missing_empty_or_unverified_identity_for_intersected_rows(tmp_path, mutate, reason):
    """Fails if a queryable symbol lacks a verified issuer identity contract."""
    pool = mutate(pd.DataFrame([_stock_row("ACME")]))
    ivv = pd.DataFrame([{"UniverseRank": 1, "Symbol": "ACME", "Name": "Acme", "Sector": "Tech", "Weight": 1.0}])

    with pytest.raises(ValueError, match=reason):
        _build(tmp_path, pool, ivv)


def test_rejects_conflicting_share_class_issuer_identity_without_name_guessing(tmp_path):
    """Fails if one issuer id can be paired with contradictory CIK evidence across share classes."""
    pool = pd.DataFrame(
        [
            _stock_row("GOOG", issuer_id="CIK:0001652044", cik="0001652044", issuer_name="Alphabet Inc."),
            _stock_row("GOOGL", issuer_id="CIK:0001652044", cik="0000000001", issuer_name="Alphabet Inc."),
        ]
    )
    ivv = pd.DataFrame(
        [
            {"UniverseRank": 1, "Symbol": "GOOG", "Name": "Alphabet", "Sector": "Tech", "Weight": 1.0},
            {"UniverseRank": 2, "Symbol": "GOOGL", "Name": "Alphabet", "Sector": "Tech", "Weight": 1.0},
        ]
    )

    with pytest.raises(ValueError, match="IssuerId.*CIK"):
        _build(tmp_path, pool, ivv)


def test_projects_verified_goog_googl_issuer_group_but_keeps_symbols_distinct(tmp_path):
    """Fails if issuer projection collapses share-class symbols or guesses by issuer display name."""
    pool = pd.DataFrame(
        [
            _stock_row("GOOG", issuer_id="CIK:0001652044", cik="0001652044", issuer_name="Alphabet Inc."),
            _stock_row("GOOGL", issuer_id="CIK:0001652044", cik="0001652044", issuer_name="Alphabet Inc."),
        ]
    )
    ivv = pd.DataFrame(
        [
            {"UniverseRank": 2, "Symbol": "GOOGL", "Name": "Alphabet", "Sector": "Tech", "Weight": 1.0},
            {"UniverseRank": 1, "Symbol": "GOOG", "Name": "Alphabet", "Sector": "Tech", "Weight": 1.0},
        ]
    )

    snapshot, *_ = _build(tmp_path, pool, ivv)

    assert [row.symbol for row in snapshot.rows] == ["GOOG", "GOOGL"]
    assert [row.symbol for row in project_rows_for_issuer(snapshot, "CIK:0001652044")] == ["GOOG", "GOOGL"]
    with pytest.raises(ValueError, match="issuer_id"):
        project_rows_for_issuer(snapshot, "Alphabet Inc.")


def test_builder_does_not_read_active_manifest_pointer(tmp_path, monkeypatch):
    """Fails if explicit snapshot construction falls back to active_manifest_path."""
    pool, ivv = _baseline_frames()

    def forbidden_active_pointer(*args, **kwargs):
        raise AssertionError("active pointer read")

    monkeypatch.setattr(
        "pulsestock.stock_catalog_runtime.load_active_stock_catalog",
        forbidden_active_pointer,
    )
    snapshot, *_ = _build(tmp_path, pool, ivv)

    assert len(snapshot.rows) == 397
