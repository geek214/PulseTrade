"""Pure persisted contracts for the V1 news workflow and input bundle.

This module deliberately contains no imports from archive, query, annotation,
rating, or ranking leaf modules.  Contextual construction and verification are
owned by :mod:`workflow_manifest` and :mod:`workflow_prepare`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
import re
from types import MappingProxyType
from typing import Literal, TypeAlias

from .workflow_primitives import canonical_sha256, format_utc_z, validate_exact_keys


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
NEWS_WORKFLOW_MANIFEST_V1_KEYS = (
    "schema_version", "canonical_release", "canonical_symbols", "canonical_manifest_hash",
    "symbol_list_hash", "canonical_universe_snapshot_hash", "universe_captured_at_utc",
    "issuer_projection_hash", "rankable_symbols", "rankable_symbol_list_hash",
    "ranking_input_snapshot_hash", "ranking_config_hash", "archive_decision_snapshot_hash",
    "archive_article_snapshot_hash", "article_window_started_at_utc", "news_content_cutoff_utc",
    "collection_frozen_at_utc", "review_completed_at_utc", "information_cutoff_utc",
    "article_lookback_seconds", "query_max_age_seconds", "news_query_run_id",
    "news_collection_run_snapshot_hash", "news_query_catalog_hash", "news_query_snapshot_hash",
    "news_annotation_snapshot_hash", "source_rating_snapshot_hash", "news_taxonomy_version",
    "human_review_schema_version", "ai_selection_prompt_version", "cost_risk_rule_version",
    "signal_session_date", "market_timezone", "regular_session_close_local",
    "feature_pipeline_version", "model_id", "model_sha256", "source_rating_generation",
    "execution_enabled", "execution_mode", "max_positions", "model_horizon_days",
    "artifact_created_at_utc", "workflow_id",
)
WORKFLOW_IDENTITY_V1_KEYS = tuple(
    key for key in NEWS_WORKFLOW_MANIFEST_V1_KEYS if key not in {"artifact_created_at_utc", "workflow_id"}
)
WORKFLOW_INPUT_KEYS = (
    "workflow_manifest", "canonical_stock_manifest", "canonical_stock_pool", "canonical_universe",
    "ranking_input", "model_artifact", "archive_decision", "news_query", "news_annotation",
    "source_rating",
)
WORKFLOW_INPUT_BUNDLE_V1_KEYS = (
    "schema_version", "workflow_id", "signal_date", "artifact_created_at_utc",
    "input_file_names", "input_sha256", "bundle_hash",
)


def _text(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{context} must be a canonical non-empty string")
    return value


def _sha(value: object, *, context: str) -> str:
    if not isinstance(value, str) or _SHA256_RE.fullmatch(value) is None:
        raise ValueError(f"{context} must be a lowercase SHA-256")
    return value


def _utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{context} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _parse_utc(value: object, *, context: str) -> datetime:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be a strict UTC Z string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{context} is invalid") from exc
    parsed = _utc(parsed, context=context)
    if value != format_utc_z(parsed):
        raise ValueError(f"{context} must be a strict UTC Z string")
    return parsed


def _symbols(values: object, *, context: str) -> tuple[str, ...]:
    if not isinstance(values, (tuple, list)):
        raise TypeError(f"{context} must be a tuple/list")
    symbols = tuple(_text(value, context=context) for value in values)
    if not symbols or len(symbols) != len(set(symbols)):
        raise ValueError(f"{context} must be non-empty and unique")
    if any(symbol != symbol.upper().replace(".", "-") for symbol in symbols):
        raise ValueError(f"{context} contains a non-canonical symbol")
    return symbols


def _date(value: object, *, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{context} must be canonical YYYY-MM-DD")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"{context} must be canonical YYYY-MM-DD") from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError(f"{context} must be canonical YYYY-MM-DD")
    return value


@dataclass(frozen=True)
class NewsWorkflowManifestV1:
    schema_version: Literal["news-workflow-manifest-v1"]
    canonical_release: str
    canonical_symbols: tuple[str, ...]
    canonical_manifest_hash: str
    symbol_list_hash: str
    canonical_universe_snapshot_hash: str
    universe_captured_at_utc: datetime
    issuer_projection_hash: str
    rankable_symbols: tuple[str, ...]
    rankable_symbol_list_hash: str
    ranking_input_snapshot_hash: str
    ranking_config_hash: str
    archive_decision_snapshot_hash: str
    archive_article_snapshot_hash: str
    article_window_started_at_utc: datetime
    news_content_cutoff_utc: datetime
    collection_frozen_at_utc: datetime
    review_completed_at_utc: datetime
    information_cutoff_utc: datetime
    article_lookback_seconds: int
    query_max_age_seconds: int
    news_query_run_id: str
    news_collection_run_snapshot_hash: str
    news_query_catalog_hash: str
    news_query_snapshot_hash: str
    news_annotation_snapshot_hash: str
    source_rating_snapshot_hash: str
    news_taxonomy_version: str
    human_review_schema_version: str
    ai_selection_prompt_version: str
    cost_risk_rule_version: str
    signal_session_date: str
    market_timezone: str
    regular_session_close_local: str
    feature_pipeline_version: str
    model_id: str
    model_sha256: str
    source_rating_generation: str
    execution_enabled: bool
    execution_mode: Literal["paper"]
    max_positions: int
    model_horizon_days: int
    artifact_created_at_utc: datetime
    workflow_id: str

    def __post_init__(self) -> None:
        if self.schema_version != "news-workflow-manifest-v1":
            raise ValueError("unsupported news workflow manifest schema_version")
        for name in (
            "canonical_release", "news_query_run_id", "news_taxonomy_version",
            "human_review_schema_version", "ai_selection_prompt_version", "cost_risk_rule_version",
            "signal_session_date", "market_timezone", "regular_session_close_local",
            "feature_pipeline_version", "model_id", "source_rating_generation",
        ):
            object.__setattr__(self, name, _text(getattr(self, name), context=name))
        object.__setattr__(self, "canonical_symbols", _symbols(self.canonical_symbols, context="canonical_symbols"))
        object.__setattr__(self, "rankable_symbols", _symbols(self.rankable_symbols, context="rankable_symbols"))
        if any(symbol not in self.canonical_symbols for symbol in self.rankable_symbols):
            raise ValueError("rankable_symbols must be an ordered canonical subset")
        canonical_order = tuple(symbol for symbol in self.canonical_symbols if symbol in set(self.rankable_symbols))
        if self.rankable_symbols != canonical_order:
            raise ValueError("rankable_symbols must preserve canonical order")
        object.__setattr__(self, "signal_session_date", _date(self.signal_session_date, context="signal_session_date"))
        for name in NEWS_WORKFLOW_MANIFEST_V1_KEYS:
            if name.endswith("_hash") or name.endswith("_sha256") or name == "workflow_id":
                object.__setattr__(self, name, _sha(getattr(self, name), context=name))
        for name in (
            "universe_captured_at_utc", "article_window_started_at_utc", "news_content_cutoff_utc",
            "collection_frozen_at_utc", "review_completed_at_utc", "information_cutoff_utc",
            "artifact_created_at_utc",
        ):
            object.__setattr__(self, name, _utc(getattr(self, name), context=name))
        for name in ("article_lookback_seconds", "query_max_age_seconds", "max_positions", "model_horizon_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if not isinstance(self.execution_enabled, bool):
            raise TypeError("execution_enabled must be boolean")
        fixed = {
            "article_lookback_seconds": 259200, "query_max_age_seconds": 900,
            "market_timezone": "America/New_York", "regular_session_close_local": "16:00:00",
            "feature_pipeline_version": "h18-feature-pipeline-v1", "execution_enabled": False,
            "execution_mode": "paper", "max_positions": 3, "model_horizon_days": 18,
        }
        if any(getattr(self, name) != expected for name, expected in fixed.items()):
            raise ValueError("news workflow manifest safety constants do not match V1")
        if self.symbol_list_hash != canonical_sha256(list(self.canonical_symbols)):
            raise ValueError("symbol_list_hash does not match canonical_symbols")
        if self.rankable_symbol_list_hash != canonical_sha256(list(self.rankable_symbols)):
            raise ValueError("rankable_symbol_list_hash does not match rankable_symbols")
        ordered = (
            self.article_window_started_at_utc, self.news_content_cutoff_utc,
            self.collection_frozen_at_utc, self.review_completed_at_utc,
            self.information_cutoff_utc, self.artifact_created_at_utc,
        )
        if ordered != tuple(sorted(ordered)):
            raise ValueError("news workflow manifest timepoints are not ordered")
        if self.universe_captured_at_utc > self.information_cutoff_utc:
            raise ValueError("universe capture follows information cutoff")
        if (self.news_content_cutoff_utc - self.article_window_started_at_utc).total_seconds() > self.article_lookback_seconds:
            raise ValueError("article window exceeds article_lookback_seconds")
        if (self.information_cutoff_utc - self.collection_frozen_at_utc).total_seconds() > self.query_max_age_seconds:
            raise ValueError("query snapshot is stale at information cutoff")

    def to_mapping(self) -> dict[str, object]:
        result: dict[str, object] = {}
        for key in NEWS_WORKFLOW_MANIFEST_V1_KEYS:
            value = getattr(self, key)
            if isinstance(value, datetime):
                value = format_utc_z(value)
            elif isinstance(value, tuple):
                value = list(value)
            result[key] = value
        return result

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "NewsWorkflowManifestV1":
        validate_exact_keys(value, NEWS_WORKFLOW_MANIFEST_V1_KEYS, context="news workflow manifest v1")
        converted = dict(value)
        for name in (
            "universe_captured_at_utc", "article_window_started_at_utc", "news_content_cutoff_utc",
            "collection_frozen_at_utc", "review_completed_at_utc", "information_cutoff_utc",
            "artifact_created_at_utc",
        ):
            converted[name] = _parse_utc(converted[name], context=name)
        converted["canonical_symbols"] = _symbols(converted["canonical_symbols"], context="canonical_symbols")
        converted["rankable_symbols"] = _symbols(converted["rankable_symbols"], context="rankable_symbols")
        return cls(**converted)


NewsWorkflowManifest: TypeAlias = NewsWorkflowManifestV1


@dataclass(frozen=True)
class WorkflowPreparationRequestV1:
    signal_date: str
    workflow_manifest_path: Path
    canonical_stock_manifest_path: Path
    canonical_stock_pool_path: Path
    canonical_universe_path: Path
    ranking_input_path: Path
    model_artifact_path: Path
    archive_decision_path: Path
    news_query_path: Path
    news_annotation_path: Path
    source_rating_path: Path

    def __post_init__(self) -> None:
        object.__setattr__(self, "signal_date", _date(self.signal_date, context="signal_date"))
        for key in WORKFLOW_INPUT_KEYS:
            name = f"{key}_path"
            object.__setattr__(self, name, Path(getattr(self, name)))

    def input_paths(self) -> Mapping[str, Path]:
        return MappingProxyType({key: getattr(self, f"{key}_path") for key in WORKFLOW_INPUT_KEYS})


@dataclass(frozen=True)
class WorkflowInputBundleManifestV1:
    schema_version: Literal["workflow-input-bundle-v1"]
    workflow_id: str
    signal_date: str
    artifact_created_at_utc: datetime
    input_file_names: Mapping[str, str]
    input_sha256: Mapping[str, str]
    bundle_hash: str

    def __post_init__(self) -> None:
        if self.schema_version != "workflow-input-bundle-v1":
            raise ValueError("unsupported workflow input bundle schema_version")
        object.__setattr__(self, "workflow_id", _sha(self.workflow_id, context="workflow_id"))
        object.__setattr__(self, "signal_date", _text(self.signal_date, context="signal_date"))
        object.__setattr__(self, "artifact_created_at_utc", _utc(self.artifact_created_at_utc, context="artifact_created_at_utc"))
        names = dict(self.input_file_names)
        hashes = dict(self.input_sha256)
        validate_exact_keys(names, WORKFLOW_INPUT_KEYS, context="workflow input file names")
        validate_exact_keys(hashes, WORKFLOW_INPUT_KEYS, context="workflow input hashes")
        ordered_names = {key: _text(names[key], context=f"input_file_names.{key}") for key in WORKFLOW_INPUT_KEYS}
        ordered_hashes = {key: _sha(hashes[key], context=f"input_sha256.{key}") for key in WORKFLOW_INPUT_KEYS}
        for key, name in ordered_names.items():
            if Path(name).name != name or name in {".", "..", "input_bundle_manifest.json"} or "/" in name or "\\" in name:
                raise ValueError(f"input_file_names.{key} must be a safe basename")
        if len(set(ordered_names.values())) != len(ordered_names):
            raise ValueError("workflow input file names must be unique")
        object.__setattr__(self, "signal_date", _date(self.signal_date, context="signal_date"))
        object.__setattr__(self, "input_file_names", MappingProxyType(ordered_names))
        object.__setattr__(self, "input_sha256", MappingProxyType(ordered_hashes))
        expected = canonical_sha256(self.to_mapping(include_bundle_hash=False))
        if _sha(self.bundle_hash, context="bundle_hash") != expected:
            raise ValueError("bundle_hash does not match workflow input bundle payload")

    def to_mapping(self, *, include_bundle_hash: bool = True) -> dict[str, object]:
        result: dict[str, object] = {
            "schema_version": self.schema_version,
            "workflow_id": self.workflow_id,
            "signal_date": self.signal_date,
            "artifact_created_at_utc": format_utc_z(self.artifact_created_at_utc),
            "input_file_names": dict(self.input_file_names),
            "input_sha256": dict(self.input_sha256),
        }
        if include_bundle_hash:
            result["bundle_hash"] = self.bundle_hash
        return result

    @classmethod
    def from_mapping(cls, value: Mapping[str, object]) -> "WorkflowInputBundleManifestV1":
        validate_exact_keys(value, WORKFLOW_INPUT_BUNDLE_V1_KEYS, context="workflow input bundle manifest v1")
        names = value["input_file_names"]
        hashes = value["input_sha256"]
        if not isinstance(names, Mapping) or not isinstance(hashes, Mapping):
            raise TypeError("workflow input bundle name/hash fields must be mappings")
        return cls(
            schema_version=value["schema_version"], workflow_id=value["workflow_id"],
            signal_date=value["signal_date"],
            artifact_created_at_utc=_parse_utc(value["artifact_created_at_utc"], context="artifact_created_at_utc"),
            input_file_names=dict(names), input_sha256=dict(hashes), bundle_hash=value["bundle_hash"],
        )


__all__ = [
    "NEWS_WORKFLOW_MANIFEST_V1_KEYS", "WORKFLOW_IDENTITY_V1_KEYS", "WORKFLOW_INPUT_KEYS",
    "NewsWorkflowManifest", "NewsWorkflowManifestV1", "WorkflowInputBundleManifestV1",
    "WorkflowPreparationRequestV1",
]
