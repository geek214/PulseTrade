"""Immutable value objects used by the source-rating scorer.

The module deliberately contains no I/O, network, persistence, or clock
dependence beyond the optional timestamp defaults on snapshots.  Callers can
therefore use the objects in batch jobs and tests without activating any
external systems.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path
from types import MappingProxyType
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


RELIABILITY_DIMENSIONS: tuple[str, ...] = (
    "historical_factual_accuracy",
    "corrections_transparency",
    "sourcing_quality",
    "editorial_standards",
    "ownership_funding_disclosure",
    "editorial_independence",
    "timeliness_update_quality",
)

INFLUENCE_DIMENSIONS: tuple[str, ...] = (
    "audience_reach",
    "distribution_breadth",
    "citation_syndication",
    "agenda_setting_pickup",
    "availability_continuity",
    "public_engagement",
)

ALL_DIMENSIONS: tuple[str, ...] = RELIABILITY_DIMENSIONS + INFLUENCE_DIMENSIONS
OBSERVATION_BASES: tuple[str, ...] = (
    "public_exact",
    "public_proxy",
    "provisional_category_prior",
    "unrated",
)

# Nested configuration keys are deliberately strict so typos cannot silently
# fall back to defaults.  The top-level spellings remain accepted by
# ``RatingConfig.from_mapping`` as a compatibility adapter for older configs.
_EVIDENCE_PROVIDER_KEYS = frozenset(
    {
        "kind",
        "request_timeout_seconds",
        "cache_ttl_hours",
        "max_staleness_days",
        "per_host_requests_per_minute",
        "max_retries",
        "retry_backoff_seconds",
    }
)
_EVIDENCE_PROVIDER_KINDS = frozenset({"not_configured", "research_archive"})
_INTERVENTION_KEYS = frozenset(
    {
        "default_max_adjustment",
        "low_confidence_threshold",
        "evidence_coverage_threshold",
        "provisional_always_queue",
        "unrated_always_queue",
        "new_source_periods",
        "inherited_channel_always_queue",
        "reliability_delta_threshold",
        "influence_delta_threshold",
        "axis_conflict_gap",
        "evidence_conflict_gap",
        "retry_interval_minutes",
    }
)

_BASIS_RANK: dict[str, int] = {
    "public_exact": 0,
    "public_proxy": 1,
    "provisional_category_prior": 2,
    "unrated": 3,
}


def _weakest_basis(values: Sequence[str]) -> str:
    return max(values, key=lambda value: _BASIS_RANK.get(value, _BASIS_RANK["unrated"]), default="unrated")

DEFAULT_RELIABILITY_WEIGHTS: dict[str, Decimal] = {
    "historical_factual_accuracy": Decimal("0.30"),
    "corrections_transparency": Decimal("0.15"),
    "sourcing_quality": Decimal("0.15"),
    "editorial_standards": Decimal("0.15"),
    "ownership_funding_disclosure": Decimal("0.10"),
    "editorial_independence": Decimal("0.10"),
    "timeliness_update_quality": Decimal("0.05"),
}

DEFAULT_INFLUENCE_WEIGHTS: dict[str, Decimal] = {
    "audience_reach": Decimal("0.30"),
    "distribution_breadth": Decimal("0.15"),
    "citation_syndication": Decimal("0.20"),
    "agenda_setting_pickup": Decimal("0.20"),
    "availability_continuity": Decimal("0.10"),
    "public_engagement": Decimal("0.05"),
}

_DIMENSION_ALIASES: dict[str, str] = {
    "historical factual accuracy": "historical_factual_accuracy",
    "corrections transparency": "corrections_transparency",
    "sourcing quality": "sourcing_quality",
    "editorial standards": "editorial_standards",
    "ownership/funding disclosure": "ownership_funding_disclosure",
    "ownership funding disclosure": "ownership_funding_disclosure",
    "editorial independence": "editorial_independence",
    "timeliness/update quality": "timeliness_update_quality",
    "timeliness update quality": "timeliness_update_quality",
    "audience reach": "audience_reach",
    "distribution breadth": "distribution_breadth",
    "citation/syndication": "citation_syndication",
    "citation syndication": "citation_syndication",
    "agenda-setting pickup": "agenda_setting_pickup",
    "agenda setting pickup": "agenda_setting_pickup",
    "availability/continuity": "availability_continuity",
    "availability continuity": "availability_continuity",
    "public engagement": "public_engagement",
}


def _canonical_dimension(value: str) -> str:
    key = str(value).strip().lower().replace("-", "_")
    return _DIMENSION_ALIASES.get(key, key)


def _mapping_values_equal(left: Any, right: Any) -> bool:
    """Compare scalar/sequence config values without list-vs-tuple false conflicts."""

    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left is right
    if isinstance(left, Mapping) or isinstance(right, Mapping):
        if not isinstance(left, Mapping) or not isinstance(right, Mapping):
            return False
        if set(left) != set(right):
            return False
        return all(_mapping_values_equal(left[key], right[key]) for key in left)
    if isinstance(left, (list, tuple)) or isinstance(right, (list, tuple)):
        if not isinstance(left, (list, tuple)) or not isinstance(right, (list, tuple)):
            return False
        return len(left) == len(right) and all(
            _mapping_values_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, Decimal) or isinstance(right, Decimal):
        try:
            return Decimal(str(left)) == Decimal(str(right))
        except (InvalidOperation, TypeError, ValueError):
            return False
    # Canonical JSON output serializes decimal thresholds as strings while
    # legacy mappings commonly use ints/floats.  Treat those representations
    # as equal when they describe the same numeric value.
    try:
        return Decimal(str(left)) == Decimal(str(right))
    except (InvalidOperation, TypeError, ValueError):
        pass
    return left == right


def _validate_nested_keys(
    value: Mapping[Any, Any], *, name: str, allowed: frozenset[str]
) -> None:
    unknown = sorted((key for key in value if key not in allowed), key=str)
    if unknown:
        raise ValueError(f"{name} contains unknown keys: {[str(key) for key in unknown]}")


def _copy_mapping(value: Mapping[Any, Any] | None) -> MappingProxyType:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("expected a mapping")
    return MappingProxyType(dict(value))


def _copy_nested_mapping(value: Mapping[Any, Any] | None) -> MappingProxyType:
    """Copy a public mapping and recursively freeze mappings/sequences."""
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError("expected a mapping")
    return MappingProxyType({key: _freeze_public(item) for key, item in value.items()})


def _freeze_public(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze_public(item) for key, item in value.items()})
    if isinstance(value, (list, tuple, set, frozenset)):
        return tuple(_freeze_public(item) for item in value)
    return value


def _copy_tuple(value: Sequence[Any] | None) -> tuple[Any, ...]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)):
        return (value,)
    return tuple(value)


def _decimal(value: Any, *, name: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be numeric") from exc
    if not result.is_finite():
        raise ValueError(f"{name} must be finite")
    return result


def _number(value: Any, *, name: str, minimum: Decimal | int | str, maximum: Decimal | int | str) -> Decimal:
    result = _decimal(value, name=name)
    lower = minimum if isinstance(minimum, Decimal) else Decimal(str(minimum))
    upper = maximum if isinstance(maximum, Decimal) else Decimal(str(maximum))
    if result < lower or result > upper:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return result


def _score(value: Any, *, name: str, allow_none: bool = True) -> Decimal | None:
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{name} may not be None")
    return _number(value, name=name, minimum=Decimal("0"), maximum=Decimal("100"))


def _confidence(value: Any, *, name: str = "confidence") -> Decimal:
    return _number(value, name=name, minimum=Decimal("0"), maximum=Decimal("1"))


def quantize_score(value: Any) -> Decimal | None:
    """Round a score using decimal half-even semantics to two decimals."""
    if value is None:
        return None
    decimal = _decimal(value, name="score").quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
    return decimal


def quantize_confidence(value: Any) -> Decimal:
    decimal = _decimal(value, name="confidence").quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)
    return decimal


def _aware(value: datetime | None, *, name: str, default_now: bool = False) -> datetime | None:
    if value is None:
        return datetime.now(timezone.utc) if default_now else None
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value


def _stable(value: Any) -> Any:
    """Return JSON-friendly deterministic values for public mappings."""
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Decimal):
        return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_EVEN):.2f}"
    if isinstance(value, datetime):
        return _aware(value, name="timestamp").isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _stable(value[k]) for k in sorted(value, key=lambda item: str(item))}
    if isinstance(value, (tuple, list, set, frozenset)):
        return [_stable(item) for item in value]
    return value


def _validate_dimension_mapping(
    value: Mapping[str, Any] | None,
    *,
    name: str,
    allow_none: bool,
) -> MappingProxyType:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    result: dict[str, Decimal | None] = {}
    for raw_key, raw_value in value.items():
        key = _canonical_dimension(raw_key)
        if key not in ALL_DIMENSIONS:
            raise ValueError(f"unknown dimension: {raw_key}")
        if raw_value is None:
            if not allow_none:
                raise ValueError(f"{name}[{key}] may be None only for unrated evidence")
            result[key] = None
        else:
            result[key] = _score(raw_value, name=f"{name}[{key}]")
    return MappingProxyType(result)


def _validate_modifier_mapping(value: Mapping[str, Any] | None, *, name: str) -> MappingProxyType:
    if value is None:
        return MappingProxyType({})
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    result: dict[str, Decimal] = {}
    for raw_key, raw_value in value.items():
        key = _canonical_dimension(raw_key)
        if key not in ALL_DIMENSIONS:
            raise ValueError(f"unknown dimension: {raw_key}")
        try:
            modifier = _decimal(raw_value, name=f"{name}[{key}]")
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError(f"{name}[{key}] must be numeric") from exc
        result[key] = modifier
    return MappingProxyType(result)


@dataclass(frozen=True, init=False)
class RatingConfig:
    """Validated immutable configuration for source rating and queueing."""

    reliability_weights: Mapping[str, Decimal]
    influence_weights: Mapping[str, Decimal]
    root: Path
    timezone: str
    methodology_version: str
    evidence_target: int
    default_max_adjustment: Decimal
    evidence_coverage_threshold: Decimal
    axis_conflict_gap: Decimal
    evidence_conflict_gap: Decimal
    preliminary_minutes: int
    intervention_minutes: int
    registry_reload_ttl_seconds: int
    project_root: Path
    evidence_root: Path | None
    evidence_budget: int
    evidence_ttl_days: int
    request_timeout_seconds: int
    cache_ttl_hours: int
    max_staleness_days: int
    per_host_requests_per_minute: int
    max_retries: int
    retry_backoff_seconds: tuple[int, ...]
    retry_interval_minutes: int
    allow_unrated_final: bool
    provisional_always_queue: bool
    unrated_always_queue: bool
    inherited_channel_always_queue: bool
    low_confidence_threshold: Decimal
    low_coverage_threshold: Decimal
    new_source_periods: int
    reliability_delta_threshold: Decimal
    influence_delta_threshold: Decimal
    axis_gap_threshold: Decimal
    evidence_conflict_threshold: Decimal
    severe_evidence_types: tuple[str, ...]
    evidence_provider_kind: str

    def __init__(
        self,
        reliability_weights: Mapping[str, Any] | None = None,
        influence_weights: Mapping[str, Any] | None = None,
        root: str | Path | None = None,
        timezone: str = "UTC",
        methodology_version: str = "v1",
        evidence_target: int = 3,
        default_max_adjustment: Any = Decimal("10"),
        evidence_coverage_threshold: Any = Decimal("0.50"),
        axis_conflict_gap: Any = Decimal("50"),
        evidence_conflict_gap: Any = Decimal("30"),
        preliminary_minutes: int = 60,
        intervention_minutes: int = 30,
        registry_reload_ttl_seconds: int = 30,
        project_root: str | Path | None = None,
        evidence_root: str | Path | None = None,
        evidence_budget: int = 100,
        evidence_ttl_days: int = 30,
        request_timeout_seconds: int = 10,
        cache_ttl_hours: int = 168,
        max_staleness_days: int = 31,
        per_host_requests_per_minute: int = 30,
        max_retries: int = 2,
        retry_backoff_seconds: Sequence[int] = (1, 4),
        retry_interval_minutes: int = 15,
        allow_unrated_final: bool = True,
        provisional_always_queue: bool = True,
        unrated_always_queue: bool = True,
        inherited_channel_always_queue: bool = True,
        low_confidence_threshold: Any = Decimal("0.60"),
        low_coverage_threshold: Any | None = None,
        new_source_periods: int = 2,
        reliability_delta_threshold: Any = Decimal("5"),
        influence_delta_threshold: Any = Decimal("15"),
        axis_gap_threshold: Any = Decimal("50"),
        evidence_conflict_threshold: Any = Decimal("30"),
        severe_evidence_types: Sequence[str] | None = None,
        evidence_provider_kind: str = "not_configured",
        **aliases: Any,
    ) -> None:
        # Accept the short names used by configuration files while keeping a
        # single canonical public representation.
        if "root" in aliases and root is None:
            root = aliases.pop("root")
        if "budget" in aliases:
            evidence_budget = aliases.pop("budget")
        if "ttl_days" in aliases:
            evidence_ttl_days = aliases.pop("ttl_days")
        if "evidence_ttl" in aliases:
            evidence_ttl_days = aliases.pop("evidence_ttl")
        if "reliability_delta" in aliases:
            reliability_delta_threshold = aliases.pop("reliability_delta")
        if "influence_delta" in aliases:
            influence_delta_threshold = aliases.pop("influence_delta")
        if "gap_threshold" in aliases:
            axis_gap_threshold = aliases.pop("gap_threshold")
        if "axis_conflict_gap" in aliases:
            axis_conflict_gap = aliases.pop("axis_conflict_gap")
        if "evidence_conflict_gap" in aliases:
            evidence_conflict_gap = aliases.pop("evidence_conflict_gap")
        if "evidence_targets" in aliases:
            evidence_target = aliases.pop("evidence_targets")
        if "ttl_seconds" in aliases:
            registry_reload_ttl_seconds = aliases.pop("ttl_seconds")
        if "timeout_seconds" in aliases:
            request_timeout_seconds = aliases.pop("timeout_seconds")
        if "cache_ttl" in aliases:
            cache_ttl_hours = aliases.pop("cache_ttl")
        if "max_stale_days" in aliases:
            max_staleness_days = aliases.pop("max_stale_days")
        if "per_host_rate_limit" in aliases:
            per_host_requests_per_minute = aliases.pop("per_host_rate_limit")
        if "retries" in aliases:
            max_retries = aliases.pop("retries")
        if "backoff_seconds" in aliases:
            retry_backoff_seconds = aliases.pop("backoff_seconds")
        if "retry_interval" in aliases:
            retry_interval_minutes = aliases.pop("retry_interval")
        if aliases:
            unknown = ", ".join(sorted(aliases))
            raise TypeError(f"unexpected RatingConfig fields: {unknown}")

        if not isinstance(evidence_provider_kind, str):
            raise TypeError("evidence_provider_kind must be a string")
        evidence_provider_kind = evidence_provider_kind.strip()
        if evidence_provider_kind not in _EVIDENCE_PROVIDER_KINDS:
            raise ValueError(
                "evidence_provider.kind must be one of: "
                + ", ".join(sorted(_EVIDENCE_PROVIDER_KINDS))
            )

        reliability_raw = dict(DEFAULT_RELIABILITY_WEIGHTS if reliability_weights is None else reliability_weights)
        influence_raw = dict(DEFAULT_INFLUENCE_WEIGHTS if influence_weights is None else influence_weights)
        reliability = {_canonical_dimension(key): value for key, value in reliability_raw.items()}
        influence = {_canonical_dimension(key): value for key, value in influence_raw.items()}
        self._validate_weights(reliability, RELIABILITY_DIMENSIONS, "reliability_weights")
        self._validate_weights(influence, INFLUENCE_DIMENSIONS, "influence_weights")

        try:
            ZoneInfo(str(timezone))
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"invalid timezone: {timezone}") from exc

        project = Path.cwd() if project_root is None else Path(project_root).expanduser()
        project = project.resolve()
        configured_root = Path(root).expanduser() if root is not None else None
        root_path: Path | None = None
        if configured_root is not None:
            if configured_root.is_absolute():
                root_path = configured_root.resolve()
            else:
                root_path = (project / configured_root).resolve()
                try:
                    root_path.relative_to(project)
                except ValueError as exc:
                    raise ValueError("relative root must remain inside project_root") from exc
        evidence_root_path: Path | None = None
        if evidence_root is not None:
            root_input = Path(evidence_root).expanduser()
            if root_input.is_absolute():
                evidence_root_path = root_input.resolve()
            else:
                evidence_root_path = (project / root_input).resolve()
                try:
                    evidence_root_path.relative_to(project)
                except ValueError as exc:
                    raise ValueError("relative evidence_root must remain inside project_root") from exc

        if isinstance(evidence_budget, bool) or int(evidence_budget) != evidence_budget or int(evidence_budget) <= 0:
            raise ValueError("evidence_budget must be positive")
        if isinstance(evidence_ttl_days, bool) or int(evidence_ttl_days) != evidence_ttl_days or int(evidence_ttl_days) <= 0:
            raise ValueError("evidence_ttl_days must be positive")
        for field_name, value in {
            "request_timeout_seconds": request_timeout_seconds,
            "cache_ttl_hours": cache_ttl_hours,
            "max_staleness_days": max_staleness_days,
            "per_host_requests_per_minute": per_host_requests_per_minute,
            "max_retries": max_retries,
            "retry_interval_minutes": retry_interval_minutes,
        }.items():
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{field_name} must be a positive integer")
            if value <= 0:
                raise ValueError(f"{field_name} must be positive")
        if isinstance(retry_backoff_seconds, (str, bytes)) or not isinstance(retry_backoff_seconds, Sequence):
            raise TypeError("retry_backoff_seconds must be a sequence of positive integers")
        if not retry_backoff_seconds:
            raise ValueError("retry_backoff_seconds must not be empty")
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in retry_backoff_seconds):
            raise ValueError("retry_backoff_seconds must contain positive integers")
        for field_name, value in {
            "allow_unrated_final": allow_unrated_final,
            "provisional_always_queue": provisional_always_queue,
            "unrated_always_queue": unrated_always_queue,
            "inherited_channel_always_queue": inherited_channel_always_queue,
        }.items():
            if not isinstance(value, bool):
                raise TypeError(f"{field_name} must be a boolean")
        if isinstance(new_source_periods, bool) or int(new_source_periods) < 0:
            raise ValueError("new_source_periods must be non-negative")
        for field_name, value in {
            "evidence_target": evidence_target,
            "preliminary_minutes": preliminary_minutes,
            "intervention_minutes": intervention_minutes,
            "registry_reload_ttl_seconds": registry_reload_ttl_seconds,
        }.items():
            if isinstance(value, bool) or int(value) <= 0:
                raise ValueError(f"{field_name} must be positive")

        if low_coverage_threshold is None:
            low_coverage_threshold = evidence_coverage_threshold
        if _decimal(axis_gap_threshold, name="axis_gap_threshold") == Decimal("50") and _decimal(axis_conflict_gap, name="axis_conflict_gap") != Decimal("50"):
            axis_gap_threshold = axis_conflict_gap
        if _decimal(evidence_conflict_threshold, name="evidence_conflict_threshold") == Decimal("30") and _decimal(evidence_conflict_gap, name="evidence_conflict_gap") != Decimal("30"):
            evidence_conflict_threshold = evidence_conflict_gap
        thresholds = {
            "low_confidence_threshold": (low_confidence_threshold, Decimal("0"), Decimal("1")),
            "low_coverage_threshold": (low_coverage_threshold, Decimal("0"), Decimal("1")),
            "reliability_delta_threshold": (reliability_delta_threshold, Decimal("0"), Decimal("100")),
            "influence_delta_threshold": (influence_delta_threshold, Decimal("0"), Decimal("100")),
            "axis_gap_threshold": (axis_gap_threshold, Decimal("0"), Decimal("100")),
            "evidence_conflict_threshold": (evidence_conflict_threshold, Decimal("0"), Decimal("100")),
            "evidence_coverage_threshold": (evidence_coverage_threshold, Decimal("0"), Decimal("1")),
            "axis_conflict_gap": (axis_conflict_gap, Decimal("0"), Decimal("100")),
            "evidence_conflict_gap": (evidence_conflict_gap, Decimal("0"), Decimal("100")),
            "default_max_adjustment": (default_max_adjustment, Decimal("0"), Decimal("100")),
        }
        normalised_thresholds: dict[str, Decimal] = {}
        for name, (value, lower, upper) in thresholds.items():
            normalised_thresholds[name] = _number(value, name=name, minimum=lower, maximum=upper)

        object.__setattr__(self, "reliability_weights", MappingProxyType({k: _decimal(reliability[k], name=f"reliability_weights[{k}]") for k in RELIABILITY_DIMENSIONS}))
        object.__setattr__(self, "influence_weights", MappingProxyType({k: _decimal(influence[k], name=f"influence_weights[{k}]") for k in INFLUENCE_DIMENSIONS}))
        object.__setattr__(self, "root", root_path if root_path is not None else project)
        object.__setattr__(self, "timezone", str(timezone))
        object.__setattr__(self, "methodology_version", str(methodology_version))
        object.__setattr__(self, "evidence_target", int(evidence_target))
        object.__setattr__(self, "default_max_adjustment", normalised_thresholds["default_max_adjustment"])
        object.__setattr__(self, "evidence_coverage_threshold", normalised_thresholds["evidence_coverage_threshold"])
        object.__setattr__(self, "axis_conflict_gap", normalised_thresholds["axis_conflict_gap"])
        object.__setattr__(self, "evidence_conflict_gap", normalised_thresholds["evidence_conflict_gap"])
        object.__setattr__(self, "preliminary_minutes", int(preliminary_minutes))
        object.__setattr__(self, "intervention_minutes", int(intervention_minutes))
        object.__setattr__(self, "registry_reload_ttl_seconds", int(registry_reload_ttl_seconds))
        object.__setattr__(self, "project_root", project)
        object.__setattr__(self, "evidence_root", evidence_root_path)
        object.__setattr__(self, "evidence_budget", int(evidence_budget))
        object.__setattr__(self, "evidence_ttl_days", int(evidence_ttl_days))
        object.__setattr__(self, "request_timeout_seconds", request_timeout_seconds)
        object.__setattr__(self, "cache_ttl_hours", cache_ttl_hours)
        object.__setattr__(self, "max_staleness_days", max_staleness_days)
        object.__setattr__(self, "per_host_requests_per_minute", per_host_requests_per_minute)
        object.__setattr__(self, "max_retries", max_retries)
        object.__setattr__(self, "retry_backoff_seconds", tuple(retry_backoff_seconds))
        object.__setattr__(self, "retry_interval_minutes", retry_interval_minutes)
        object.__setattr__(self, "allow_unrated_final", allow_unrated_final)
        object.__setattr__(self, "provisional_always_queue", provisional_always_queue)
        object.__setattr__(self, "unrated_always_queue", unrated_always_queue)
        object.__setattr__(self, "inherited_channel_always_queue", inherited_channel_always_queue)
        object.__setattr__(self, "new_source_periods", int(new_source_periods))
        for name, value in normalised_thresholds.items():
            object.__setattr__(self, name, value)
        object.__setattr__(
            self,
            "severe_evidence_types",
            tuple(sorted(str(item) for item in (severe_evidence_types or ("retraction", "fabrication", "plagiarism")))),
        )
        object.__setattr__(self, "evidence_provider_kind", evidence_provider_kind)

    @staticmethod
    def _validate_weights(weights: Mapping[str, Any], required: Sequence[str], name: str) -> None:
        keys = {_canonical_dimension(key) for key in weights}
        expected = set(required)
        unknown = keys - expected
        missing = expected - keys
        if unknown:
            raise ValueError(f"{name} contains unknown dimensions: {sorted(unknown)}")
        if missing:
            raise ValueError(f"{name} is missing dimensions: {sorted(missing)}")
        total = Decimal("0")
        for key in required:
            value = weights.get(key, weights.get(next((raw for raw in weights if _canonical_dimension(raw) == key), key)))
            if isinstance(value, bool):
                raise ValueError(f"{name}[{key}] must be numeric")
            try:
                number = _decimal(value, name=f"{name}[{key}]")
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError(f"{name}[{key}] must be numeric") from exc
            if number < 0:
                raise ValueError(f"{name}[{key}] must be non-negative")
            total += number
        if abs(total - Decimal("1")) > Decimal("0.000000001"):
            raise ValueError(f"{name} must sum to 1.0")

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any], *, project_root: str | Path) -> "RatingConfig":
        """Build a config from the documented ``news_source_ratings`` mapping."""
        if not isinstance(mapping, Mapping):
            raise TypeError("RatingConfig mapping must be a mapping")
        intervention = mapping.get("intervention", {})
        budgets = mapping.get("budgets", {})
        evidence_provider = mapping.get("evidence_provider", {})
        # Older mappings used the nested key name at the top level (``kind``);
        # a later adapter also emitted the explicit field name.  Accept both
        # spellings while preserving the same conflict semantics as the other
        # provider settings.
        legacy_kind_values = [
            mapping[key]
            for key in ("kind", "evidence_provider_kind")
            if key in mapping
        ]
        if len(legacy_kind_values) > 1 and legacy_kind_values[0] != legacy_kind_values[1]:
            raise ValueError("evidence_provider.kind conflicts with legacy top-level kind")
        legacy_provider_kind = legacy_kind_values[0] if legacy_kind_values else None
        targets = mapping.get("evidence_targets", mapping.get("evidence_target", 3))
        if isinstance(targets, Mapping):
            targets = targets.get("default", 3)
        if not isinstance(intervention, Mapping):
            raise ValueError("intervention must be a mapping")
        if not isinstance(budgets, Mapping):
            raise ValueError("budgets must be a mapping")
        if not isinstance(evidence_provider, Mapping):
            raise ValueError("evidence_provider must be a mapping")

        nested_provider_kind = evidence_provider.get("kind", None)
        if nested_provider_kind is not None and legacy_provider_kind is not None and nested_provider_kind != legacy_provider_kind:
            raise ValueError("evidence_provider.kind conflicts with top-level provider kind")
        provider_kind = (
            nested_provider_kind
            if nested_provider_kind is not None
            else legacy_provider_kind
            if legacy_provider_kind is not None
            else "not_configured"
        )

        _validate_nested_keys(
            evidence_provider,
            name="evidence_provider",
            allowed=_EVIDENCE_PROVIDER_KEYS,
        )
        _validate_nested_keys(
            intervention,
            name="intervention",
            allowed=_INTERVENTION_KEYS,
        )

        def _resolve_setting(
            section: Mapping[str, Any],
            name: str,
            default: Any,
            *,
            section_name: str,
        ) -> Any:
            top_present = name in mapping
            nested_present = name in section
            if top_present and nested_present:
                top_value = mapping[name]
                nested_value = section[name]
                if not _mapping_values_equal(top_value, nested_value):
                    raise ValueError(
                        f"{section_name}.{name} conflicts with top-level {name}"
                    )
                # Prefer the nested spelling once equality is established so
                # nested edits are never silently masked by legacy fields.
                return nested_value
            if nested_present:
                return section[name]
            if top_present:
                return mapping[name]
            return default

        def _setting(name: str, default: Any) -> Any:
            return _resolve_setting(
                intervention,
                name,
                default,
                section_name="intervention",
            )

        def _provider_setting(name: str, default: Any) -> Any:
            return _resolve_setting(
                evidence_provider,
                name,
                default,
                section_name="evidence_provider",
            )

        root = mapping.get("root", "data/news/source_ratings")
        return cls(
            reliability_weights=mapping.get("reliability_weights"),
            influence_weights=mapping.get("influence_weights"),
            root=root,
            timezone=mapping.get("timezone", "UTC"),
            methodology_version=mapping.get("methodology_version", "v1"),
            evidence_target=targets,
            default_max_adjustment=_setting("default_max_adjustment", 10),
            low_confidence_threshold=_setting("low_confidence_threshold", Decimal("0.60")),
            evidence_coverage_threshold=_setting("evidence_coverage_threshold", Decimal("0.50")),
            reliability_delta_threshold=_setting("reliability_delta_threshold", 5),
            influence_delta_threshold=_setting("influence_delta_threshold", 15),
            axis_conflict_gap=_setting("axis_conflict_gap", 50),
            evidence_conflict_gap=_setting("evidence_conflict_gap", 30),
            preliminary_minutes=mapping.get("preliminary_minutes", budgets.get("preliminary_minutes", 60)),
            intervention_minutes=mapping.get("intervention_minutes", budgets.get("intervention_minutes", 30)),
            registry_reload_ttl_seconds=mapping.get("registry_reload_ttl_seconds", 30),
            project_root=project_root,
            evidence_root=mapping.get("evidence_root"),
            evidence_budget=mapping.get("evidence_budget", 100),
            evidence_ttl_days=mapping.get("evidence_ttl_days", 31),
            request_timeout_seconds=_provider_setting("request_timeout_seconds", 10),
            cache_ttl_hours=_provider_setting("cache_ttl_hours", 168),
            max_staleness_days=_provider_setting("max_staleness_days", 31),
            per_host_requests_per_minute=_provider_setting("per_host_requests_per_minute", 30),
            max_retries=_provider_setting("max_retries", 2),
            retry_backoff_seconds=_provider_setting("retry_backoff_seconds", (1, 4)),
            retry_interval_minutes=_setting("retry_interval_minutes", 15),
            allow_unrated_final=mapping.get("allow_unrated_final", True),
            provisional_always_queue=_setting("provisional_always_queue", True),
            unrated_always_queue=_setting("unrated_always_queue", True),
            inherited_channel_always_queue=_setting("inherited_channel_always_queue", True),
            new_source_periods=_setting("new_source_periods", 2),
            low_coverage_threshold=mapping.get("low_coverage_threshold", _setting("evidence_coverage_threshold", Decimal("0.50"))),
            axis_gap_threshold=mapping.get("axis_gap_threshold", _setting("axis_conflict_gap", 50)),
            evidence_conflict_threshold=mapping.get("evidence_conflict_threshold", _setting("evidence_conflict_gap", 30)),
            severe_evidence_types=mapping.get("severe_evidence_types"),
            evidence_provider_kind=provider_kind,
        )

    def to_json_mapping(self) -> dict[str, Any]:
        return _stable(
            {
                "evidence_target": self.evidence_target,
                "evidence_budget": self.evidence_budget,
                "evidence_root": self.evidence_root,
                "evidence_ttl_days": self.evidence_ttl_days,
                "allow_unrated_final": self.allow_unrated_final,
                "evidence_provider": {
                    "kind": self.evidence_provider_kind,
                    "request_timeout_seconds": self.request_timeout_seconds,
                    "cache_ttl_hours": self.cache_ttl_hours,
                    "max_staleness_days": self.max_staleness_days,
                    "per_host_requests_per_minute": self.per_host_requests_per_minute,
                    "max_retries": self.max_retries,
                    "retry_backoff_seconds": self.retry_backoff_seconds,
                },
                # The following three are internal extensions rather than
                # documented intervention keys; retain them top-level so
                # round-trips do not discard an explicit override.
                "evidence_conflict_threshold": f"{self.evidence_conflict_threshold:.2f}",
                "influence_weights": self.influence_weights,
                "low_coverage_threshold": f"{self.low_coverage_threshold:.4f}",
                "methodology_version": self.methodology_version,
                "preliminary_minutes": self.preliminary_minutes,
                "intervention_minutes": self.intervention_minutes,
                "reliability_weights": self.reliability_weights,
                "registry_reload_ttl_seconds": self.registry_reload_ttl_seconds,
                "intervention": {
                    "default_max_adjustment": f"{self.default_max_adjustment:.2f}",
                    "low_confidence_threshold": f"{self.low_confidence_threshold:.4f}",
                    "evidence_coverage_threshold": f"{self.evidence_coverage_threshold:.4f}",
                    "new_source_periods": self.new_source_periods,
                    "reliability_delta_threshold": f"{self.reliability_delta_threshold:.2f}",
                    "influence_delta_threshold": f"{self.influence_delta_threshold:.2f}",
                    "axis_conflict_gap": f"{self.axis_conflict_gap:.2f}",
                    "evidence_conflict_gap": f"{self.evidence_conflict_gap:.2f}",
                    "retry_interval_minutes": self.retry_interval_minutes,
                    "provisional_always_queue": self.provisional_always_queue,
                    "unrated_always_queue": self.unrated_always_queue,
                    "inherited_channel_always_queue": self.inherited_channel_always_queue,
                },
                "root": self.root,
                "timezone": self.timezone,
                "axis_gap_threshold": f"{self.axis_gap_threshold:.2f}",
                "project_root": self.project_root,
                "severe_evidence_types": self.severe_evidence_types,
            }
        )

    to_mapping = to_json_mapping
    to_dict = to_json_mapping


@dataclass(frozen=True, init=False)
class SourceProfile:
    source_id: str
    parent_source_id: str
    display_name: str
    source_category: str
    language: str | None
    region: str | None
    name: str
    channel: str | None
    period: str | None
    reliability_dimensions: Mapping[str, Decimal | None]
    influence_dimensions: Mapping[str, Decimal | None]
    observation_basis: Mapping[str, str]
    inheritance_status: str | None
    domains: tuple[str, ...]
    aliases: tuple[str, ...]
    observed_periods: tuple[str, ...]
    metadata: Mapping[str, Any]

    def __init__(
        self,
        source_id: str,
        name: str = "",
        parent_source_id: str | None = None,
        display_name: str | None = None,
        source_category: str = "",
        language: str | None = None,
        region: str | None = None,
        channel: str | None = None,
        period: str | None = None,
        reliability_dimensions: Mapping[str, Any] | None = None,
        influence_dimensions: Mapping[str, Any] | None = None,
        observation_basis: Mapping[str, str] | None = None,
        inheritance_status: str | None = None,
        domains: Sequence[str] | None = None,
        aliases: Sequence[str] | None = None,
        observed_periods: Sequence[str] | None = None,
        metadata: Mapping[str, Any] | None = None,
        **extra: Any,
    ) -> None:
        if "parent_id" in extra and parent_source_id is None:
            parent_source_id = extra.pop("parent_id")
        if "reliability" in extra and reliability_dimensions is None:
            reliability_dimensions = extra.pop("reliability")
        if "influence" in extra and influence_dimensions is None:
            influence_dimensions = extra.pop("influence")
        if extra:
            unknown = ", ".join(sorted(extra))
            raise TypeError(f"unexpected SourceProfile fields: {unknown}")
        if not str(source_id).strip():
            raise ValueError("source_id is required")
        if parent_source_id is not None and not str(parent_source_id).strip():
            raise ValueError("parent_source_id is required")
        parent = str(parent_source_id).strip() if parent_source_id is not None else str(source_id)
        shown_name = str(display_name if display_name is not None else name)
        object.__setattr__(self, "source_id", str(source_id))
        object.__setattr__(self, "parent_source_id", parent)
        object.__setattr__(self, "display_name", shown_name)
        object.__setattr__(self, "source_category", str(source_category))
        object.__setattr__(self, "language", None if language is None else str(language))
        object.__setattr__(self, "region", None if region is None else str(region))
        object.__setattr__(self, "name", shown_name)
        object.__setattr__(self, "channel", None if channel is None else str(channel))
        object.__setattr__(self, "period", None if period is None else str(period))
        object.__setattr__(
            self,
            "reliability_dimensions",
            _validate_dimension_mapping(reliability_dimensions, name="reliability_dimensions", allow_none=True),
        )
        object.__setattr__(
            self,
            "influence_dimensions",
            _validate_dimension_mapping(influence_dimensions, name="influence_dimensions", allow_none=True),
        )
        basis = {
            _canonical_dimension(key): str(value)
            for key, value in (observation_basis or {}).items()
        }
        unknown_basis = set(basis) - set(ALL_DIMENSIONS)
        if unknown_basis:
            raise ValueError(f"unknown observation basis dimensions: {sorted(unknown_basis)}")
        invalid_basis = set(basis.values()) - set(OBSERVATION_BASES)
        if invalid_basis:
            raise ValueError(f"invalid observation basis: {sorted(invalid_basis)}")
        for dimension, dimension_value in (*self._dimension_items(reliability_dimensions), *self._dimension_items(influence_dimensions)):
            if dimension_value is None and basis.get(dimension) != "unrated":
                raise ValueError(f"observation_basis[{dimension}] must be 'unrated' when the dimension is missing")
        object.__setattr__(self, "observation_basis", MappingProxyType(basis))
        object.__setattr__(self, "inheritance_status", None if inheritance_status is None else str(inheritance_status))
        object.__setattr__(self, "domains", tuple(str(item) for item in (domains or ())))
        object.__setattr__(self, "aliases", tuple(str(item) for item in (aliases or ())))
        object.__setattr__(self, "observed_periods", tuple(str(item) for item in (observed_periods or ())))
        object.__setattr__(self, "metadata", _copy_nested_mapping(metadata))

    @staticmethod
    def _dimension_items(value: Mapping[str, Any] | None) -> tuple[tuple[str, Any], ...]:
        if not value:
            return ()
        return tuple((_canonical_dimension(key), item) for key, item in value.items())

    def to_json_mapping(self) -> dict[str, Any]:
        return _stable(
            {
                "channel": self.channel,
                "aliases": self.aliases,
                "display_name": self.display_name,
                "domains": self.domains,
                "influence_dimensions": self.influence_dimensions,
                "inheritance_status": self.inheritance_status,
                "language": self.language,
                "metadata": self.metadata,
                "name": self.name,
                "observation_basis": self.observation_basis,
                "observed_periods": self.observed_periods,
                "parent_source_id": self.parent_source_id,
                "period": self.period,
                "region": self.region,
                "reliability_dimensions": self.reliability_dimensions,
                "source_category": self.source_category,
                "source_id": self.source_id,
            }
        )

    to_mapping = to_json_mapping
    to_dict = to_json_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "SourceProfile":
        if not isinstance(mapping, Mapping):
            raise TypeError("SourceProfile mapping must be a mapping")
        return cls(
            source_id=mapping.get("source_id", ""),
            parent_source_id=mapping.get("parent_source_id"),
            display_name=mapping.get("display_name", mapping.get("name", "")),
            source_category=mapping.get("source_category", mapping.get("category", "")),
            language=mapping.get("language"),
            region=mapping.get("region"),
            channel=mapping.get("channel"),
            period=mapping.get("period"),
            reliability_dimensions=mapping.get("reliability_dimensions", mapping.get("reliability")),
            influence_dimensions=mapping.get("influence_dimensions", mapping.get("influence")),
            observation_basis=mapping.get("observation_basis"),
            inheritance_status=mapping.get("inheritance_status"),
            domains=mapping.get("domains"),
            aliases=mapping.get("aliases"),
            observed_periods=mapping.get("observed_periods"),
            metadata=mapping.get("metadata"),
        )


@dataclass(frozen=True, init=False)
class EvidenceRecord:
    evidence_id: str
    source_id: str
    parent_source_id: str
    period: str
    observation_base: str
    observation_basis: str
    dimension: str | None
    value: Decimal | None
    dimensions: Mapping[str, Decimal | None]
    modifiers: Mapping[str, Decimal]
    evidence_type: str | None
    severity: str | None
    conflict_score: Decimal
    contradiction: bool
    channel: str | None
    observed_at: datetime | None
    reference: str | None
    method_version: str | None
    metadata: Mapping[str, Any]

    def __init__(
        self,
        evidence_id: str = "",
        source_id: str = "",
        period: str | int | date = "",
        observation_base: str = "public_exact",
        dimensions: Mapping[str, Any] | None = None,
        modifiers: Mapping[str, Any] | None = None,
        evidence_type: str | None = None,
        severity: str | None = None,
        conflict_score: Any = Decimal("0"),
        contradiction: bool = False,
        channel: str | None = None,
        observed_at: datetime | None = None,
        metadata: Mapping[str, Any] | None = None,
        parent_source_id: str | None = None,
        dimension: str | None = None,
        value: Any = None,
        observation_basis: str | None = None,
        reference: str | None = None,
        method_version: str | None = None,
        **aliases: Any,
    ) -> None:
        if "basis" in aliases:
            observation_base = aliases.pop("basis")
        if "observation_basis" in aliases:
            observation_basis = aliases.pop("observation_basis")
        if "dimension_scores" in aliases and dimensions is None:
            dimensions = aliases.pop("dimension_scores")
        if "channel_modifiers" in aliases and modifiers is None:
            modifiers = aliases.pop("channel_modifiers")
        if "type" in aliases and evidence_type is None:
            evidence_type = aliases.pop("type")
        if "conflict" in aliases:
            conflict_score = aliases.pop("conflict")
        if "observed" in aliases and observed_at is None:
            observed_at = aliases.pop("observed")
        if aliases:
            unknown = ", ".join(sorted(aliases))
            raise TypeError(f"unexpected EvidenceRecord fields: {unknown}")
        base = str(observation_basis if observation_basis is not None else observation_base)
        if base not in OBSERVATION_BASES:
            raise ValueError(f"invalid observation_base: {base}")
        dimensions_input = dict(dimensions or {})
        canonical_dimension = None if dimension is None else _canonical_dimension(dimension)
        if canonical_dimension is not None:
            if canonical_dimension not in ALL_DIMENSIONS:
                raise ValueError(f"unknown dimension: {dimension}")
            dimensions_input[canonical_dimension] = value
        dimension_values = _validate_dimension_mapping(
            dimensions_input,
            name="dimensions",
            allow_none=base == "unrated",
        )
        object.__setattr__(self, "evidence_id", str(evidence_id))
        object.__setattr__(self, "source_id", str(source_id))
        object.__setattr__(self, "parent_source_id", str(parent_source_id) if parent_source_id else str(source_id))
        object.__setattr__(self, "period", period.isoformat() if isinstance(period, (date, datetime)) else str(period))
        object.__setattr__(self, "observation_base", base)
        object.__setattr__(self, "observation_basis", base)
        object.__setattr__(self, "dimension", canonical_dimension)
        object.__setattr__(self, "value", None if canonical_dimension is None else dimension_values.get(canonical_dimension))
        object.__setattr__(self, "dimensions", dimension_values)
        object.__setattr__(self, "modifiers", _validate_modifier_mapping(modifiers, name="modifiers"))
        object.__setattr__(self, "evidence_type", None if evidence_type is None else str(evidence_type))
        object.__setattr__(self, "severity", None if severity is None else str(severity))
        object.__setattr__(self, "conflict_score", _number(conflict_score, name="conflict_score", minimum=0, maximum=100))
        object.__setattr__(self, "contradiction", bool(contradiction))
        object.__setattr__(self, "channel", None if channel is None else str(channel))
        object.__setattr__(self, "observed_at", _aware(observed_at, name="observed_at"))
        object.__setattr__(self, "reference", None if reference is None else str(reference))
        object.__setattr__(self, "method_version", None if method_version is None else str(method_version))
        object.__setattr__(self, "metadata", _copy_nested_mapping(metadata))

    @property
    def basis(self) -> str:
        return self.observation_base

    @property
    def provisional(self) -> bool:
        return self.observation_base == "provisional_category_prior"

    @property
    def unrated(self) -> bool:
        return self.observation_base == "unrated"

    def to_json_mapping(self) -> dict[str, Any]:
        return _stable(
            {
                "channel": self.channel,
                "conflict_score": f"{quantize_score(self.conflict_score):.2f}",
                "contradiction": self.contradiction,
                "dimensions": self.dimensions,
                "evidence_id": self.evidence_id,
                "evidence_type": self.evidence_type,
                "metadata": self.metadata,
                "modifiers": self.modifiers,
                "observation_base": self.observation_base,
                "observation_basis": self.observation_basis,
                "dimension": self.dimension,
                "value": None if self.value is None else f"{self.value:.2f}",
                "observed_at": self.observed_at,
                "period": self.period,
                "parent_source_id": self.parent_source_id,
                "reference": self.reference,
                "method_version": self.method_version,
                "severity": self.severity,
                "source_id": self.source_id,
            }
        )

    to_mapping = to_json_mapping
    to_dict = to_json_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "EvidenceRecord":
        if not isinstance(mapping, Mapping):
            raise TypeError("EvidenceRecord mapping must be a mapping")
        observed_at = mapping.get("observed_at")
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
        return cls(
            evidence_id=mapping.get("evidence_id", ""),
            source_id=mapping.get("source_id", ""),
            parent_source_id=mapping.get("parent_source_id"),
            period=mapping.get("period", ""),
            dimension=mapping.get("dimension"),
            value=mapping.get("value"),
            observation_basis=mapping.get("observation_basis", mapping.get("observation_base", "public_exact")),
            dimensions=mapping.get("dimensions"),
            modifiers=mapping.get("modifiers"),
            evidence_type=mapping.get("evidence_type", mapping.get("type")),
            severity=mapping.get("severity"),
            conflict_score=mapping.get("conflict_score", 0),
            contradiction=mapping.get("contradiction", False),
            channel=mapping.get("channel"),
            observed_at=observed_at,
            reference=mapping.get("reference"),
            method_version=mapping.get("method_version"),
            metadata=mapping.get("metadata"),
        )


@dataclass(frozen=True, init=False)
class InterventionAdjustment:
    """A pure queue/intervention reason; it never changes a rating score."""

    code: str
    reason: str
    severity: str
    dimension: str | None
    delta: Decimal | None
    details: Mapping[str, Any]

    def __init__(
        self,
        code: str,
        reason: str | None = None,
        severity: str = "warning",
        dimension: str | None = None,
        delta: Any = None,
        details: Mapping[str, Any] | None = None,
        **aliases: Any,
    ) -> None:
        if "kind" in aliases:
            code = aliases.pop("kind")
        if "message" in aliases and reason is None:
            reason = aliases.pop("message")
        if "metadata" in aliases and details is None:
            details = aliases.pop("metadata")
        if aliases:
            unknown = ", ".join(sorted(aliases))
            raise TypeError(f"unexpected InterventionAdjustment fields: {unknown}")
        object.__setattr__(self, "code", str(code))
        object.__setattr__(self, "reason", str(reason if reason is not None else code))
        object.__setattr__(self, "severity", str(severity))
        object.__setattr__(self, "dimension", None if dimension is None else _canonical_dimension(dimension))
        object.__setattr__(self, "delta", None if delta is None else _decimal(delta, name="delta"))
        object.__setattr__(self, "details", _copy_nested_mapping(details))

    @property
    def kind(self) -> str:
        return self.code

    def __eq__(self, other: object) -> bool:
        if isinstance(other, str):
            aliases = {
                "provisional_or_unrated": {"provisional_basis", "unrated_axis"},
                "inherited_child": {"inherited_channel", "parent_inheritance"},
                "reliability_delta": {"large_reliability_delta"},
                "influence_delta": {"large_influence_delta"},
                "evidence_conflict": {"evidence_contradiction"},
                "severe_evidence": {"severe_evidence_type"},
            }
            return other == self.code or other == self.reason or other in aliases.get(self.code, set())
        if not isinstance(other, InterventionAdjustment):
            return NotImplemented
        return (
            self.code,
            self.reason,
            self.severity,
            self.dimension,
            self.delta,
            self.details,
        ) == (
            other.code,
            other.reason,
            other.severity,
            other.dimension,
            other.delta,
            other.details,
        )

    def __hash__(self) -> int:
        return hash((self.code, self.reason, self.severity, self.dimension, self.delta, tuple(self.details.items())))

    def to_json_mapping(self) -> dict[str, Any]:
        return _stable(
            {
                "code": self.code,
                "delta": None if self.delta is None else f"{quantize_score(self.delta):.2f}",
                "details": self.details,
                "dimension": self.dimension,
                "reason": self.reason,
                "severity": self.severity,
            }
        )

    to_mapping = to_json_mapping
    to_dict = to_json_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "InterventionAdjustment":
        if not isinstance(mapping, Mapping):
            raise TypeError("InterventionAdjustment mapping must be a mapping")
        delta = mapping.get("delta")
        return cls(
            code=mapping.get("code", mapping.get("kind", "")),
            reason=mapping.get("reason", mapping.get("message")),
            severity=mapping.get("severity", "warning"),
            dimension=mapping.get("dimension"),
            delta=delta,
            details=mapping.get("details", mapping.get("metadata")),
        )


@dataclass(frozen=True, init=False)
class RatingRecord:
    source_id: str
    period: str
    reliability_score: Decimal | None
    influence_score: Decimal | None
    reliability_score_raw_value: Decimal | None
    influence_score_raw_value: Decimal | None
    reliability_adjustment: Decimal
    influence_adjustment: Decimal
    confidence: Decimal
    coverage: Decimal
    tier: str | None
    reliability_dimensions: Mapping[str, Decimal | None]
    influence_dimensions: Mapping[str, Decimal | None]
    evidence_count: int
    periods_observed: int
    parent_source_id: str | None
    inheritance_status: str | None
    provisional: bool
    unrated: bool
    evidence_conflict: Decimal
    contradiction: bool
    severe_evidence_types: tuple[str, ...]
    channel: str | None
    _evidence_basis: str | None
    reliability_evidence_basis: str | None
    influence_evidence_basis: str | None
    methodology_version: str | None
    input_hash: str | None
    as_of: datetime | None
    intervention_reasons: tuple[InterventionAdjustment, ...]

    def __init__(
        self,
        source_id: str,
        period: str = "",
        reliability_score: Any = None,
        influence_score: Any = None,
        reliability_score_raw_value: Any = None,
        influence_score_raw_value: Any = None,
        reliability_adjustment: Any = Decimal("0"),
        influence_adjustment: Any = Decimal("0"),
        confidence: Any = Decimal("0"),
        coverage: Any = Decimal("0"),
        tier: str | None = None,
        reliability_dimensions: Mapping[str, Any] | None = None,
        influence_dimensions: Mapping[str, Any] | None = None,
        evidence_count: int = 0,
        periods_observed: int = 0,
        parent_source_id: str | None = None,
        inheritance_status: str | None = None,
        provisional: bool = False,
        unrated: bool = False,
        evidence_conflict: Any = Decimal("0"),
        contradiction: bool = False,
        severe_evidence_types: Sequence[str] | None = None,
        channel: str | None = None,
        evidence_basis: str | None = None,
        reliability_evidence_basis: str | None = None,
        influence_evidence_basis: str | None = None,
        methodology_version: str | None = None,
        input_hash: str | None = None,
        as_of: datetime | None = None,
        intervention_reasons: Sequence[InterventionAdjustment] | None = None,
        **aliases: Any,
    ) -> None:
        if "reliability" in aliases and reliability_score is None:
            reliability_score = aliases.pop("reliability")
        if "reliability_score_raw" in aliases and reliability_score is None:
            reliability_score_raw_value = aliases.pop("reliability_score_raw")
            reliability_score = reliability_score_raw_value
        if "influence" in aliases and influence_score is None:
            influence_score = aliases.pop("influence")
        if "influence_score_raw" in aliases and influence_score is None:
            influence_score_raw_value = aliases.pop("influence_score_raw")
            influence_score = influence_score_raw_value
        if "reliability_score_final" in aliases:
            reliability_score = aliases.pop("reliability_score_final")
        if "influence_score_final" in aliases:
            influence_score = aliases.pop("influence_score_final")
        if "rating_tier" in aliases and tier is None:
            tier = aliases.pop("rating_tier")
        if "confidence_score" in aliases:
            confidence = aliases.pop("confidence_score")
        if "assessment_confidence" in aliases:
            confidence = aliases.pop("assessment_confidence")
        if "coverage_ratio" in aliases:
            coverage = aliases.pop("coverage_ratio")
        if "evidence_coverage" in aliases:
            coverage = aliases.pop("evidence_coverage")
        if "observed_periods" in aliases:
            periods_observed = aliases.pop("observed_periods")
        if "reasons" in aliases and intervention_reasons is None:
            intervention_reasons = aliases.pop("reasons")
        if "evaluated_at" in aliases and as_of is None:
            as_of = aliases.pop("evaluated_at")
        if aliases:
            unknown = ", ".join(sorted(aliases))
            raise TypeError(f"unexpected RatingRecord fields: {unknown}")
        if isinstance(evidence_count, bool) or int(evidence_count) < 0:
            raise ValueError("evidence_count must be non-negative")
        if isinstance(periods_observed, bool) or int(periods_observed) < 0:
            raise ValueError("periods_observed must be non-negative")
        confidence_value = quantize_confidence(_confidence(confidence))
        coverage_value = _confidence(coverage, name="coverage")
        object.__setattr__(self, "source_id", str(source_id))
        object.__setattr__(self, "period", str(period))
        object.__setattr__(self, "reliability_score", quantize_score(_score(reliability_score, name="reliability_score")))
        object.__setattr__(self, "influence_score", quantize_score(_score(influence_score, name="influence_score")))
        object.__setattr__(self, "reliability_score_raw_value", quantize_score(_score(reliability_score_raw_value if reliability_score_raw_value is not None else reliability_score, name="reliability_score_raw_value")))
        object.__setattr__(self, "influence_score_raw_value", quantize_score(_score(influence_score_raw_value if influence_score_raw_value is not None else influence_score, name="influence_score_raw_value")))
        object.__setattr__(self, "reliability_adjustment", _decimal(reliability_adjustment, name="reliability_adjustment"))
        object.__setattr__(self, "influence_adjustment", _decimal(influence_adjustment, name="influence_adjustment"))
        object.__setattr__(self, "confidence", confidence_value)
        object.__setattr__(self, "coverage", coverage_value)
        object.__setattr__(self, "tier", None if tier is None else str(tier))
        object.__setattr__(
            self,
            "reliability_dimensions",
            _validate_dimension_mapping(reliability_dimensions, name="reliability_dimensions", allow_none=True),
        )
        object.__setattr__(
            self,
            "influence_dimensions",
            _validate_dimension_mapping(influence_dimensions, name="influence_dimensions", allow_none=True),
        )
        reliability_state = self._axis_state(self.reliability_dimensions, RELIABILITY_DIMENSIONS, "reliability_dimensions")
        influence_state = self._axis_state(self.influence_dimensions, INFLUENCE_DIMENSIONS, "influence_dimensions")
        if not bool(unrated) and (reliability_state != "rated" or influence_state != "rated"):
            raise ValueError("unrated=True is required unless every rating dimension is numeric")
        if bool(unrated):
            if reliability_state == "invalid" or influence_state == "invalid":
                raise ValueError("an unrated axis must contain every required dimension as None")
            if reliability_state == "rated" and influence_state == "rated":
                raise ValueError("unrated=True is inconsistent with complete axes")
            if reliability_state != "unrated" and influence_state != "unrated":
                raise ValueError("unrated=True requires at least one all-None axis")
        normalized_evidence_basis = None if evidence_basis is None else str(evidence_basis)
        normalized_reliability_basis = (
            None if reliability_evidence_basis is None else str(reliability_evidence_basis)
        )
        normalized_influence_basis = None if influence_evidence_basis is None else str(influence_evidence_basis)
        for field_name, basis in (
            ("evidence_basis", normalized_evidence_basis),
            ("reliability_evidence_basis", normalized_reliability_basis),
            ("influence_evidence_basis", normalized_influence_basis),
        ):
            if basis is not None and basis not in OBSERVATION_BASES:
                raise ValueError(f"{field_name} must be one of {OBSERVATION_BASES}")
        axis_bases = tuple(
            basis for basis in (normalized_reliability_basis, normalized_influence_basis) if basis is not None
        )
        if normalized_evidence_basis is not None and axis_bases:
            expected_basis = _weakest_basis(axis_bases)
            if normalized_evidence_basis != expected_basis:
                raise ValueError("evidence_basis must be the weakest axis evidence basis")
        object.__setattr__(self, "evidence_count", int(evidence_count))
        object.__setattr__(self, "periods_observed", int(periods_observed))
        object.__setattr__(self, "parent_source_id", str(parent_source_id) if parent_source_id is not None else str(source_id))
        object.__setattr__(self, "inheritance_status", None if inheritance_status is None else str(inheritance_status))
        object.__setattr__(self, "provisional", bool(provisional))
        object.__setattr__(self, "unrated", bool(unrated))
        object.__setattr__(self, "evidence_conflict", _number(evidence_conflict, name="evidence_conflict", minimum=0, maximum=100))
        object.__setattr__(self, "contradiction", bool(contradiction))
        object.__setattr__(self, "severe_evidence_types", tuple(sorted(str(item) for item in (severe_evidence_types or ()))))
        object.__setattr__(self, "channel", None if channel is None else str(channel))
        object.__setattr__(self, "_evidence_basis", normalized_evidence_basis)
        object.__setattr__(self, "reliability_evidence_basis", normalized_reliability_basis)
        object.__setattr__(self, "influence_evidence_basis", normalized_influence_basis)
        object.__setattr__(self, "methodology_version", None if methodology_version is None else str(methodology_version))
        object.__setattr__(self, "input_hash", None if input_hash is None else str(input_hash))
        object.__setattr__(self, "as_of", _aware(as_of, name="as_of"))
        object.__setattr__(self, "intervention_reasons", tuple(intervention_reasons or ()))

    @staticmethod
    def _axis_state(mapping: Mapping[str, Decimal | None], required: Sequence[str], name: str) -> str:
        if set(mapping) != set(required):
            return "invalid"
        values = tuple(mapping[dimension] for dimension in required)
        if all(value is None for value in values):
            return "unrated"
        if all(value is not None for value in values):
            return "rated"
        return "invalid"

    @property
    def reliability(self) -> Decimal | None:
        return self.reliability_score

    @property
    def reliability_score_raw(self) -> Decimal | None:
        return self.reliability_score_raw_value

    @property
    def influence(self) -> Decimal | None:
        return self.influence_score

    @property
    def influence_score_raw(self) -> Decimal | None:
        return self.influence_score_raw_value

    @property
    def rating_tier(self) -> str | None:
        return self.tier

    @property
    def confidence_score(self) -> Decimal:
        return self.confidence

    @property
    def assessment_confidence(self) -> Decimal:
        return self.confidence

    @property
    def coverage_ratio(self) -> Decimal:
        return self.coverage

    @property
    def evidence_coverage(self) -> Decimal:
        return self.coverage

    @property
    def evidence_basis(self) -> str:
        if self._evidence_basis is not None:
            return self._evidence_basis
        axis_bases = tuple(
            item for item in (self.reliability_evidence_basis, self.influence_evidence_basis) if item is not None
        )
        if axis_bases:
            return _weakest_basis(axis_bases)
        if self.unrated:
            return "unrated"
        if self.provisional:
            return "provisional_category_prior"
        return "public_exact"

    @property
    def reasons(self) -> tuple[InterventionAdjustment, ...]:
        return self.intervention_reasons

    def to_json_mapping(self) -> dict[str, Any]:
        payload = {
            "as_of": self.as_of,
            "channel": self.channel,
            "confidence": f"{self.confidence:.4f}",
            "contradiction": self.contradiction,
            "coverage": f"{self.coverage:.4f}",
            "evidence_conflict": f"{quantize_score(self.evidence_conflict):.2f}",
            "evidence_count": self.evidence_count,
            "evidence_basis": self.evidence_basis,
            "reliability_evidence_basis": self.reliability_evidence_basis,
            "influence_evidence_basis": self.influence_evidence_basis,
            "influence_adjustment": f"{quantize_score(self.influence_adjustment):.2f}",
            "influence_dimensions": self.influence_dimensions,
            "influence_score": None if self.influence_score is None else f"{self.influence_score:.2f}",
            "influence_score_raw": None if self.influence_score_raw is None else f"{self.influence_score_raw:.2f}",
            "inheritance_status": self.inheritance_status,
            "intervention_reasons": [item.to_json_mapping() for item in self.intervention_reasons],
            "input_hash": self.input_hash,
            "methodology_version": self.methodology_version,
            "parent_source_id": self.parent_source_id,
            "period": self.period,
            "periods_observed": self.periods_observed,
            "provisional": self.provisional,
            "reliability_dimensions": self.reliability_dimensions,
            "reliability_adjustment": f"{quantize_score(self.reliability_adjustment):.2f}",
            "reliability_score": None if self.reliability_score is None else f"{self.reliability_score:.2f}",
            "reliability_score_raw": None if self.reliability_score_raw is None else f"{self.reliability_score_raw:.2f}",
            "severe_evidence_types": self.severe_evidence_types,
            "source_id": self.source_id,
            "tier": self.tier,
            "rating_tier": self.tier,
            "unrated": self.unrated,
        }
        return _stable(payload)

    to_mapping = to_json_mapping
    to_dict = to_json_mapping

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "RatingRecord":
        if not isinstance(mapping, Mapping):
            raise TypeError("RatingRecord mapping must be a mapping")
        as_of = mapping.get("as_of", mapping.get("evaluated_at"))
        if isinstance(as_of, str):
            as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        reasons = mapping.get("intervention_reasons", mapping.get("reasons", ()))
        parsed_reasons = tuple(
            item if isinstance(item, InterventionAdjustment) else InterventionAdjustment.from_mapping(item)
            for item in reasons
        )
        def _num(value: Any) -> Any:
            if value is None:
                return value
            return _decimal(value, name="rating value")
        return cls(
            source_id=mapping.get("source_id", ""),
            period=mapping.get("period", ""),
            reliability_score=_num(mapping.get("reliability_score", mapping.get("reliability_score_raw"))),
            influence_score=_num(mapping.get("influence_score", mapping.get("influence_score_raw"))),
            reliability_score_raw_value=_num(mapping.get("reliability_score_raw")),
            influence_score_raw_value=_num(mapping.get("influence_score_raw")),
            reliability_adjustment=_num(mapping.get("reliability_adjustment", 0)),
            influence_adjustment=_num(mapping.get("influence_adjustment", 0)),
            confidence=_num(mapping.get("confidence", mapping.get("assessment_confidence", 0))),
            coverage=_num(mapping.get("coverage", mapping.get("evidence_coverage", 0))),
            tier=mapping.get("tier", mapping.get("rating_tier")),
            reliability_dimensions=mapping.get("reliability_dimensions"),
            influence_dimensions=mapping.get("influence_dimensions"),
            evidence_count=mapping.get("evidence_count", 0),
            periods_observed=mapping.get("periods_observed", 0),
            parent_source_id=mapping.get("parent_source_id"),
            inheritance_status=mapping.get("inheritance_status"),
            provisional=mapping.get("provisional", False),
            unrated=mapping.get("unrated", False),
            evidence_conflict=_num(mapping.get("evidence_conflict", 0)),
            contradiction=mapping.get("contradiction", False),
            severe_evidence_types=mapping.get("severe_evidence_types", ()),
            channel=mapping.get("channel"),
            evidence_basis=mapping.get("evidence_basis"),
            reliability_evidence_basis=mapping.get("reliability_evidence_basis"),
            influence_evidence_basis=mapping.get("influence_evidence_basis"),
            methodology_version=mapping.get("methodology_version"),
            input_hash=mapping.get("input_hash"),
            as_of=as_of,
            intervention_reasons=parsed_reasons,
        )


@dataclass(frozen=True, init=False)
class RatingSnapshot:
    period: str
    status: str
    generation: str
    methodology_version: str
    run_id: str
    evaluated_at: datetime
    published_at: datetime | None
    input_hash: str
    as_of: datetime
    records: Mapping[str, RatingRecord]
    metadata: Mapping[str, Any]

    def __init__(
        self,
        as_of: datetime | None = None,
        records: Mapping[str, RatingRecord] | Sequence[RatingRecord] | None = None,
        metadata: Mapping[str, Any] | None = None,
        period: str = "",
        status: str = "final",
        generation: str = "",
        methodology_version: str = "v1",
        run_id: str = "",
        evaluated_at: datetime | None = None,
        published_at: datetime | None = None,
        input_hash: str = "",
        sources: Mapping[str, RatingRecord] | Sequence[RatingRecord] | None = None,
        **aliases: Any,
    ) -> None:
        if "timestamp" in aliases and as_of is None:
            as_of = aliases.pop("timestamp")
        if "ratings" in aliases and records is None:
            records = aliases.pop("ratings")
        if "sources" in aliases and sources is None:
            sources = aliases.pop("sources")
        if "evaluated_at" in aliases and evaluated_at is None:
            evaluated_at = aliases.pop("evaluated_at")
        if aliases:
            unknown = ", ".join(sorted(aliases))
            raise TypeError(f"unexpected RatingSnapshot fields: {unknown}")
        timestamp = _aware(evaluated_at if evaluated_at is not None else as_of, name="as_of", default_now=True)
        published_timestamp = _aware(published_at, name="published_at")
        if str(status) not in {"preliminary", "final"}:
            raise ValueError("status must be 'preliminary' or 'final'")
        if records is None:
            records = sources
        record_map: dict[str, RatingRecord] = {}
        if records is not None:
            if isinstance(records, Mapping):
                iterable = records.items()
                for key, record in iterable:
                    if not isinstance(record, RatingRecord):
                        raise TypeError("records must contain RatingRecord values")
                    record_map[str(key)] = record
            else:
                for record in records:
                    if not isinstance(record, RatingRecord):
                        raise TypeError("records must contain RatingRecord values")
                    record_map[record.source_id] = record
        object.__setattr__(self, "period", str(period))
        object.__setattr__(self, "status", str(status))
        object.__setattr__(self, "generation", str(generation))
        object.__setattr__(self, "methodology_version", str(methodology_version))
        object.__setattr__(self, "run_id", str(run_id))
        object.__setattr__(self, "evaluated_at", timestamp)
        object.__setattr__(self, "published_at", published_timestamp)
        object.__setattr__(self, "input_hash", str(input_hash))
        object.__setattr__(self, "as_of", timestamp)
        object.__setattr__(self, "records", MappingProxyType(dict(sorted(record_map.items()))))
        object.__setattr__(self, "metadata", _copy_nested_mapping(metadata))

    def to_json_mapping(self) -> dict[str, Any]:
        payload = {
            "as_of": self.as_of,
            "evaluated_at": self.evaluated_at,
            "generation": self.generation,
            "input_hash": self.input_hash,
            "methodology_version": self.methodology_version,
            "metadata": self.metadata,
            "period": self.period,
            "published_at": self.published_at,
            "records": {key: self.records[key].to_json_mapping() for key in sorted(self.records)},
            "run_id": self.run_id,
            "sources": {key: self.records[key].to_json_mapping() for key in sorted(self.records)},
            "status": self.status,
        }
        return _stable(payload)

    to_mapping = to_json_mapping
    to_dict = to_json_mapping

    @property
    def sources(self) -> Mapping[str, RatingRecord]:
        return self.records

    @classmethod
    def from_mapping(cls, mapping: Mapping[str, Any]) -> "RatingSnapshot":
        if not isinstance(mapping, Mapping):
            raise TypeError("RatingSnapshot mapping must be a mapping")
        evaluated_at = mapping.get("evaluated_at", mapping.get("as_of"))
        published_at = mapping.get("published_at")
        if isinstance(evaluated_at, str):
            evaluated_at = datetime.fromisoformat(evaluated_at.replace("Z", "+00:00"))
        if isinstance(published_at, str):
            published_at = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
        raw_records = mapping.get("records", mapping.get("sources", {}))
        parsed_records = {
            str(key): value if isinstance(value, RatingRecord) else RatingRecord.from_mapping(value)
            for key, value in (raw_records.items() if isinstance(raw_records, Mapping) else ((item.source_id, item) for item in raw_records))
        }
        return cls(
            period=mapping.get("period", ""),
            status=mapping.get("status", "final"),
            generation=mapping.get("generation", ""),
            methodology_version=mapping.get("methodology_version", "v1"),
            run_id=mapping.get("run_id", ""),
            evaluated_at=evaluated_at,
            published_at=published_at,
            input_hash=mapping.get("input_hash", ""),
            records=parsed_records,
            metadata=mapping.get("metadata"),
        )


__all__ = [
    "ALL_DIMENSIONS",
    "DEFAULT_INFLUENCE_WEIGHTS",
    "DEFAULT_RELIABILITY_WEIGHTS",
    "EvidenceRecord",
    "INFLUENCE_DIMENSIONS",
    "InterventionAdjustment",
    "OBSERVATION_BASES",
    "RatingConfig",
    "RatingRecord",
    "RatingSnapshot",
    "RELIABILITY_DIMENSIONS",
    "SourceProfile",
    "quantize_confidence",
    "quantize_score",
]
