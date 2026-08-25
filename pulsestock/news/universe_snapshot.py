"""Immutable canonical active-universe and issuer identity snapshot."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Literal

import pandas as pd

from pulsestock.config import Settings
from pulsestock.news.workflow_primitives import (
    canonical_json_bytes,
    canonical_sha256,
    file_sha256,
    format_utc_z,
    rename_file_without_overwrite,
    validate_exact_keys,
)
from pulsestock.stock_catalog_runtime import (
    ActiveStockCatalog,
    load_stock_catalog_from_manifest,
)


_ROW_KEYS = (
    "universe_rank",
    "symbol",
    "issuer_name",
    "issuer_id",
    "cik",
    "identity_status",
    "sector",
    "can_buy",
)
_SNAPSHOT_KEYS = (
    "schema_version",
    "canonical_release",
    "universe_captured_at_utc",
    "artifact_created_at_utc",
    "canonical_manifest_raw_sha256",
    "canonical_stock_pool_raw_sha256",
    "ivv_universe_raw_sha256",
    "ivv_normalized_rows_hash",
    "rows",
    "symbol_list_hash",
    "issuer_projection_hash",
    "snapshot_hash",
)
_REQUIRED_IVV_COLUMNS = frozenset({"UniverseRank", "Symbol", "Name", "Sector", "Weight"})
_REQUIRED_IDENTITY_COLUMNS = frozenset({"IssuerId", "CIK", "IssuerName", "IdentityStatus"})


def _utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _parse_utc_z(value: object, *, context: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be a strict UTC Z string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{context} is invalid") from exc
    normalized = _utc(parsed, context=context)
    if value != format_utc_z(normalized):
        raise ValueError(f"{context} must be a strict UTC Z string")
    return normalized


def _text(value: object, *, context: str) -> str:
    if value is None or pd.isna(value) or not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} is required")
    return value.strip()


def _sha256(value: object, *, context: str) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in "0123456789abcdef" for char in value):
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


def _normalise_symbol(value: object, *, context: str) -> str:
    if value is None or pd.isna(value):
        raise ValueError(f"{context} is required")
    symbol = str(value).strip().upper().replace(".", "-")
    if not symbol:
        raise ValueError(f"{context} is required")
    return symbol


def _normalise_cik(value: object, *, context: str) -> str:
    if value is None or pd.isna(value):
        raise ValueError(f"{context} is required")
    raw = str(value).strip()
    if not raw.isdigit() or len(raw) > 10:
        raise ValueError(f"{context} must contain at most ten digits")
    return raw.zfill(10)


def _positive_rank(value: object, *, context: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{context} must be a positive integer")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context} must be a positive integer") from exc
    if not math.isfinite(numeric) or not numeric.is_integer() or numeric < 1:
        raise ValueError(f"{context} must be a positive integer")
    return int(numeric)


def _finite_weight(value: object, *, context: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{context} must be finite")
    try:
        numeric = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{context} must be finite") from exc
    if not math.isfinite(numeric):
        raise ValueError(f"{context} must be finite")
    return numeric


def _normalise_ivv_rows(path: Path) -> tuple[tuple[dict[str, object], ...], pd.DataFrame]:
    if not path.is_file():
        raise FileNotFoundError(f"IVV universe source not found: {path}")
    try:
        frame = pd.read_csv(path)
    except (OSError, pd.errors.ParserError) as exc:
        raise ValueError(f"IVV universe source is unreadable: {path}") from exc
    missing = sorted(_REQUIRED_IVV_COLUMNS.difference(frame.columns))
    if missing:
        raise ValueError(f"IVV universe source is missing required columns: {missing}")
    rows: list[dict[str, object]] = []
    for index, value in frame.iterrows():
        rows.append(
            {
                "universe_rank": _positive_rank(value["UniverseRank"], context=f"IVV row {index} UniverseRank"),
                "symbol": _normalise_symbol(value["Symbol"], context=f"IVV row {index} Symbol"),
                "name": _text(value["Name"], context=f"IVV row {index} Name"),
                "sector": _text(value["Sector"], context=f"IVV row {index} Sector"),
                "weight": _finite_weight(value["Weight"], context=f"IVV row {index} Weight"),
            }
        )
    ordered = tuple(sorted(rows, key=lambda item: item["universe_rank"]))
    ranks = [item["universe_rank"] for item in ordered]
    symbols = [item["symbol"] for item in ordered]
    if len(set(ranks)) != len(ranks):
        raise ValueError("IVV universe contains duplicate UniverseRank values")
    if len(set(symbols)) != len(symbols):
        raise ValueError("IVV universe contains duplicate normalized symbols")
    return ordered, frame


def _identity_rows(catalog: ActiveStockCatalog) -> dict[str, dict[str, object]]:
    missing = sorted(_REQUIRED_IDENTITY_COLUMNS.difference(catalog.stock_pool.columns))
    if missing:
        raise ValueError(f"canonical stock-pool is missing required identity columns: {missing}")
    rows: dict[str, dict[str, object]] = {}
    issuer_ciks: dict[str, str] = {}
    ciks_to_issuer: dict[str, str] = {}
    for index, value in catalog.stock_pool.iterrows():
        symbol = _normalise_symbol(value["Symbol"], context=f"canonical stock-pool row {index} Symbol")
        if symbol in rows:
            raise ValueError("canonical stock-pool contains duplicate normalized symbols")
        can_buy = value["CanBuy"]
        operating = value["IsOperatingEquity"]
        if not pd.api.types.is_bool(can_buy) or not pd.api.types.is_bool(operating):
            raise ValueError("canonical stock-pool eligibility values must be booleans")
        issuer_id = _text(value["IssuerId"], context=f"canonical stock-pool row {index} IssuerId")
        cik = _normalise_cik(value["CIK"], context=f"canonical stock-pool row {index} CIK")
        if issuer_id != f"CIK:{cik}":
            raise ValueError("canonical stock-pool IssuerId and CIK conflict")
        identity_status = _text(
            value["IdentityStatus"], context=f"canonical stock-pool row {index} IdentityStatus"
        ).casefold()
        if identity_status != "sec_verified":
            raise ValueError("canonical stock-pool identity must be SEC verified")
        prior_cik = issuer_ciks.setdefault(issuer_id, cik)
        if prior_cik != cik or ciks_to_issuer.setdefault(cik, issuer_id) != issuer_id:
            raise ValueError("canonical stock-pool has conflicting IssuerId and CIK mapping")
        rows[symbol] = {
            "issuer_name": _text(value["IssuerName"], context=f"canonical stock-pool row {index} IssuerName"),
            "issuer_id": issuer_id,
            "cik": cik,
            "sector": _text(value["NasdaqSector"], context=f"canonical stock-pool row {index} NasdaqSector"),
            "can_buy": bool(can_buy),
            "is_operating_equity": bool(operating),
        }
    return rows


@dataclass(frozen=True)
class CanonicalUniverseRowV1:
    universe_rank: int
    symbol: str
    issuer_name: str
    issuer_id: str
    cik: str
    identity_status: Literal["verified"]
    sector: str
    can_buy: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "universe_rank", _positive_rank(self.universe_rank, context="universe_rank"))
        object.__setattr__(self, "symbol", _normalise_symbol(self.symbol, context="symbol"))
        object.__setattr__(self, "issuer_name", _text(self.issuer_name, context="issuer_name"))
        issuer_id = _text(self.issuer_id, context="issuer_id")
        cik = _normalise_cik(self.cik, context="cik")
        if issuer_id != f"CIK:{cik}":
            raise ValueError("issuer_id and cik conflict")
        object.__setattr__(self, "issuer_id", issuer_id)
        object.__setattr__(self, "cik", cik)
        if self.identity_status != "verified":
            raise ValueError("identity_status must be verified")
        object.__setattr__(self, "sector", _text(self.sector, context="sector"))
        if not isinstance(self.can_buy, bool) or not self.can_buy:
            raise ValueError("can_buy must be boolean True")

    def to_mapping(self) -> dict[str, object]:
        return {
            "universe_rank": self.universe_rank,
            "symbol": self.symbol,
            "issuer_name": self.issuer_name,
            "issuer_id": self.issuer_id,
            "cik": self.cik,
            "identity_status": self.identity_status,
            "sector": self.sector,
            "can_buy": self.can_buy,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "CanonicalUniverseRowV1":
        validate_exact_keys(value, _ROW_KEYS, context="canonical universe row")
        return cls(**dict(value))


def _issuer_projection(rows: Sequence[CanonicalUniverseRowV1]) -> list[dict[str, object]]:
    grouped: dict[str, list[str]] = {}
    for row in rows:
        grouped.setdefault(row.issuer_id, []).append(row.symbol)
    return [
        {"issuer_id": issuer_id, "symbols": symbols}
        for issuer_id, symbols in sorted(grouped.items())
    ]


@dataclass(frozen=True)
class CanonicalUniverseSnapshotV1:
    schema_version: Literal["canonical-universe-snapshot-v1"]
    canonical_release: str
    universe_captured_at_utc: datetime
    artifact_created_at_utc: datetime
    canonical_manifest_raw_sha256: str
    canonical_stock_pool_raw_sha256: str
    ivv_universe_raw_sha256: str
    ivv_normalized_rows_hash: str
    rows: tuple[CanonicalUniverseRowV1, ...]
    symbol_list_hash: str
    issuer_projection_hash: str
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "canonical-universe-snapshot-v1":
            raise ValueError("unsupported canonical universe snapshot schema_version")
        object.__setattr__(self, "canonical_release", _text(self.canonical_release, context="canonical_release"))
        captured = _utc(self.universe_captured_at_utc, context="universe_captured_at_utc")
        created = _utc(self.artifact_created_at_utc, context="artifact_created_at_utc")
        if captured > created:
            raise ValueError("universe_captured_at_utc must not follow artifact_created_at_utc")
        object.__setattr__(self, "universe_captured_at_utc", captured)
        object.__setattr__(self, "artifact_created_at_utc", created)
        for name in (
            "canonical_manifest_raw_sha256",
            "canonical_stock_pool_raw_sha256",
            "ivv_universe_raw_sha256",
            "ivv_normalized_rows_hash",
            "symbol_list_hash",
            "issuer_projection_hash",
        ):
            object.__setattr__(self, name, _sha256(getattr(self, name), context=name))
        rows = tuple(self.rows)
        if not rows or any(not isinstance(row, CanonicalUniverseRowV1) for row in rows):
            raise ValueError("rows must be a non-empty tuple of CanonicalUniverseRowV1 values")
        if rows != tuple(sorted(rows, key=lambda row: row.universe_rank)):
            raise ValueError("canonical universe rows must be ordered by universe_rank")
        if len({row.universe_rank for row in rows}) != len(rows):
            raise ValueError("canonical universe ranks must be unique")
        if len({row.symbol for row in rows}) != len(rows):
            raise ValueError("canonical universe symbols must be unique")
        issuer_ciks: dict[str, str] = {}
        for row in rows:
            prior_cik = issuer_ciks.setdefault(row.issuer_id, row.cik)
            if prior_cik != row.cik:
                raise ValueError("canonical universe issuer projection has conflicting CIK values")
        object.__setattr__(self, "rows", rows)
        if self.symbol_list_hash != canonical_sha256([row.symbol for row in rows]):
            raise ValueError("symbol_list_hash does not match ordered rows")
        if self.issuer_projection_hash != canonical_sha256(_issuer_projection(rows)):
            raise ValueError("issuer_projection_hash does not match ordered rows")
        expected_hash = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if _sha256(self.snapshot_hash, context="snapshot_hash") != expected_hash:
            raise ValueError("snapshot_hash does not match canonical universe payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "canonical_release": self.canonical_release,
            "universe_captured_at_utc": format_utc_z(self.universe_captured_at_utc),
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "canonical_manifest_raw_sha256": self.canonical_manifest_raw_sha256,
            "canonical_stock_pool_raw_sha256": self.canonical_stock_pool_raw_sha256,
            "ivv_universe_raw_sha256": self.ivv_universe_raw_sha256,
            "ivv_normalized_rows_hash": self.ivv_normalized_rows_hash,
            "rows": [row.to_mapping() for row in self.rows],
            "symbol_list_hash": self.symbol_list_hash,
            "issuer_projection_hash": self.issuer_projection_hash,
        }
        if include_snapshot_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "CanonicalUniverseSnapshotV1":
        validate_exact_keys(value, _SNAPSHOT_KEYS, context="canonical universe snapshot")
        raw_rows = value["rows"]
        if not isinstance(raw_rows, list) or any(not isinstance(row, Mapping) for row in raw_rows):
            raise TypeError("canonical universe rows must be a list of mappings")
        return cls(
            schema_version=value["schema_version"],
            canonical_release=value["canonical_release"],
            universe_captured_at_utc=_parse_utc_z(value["universe_captured_at_utc"], context="universe_captured_at_utc"),
            artifact_created_at_utc=_parse_utc_z(value["artifact_created_at_utc"], context="artifact_created_at_utc"),
            canonical_manifest_raw_sha256=value["canonical_manifest_raw_sha256"],
            canonical_stock_pool_raw_sha256=value["canonical_stock_pool_raw_sha256"],
            ivv_universe_raw_sha256=value["ivv_universe_raw_sha256"],
            ivv_normalized_rows_hash=value["ivv_normalized_rows_hash"],
            rows=tuple(CanonicalUniverseRowV1.from_mapping(row) for row in raw_rows),
            symbol_list_hash=value["symbol_list_hash"],
            issuer_projection_hash=value["issuer_projection_hash"],
            snapshot_hash=value["snapshot_hash"],
        )


def build_canonical_universe_snapshot(
    settings: Settings,
    *,
    canonical_manifest_path: str | Path,
    canonical_stock_pool_path: str | Path,
    ivv_universe_path: str | Path,
    universe_captured_at_utc: datetime,
    artifact_created_at_utc: datetime,
) -> CanonicalUniverseSnapshotV1:
    """Freeze one explicit IVV/canonical active universe before provider work begins."""

    captured = _utc(universe_captured_at_utc, context="universe_captured_at_utc")
    created = _utc(artifact_created_at_utc, context="artifact_created_at_utc")
    if captured > created:
        raise ValueError("universe_captured_at_utc must not follow artifact_created_at_utc")
    manifest_path = Path(canonical_manifest_path)
    stock_pool_path = Path(canonical_stock_pool_path)
    ivv_path = Path(ivv_universe_path)
    catalog = load_stock_catalog_from_manifest(
        settings,
        manifest_path,
        stock_pool_path=stock_pool_path,
    )
    ivv_rows, _ = _normalise_ivv_rows(ivv_path)
    identities = _identity_rows(catalog)
    rows: list[CanonicalUniverseRowV1] = []
    for ivv_row in ivv_rows:
        identity = identities.get(ivv_row["symbol"])
        if identity is None or not identity["can_buy"] or not identity["is_operating_equity"]:
            continue
        rows.append(
            CanonicalUniverseRowV1(
                universe_rank=ivv_row["universe_rank"],
                symbol=ivv_row["symbol"],
                issuer_name=identity["issuer_name"],
                issuer_id=identity["issuer_id"],
                cik=identity["cik"],
                identity_status="verified",
                sector=identity["sector"],
                can_buy=True,
            )
        )
    normalized_ivv_hash = canonical_sha256(ivv_rows)
    symbol_hash = canonical_sha256([row.symbol for row in rows])
    projection_hash = canonical_sha256(_issuer_projection(rows))
    payload = {
        "schema_version": "canonical-universe-snapshot-v1",
        "canonical_release": catalog.release_id,
        "universe_captured_at_utc": format_utc_z(captured),
        "artifact_created_at_utc": format_utc_z(created),
        "canonical_manifest_raw_sha256": file_sha256(manifest_path),
        "canonical_stock_pool_raw_sha256": catalog.artifact_sha256,
        "ivv_universe_raw_sha256": file_sha256(ivv_path),
        "ivv_normalized_rows_hash": normalized_ivv_hash,
        "rows": [row.to_mapping() for row in rows],
        "symbol_list_hash": symbol_hash,
        "issuer_projection_hash": projection_hash,
    }
    return CanonicalUniverseSnapshotV1(
        schema_version="canonical-universe-snapshot-v1",
        canonical_release=catalog.release_id,
        universe_captured_at_utc=captured,
        artifact_created_at_utc=created,
        canonical_manifest_raw_sha256=payload["canonical_manifest_raw_sha256"],
        canonical_stock_pool_raw_sha256=payload["canonical_stock_pool_raw_sha256"],
        ivv_universe_raw_sha256=payload["ivv_universe_raw_sha256"],
        ivv_normalized_rows_hash=normalized_ivv_hash,
        rows=tuple(rows),
        symbol_list_hash=symbol_hash,
        issuer_projection_hash=projection_hash,
        snapshot_hash=canonical_sha256(payload),
    )


def verify_canonical_universe_snapshot_against_inputs(
    snapshot: CanonicalUniverseSnapshotV1,
    settings: Settings,
    *,
    canonical_manifest_path: str | Path,
    canonical_stock_pool_path: str | Path,
    ivv_universe_path: str | Path,
    expected_universe_captured_at_utc: datetime,
    expected_artifact_created_at_utc: datetime,
) -> None:
    """Contextually verify the snapshot against only its explicit immutable inputs."""

    if not isinstance(snapshot, CanonicalUniverseSnapshotV1):
        raise TypeError("snapshot must be CanonicalUniverseSnapshotV1")
    CanonicalUniverseSnapshotV1.from_mapping(json.loads(canonical_json_bytes(snapshot.to_mapping())))
    expected_captured = _utc(expected_universe_captured_at_utc, context="expected_universe_captured_at_utc")
    expected_created = _utc(expected_artifact_created_at_utc, context="expected_artifact_created_at_utc")
    if (snapshot.universe_captured_at_utc, snapshot.artifact_created_at_utc) != (expected_captured, expected_created):
        raise ValueError("canonical universe snapshot times do not match expected context")
    rebuilt = build_canonical_universe_snapshot(
        settings,
        canonical_manifest_path=canonical_manifest_path,
        canonical_stock_pool_path=canonical_stock_pool_path,
        ivv_universe_path=ivv_universe_path,
        universe_captured_at_utc=expected_captured,
        artifact_created_at_utc=expected_created,
    )
    if canonical_json_bytes(rebuilt.to_mapping()) != canonical_json_bytes(snapshot.to_mapping()):
        raise ValueError("canonical universe snapshot does not match explicit raw input context")


def project_rows_for_issuer(
    snapshot: CanonicalUniverseSnapshotV1,
    issuer_id: str,
) -> tuple[CanonicalUniverseRowV1, ...]:
    """Project a verified issuer id to its existing share classes; never infer by name."""

    if not isinstance(snapshot, CanonicalUniverseSnapshotV1):
        raise TypeError("snapshot must be CanonicalUniverseSnapshotV1")
    value = _text(issuer_id, context="issuer_id")
    if not value.startswith("CIK:"):
        raise ValueError("issuer_id must be a verified CIK issuer id")
    rows = tuple(row for row in snapshot.rows if row.issuer_id == value)
    if not rows:
        raise ValueError("issuer_id is absent from canonical universe snapshot")
    return rows


def _write_snapshot(snapshot: CanonicalUniverseSnapshotV1, path: str | Path) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=str(destination.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()))
            handle.flush()
            os.fsync(handle.fileno())
        rename_file_without_overwrite(temporary, destination)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def write_canonical_universe_snapshot(snapshot: CanonicalUniverseSnapshotV1, path: str | Path) -> None:
    if not isinstance(snapshot, CanonicalUniverseSnapshotV1):
        raise TypeError("snapshot must be CanonicalUniverseSnapshotV1")
    _write_snapshot(snapshot, path)


def read_canonical_universe_snapshot(path: str | Path) -> CanonicalUniverseSnapshotV1:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise TypeError("canonical universe snapshot must be a mapping")
    return CanonicalUniverseSnapshotV1.from_mapping(value)


__all__ = [
    "CanonicalUniverseRowV1",
    "CanonicalUniverseSnapshotV1",
    "build_canonical_universe_snapshot",
    "project_rows_for_issuer",
    "read_canonical_universe_snapshot",
    "verify_canonical_universe_snapshot_against_inputs",
    "write_canonical_universe_snapshot",
]
