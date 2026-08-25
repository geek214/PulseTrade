"""Immutable, replay-safe inputs for the formal H18 ranking boundary.

This module intentionally has no pipeline or provider imports.  A ranking
snapshot is an intrinsic artifact: replay verifies its frozen rows and hashes
without opening the mutable files recorded in its source manifest.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal
from zoneinfo import ZoneInfo

import pandas as pd

from pulsestock.news.workflow_primitives import (
    canonical_json_bytes,
    canonical_sha256,
    file_sha256,
    format_utc_z,
    validate_exact_keys,
)


_SHA256_LENGTH = 64
_SOURCE_FILE_KEYS = ("logical_name", "source_artifact_id", "raw_sha256")
_SOURCE_MANIFEST_KEYS = (
    "schema_version",
    "canonical_universe_snapshot_hash",
    "price_files",
    "fundamental_files",
    "prepared_fundamental_cache_sha256",
    "config_source_sha256",
    "manifest_hash",
)
_CONFIG_KEYS = (
    "horizon_days",
    "regression_weight",
    "probability_weight",
    "target_top_quantile",
    "top_primary",
    "max_sector_weight",
    "require_validated_model_for_trade",
    "minimum_validation_rank_ic",
    "minimum_validation_net_excess_return",
    "with_chronos",
    "with_overlays",
    "research_features_enabled",
    "excluded_symbols",
)
_UNIVERSE_SOURCE_ROW_KEYS = ("universe_rank", "symbol", "name", "sector", "weight")
_UNIVERSE_ROW_KEYS = ("universe_rank", "symbol", "sector", "can_buy")
_FEATURE_ROW_KEYS = (
    "signal_session_date",
    "reference_rank",
    "symbol",
    "sector",
    "can_buy",
    "canonical_can_buy",
    "price_data_status",
    "fundamental_data_status",
    "feature_row_complete",
    "feature_values",
)
_SNAPSHOT_KEYS = (
    "schema_version",
    "information_cutoff_utc",
    "signal_session_date",
    "market_timezone",
    "regular_session_close_local",
    "benchmark_symbol",
    "canonical_release",
    "canonical_manifest_hash",
    "canonical_universe_snapshot_hash",
    "issuer_projection_hash",
    "ranking_source_manifest",
    "ranking_source_manifest_hash",
    "universe_source_rows_hash",
    "feature_pipeline_version",
    "feature_columns",
    "feature_columns_hash",
    "model_id",
    "model_sha256",
    "resolved_config",
    "ranking_config_hash",
    "universe_source_rows",
    "universe_rows",
    "feature_rows",
    "feature_reference_universe_hash",
    "scoring_matrix_hash",
    "sector_metadata_hash",
    "snapshot_hash",
)


def _text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{context} is required")
    return value.strip()


def _sha256(value: object, *, context: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != _SHA256_LENGTH
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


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


def _date(value: object, *, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be YYYY-MM-DD")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{context} must be YYYY-MM-DD") from exc
    if value != parsed.strftime("%Y-%m-%d"):
        raise ValueError(f"{context} must be YYYY-MM-DD")
    return value


def _session_close_utc(*, signal_session_date: str, market_timezone: str, close_local: str) -> datetime:
    if not isinstance(close_local, str):
        raise TypeError("regular_session_close_local must be HH:MM:SS")
    try:
        close_time = datetime.strptime(close_local, "%H:%M:%S").time()
    except ValueError as exc:
        raise ValueError("regular_session_close_local must be HH:MM:SS") from exc
    if close_local != close_time.isoformat():
        raise ValueError("regular_session_close_local must be HH:MM:SS")
    try:
        zone = ZoneInfo(market_timezone)
    except Exception as exc:  # pragma: no cover - platform zone database detail
        raise ValueError("market_timezone must be an IANA timezone") from exc
    local = datetime.combine(datetime.strptime(signal_session_date, "%Y-%m-%d").date(), close_time, tzinfo=zone)
    return local.astimezone(timezone.utc)


def _symbol(value: object, *, context: str) -> str:
    symbol = _text(value, context=context).upper().replace(".", "-")
    if symbol != value.strip().upper().replace(".", "-"):
        raise ValueError(f"{context} is invalid")
    return symbol


def _positive_integer(value: object, *, context: str, allow_zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{context} must be an integer")
    if value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f"{context} must be positive")
    return value


def _finite(value: object, *, context: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{context} must be finite")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ValueError(f"{context} must be finite")
    return numeric


def _bool(value: object, *, context: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{context} must be boolean")
    return value


@dataclass(frozen=True)
class SourceFileDigestV1:
    logical_name: str
    source_artifact_id: str
    raw_sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "logical_name", _text(self.logical_name, context="logical_name"))
        object.__setattr__(self, "source_artifact_id", _text(self.source_artifact_id, context="source_artifact_id"))
        object.__setattr__(self, "raw_sha256", _sha256(self.raw_sha256, context="raw_sha256"))

    def to_mapping(self) -> dict[str, object]:
        return {field.name: getattr(self, field.name) for field in fields(self)}

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "SourceFileDigestV1":
        validate_exact_keys(value, _SOURCE_FILE_KEYS, context="ranking source file")
        return cls(**dict(value))


@dataclass(frozen=True)
class RankingSourceManifestV1:
    schema_version: Literal["ranking-source-manifest-v1"]
    canonical_universe_snapshot_hash: str
    price_files: tuple[SourceFileDigestV1, ...]
    fundamental_files: tuple[SourceFileDigestV1, ...]
    prepared_fundamental_cache_sha256: str | Literal["DISABLED"]
    config_source_sha256: str
    manifest_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "ranking-source-manifest-v1":
            raise ValueError("unsupported ranking source manifest schema_version")
        object.__setattr__(self, "canonical_universe_snapshot_hash", _sha256(self.canonical_universe_snapshot_hash, context="canonical_universe_snapshot_hash"))
        for name in ("price_files", "fundamental_files"):
            items = tuple(getattr(self, name))
            if any(not isinstance(item, SourceFileDigestV1) for item in items):
                raise ValueError(f"{name} must contain SourceFileDigestV1 values")
            logical_names = [item.logical_name for item in items]
            artifact_ids = [item.source_artifact_id for item in items]
            if len(set(logical_names)) != len(logical_names) or len(set(artifact_ids)) != len(artifact_ids):
                raise ValueError(f"{name} contains duplicate source identity")
            if items != tuple(sorted(items, key=lambda item: (item.logical_name, item.source_artifact_id))):
                raise ValueError(f"{name} must use canonical source order")
            object.__setattr__(self, name, items)
        if not self.price_files:
            raise ValueError("price_files must contain at least one source")
        all_files = (*self.price_files, *self.fundamental_files)
        all_logical_names = [item.logical_name for item in all_files]
        all_artifact_ids = [item.source_artifact_id for item in all_files]
        if len(set(all_logical_names)) != len(all_logical_names) or len(set(all_artifact_ids)) != len(all_artifact_ids):
            raise ValueError("ranking source manifest contains duplicate source identity across categories")
        cache_hash = self.prepared_fundamental_cache_sha256
        if cache_hash != "DISABLED":
            cache_hash = _sha256(cache_hash, context="prepared_fundamental_cache_sha256")
        object.__setattr__(self, "prepared_fundamental_cache_sha256", cache_hash)
        object.__setattr__(self, "config_source_sha256", _sha256(self.config_source_sha256, context="config_source_sha256"))
        expected = canonical_sha256(self.to_mapping(include_manifest_hash=False))
        if _sha256(self.manifest_hash, context="manifest_hash") != expected:
            raise ValueError("ranking source manifest hash does not match payload")

    def to_mapping(self, *, include_manifest_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "canonical_universe_snapshot_hash": self.canonical_universe_snapshot_hash,
            "price_files": [item.to_mapping() for item in self.price_files],
            "fundamental_files": [item.to_mapping() for item in self.fundamental_files],
            "prepared_fundamental_cache_sha256": self.prepared_fundamental_cache_sha256,
            "config_source_sha256": self.config_source_sha256,
        }
        if include_manifest_hash:
            value["manifest_hash"] = self.manifest_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "RankingSourceManifestV1":
        validate_exact_keys(value, _SOURCE_MANIFEST_KEYS, context="ranking source manifest")
        price_files = value["price_files"]
        fundamental_files = value["fundamental_files"]
        if not isinstance(price_files, list) or not isinstance(fundamental_files, list):
            raise TypeError("ranking source manifest file lists must be lists")
        if any(not isinstance(item, Mapping) for item in [*price_files, *fundamental_files]):
            raise TypeError("ranking source manifest file entries must be mappings")
        return cls(
            schema_version=value["schema_version"],
            canonical_universe_snapshot_hash=value["canonical_universe_snapshot_hash"],
            price_files=tuple(SourceFileDigestV1.from_mapping(item) for item in price_files),
            fundamental_files=tuple(SourceFileDigestV1.from_mapping(item) for item in fundamental_files),
            prepared_fundamental_cache_sha256=value["prepared_fundamental_cache_sha256"],
            config_source_sha256=value["config_source_sha256"],
            manifest_hash=value["manifest_hash"],
        )


@dataclass(frozen=True)
class FrozenRankingConfig:
    horizon_days: int
    regression_weight: float
    probability_weight: float
    target_top_quantile: float
    top_primary: int
    max_sector_weight: float
    require_validated_model_for_trade: bool
    minimum_validation_rank_ic: float
    minimum_validation_net_excess_return: float
    with_chronos: bool
    with_overlays: bool
    research_features_enabled: bool
    excluded_symbols: tuple[str, ...]

    def __post_init__(self) -> None:
        if _positive_integer(self.horizon_days, context="horizon_days") != 18:
            raise ValueError("formal ranking config must freeze horizon_days=18")
        object.__setattr__(self, "horizon_days", 18)
        for name in ("regression_weight", "probability_weight", "target_top_quantile", "max_sector_weight", "minimum_validation_rank_ic", "minimum_validation_net_excess_return"):
            object.__setattr__(self, name, _finite(getattr(self, name), context=name))
        if not 0.5 < self.target_top_quantile <= 1.0:
            raise ValueError("target_top_quantile must be in (0.5, 1.0]")
        if not 0.0 < self.max_sector_weight <= 1.0:
            raise ValueError("max_sector_weight must be in (0, 1]")
        object.__setattr__(self, "top_primary", _positive_integer(self.top_primary, context="top_primary"))
        for name in ("require_validated_model_for_trade", "with_chronos", "with_overlays", "research_features_enabled"):
            object.__setattr__(self, name, _bool(getattr(self, name), context=name))
        if self.with_chronos or self.with_overlays:
            raise ValueError("formal ranking config disables Chronos and overlays")
        excluded = tuple(_symbol(value, context="excluded_symbols") for value in self.excluded_symbols)
        if len(excluded) != len(set(excluded)):
            raise ValueError("excluded_symbols contains duplicates")
        object.__setattr__(self, "excluded_symbols", excluded)

    def to_mapping(self) -> dict[str, object]:
        value = {field.name: getattr(self, field.name) for field in fields(self)}
        value["excluded_symbols"] = list(self.excluded_symbols)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "FrozenRankingConfig":
        validate_exact_keys(value, _CONFIG_KEYS, context="frozen ranking config")
        excluded = value["excluded_symbols"]
        if not isinstance(excluded, list):
            raise TypeError("excluded_symbols must be a list")
        return cls(**{**dict(value), "excluded_symbols": tuple(excluded)})


@dataclass(frozen=True)
class ModelUniverseSourceRow:
    universe_rank: int
    symbol: str
    name: str
    sector: str
    weight: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "universe_rank", _positive_integer(self.universe_rank, context="universe_rank"))
        object.__setattr__(self, "symbol", _symbol(self.symbol, context="symbol"))
        object.__setattr__(self, "name", _text(self.name, context="name"))
        object.__setattr__(self, "sector", _text(self.sector, context="sector"))
        object.__setattr__(self, "weight", _finite(self.weight, context="weight"))

    def to_mapping(self) -> dict[str, object]:
        return {field.name: getattr(self, field.name) for field in fields(self)}

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "ModelUniverseSourceRow":
        validate_exact_keys(value, _UNIVERSE_SOURCE_ROW_KEYS, context="ranking universe source row")
        return cls(**dict(value))


@dataclass(frozen=True)
class RankingUniverseRow:
    universe_rank: int
    symbol: str
    sector: str
    can_buy: bool

    def __post_init__(self) -> None:
        object.__setattr__(self, "universe_rank", _positive_integer(self.universe_rank, context="universe_rank"))
        object.__setattr__(self, "symbol", _symbol(self.symbol, context="symbol"))
        object.__setattr__(self, "sector", _text(self.sector, context="sector"))
        object.__setattr__(self, "can_buy", _bool(self.can_buy, context="can_buy"))

    def to_mapping(self) -> dict[str, object]:
        return {field.name: getattr(self, field.name) for field in fields(self)}

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "RankingUniverseRow":
        validate_exact_keys(value, _UNIVERSE_ROW_KEYS, context="ranking universe row")
        return cls(**dict(value))


@dataclass(frozen=True)
class FrozenFeatureRow:
    signal_session_date: str
    reference_rank: int
    symbol: str
    sector: str
    can_buy: bool
    canonical_can_buy: bool
    price_data_status: str
    fundamental_data_status: str
    feature_row_complete: bool
    feature_values: tuple[float | None, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "signal_session_date", _date(self.signal_session_date, context="signal_session_date"))
        object.__setattr__(self, "reference_rank", _positive_integer(self.reference_rank, context="reference_rank", allow_zero=True))
        object.__setattr__(self, "symbol", _symbol(self.symbol, context="symbol"))
        object.__setattr__(self, "sector", _text(self.sector, context="sector"))
        object.__setattr__(self, "can_buy", _bool(self.can_buy, context="can_buy"))
        object.__setattr__(self, "canonical_can_buy", _bool(self.canonical_can_buy, context="canonical_can_buy"))
        object.__setattr__(self, "price_data_status", _text(self.price_data_status, context="price_data_status").upper())
        object.__setattr__(self, "fundamental_data_status", _text(self.fundamental_data_status, context="fundamental_data_status").upper())
        object.__setattr__(self, "feature_row_complete", _bool(self.feature_row_complete, context="feature_row_complete"))
        normalized: list[float | None] = []
        for value in tuple(self.feature_values):
            if value is None:
                normalized.append(None)
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError("feature_values must be numbers or null")
            numeric = float(value)
            normalized.append(numeric if math.isfinite(numeric) else None)
        object.__setattr__(self, "feature_values", tuple(normalized))

    def to_mapping(self) -> dict[str, object]:
        value = {field.name: getattr(self, field.name) for field in fields(self)}
        value["feature_values"] = list(self.feature_values)
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "FrozenFeatureRow":
        validate_exact_keys(value, _FEATURE_ROW_KEYS, context="frozen feature row")
        features = value["feature_values"]
        if not isinstance(features, list):
            raise TypeError("feature_values must be a list")
        return cls(**{**dict(value), "feature_values": tuple(features)})


@dataclass(frozen=True)
class RankingInputSnapshot:
    schema_version: Literal["ranking-input-snapshot-v1"]
    information_cutoff_utc: datetime
    signal_session_date: str
    market_timezone: str
    regular_session_close_local: str
    benchmark_symbol: str
    canonical_release: str
    canonical_manifest_hash: str
    canonical_universe_snapshot_hash: str
    issuer_projection_hash: str
    ranking_source_manifest: RankingSourceManifestV1
    ranking_source_manifest_hash: str
    universe_source_rows_hash: str
    feature_pipeline_version: str
    feature_columns: tuple[str, ...]
    feature_columns_hash: str
    model_id: str
    model_sha256: str
    resolved_config: FrozenRankingConfig
    ranking_config_hash: str
    universe_source_rows: tuple[ModelUniverseSourceRow, ...]
    universe_rows: tuple[RankingUniverseRow, ...]
    feature_rows: tuple[FrozenFeatureRow, ...]
    feature_reference_universe_hash: str
    scoring_matrix_hash: str
    sector_metadata_hash: str
    snapshot_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "ranking-input-snapshot-v1":
            raise ValueError("unsupported ranking input snapshot schema_version")
        cutoff = _utc(self.information_cutoff_utc, context="information_cutoff_utc")
        session_date = _date(self.signal_session_date, context="signal_session_date")
        timezone_name = _text(self.market_timezone, context="market_timezone")
        close_local = _text(self.regular_session_close_local, context="regular_session_close_local")
        if _session_close_utc(signal_session_date=session_date, market_timezone=timezone_name, close_local=close_local) > cutoff:
            raise ValueError("information_cutoff_utc precedes the signal session close")
        object.__setattr__(self, "information_cutoff_utc", cutoff)
        object.__setattr__(self, "signal_session_date", session_date)
        object.__setattr__(self, "market_timezone", timezone_name)
        object.__setattr__(self, "regular_session_close_local", close_local)
        object.__setattr__(self, "benchmark_symbol", _symbol(self.benchmark_symbol, context="benchmark_symbol"))
        object.__setattr__(self, "canonical_release", _text(self.canonical_release, context="canonical_release"))
        for name in ("canonical_manifest_hash", "canonical_universe_snapshot_hash", "issuer_projection_hash", "ranking_source_manifest_hash", "universe_source_rows_hash", "feature_columns_hash", "model_sha256", "ranking_config_hash", "feature_reference_universe_hash", "scoring_matrix_hash", "sector_metadata_hash"):
            object.__setattr__(self, name, _sha256(getattr(self, name), context=name))
        object.__setattr__(self, "feature_pipeline_version", _text(self.feature_pipeline_version, context="feature_pipeline_version"))
        object.__setattr__(self, "model_id", _text(self.model_id, context="model_id"))
        if not isinstance(self.ranking_source_manifest, RankingSourceManifestV1):
            raise ValueError("ranking_source_manifest must be RankingSourceManifestV1")
        if self.ranking_source_manifest.canonical_universe_snapshot_hash != self.canonical_universe_snapshot_hash:
            raise ValueError("ranking source manifest canonical universe identity does not match snapshot")
        if self.ranking_source_manifest.manifest_hash != self.ranking_source_manifest_hash:
            raise ValueError("ranking_source_manifest_hash does not match source manifest")
        if not isinstance(self.resolved_config, FrozenRankingConfig):
            raise ValueError("resolved_config must be FrozenRankingConfig")
        columns = tuple(_text(value, context="feature_columns") for value in self.feature_columns)
        if not columns or len(columns) != len(set(columns)):
            raise ValueError("feature_columns must be a non-empty unique tuple")
        object.__setattr__(self, "feature_columns", columns)
        if self.feature_columns_hash != canonical_sha256(list(columns)):
            raise ValueError("feature_columns_hash does not match feature_columns")
        if self.ranking_config_hash != canonical_sha256(self.resolved_config.to_mapping()):
            raise ValueError("ranking_config_hash does not match resolved_config")
        source_rows = tuple(self.universe_source_rows)
        universe_rows = tuple(self.universe_rows)
        feature_rows = tuple(self.feature_rows)
        if not source_rows or any(not isinstance(row, ModelUniverseSourceRow) for row in source_rows):
            raise ValueError("universe_source_rows must be non-empty ModelUniverseSourceRow values")
        if not universe_rows or any(not isinstance(row, RankingUniverseRow) for row in universe_rows):
            raise ValueError("universe_rows must be non-empty RankingUniverseRow values")
        if source_rows != tuple(sorted(source_rows, key=lambda row: row.universe_rank)):
            raise ValueError("universe_source_rows must be ordered by universe_rank")
        if universe_rows != tuple(sorted(universe_rows, key=lambda row: row.universe_rank)):
            raise ValueError("universe_rows must be ordered by universe_rank")
        if len({row.universe_rank for row in source_rows}) != len(source_rows) or len({row.symbol for row in source_rows}) != len(source_rows):
            raise ValueError("universe_source_rows must have unique ranks and symbols")
        if len({row.universe_rank for row in universe_rows}) != len(universe_rows) or len({row.symbol for row in universe_rows}) != len(universe_rows):
            raise ValueError("universe_rows must have unique ranks and symbols")
        source_identity = {(row.universe_rank, row.symbol) for row in source_rows}
        active_identity = tuple((row.universe_rank, row.symbol) for row in universe_rows)
        if any(item not in source_identity for item in active_identity):
            raise ValueError("universe_rows must be an ordered subset of universe_source_rows")
        if any(not row.can_buy for row in universe_rows):
            raise ValueError("universe_rows must contain only canonical buyable rows")
        object.__setattr__(self, "universe_source_rows", source_rows)
        object.__setattr__(self, "universe_rows", universe_rows)
        if self.universe_source_rows_hash != canonical_sha256([row.to_mapping() for row in source_rows]):
            raise ValueError("universe_source_rows_hash does not match universe_source_rows")
        if self.sector_metadata_hash != canonical_sha256([row.to_mapping() for row in universe_rows]):
            raise ValueError("sector_metadata_hash does not match universe_rows")
        if len(feature_rows) != len(universe_rows) + 1 or any(not isinstance(row, FrozenFeatureRow) for row in feature_rows):
            raise ValueError("feature_rows must contain benchmark plus every universe row")
        expected_symbols = (self.benchmark_symbol, *(row.symbol for row in universe_rows))
        expected_ranks = (0, *(row.universe_rank for row in universe_rows))
        if tuple(row.symbol for row in feature_rows) != expected_symbols or tuple(row.reference_rank for row in feature_rows) != expected_ranks:
            raise ValueError("feature_rows must preserve benchmark and universe reference order")
        if len({row.symbol for row in feature_rows}) != len(feature_rows):
            raise ValueError("feature_rows contains duplicate symbols")
        for row in feature_rows:
            if row.signal_session_date != self.signal_session_date:
                raise ValueError("feature row signal session is outside the frozen cutoff session")
            if len(row.feature_values) != len(columns):
                raise ValueError("feature_values length does not match feature_columns")
            if row.feature_row_complete and any(value is None for value in row.feature_values):
                raise ValueError("feature_row_complete rows must contain complete feature_values")
        benchmark_row = feature_rows[0]
        if benchmark_row.can_buy or benchmark_row.canonical_can_buy:
            raise ValueError("benchmark feature row cannot be buyable")
        for row, universe in zip(feature_rows[1:], universe_rows, strict=True):
            if (row.sector, row.can_buy, row.canonical_can_buy) != (universe.sector, universe.can_buy, universe.can_buy):
                raise ValueError("feature_rows must preserve frozen universe metadata")
        object.__setattr__(self, "feature_rows", feature_rows)
        reference_payload = [row.to_mapping() for row in feature_rows]
        if self.feature_reference_universe_hash != canonical_sha256(reference_payload):
            raise ValueError("feature_reference_universe_hash does not match feature_rows")
        scoring_payload = {
            "feature_columns": list(columns),
            "rows": [row.to_mapping() for row in feature_rows if is_formal_scorable(row)],
        }
        if self.scoring_matrix_hash != canonical_sha256(scoring_payload):
            raise ValueError("scoring_matrix_hash does not match formal scorable rows")
        expected_snapshot_hash = canonical_sha256(self.to_mapping(include_snapshot_hash=False))
        if _sha256(self.snapshot_hash, context="snapshot_hash") != expected_snapshot_hash:
            raise ValueError("snapshot_hash does not match ranking input payload")

    def to_mapping(self, *, include_snapshot_hash: bool = True) -> dict[str, object]:
        value: dict[str, object] = {
            "schema_version": self.schema_version,
            "information_cutoff_utc": format_utc_z(self.information_cutoff_utc),
            "signal_session_date": self.signal_session_date,
            "market_timezone": self.market_timezone,
            "regular_session_close_local": self.regular_session_close_local,
            "benchmark_symbol": self.benchmark_symbol,
            "canonical_release": self.canonical_release,
            "canonical_manifest_hash": self.canonical_manifest_hash,
            "canonical_universe_snapshot_hash": self.canonical_universe_snapshot_hash,
            "issuer_projection_hash": self.issuer_projection_hash,
            "ranking_source_manifest": self.ranking_source_manifest.to_mapping(),
            "ranking_source_manifest_hash": self.ranking_source_manifest_hash,
            "universe_source_rows_hash": self.universe_source_rows_hash,
            "feature_pipeline_version": self.feature_pipeline_version,
            "feature_columns": list(self.feature_columns),
            "feature_columns_hash": self.feature_columns_hash,
            "model_id": self.model_id,
            "model_sha256": self.model_sha256,
            "resolved_config": self.resolved_config.to_mapping(),
            "ranking_config_hash": self.ranking_config_hash,
            "universe_source_rows": [row.to_mapping() for row in self.universe_source_rows],
            "universe_rows": [row.to_mapping() for row in self.universe_rows],
            "feature_rows": [row.to_mapping() for row in self.feature_rows],
            "feature_reference_universe_hash": self.feature_reference_universe_hash,
            "scoring_matrix_hash": self.scoring_matrix_hash,
            "sector_metadata_hash": self.sector_metadata_hash,
        }
        if include_snapshot_hash:
            value["snapshot_hash"] = self.snapshot_hash
        return value

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "RankingInputSnapshot":
        validate_exact_keys(value, _SNAPSHOT_KEYS, context="ranking input snapshot")
        source_rows = value["universe_source_rows"]
        universe_rows = value["universe_rows"]
        feature_rows = value["feature_rows"]
        feature_columns = value["feature_columns"]
        if not all(isinstance(rows, list) for rows in (source_rows, universe_rows, feature_rows)):
            raise TypeError("ranking input rows must be lists")
        if not isinstance(feature_columns, list):
            raise TypeError("feature_columns must be a list")
        if any(not isinstance(row, Mapping) for row in [*source_rows, *universe_rows, *feature_rows]):
            raise TypeError("ranking input rows must be mappings")
        source_manifest = value["ranking_source_manifest"]
        config = value["resolved_config"]
        if not isinstance(source_manifest, Mapping) or not isinstance(config, Mapping):
            raise TypeError("ranking source manifest and config must be mappings")
        return cls(
            schema_version=value["schema_version"],
            information_cutoff_utc=_parse_utc_z(value["information_cutoff_utc"], context="information_cutoff_utc"),
            signal_session_date=value["signal_session_date"],
            market_timezone=value["market_timezone"],
            regular_session_close_local=value["regular_session_close_local"],
            benchmark_symbol=value["benchmark_symbol"],
            canonical_release=value["canonical_release"],
            canonical_manifest_hash=value["canonical_manifest_hash"],
            canonical_universe_snapshot_hash=value["canonical_universe_snapshot_hash"],
            issuer_projection_hash=value["issuer_projection_hash"],
            ranking_source_manifest=RankingSourceManifestV1.from_mapping(source_manifest),
            ranking_source_manifest_hash=value["ranking_source_manifest_hash"],
            universe_source_rows_hash=value["universe_source_rows_hash"],
            feature_pipeline_version=value["feature_pipeline_version"],
            feature_columns=tuple(feature_columns),
            feature_columns_hash=value["feature_columns_hash"],
            model_id=value["model_id"],
            model_sha256=value["model_sha256"],
            resolved_config=FrozenRankingConfig.from_mapping(config),
            ranking_config_hash=value["ranking_config_hash"],
            universe_source_rows=tuple(ModelUniverseSourceRow.from_mapping(row) for row in source_rows),
            universe_rows=tuple(RankingUniverseRow.from_mapping(row) for row in universe_rows),
            feature_rows=tuple(FrozenFeatureRow.from_mapping(row) for row in feature_rows),
            feature_reference_universe_hash=value["feature_reference_universe_hash"],
            scoring_matrix_hash=value["scoring_matrix_hash"],
            sector_metadata_hash=value["sector_metadata_hash"],
            snapshot_hash=value["snapshot_hash"],
        )


def is_formal_scorable(row: FrozenFeatureRow) -> bool:
    """Return the plan-defined eligibility predicate for frozen scoring rows."""

    return row.feature_row_complete and row.price_data_status == "COMPLETE"


def hash_candidate_payload(payload: Mapping[str, object]) -> str:
    """Typed ownership boundary for candidate hash callers; no second serializer."""

    if not isinstance(payload, Mapping):
        raise TypeError("candidate payload must be a mapping")
    return canonical_sha256(payload)


def verify_ranking_input_snapshot(snapshot: RankingInputSnapshot) -> None:
    """Reconstruct and validate intrinsic hashes without touching raw source paths."""

    if not isinstance(snapshot, RankingInputSnapshot):
        raise TypeError("snapshot must be RankingInputSnapshot")
    RankingInputSnapshot.from_mapping(snapshot.to_mapping())


def verify_ranking_input_snapshot_against_canonical_universe(
    snapshot: RankingInputSnapshot,
    canonical_universe_snapshot: object,
) -> None:
    """Contextually bind a ranking input to the explicit Task 0U artifact.

    Intrinsic replay remains pointer-free.  This companion verifier is the
    preparation/bundle boundary that proves the external release, raw manifest,
    normalized IVV rows, issuer projection, and active canonical rows agree.
    """

    from pulsestock.news.universe_snapshot import CanonicalUniverseSnapshotV1

    verify_ranking_input_snapshot(snapshot)
    if not isinstance(canonical_universe_snapshot, CanonicalUniverseSnapshotV1):
        raise TypeError("canonical_universe_snapshot must be CanonicalUniverseSnapshotV1")
    CanonicalUniverseSnapshotV1.from_mapping(canonical_universe_snapshot.to_mapping())
    if snapshot.canonical_release != canonical_universe_snapshot.canonical_release:
        raise ValueError("canonical release does not match canonical universe")
    if snapshot.canonical_manifest_hash != canonical_universe_snapshot.canonical_manifest_raw_sha256:
        raise ValueError("canonical manifest hash does not match canonical universe")
    if snapshot.canonical_universe_snapshot_hash != canonical_universe_snapshot.snapshot_hash:
        raise ValueError("canonical universe snapshot hash does not match canonical universe")
    if snapshot.issuer_projection_hash != canonical_universe_snapshot.issuer_projection_hash:
        raise ValueError("issuer projection hash does not match canonical universe")
    if snapshot.universe_source_rows_hash != canonical_universe_snapshot.ivv_normalized_rows_hash:
        raise ValueError("normalized universe source rows do not match canonical universe")
    expected_rows = tuple(
        (row.universe_rank, row.symbol, row.sector, row.can_buy)
        for row in canonical_universe_snapshot.rows
    )
    actual_rows = tuple(
        (row.universe_rank, row.symbol, row.sector, row.can_buy)
        for row in snapshot.universe_rows
    )
    if actual_rows != expected_rows:
        raise ValueError("active universe rows do not match canonical universe")


def write_ranking_input_snapshot(snapshot: RankingInputSnapshot, path: str | Path) -> None:
    """Write one new canonical snapshot; an existing artifact is never overwritten."""

    verify_ranking_input_snapshot(snapshot)
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with destination.open("xb") as handle:
            handle.write(canonical_json_bytes(snapshot.to_mapping()))
    except FileExistsError as exc:
        raise FileExistsError(f"ranking input snapshot already exists: {destination}") from exc


def read_ranking_input_snapshot(path: str | Path) -> RankingInputSnapshot:
    """Read and intrinsically verify a frozen snapshot, never reopening its sources."""

    source = Path(path)
    try:
        with source.open("rb") as handle:
            value = json.load(handle)
    except OSError as exc:
        raise ValueError(f"ranking input snapshot is unreadable: {source}") from exc
    if not isinstance(value, Mapping):
        raise TypeError("ranking input snapshot JSON must be a mapping")
    snapshot = RankingInputSnapshot.from_mapping(value)
    verify_ranking_input_snapshot(snapshot)
    return snapshot


def ranking_input_rows_to_frame(
    snapshot: RankingInputSnapshot,
    *,
    row_scope: Literal["reference", "formal_scorable"],
) -> pd.DataFrame:
    """Project frozen rows into a fresh frame for explicit reference/scoring use."""

    verify_ranking_input_snapshot(snapshot)
    if row_scope not in {"reference", "formal_scorable"}:
        raise ValueError("row_scope must be reference or formal_scorable")
    rows = snapshot.feature_rows
    if row_scope == "formal_scorable":
        rows = tuple(row for row in rows if is_formal_scorable(row))
    records: list[dict[str, object]] = []
    for row in rows:
        record: dict[str, object] = {
            "Date": pd.Timestamp(row.signal_session_date),
            "reference_rank": row.reference_rank,
            "Symbol": row.symbol,
            "Sector": row.sector,
            "CanBuy": row.can_buy,
            "CanonicalCanBuy": row.canonical_can_buy,
            "price_data_status": row.price_data_status,
            "fundamental_data_status": row.fundamental_data_status,
            "feature_row_complete": row.feature_row_complete,
        }
        record.update(dict(zip(snapshot.feature_columns, row.feature_values, strict=True)))
        records.append(record)
    columns = [
        "Date",
        "reference_rank",
        "Symbol",
        "Sector",
        "CanBuy",
        "CanonicalCanBuy",
        "price_data_status",
        "fundamental_data_status",
        "feature_row_complete",
        *snapshot.feature_columns,
    ]
    return pd.DataFrame.from_records(records, columns=columns).copy()


def build_ranking_identity_context(snapshot: RankingInputSnapshot) -> Mapping[str, object]:
    """Return the exact immutable identity payload required by formal ranking users."""

    verify_ranking_input_snapshot(snapshot)
    return MappingProxyType(
        {
            "ranking_input_snapshot_hash": snapshot.snapshot_hash,
            "ranking_config_hash": snapshot.ranking_config_hash,
            "feature_reference_date": snapshot.signal_session_date,
            "feature_reference_universe_hash": snapshot.feature_reference_universe_hash,
            "feature_reference_universe_size": len(snapshot.feature_rows),
            "scoring_matrix_hash": snapshot.scoring_matrix_hash,
            "sector_metadata_hash": snapshot.sector_metadata_hash,
            "model_id": snapshot.model_id,
            "model_sha256": snapshot.model_sha256,
            "model_horizon_days": snapshot.resolved_config.horizon_days,
        }
    )


@dataclass(frozen=True)
class CanonicalRankingScope:
    """Frozen Task0U-to-U07 relation consumed by the V1 workflow manifest.

    ``manifest_path`` is a bundle-local logical path.  It is deliberately not
    resolved or opened here; raw-path verification belongs to workflow
    preparation, while this type owns only immutable relation identities.
    """

    release_id: str
    observed_at_utc: datetime
    manifest_path: Path
    canonical_manifest_hash: str
    stock_pool_artifact_sha256: str
    canonical_universe_snapshot_hash: str
    issuer_projection_hash: str
    canonical_symbols: tuple[str, ...]
    symbol_list_hash: str
    rankable_symbols: tuple[str, ...]
    rankable_symbol_list_hash: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "release_id", _text(self.release_id, context="release_id"))
        object.__setattr__(self, "observed_at_utc", _utc(self.observed_at_utc, context="observed_at_utc"))
        manifest_path = Path(self.manifest_path)
        if manifest_path.is_absolute() or manifest_path.parts != ("canonical_stock_manifest",):
            raise ValueError("manifest_path must be the bundle-local canonical_stock_manifest identity")
        object.__setattr__(self, "manifest_path", manifest_path)
        for name in (
            "canonical_manifest_hash", "stock_pool_artifact_sha256",
            "canonical_universe_snapshot_hash", "issuer_projection_hash",
            "symbol_list_hash", "rankable_symbol_list_hash",
        ):
            object.__setattr__(self, name, _sha256(getattr(self, name), context=name))
        canonical = tuple(_symbol(item, context="canonical_symbols") for item in self.canonical_symbols)
        rankable = tuple(_symbol(item, context="rankable_symbols") for item in self.rankable_symbols)
        if not canonical or len(canonical) != len(set(canonical)):
            raise ValueError("canonical_symbols must be non-empty and unique")
        if not rankable or len(rankable) != len(set(rankable)):
            raise ValueError("rankable_symbols must be non-empty and unique")
        expected_rankable = tuple(symbol for symbol in canonical if symbol in set(rankable))
        if rankable != expected_rankable:
            raise ValueError("rankable_symbols must preserve canonical order")
        object.__setattr__(self, "canonical_symbols", canonical)
        object.__setattr__(self, "rankable_symbols", rankable)
        if self.symbol_list_hash != canonical_sha256(list(canonical)):
            raise ValueError("symbol_list_hash does not match canonical_symbols")
        if self.rankable_symbol_list_hash != canonical_sha256(list(rankable)):
            raise ValueError("rankable_symbol_list_hash does not match rankable_symbols")


def build_canonical_ranking_scope(
    canonical_universe_snapshot: object,
    ranking_input_snapshot: RankingInputSnapshot,
) -> CanonicalRankingScope:
    """Build the pointer-free canonical/ranking relation from verified inputs."""

    from pulsestock.news.universe_snapshot import CanonicalUniverseSnapshotV1

    if not isinstance(canonical_universe_snapshot, CanonicalUniverseSnapshotV1):
        raise TypeError("canonical_universe_snapshot must be CanonicalUniverseSnapshotV1")
    verify_ranking_input_snapshot_against_canonical_universe(
        ranking_input_snapshot, canonical_universe_snapshot
    )
    canonical_symbols = tuple(row.symbol for row in canonical_universe_snapshot.rows)
    excluded = set(ranking_input_snapshot.resolved_config.excluded_symbols)
    rankable_symbols = tuple(symbol for symbol in canonical_symbols if symbol not in excluded)
    if not rankable_symbols:
        raise ValueError("canonical ranking scope has no rankable symbols after frozen exclusions")
    return CanonicalRankingScope(
        release_id=canonical_universe_snapshot.canonical_release,
        observed_at_utc=canonical_universe_snapshot.universe_captured_at_utc,
        manifest_path=Path("canonical_stock_manifest"),
        canonical_manifest_hash=canonical_universe_snapshot.canonical_manifest_raw_sha256,
        stock_pool_artifact_sha256=canonical_universe_snapshot.canonical_stock_pool_raw_sha256,
        canonical_universe_snapshot_hash=canonical_universe_snapshot.snapshot_hash,
        issuer_projection_hash=canonical_universe_snapshot.issuer_projection_hash,
        canonical_symbols=canonical_symbols,
        symbol_list_hash=canonical_universe_snapshot.symbol_list_hash,
        rankable_symbols=rankable_symbols,
        rankable_symbol_list_hash=canonical_sha256(list(rankable_symbols)),
    )


def verify_canonical_ranking_scope(
    scope: CanonicalRankingScope,
    *,
    manifest: object | None,
    ranking_input_snapshot: RankingInputSnapshot,
) -> None:
    """Verify intrinsic scope identity, optionally binding a supplied V1 manifest."""

    if not isinstance(scope, CanonicalRankingScope):
        raise TypeError("scope must be CanonicalRankingScope")
    verify_ranking_input_snapshot(ranking_input_snapshot)
    CanonicalRankingScope(**{field.name: getattr(scope, field.name) for field in fields(scope)})
    ranking_symbols = tuple(row.symbol for row in ranking_input_snapshot.universe_rows)
    excluded = set(ranking_input_snapshot.resolved_config.excluded_symbols)
    expected_rankable = tuple(symbol for symbol in ranking_symbols if symbol not in excluded)
    relations = (
        (scope.release_id, ranking_input_snapshot.canonical_release, "release"),
        (scope.canonical_manifest_hash, ranking_input_snapshot.canonical_manifest_hash, "canonical manifest"),
        (scope.canonical_universe_snapshot_hash, ranking_input_snapshot.canonical_universe_snapshot_hash, "canonical universe"),
        (scope.issuer_projection_hash, ranking_input_snapshot.issuer_projection_hash, "issuer projection"),
        (scope.canonical_symbols, ranking_symbols, "canonical symbols"),
        (scope.rankable_symbols, expected_rankable, "rankable symbols"),
    )
    for actual, expected, context in relations:
        if actual != expected:
            raise ValueError(f"canonical ranking scope {context} does not match ranking input")
    if manifest is None:
        return
    from pulsestock.news.workflow_contracts import NewsWorkflowManifestV1

    if not isinstance(manifest, NewsWorkflowManifestV1):
        raise TypeError("manifest must be NewsWorkflowManifestV1 or None")
    manifest_relations = (
        (scope.release_id, manifest.canonical_release, "release"),
        (scope.canonical_manifest_hash, manifest.canonical_manifest_hash, "canonical manifest"),
        (scope.canonical_universe_snapshot_hash, manifest.canonical_universe_snapshot_hash, "canonical universe"),
        (scope.issuer_projection_hash, manifest.issuer_projection_hash, "issuer projection"),
        (scope.canonical_symbols, manifest.canonical_symbols, "canonical symbols"),
        (scope.symbol_list_hash, manifest.symbol_list_hash, "symbol list"),
        (scope.rankable_symbols, manifest.rankable_symbols, "rankable symbols"),
        (scope.rankable_symbol_list_hash, manifest.rankable_symbol_list_hash, "rankable symbol list"),
    )
    for actual, expected, context in manifest_relations:
        if actual != expected:
            raise ValueError(f"canonical ranking scope {context} does not match workflow manifest")


__all__ = [
    "CanonicalRankingScope",
    "FrozenFeatureRow",
    "FrozenRankingConfig",
    "ModelUniverseSourceRow",
    "RankingInputSnapshot",
    "RankingSourceManifestV1",
    "RankingUniverseRow",
    "SourceFileDigestV1",
    "build_ranking_identity_context",
    "build_canonical_ranking_scope",
    "file_sha256",
    "hash_candidate_payload",
    "is_formal_scorable",
    "ranking_input_rows_to_frame",
    "read_ranking_input_snapshot",
    "verify_ranking_input_snapshot",
    "verify_ranking_input_snapshot_against_canonical_universe",
    "verify_canonical_ranking_scope",
    "write_ranking_input_snapshot",
]
