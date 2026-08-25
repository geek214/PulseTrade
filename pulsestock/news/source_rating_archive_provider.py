"""Deterministic evidence proxies derived from an archive catalog snapshot.

The provider intentionally performs no archive or network I/O.  A catalog
snapshot is supplied by the synchronizer and all calculations are pure
Decimal proxies over the already-deduplicated publisher aggregates.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import math
from typing import Any

from .source_rating_archive_catalog import (
    ArchiveBootstrapProgress,
    ArchiveCatalogSnapshot,
    ArchivePublisherCatalog,
    ArchiveRatingConfig,
    PublisherStats,
)
from .source_rating_models import (
    ALL_DIMENSIONS,
    INFLUENCE_DIMENSIONS,
    RELIABILITY_DIMENSIONS,
    EvidenceRecord,
    SourceProfile,
)
from .source_rating_updater import EvidenceRefreshResult, SourceEvidenceProvider


ARCHIVE_PROVIDER = "research_archive"
ARCHIVE_METHOD_VERSION = "archive-proxy-v1"
REUSE_CAP = 20

_FORMULAS = {
    "audience_reach": "100*log1p(unique_articles)/log1p(batch_max_articles)",
    "distribution_breadth": "100*log1p(distinct_symbols)/log1p(batch_max_symbols)",
    "citation_syndication": "100*mean(min(article_reuse_count,20))/batch_max_mean_reuse",
    "agenda_setting_pickup": "100*earliest_symbol_day_credit/batch_max_earliest_symbol_day_credit",
    "availability_continuity": "100*active_calendar_days/corpus_window_days",
}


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


def _nonnegative(value: Any, *, name: str) -> Decimal:
    result = _decimal(value, name=name)
    return max(Decimal("0"), result)


def _clamp(value: Decimal) -> Decimal:
    return max(Decimal("0"), min(Decimal("100"), value))


def _log1p_decimal(value: Any, *, name: str) -> Decimal:
    number = _nonnegative(value, name=name)
    # Archive counters are integral by contract.  Converting at this
    # boundary makes the floating-point logarithm explicit and deterministic.
    integer = int(number)
    return Decimal(str(math.log1p(integer)))


def _log_ratio(value: Any, maximum: Any, *, name: str) -> Decimal:
    numerator = _nonnegative(value, name=name)
    denominator = _nonnegative(maximum, name=f"{name}_maximum")
    if denominator <= 0:
        return Decimal("0")
    result = Decimal("100") * _log1p_decimal(numerator, name=name) / _log1p_decimal(denominator, name=f"{name}_maximum")
    return _clamp(result)


def audience_reach(unique_articles: int, batch_max_articles: int) -> Decimal:
    """Return the log-normalized article-count audience proxy."""

    return _log_ratio(unique_articles, batch_max_articles, name="unique_articles")


def distribution_breadth(distinct_symbols: int, batch_max_symbols: int) -> Decimal:
    """Return the log-normalized symbol breadth proxy."""

    return _log_ratio(distinct_symbols, batch_max_symbols, name="distinct_symbols")


def _capped_reuse_values(article_reuse_counts: Sequence[int] | int) -> tuple[Decimal, ...]:
    if isinstance(article_reuse_counts, bool):
        raise ValueError("article_reuse_counts must be numeric")
    if isinstance(article_reuse_counts, (str, bytes)):
        raise ValueError("article_reuse_counts must be a sequence")
    values = (article_reuse_counts,) if isinstance(article_reuse_counts, int) else tuple(article_reuse_counts)
    result: list[Decimal] = []
    for value in values:
        count = _nonnegative(value, name="article_reuse_count")
        result.append(min(Decimal(REUSE_CAP), count))
    return tuple(result)


def mean_capped_reuse(article_reuse_counts: Sequence[int] | int) -> Decimal:
    """Return mean archive occurrences after the per-article cap."""

    values = _capped_reuse_values(article_reuse_counts)
    if not values:
        return Decimal("0")
    return sum(values, Decimal("0")) / Decimal(len(values))


def citation_syndication(
    article_reuse_counts: Sequence[int] | int,
    batch_max_mean_reuse: int | Decimal,
) -> Decimal:
    """Return normalized mean capped article reuse.

    ``article_reuse_counts`` is the archive occurrence count exposed by the
    catalog.  The cap is applied before the batch maximum is calculated so a
    malformed row cannot dominate normalization.
    """

    denominator = _nonnegative(batch_max_mean_reuse, name="batch_max_mean_reuse")
    if denominator <= 0:
        return Decimal("0")
    return _clamp(Decimal("100") * mean_capped_reuse(article_reuse_counts) / denominator)


def agenda_setting_pickup(
    earliest_symbol_day_credit: Decimal,
    batch_max_earliest_symbol_day_credit: Decimal,
) -> Decimal:
    """Return normalized earliest-publisher credit (ties already split)."""

    numerator = _nonnegative(earliest_symbol_day_credit, name="earliest_symbol_day_credit")
    denominator = _nonnegative(batch_max_earliest_symbol_day_credit, name="batch_max_earliest_symbol_day_credit")
    if denominator <= 0:
        return Decimal("0")
    return _clamp(Decimal("100") * numerator / denominator)


def availability_continuity(active_dates: Sequence[date] | int, corpus_window_days: int) -> Decimal:
    """Return active calendar-day coverage of the inclusive corpus window."""

    if isinstance(active_dates, bool):
        active_count = int(_nonnegative(active_dates, name="active_dates"))
    elif isinstance(active_dates, int):
        active_count = max(0, active_dates)
    else:
        active_count = len({item for item in active_dates if isinstance(item, date)})
    denominator = _nonnegative(corpus_window_days, name="corpus_window_days")
    if denominator <= 0:
        return Decimal("0")
    return _clamp(Decimal("100") * Decimal(active_count) / denominator)


# Descriptive aliases retained for callers that prefer explicit proxy names.
archive_audience_reach = audience_reach
archive_distribution_breadth = distribution_breadth
archive_citation_syndication = citation_syndication
archive_agenda_setting_pickup = agenda_setting_pickup
archive_availability_continuity = availability_continuity


def _canonical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _canonical(value[key]) for key in sorted(value, key=lambda item: str(item))}
    if isinstance(value, (tuple, list)):
        return [_canonical(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return [_canonical(item) for item in sorted(value, key=lambda item: str(item))]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if hasattr(value, "as_posix"):
        return value.as_posix()
    return value


def _hash_mapping(value: Any) -> str:
    payload = json.dumps(_canonical(value), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _aware(value: datetime, *, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value.astimezone(timezone.utc)


def _corpus_window_days(snapshot: ArchiveCatalogSnapshot) -> int:
    started = _aware(snapshot.corpus_started_at, name="corpus_started_at")
    ended = _aware(snapshot.corpus_ended_at, name="corpus_ended_at")
    if ended < started:
        return 0
    if started.year == 1 and ended.year == 1:
        return 0
    return max(0, (ended.date() - started.date()).days + 1)


def _stats_valid(stats: Any, source_id: str) -> tuple[bool, str]:
    if not isinstance(stats, PublisherStats):
        return False, "publisher stats missing or invalid"
    if stats.source_id != source_id:
        return False, "publisher stats source mismatch"
    for name in ("unique_articles", "distinct_symbols"):
        value = getattr(stats, name, None)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            return False, f"{name} must be a non-negative integer"
    try:
        dates = tuple(stats.active_dates)
        if any(not isinstance(item, date) for item in dates):
            return False, "active_dates must contain dates"
        reuse = tuple(stats.article_reuse_counts)
        if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in reuse):
            return False, "article_reuse_counts must contain non-negative integers"
        credit = _nonnegative(stats.earliest_symbol_day_credit, name="earliest_symbol_day_credit")
        if credit != stats.earliest_symbol_day_credit and _decimal(stats.earliest_symbol_day_credit, name="earliest_symbol_day_credit") < 0:
            return False, "earliest_symbol_day_credit must be non-negative"
    except (TypeError, ValueError):
        return False, "publisher stats fields are malformed"
    for name in ("first_published_at", "last_published_at"):
        value = getattr(stats, name, None)
        if value is not None:
            try:
                _aware(value, name=name)
            except ValueError:
                return False, f"{name} must be timezone-aware"
    return True, ""


class ArchiveSourceEvidenceProvider(SourceEvidenceProvider):
    """Build two deterministic evidence records per valid archive source."""

    provider = ARCHIVE_PROVIDER

    def __init__(
        self,
        config: ArchiveRatingConfig | Mapping[str, Any] | ArchivePublisherCatalog,
        snapshot: ArchiveCatalogSnapshot | ArchivePublisherCatalog | None = None,
        *,
        catalog: ArchivePublisherCatalog | None = None,
        progress: Any | None = None,
    ) -> None:
        if isinstance(config, ArchivePublisherCatalog):
            catalog = config
            config = config.config
            if snapshot is None:
                snapshot = catalog
        if isinstance(config, Mapping):
            config = ArchiveRatingConfig.from_mapping(config)
        if not isinstance(config, ArchiveRatingConfig):
            raise TypeError("config must be ArchiveRatingConfig")
        if isinstance(snapshot, ArchivePublisherCatalog):
            catalog = snapshot
            snapshot = None
        self.config = config
        self.catalog = catalog
        self._snapshot = snapshot
        self.progress = progress if progress is not None else getattr(catalog, "progress", None)
        if self.progress is None:
            self.progress = ArchiveBootstrapProgress(config.progress_root)

    def _snapshot_or_raise(self) -> ArchiveCatalogSnapshot:
        snapshot = self._snapshot
        if snapshot is None and self.catalog is not None:
            try:
                snapshot = self.catalog.snapshot()
            except Exception as exc:
                raise RuntimeError("cached archive catalog snapshot is missing") from exc
        if not isinstance(snapshot, ArchiveCatalogSnapshot):
            raise RuntimeError("cached archive catalog snapshot is missing")
        return snapshot

    def _method_hash(self, snapshot: ArchiveCatalogSnapshot) -> str:
        return _hash_mapping(
            {
                "provider": self.provider,
                "method_version": ARCHIVE_METHOD_VERSION,
                "formulas": _FORMULAS,
                "reuse_cap": REUSE_CAP,
                "reliability_dimensions": RELIABILITY_DIMENSIONS,
                "influence_dimensions": INFLUENCE_DIMENSIONS,
                "category_priors": self.config.category_priors,
                "engagement_priors": self.config.engagement_priors,
                "category_publishers": self.config.category_publishers,
            }
        )

    @staticmethod
    def _corpus_hash(snapshot: ArchiveCatalogSnapshot) -> str:
        publishers = []
        for source_id in sorted(snapshot.publishers):
            stats = snapshot.publishers[source_id]
            publishers.append(
                {
                    "source_id": source_id,
                    "publisher": getattr(stats, "publisher", None),
                    "category": getattr(stats, "category", None),
                    "unique_articles": getattr(stats, "unique_articles", None),
                    "distinct_symbols": getattr(stats, "distinct_symbols", None),
                    "active_dates": getattr(stats, "active_dates", None),
                    "article_reuse_counts": getattr(stats, "article_reuse_counts", None),
                    "earliest_symbol_day_credit": getattr(stats, "earliest_symbol_day_credit", None),
                    "first_published_at": getattr(stats, "first_published_at", None),
                    "last_published_at": getattr(stats, "last_published_at", None),
                    "classifier_rule": getattr(stats, "classifier_rule", "fallback"),
                }
            )
        return _hash_mapping(
            {
                "period": snapshot.period,
                "corpus_started_at": snapshot.corpus_started_at,
                "corpus_ended_at": snapshot.corpus_ended_at,
                "files_scanned": snapshot.files_scanned,
                "rows_read": snapshot.rows_read,
                "malformed_rows": snapshot.malformed_rows,
                "publishers": publishers,
            }
        )

    @staticmethod
    def _staleness(snapshot: ArchiveCatalogSnapshot, cache_policy: Mapping[str, Any], now: datetime) -> tuple[bool, Any]:
        if snapshot.corpus_ended_at.year == 1:
            return False, None
        raw_max = cache_policy.get("max_staleness_days", 31)
        try:
            max_days = int(raw_max)
        except (TypeError, ValueError) as exc:
            raise ValueError("max_staleness_days must be an integer") from exc
        if max_days < 0:
            raise ValueError("max_staleness_days must be non-negative")
        ended = _aware(snapshot.corpus_ended_at, name="corpus_ended_at")
        age_seconds = max(0.0, (now - ended).total_seconds())
        # Keep audit metadata stable for repeated refreshes during one UTC
        # calendar day while the comparison itself retains full precision.
        age_days = int(age_seconds // 86400)
        # Failure mappings are persisted through the updater's strict JSON
        # domain; keep the audit value as a canonical decimal string there.
        return age_seconds > max_days * 86400, {"max_staleness_days": max_days, "age_days": age_days}

    def _progress(self, period: str, snapshot: ArchiveCatalogSnapshot, records: Sequence[EvidenceRecord], failures: Sequence[Mapping[str, Any]]) -> None:
        if not hasattr(self.progress, "write"):
            return
        expected = {profile.source_id for profile in snapshot.profiles}
        counts = {source_id: 0 for source_id in expected}
        for record in records:
            counts[record.source_id] = counts.get(record.source_id, 0) + 1
        if failures or set(counts) != expected or any(count != 2 for count in counts.values()):
            return
        self.progress.write(
            "evidence_built",
            period=period,
            files_scanned=snapshot.files_scanned,
            rows_read=snapshot.rows_read,
            source_count=len(snapshot.publishers),
            evidence_count=len(records),
            failures=tuple(failures),
        )

    def validate_cached_snapshot(self, period: str, *, now: datetime, cache_policy: Mapping[str, Any]) -> None:
        """Validate archive cache freshness without producing evidence."""
        snapshot = self._snapshot_or_raise()
        if str(period) != snapshot.period:
            raise ValueError("period does not match cached archive snapshot")
        now = _aware(now, name="now")
        stale, stale_details = self._staleness(snapshot, cache_policy, now)
        if stale:
            raise RuntimeError(
                "stale archive corpus: newest dated article exceeds max_staleness_days "
                f"({stale_details['max_staleness_days']})"
            )

    def refresh_public_evidence(
        self,
        period: str,
        source_profiles: Sequence[SourceProfile],
        *,
        deadline: datetime,
        timeout: float,
        rate_limit: int,
        cache_policy: Mapping[str, Any],
    ) -> EvidenceRefreshResult:
        snapshot = self._snapshot_or_raise()
        if str(period) != snapshot.period:
            raise ValueError("period does not match cached archive snapshot")
        deadline_utc = _aware(deadline, name="deadline")
        now_raw = cache_policy.get("now", cache_policy.get("as_of")) if isinstance(cache_policy, Mapping) else None
        now = _aware(now_raw, name="cache_policy.now") if now_raw is not None else datetime.now(timezone.utc)
        if now >= deadline_utc:
            raise TimeoutError("archive evidence deadline has passed")
        if isinstance(cache_policy, (str, bytes)) or not isinstance(cache_policy, Mapping):
            raise TypeError("cache_policy must be a mapping")
        if isinstance(source_profiles, (str, bytes)):
            raise TypeError("source_profiles must be a sequence")
        profiles = tuple(source_profiles)
        if any(not isinstance(profile, SourceProfile) for profile in profiles):
            raise TypeError("source_profiles must contain SourceProfile values")
        source_ids = [profile.source_id for profile in profiles]
        if len(set(source_ids)) != len(source_ids):
            raise ValueError("source_profiles contains duplicate source IDs")
        snapshot_ids = set(snapshot.publishers)
        missing = sorted(set(source_ids) - snapshot_ids)
        if missing:
            raise ValueError(f"profile source IDs are absent from cached snapshot: {missing}")
        try:
            snapshot_profile_ids = {profile.source_id for profile in snapshot.profiles}
        except (AttributeError, TypeError) as exc:
            raise ValueError("cached snapshot profiles are invalid") from exc
        missing_profiles = sorted(set(source_ids) - snapshot_profile_ids)
        if missing_profiles:
            raise ValueError(f"profile source IDs are absent from snapshot profiles: {missing_profiles}")
        stale, stale_details = self._staleness(snapshot, cache_policy, now)
        if stale:
            raise RuntimeError(
                "stale archive corpus: newest dated article exceeds max_staleness_days "
                f"({stale_details['max_staleness_days']})"
            )
        valid: dict[str, PublisherStats] = {}
        failures: list[Mapping[str, Any]] = []
        for source_id in sorted(source_ids):
            stats = snapshot.publishers.get(source_id)
            ok, reason = _stats_valid(stats, source_id)
            if not ok:
                failures.append({"source_id": source_id, "code": "invalid_publisher_stats", "message": reason})
                continue
            valid[source_id] = stats

        max_articles = max((stats.unique_articles for stats in valid.values()), default=0)
        max_symbols = max((stats.distinct_symbols for stats in valid.values()), default=0)
        max_reuse = max((mean_capped_reuse(stats.article_reuse_counts) for stats in valid.values()), default=Decimal("0"))
        max_credit = max((_nonnegative(stats.earliest_symbol_day_credit, name="earliest_symbol_day_credit") for stats in valid.values()), default=Decimal("0"))
        window_days = _corpus_window_days(snapshot)
        method_hash = self._method_hash(snapshot)
        corpus_hash = self._corpus_hash(snapshot)
        formula_metadata = dict(_FORMULAS)
        records: list[EvidenceRecord] = []
        for profile in sorted(profiles, key=lambda item: item.source_id):
            stats = valid.get(profile.source_id)
            if stats is None:
                continue
            category = profile.source_category or stats.category
            if category not in self.config.category_priors or category not in self.config.engagement_priors:
                failures.append({"source_id": profile.source_id, "code": "unknown_category", "message": f"no configured prior for {category}"})
                continue
            classifier_rule = getattr(stats, "classifier_rule", "fallback")
            prior_identity = _hash_mapping({
                "category": category,
                "classifier_rule": classifier_rule,
                "reliability_prior": self.config.category_priors[category],
                "engagement_prior": self.config.engagement_priors[category],
            })
            prior_metadata = {
                "provider": self.provider,
                "method_version": ARCHIVE_METHOD_VERSION,
                "formula": "provisional_category_prior",
                "formulas": formula_metadata,
                "category": category,
                "category_rule": classifier_rule,
                "category_prior_rule": "configured_category_prior",
                "classifier_rule": classifier_rule,
                "prior_identity": prior_identity,
                "archive_window": {"period": period, "started_at": snapshot.corpus_started_at, "ended_at": snapshot.corpus_ended_at},
                "raw_counts": {"files_scanned": snapshot.files_scanned, "rows_read": snapshot.rows_read, "malformed_rows": snapshot.malformed_rows},
                "deduplicated_counts": {"unique_articles": stats.unique_articles, "distinct_symbols": stats.distinct_symbols, "active_calendar_days": len(set(stats.active_dates)), "article_reuse_counts": tuple(stats.article_reuse_counts), "earliest_symbol_day_credit": stats.earliest_symbol_day_credit},
                "normalization_maxima": {"batch_max_articles": max_articles, "batch_max_symbols": max_symbols, "batch_max_mean_reuse": max_reuse, "batch_max_earliest_symbol_day_credit": max_credit, "corpus_window_days": window_days},
                "corpus_hash": corpus_hash,
                "staleness": stale_details or {"max_staleness_days": cache_policy.get("max_staleness_days", 31), "age_days": None},
                "archive_file_count": snapshot.files_scanned,
            }
            prior_dimensions = {dimension: value for dimension, value in zip(RELIABILITY_DIMENSIONS, self.config.category_priors[category])}
            prior_dimensions["public_engagement"] = self.config.engagement_priors[category]
            prior_id = f"archive-prior-{period}-{profile.source_id}-{prior_identity[:12]}-{method_hash[:12]}"
            records.append(EvidenceRecord(evidence_id=prior_id, source_id=profile.source_id, parent_source_id=profile.parent_source_id, period=period, observation_base="provisional_category_prior", dimensions=prior_dimensions, evidence_type="archive_category_prior", reference=f"archive://{period}/{profile.source_id}/{corpus_hash[:16]}", method_version=ARCHIVE_METHOD_VERSION, metadata=prior_metadata))
            proxy_dimensions = {
                "audience_reach": audience_reach(stats.unique_articles, max_articles),
                "distribution_breadth": distribution_breadth(stats.distinct_symbols, max_symbols),
                "citation_syndication": citation_syndication(stats.article_reuse_counts, max_reuse),
                "agenda_setting_pickup": agenda_setting_pickup(stats.earliest_symbol_day_credit, max_credit),
                "availability_continuity": availability_continuity(stats.active_dates, window_days),
            }
            proxy_metadata = dict(prior_metadata)
            proxy_metadata.update({"formula": "public_proxy", "proxy_dimensions": tuple(proxy_dimensions), "proxy_values": proxy_dimensions, "reuse_cap": REUSE_CAP})
            proxy_id = f"archive-proxy-{period}-{profile.source_id}-{corpus_hash[:12]}-{prior_identity[:12]}"
            records.append(EvidenceRecord(evidence_id=proxy_id, source_id=profile.source_id, parent_source_id=profile.parent_source_id, period=period, observation_base="public_proxy", dimensions=proxy_dimensions, evidence_type="archive_distribution_proxy", reference=f"archive://{period}/{profile.source_id}/{corpus_hash[:16]}", method_version=ARCHIVE_METHOD_VERSION, metadata=proxy_metadata))

        records = sorted(records, key=lambda item: (item.source_id, 0 if item.observation_base == "provisional_category_prior" else 1, item.evidence_id))
        failures = sorted(failures, key=lambda item: (str(item.get("source_id", "")), str(item.get("code", ""))))[:100]
        result = EvidenceRefreshResult(records=tuple(records), failures=tuple(failures), cached_count=len(records))
        if all(isinstance(record, EvidenceRecord) for record in result.records):
            self._progress(period, snapshot, result.records, result.failures)
        return result


__all__ = [
    "ARCHIVE_METHOD_VERSION",
    "ARCHIVE_PROVIDER",
    "ArchiveSourceEvidenceProvider",
    "archive_agenda_setting_pickup",
    "archive_audience_reach",
    "archive_availability_continuity",
    "archive_citation_syndication",
    "archive_distribution_breadth",
    "agenda_setting_pickup",
    "audience_reach",
    "availability_continuity",
    "citation_syndication",
    "distribution_breadth",
    "mean_capped_reuse",
]
