from __future__ import annotations

import hashlib
from numbers import Real
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pulsestock.execution_prices import resolve_next_session_entries


FORWARD_HORIZONS = (5, 10, 18)
TASK8_QUALIFYING_HORIZON_DAYS = 18


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def adjusted_price_column(prices: pd.DataFrame) -> str:
    if "AdjClose" in prices and prices["AdjClose"].notna().any():
        return "AdjClose"
    return "Close"


def _optional_text(value: object) -> str | None:
    """Return a normalized nonempty identity value without inventing one."""
    if value is None or pd.isna(value):
        return None
    if not isinstance(value, str):
        return None
    result = value.strip()
    return result or None


def _single_snapshot_value(snapshot: pd.DataFrame, column: str) -> str | None:
    if column not in snapshot:
        return None
    values = {
        normalized
        for value in snapshot[column].tolist()
        if (normalized := _optional_text(value)) is not None
    }
    return next(iter(values)) if len(values) == 1 else None


def _market_dates(
    prices: pd.DataFrame,
    *,
    benchmark: str | None = None,
) -> pd.DatetimeIndex:
    if "Date" not in prices:
        raise ValueError("prices missing required Date column")
    dates = pd.to_datetime(prices["Date"], errors="raise", utc=True)
    normalized = dates.dt.tz_localize(None).dt.normalize()
    if benchmark is not None and "Symbol" in prices:
        normalized_benchmark = str(benchmark).strip().upper()
        benchmark_dates = normalized.loc[
            prices["Symbol"].astype(str).str.strip().str.upper().eq(normalized_benchmark)
        ]
        if not benchmark_dates.empty:
            return pd.DatetimeIndex(benchmark_dates.unique()).sort_values()
    return pd.DatetimeIndex(normalized.unique()).sort_values()


def _due_date_for_entry(
    entry_date: object,
    market_dates: pd.DatetimeIndex,
    horizon_days: int,
) -> str | None:
    if entry_date is None or pd.isna(entry_date):
        return None
    try:
        entry = pd.Timestamp(entry_date).normalize()
    except (TypeError, ValueError):
        return None
    locations = market_dates.get_indexer([entry])
    if len(locations) != 1 or locations[0] < 0:
        return None
    due_index = int(locations[0]) + horizon_days - 1
    if due_index >= len(market_dates):
        return None
    return pd.Timestamp(market_dates[due_index]).date().isoformat()


def _strict_nonnegative_number(value: object) -> float | None:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        return None
    number = float(value)
    return number if np.isfinite(number) and number >= 0 else None


def _strict_integer(value: object) -> int | None:
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, Real):
        return None
    number = float(value)
    if not np.isfinite(number) or not number.is_integer():
        return None
    return int(number)


def _snapshot_cost_bps(snapshot: pd.DataFrame, fallback: float) -> tuple[float, bool]:
    fallback_value = _strict_nonnegative_number(fallback)
    if fallback_value is None:
        raise ValueError("transaction_cost_bps must be finite and nonnegative")
    if "transaction_cost_bps" not in snapshot:
        return fallback_value, False
    values = snapshot["transaction_cost_bps"].tolist()
    normalized = [_strict_nonnegative_number(value) for value in values]
    if not normalized or any(value is None for value in normalized):
        return fallback_value, False
    unique = {float(value) for value in normalized if value is not None}
    if len(unique) != 1:
        return fallback_value, False
    return next(iter(unique)), True


def _strict_true(value: object) -> bool:
    return bool(isinstance(value, (bool, np.bool_)) and bool(value))


def _summary_text_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series([None] * len(frame), index=frame.index, dtype=object)
    return frame[column].map(_optional_text)


def _summary_date_series(frame: pd.DataFrame, column: str) -> pd.Series:
    if column not in frame:
        return pd.Series(pd.NaT, index=frame.index)
    try:
        values = pd.to_datetime(frame[column], errors="coerce", utc=True)
        return values.dt.tz_localize(None).dt.normalize()
    except (AttributeError, TypeError, ValueError):
        return pd.Series(pd.NaT, index=frame.index)


def _task8_qualifying_mask(frame: pd.DataFrame) -> pd.Series:
    """Return only fully frozen, settled 18-session Task 8 evidence rows."""
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("summary must be a DataFrame")
    if frame.empty:
        return pd.Series([], index=frame.index, dtype=bool)
    experiment_ids = _summary_text_series(frame, "experiment_id")
    catalog_release_ids = _summary_text_series(frame, "catalog_release_id")
    cohort_ids = _summary_text_series(frame, "cohort_id")
    entry_sources = _summary_text_series(frame, "entry_price_source")
    conventions = _summary_text_series(frame, "entry_convention")
    signal_dates = _summary_date_series(frame, "signal_date")
    entry_dates = _summary_date_series(frame, "entry_date")
    due_dates = _summary_date_series(frame, "due_date")
    settled = (
        frame["settled"].map(_strict_true)
        if "settled" in frame
        else pd.Series(False, index=frame.index)
    )
    qualifying_convention = (
        frame["qualifying_entry_convention"].map(_strict_true)
        if "qualifying_entry_convention" in frame
        else pd.Series(False, index=frame.index)
    )
    horizons = (
        frame["horizon_days"].map(_strict_integer)
        if "horizon_days" in frame
        else pd.Series(None, index=frame.index)
    )
    cost_evidence = (
        frame["transaction_cost_bps"].map(_strict_nonnegative_number).notna()
        if "transaction_cost_bps" in frame
        else pd.Series(False, index=frame.index)
    )
    return (
        settled
        & qualifying_convention
        & experiment_ids.notna()
        & catalog_release_ids.notna()
        & cohort_ids.notna()
        & entry_sources.eq("next_session_open")
        & conventions.eq("next_session_open")
        & horizons.eq(TASK8_QUALIFYING_HORIZON_DAYS)
        & cost_evidence
        & signal_dates.notna()
        & entry_dates.notna()
        & due_dates.notna()
        & entry_dates.gt(signal_dates)
        & due_dates.gt(entry_dates)
    )


def qualifying_cohort_evidence(summary: pd.DataFrame) -> pd.DataFrame:
    """Return one complete Task 8 record per frozen experiment/cohort/horizon."""
    if not isinstance(summary, pd.DataFrame):
        raise ValueError("summary must be a DataFrame")
    qualified = summary.loc[_task8_qualifying_mask(summary)].copy()
    if qualified.empty:
        return qualified
    qualified["_task8_signal_date"] = _summary_date_series(qualified, "signal_date")
    qualified["_task8_entry_date"] = _summary_date_series(qualified, "entry_date")
    qualified["_task8_due_date"] = _summary_date_series(qualified, "due_date")
    keys = ["experiment_id", "cohort_id", "horizon_days"]
    stable_identity = ["_task8_signal_date", "_task8_entry_date", "_task8_due_date"]
    consistent = qualified.groupby(keys, sort=True, observed=True)[stable_identity].transform(
        lambda values: bool(values.nunique(dropna=False) == 1)
    ).all(axis=1)
    qualified = qualified.loc[consistent].sort_values(
        keys + stable_identity,
        kind="mergesort",
    )
    qualified = qualified.drop_duplicates(keys, keep="first")
    return qualified.drop(columns=stable_identity).reset_index(drop=True)


def _summary_qualifies_task8(summary: dict[str, Any]) -> bool:
    candidate = {**summary, "qualifying_entry_convention": True}
    return bool(_task8_qualifying_mask(pd.DataFrame([candidate])).iloc[0])


def prepare_snapshot(
    ranking: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    top_n: int,
    model_sha256: str,
    model_horizon_days: int,
    regression_weight: float,
    probability_weight: float,
    experiment_id: str | None = None,
    catalog_release_id: str | None = None,
    cohort_id: str | None = None,
    transaction_cost_bps: float = 20.0,
    benchmark: str = "SPY",
) -> pd.DataFrame:
    if ranking.empty:
        raise ValueError("ranking is empty")
    signal_date = pd.Timestamp(ranking["Date"].max()).normalize()
    selected = ranking.loc[
        pd.to_datetime(ranking["Date"]).dt.normalize().eq(signal_date)
    ].copy()
    selected = selected.sort_values("model_rank").head(top_n)
    if selected.empty:
        raise ValueError("ranking has no rows on its latest date")

    selected = resolve_next_session_entries(selected, prices)
    try:
        horizon_days = int(model_horizon_days)
    except (TypeError, ValueError) as exc:
        raise ValueError("model_horizon_days must be a positive integer") from exc
    if horizon_days < 1:
        raise ValueError("model_horizon_days must be a positive integer")
    cost_bps = _strict_nonnegative_number(transaction_cost_bps)
    if cost_bps is None:
        raise ValueError("transaction_cost_bps must be finite and nonnegative")
    resolved_experiment_id = _optional_text(experiment_id)
    resolved_catalog_release_id = _optional_text(catalog_release_id) or _single_snapshot_value(
        selected, "canonical_release_id"
    )
    resolved_cohort_id = _optional_text(cohort_id) or signal_date.date().isoformat()
    market_dates = _market_dates(prices, benchmark=benchmark)
    selected["experiment_id"] = resolved_experiment_id
    selected["catalog_release_id"] = resolved_catalog_release_id
    selected["cohort_id"] = resolved_cohort_id
    selected["horizon_days"] = horizon_days
    selected["due_date"] = [
        _due_date_for_entry(entry_date, market_dates, horizon_days)
        for entry_date in selected["entry_date"]
    ]
    selected["transaction_cost_bps"] = cost_bps
    # An entry intent is not prospective evidence.  Only evaluation against an
    # observed due-session exit may set an outcome row to settled.
    selected["settled"] = False
    selected["is_top5"] = selected["model_rank"].le(5)
    selected["model_sha256"] = model_sha256
    selected["model_horizon_days"] = int(model_horizon_days)
    selected["regression_weight"] = float(regression_weight)
    selected["probability_weight"] = float(probability_weight)
    columns = [
        "experiment_id",
        "catalog_release_id",
        "signal_date",
        "model_rank",
        "Symbol",
        "Name",
        "Sector",
        "model_score",
        "outperform_probability",
        "predicted_rank",
        "entry_date",
        "entry_price",
        "entry_price_source",
        "entry_convention",
        "cohort_id",
        "horizon_days",
        "due_date",
        "transaction_cost_bps",
        "rejection_reason",
        "settled",
        "is_top5",
        "model_sha256",
        "model_horizon_days",
        "regression_weight",
        "probability_weight",
    ]
    return selected[[column for column in columns if column in selected]].reset_index(
        drop=True
    )


def evaluate_snapshot(
    snapshot: pd.DataFrame,
    prices: pd.DataFrame,
    *,
    benchmark: str,
    horizons: tuple[int, ...] = FORWARD_HORIZONS,
    transaction_cost_bps: float = 20.0,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if snapshot.empty:
        raise ValueError("snapshot is empty")
    signal_dates = pd.to_datetime(snapshot["signal_date"]).dt.normalize().unique()
    if len(signal_dates) != 1:
        raise ValueError("snapshot must contain exactly one signal date")
    signal_date = pd.Timestamp(signal_dates[0])
    has_entry_date = "entry_date" in snapshot
    has_entry_convention = "entry_convention" in snapshot
    is_legacy = not has_entry_date and not has_entry_convention
    no_valid_entries = False
    if is_legacy:
        entry_date = None
        entry_convention = "legacy_same_close"
        rejection_reason = pd.Series(None, index=snapshot.index, dtype=object)
    else:
        conventions = (
            {
                normalized
                for value in snapshot["entry_convention"].tolist()
                if (normalized := _optional_text(value)) is not None
            }
            if has_entry_convention
            else set()
        )
        entry_convention = next(iter(conventions)) if len(conventions) == 1 else None
        rejection_reason = (
            snapshot["rejection_reason"].copy()
            if "rejection_reason" in snapshot
            else pd.Series(None, index=snapshot.index, dtype=object)
        )
        valid_rows = rejection_reason.isna()
        if not has_entry_date or not valid_rows.any():
            # A next-session resolver can reject every intended trade before
            # any entry exists.  This is a pending factual snapshot, not a
            # malformed legacy fallback and not settled evidence.
            entry_date = None
            no_valid_entries = True
        else:
            valid_entry_dates = pd.to_datetime(
                snapshot.loc[valid_rows, "entry_date"], errors="coerce", utc=True
            ).dt.tz_localize(None).dt.normalize()
            if valid_entry_dates.isna().any() or valid_entry_dates.nunique() != 1:
                entry_date = None
                no_valid_entries = True
            else:
                entry_date = pd.Timestamp(valid_entry_dates.iloc[0])

    experiment_id = _single_snapshot_value(snapshot, "experiment_id")
    catalog_release_id = _single_snapshot_value(snapshot, "catalog_release_id")
    cohort_id = _single_snapshot_value(snapshot, "cohort_id")
    if cohort_id is None and is_legacy:
        cohort_id = signal_date.date().isoformat()
    entry_price_source = _single_snapshot_value(snapshot, "entry_price_source")
    cost_bps, cost_evidence = _snapshot_cost_bps(snapshot, transaction_cost_bps)
    if no_valid_entries:
        summaries = [
            {
                "signal_date": signal_date.date().isoformat(),
                "experiment_id": experiment_id,
                "catalog_release_id": catalog_release_id,
                "entry_date": None,
                "cohort_id": cohort_id,
                "entry_price_source": entry_price_source,
                "entry_convention": entry_convention,
                "qualifying_entry_convention": False,
                "rejected_row_count": int(rejection_reason.notna().sum()),
                "horizon_days": int(horizon),
                "settled": False,
                "due_date": None,
                "transaction_cost_bps": cost_bps,
                "rejection_reason": "no_valid_entries",
                "coverage": 0.0,
            }
            for horizon in horizons
        ]
        return pd.DataFrame(), pd.DataFrame(summaries)

    price_column = adjusted_price_column(prices)
    required_columns = ["Date", "Symbol", price_column]
    if not is_legacy:
        if "Open" not in prices:
            raise ValueError("new snapshot evaluation requires benchmark Open prices")
        required_columns.append("Open")
    normalized = prices[required_columns].copy()
    normalized["Date"] = (
        pd.to_datetime(normalized["Date"], errors="raise", utc=True)
        .dt.tz_localize(None)
        .dt.normalize()
    )
    normalized["Symbol"] = normalized["Symbol"].astype(str).str.strip().str.upper()
    normalized = normalized.drop_duplicates(["Date", "Symbol"], keep="last")
    benchmark = benchmark.strip().upper()

    benchmark_rows = (
        normalized.loc[normalized["Symbol"].eq(benchmark), ["Date", price_column]]
        .sort_values("Date")
    )
    benchmark_prices = benchmark_rows.dropna()
    if is_legacy:
        future_dates = benchmark_prices.loc[
            benchmark_prices["Date"].gt(signal_date), "Date"
        ].tolist()
        benchmark_start_rows = benchmark_prices.loc[
            benchmark_prices["Date"].eq(signal_date), price_column
        ]
        if benchmark_start_rows.empty:
            raise ValueError(
                f"benchmark has no price on signal date {signal_date.date()}"
            )
        benchmark_start = float(benchmark_start_rows.iloc[-1])
    else:
        future_dates = benchmark_rows.loc[
            benchmark_rows["Date"].ge(entry_date), "Date"
        ].tolist()
        benchmark_start_rows = normalized.loc[
            normalized["Symbol"].eq(benchmark) & normalized["Date"].eq(entry_date),
            "Open",
        ]
        benchmark_start = pd.to_numeric(
            benchmark_start_rows.iloc[-1] if not benchmark_start_rows.empty else np.nan,
            errors="coerce",
        )
        if not np.isfinite(benchmark_start) or benchmark_start <= 0:
            raise ValueError(
                f"benchmark has no executable Open on entry date {entry_date.date()}"
            )
        benchmark_start = float(benchmark_start)
    cost = cost_bps / 10_000.0

    outcomes: list[pd.DataFrame] = []
    summaries: list[dict[str, Any]] = []
    rejected_row_count = int(rejection_reason.notna().sum())
    for horizon in horizons:
        if len(future_dates) < horizon:
            summaries.append(
                {
                    "signal_date": signal_date.date().isoformat(),
                    "experiment_id": experiment_id,
                    "catalog_release_id": catalog_release_id,
                    "entry_date": entry_date.date().isoformat() if entry_date else None,
                    "cohort_id": cohort_id,
                    "entry_price_source": entry_price_source,
                    "entry_convention": entry_convention,
                    "qualifying_entry_convention": False,
                    "rejected_row_count": rejected_row_count,
                    "horizon_days": int(horizon),
                    "settled": False,
                    "due_date": None,
                    "transaction_cost_bps": cost_bps,
                    "rejection_reason": "insufficient_future_sessions",
                    "coverage": 0.0,
                }
            )
            continue
        due_date = pd.Timestamp(future_dates[horizon - 1])
        due_prices = normalized.loc[
            normalized["Date"].eq(due_date), ["Symbol", price_column]
        ].rename(columns={price_column: "exit_price"})
        current = snapshot.merge(due_prices, on="Symbol", how="left")
        benchmark_end = pd.to_numeric(
            benchmark_rows.loc[
                benchmark_rows["Date"].eq(due_date), price_column
            ].iloc[-1]
            if benchmark_rows["Date"].eq(due_date).any()
            else np.nan,
            errors="coerce",
        )
        if not np.isfinite(benchmark_end) or benchmark_end <= 0:
            raise ValueError(f"benchmark has no valid exit price on {due_date.date()}")
        benchmark_end = float(benchmark_end)
        current["horizon_days"] = int(horizon)
        current["due_date"] = due_date.date().isoformat()
        current["entry_convention"] = entry_convention
        current["rejection_reason"] = rejection_reason.to_numpy()
        current["transaction_cost_bps"] = cost_bps
        if "entry_price" not in current:
            current["entry_price"] = np.nan
        if "model_score" not in current:
            current["model_score"] = np.nan
        if "is_top5" not in current:
            current["is_top5"] = False
        entry_prices = pd.to_numeric(current["entry_price"], errors="coerce")
        exit_prices = pd.to_numeric(current["exit_price"], errors="coerce")
        valid_entries = (
            current["rejection_reason"].isna()
            & entry_prices.notna()
            & np.isfinite(entry_prices)
            & entry_prices.gt(0)
        )
        valid_exits = (
            exit_prices.notna() & np.isfinite(exit_prices) & exit_prices.gt(0)
        )
        current["stock_return"] = (
            exit_prices / entry_prices - 1.0
        ).where(valid_entries & valid_exits)
        current["benchmark_return"] = benchmark_end / benchmark_start - 1.0
        current["gross_excess_return"] = (
            current["stock_return"] - current["benchmark_return"]
        )
        current["net_excess_return"] = current["gross_excess_return"] - cost
        current["outperformed"] = current["gross_excess_return"].gt(0)
        current["settled"] = (valid_entries & valid_exits).astype(bool)
        current["realized_transaction_cost_bps"] = cost_bps
        current["realized_transaction_cost_return"] = cost
        valid = current.loc[current["net_excess_return"].notna()].copy()
        coverage = float(len(valid) / len(current)) if len(current) else 0.0

        summary: dict[str, Any] = {
            "signal_date": signal_date.date().isoformat(),
            "experiment_id": experiment_id,
            "catalog_release_id": catalog_release_id,
            "entry_date": entry_date.date().isoformat() if entry_date else None,
            "cohort_id": cohort_id,
            "entry_price_source": entry_price_source,
            "entry_convention": entry_convention,
            "qualifying_entry_convention": False,
            "rejected_row_count": rejected_row_count,
            "horizon_days": int(horizon),
            "settled": bool(not valid.empty),
            "due_date": due_date.date().isoformat(),
            "transaction_cost_bps": cost_bps,
            "rejection_reason": None if not valid.empty else "no_valid_settled_rows",
            "coverage": coverage,
            "top50_net_excess_return": float(valid["net_excess_return"].mean()),
            "top50_outperform_rate": float(valid["outperformed"].mean()),
            "rank_ic": float(
                valid["model_score"].corr(
                    valid["gross_excess_return"], method="spearman"
                )
            ),
        }
        top5 = valid.loc[valid["is_top5"].astype(bool)]
        summary["top5_net_excess_return"] = float(
            top5["net_excess_return"].mean()
        )
        summary["top5_outperform_rate"] = float(top5["outperformed"].mean())
        summary["qualifying_entry_convention"] = bool(
            cost_evidence and _summary_qualifies_task8(summary)
        )
        summaries.append(summary)
        outcomes.append(current)

    outcomes_frame = (
        pd.concat(outcomes, ignore_index=True) if outcomes else pd.DataFrame()
    )
    return outcomes_frame, pd.DataFrame(summaries)


def aggregate_status(summary: pd.DataFrame) -> dict[str, Any]:
    """Summarize forward evidence without treating security rows as cohorts.

    Task 4 produced one summary row per snapshot/horizon.  Task 8 also accepts
    row-level evidence so that an individual failed security cannot manufacture
    additional prospective volume.  Every count is therefore collapsed by the
    frozen experiment and cohort before it is reported.
    """

    zero_counts: dict[str, int] = {
        "snapshot_count": 0,
        "total_snapshot_count": 0,
        "settled_snapshot_count": 0,
        "pending_snapshot_count": 0,
        "legacy_snapshot_count": 0,
        "qualifying_snapshot_count": 0,
        "total_cohort_count": 0,
        "settled_cohort_count": 0,
        "pending_cohort_count": 0,
        "legacy_cohort_count": 0,
        "qualifying_cohort_count": 0,
    }
    result: dict[str, Any] = {**zero_counts, "horizons": {}}
    if not isinstance(summary, pd.DataFrame):
        raise ValueError("summary must be a DataFrame")
    if summary.empty:
        return result
    required = {"signal_date", "horizon_days", "settled"}
    missing = sorted(required.difference(summary.columns))
    if missing:
        raise ValueError("summary missing required columns: " + ", ".join(missing))

    frame = summary.copy(deep=True)

    signal_dates = _summary_date_series(frame, "signal_date")
    conventions = _summary_text_series(frame, "entry_convention").fillna(
        "legacy_same_close"
    )
    settled = frame["settled"].map(_strict_true)
    experiment_ids = _summary_text_series(frame, "experiment_id")
    cohort_ids = _summary_text_series(frame, "cohort_id")
    signal_labels = signal_dates.map(
        lambda value: value.date().isoformat() if pd.notna(value) else None
    )
    cohort_keys = cohort_ids.where(cohort_ids.notna(), signal_labels)
    frame["_horizon"] = pd.to_numeric(frame["horizon_days"], errors="coerce")
    if frame["_horizon"].isna().any() or (frame["_horizon"] < 1).any():
        raise ValueError("summary horizon_days must be positive integers")
    if not np.equal(frame["_horizon"], np.floor(frame["_horizon"])).all():
        raise ValueError("summary horizon_days must be positive integers")
    frame["_horizon"] = frame["_horizon"].astype(int)
    frame["_experiment_key"] = experiment_ids.fillna("__legacy__")
    frame["_cohort_key"] = cohort_keys.fillna(
        pd.Series([f"__row_{index}" for index in frame.index], index=frame.index)
    )
    frame["_settled"] = settled
    frame["_legacy"] = conventions.eq("legacy_same_close")
    frame["_qualifying"] = _task8_qualifying_mask(frame)

    metric_columns = (
        "top50_net_excess_return",
        "top5_net_excess_return",
        "top50_outperform_rate",
        "top5_outperform_rate",
        "rank_ic",
        "coverage",
    )

    def collapsed_records(source: pd.DataFrame, *, with_horizon: bool) -> list[dict[str, Any]]:
        keys = ["_experiment_key", "_cohort_key"]
        if with_horizon:
            keys.append("_horizon")
        records: list[dict[str, Any]] = []
        for _, group in source.groupby(keys, dropna=False, sort=True, observed=True):
            record: dict[str, Any] = {
                "settled": bool(group["_settled"].any()),
                "legacy": bool(group["_legacy"].any()),
                "qualifying": bool(group["_qualifying"].any()),
            }
            for column in metric_columns:
                if column not in group:
                    continue
                values = pd.to_numeric(group.loc[group["_settled"], column], errors="coerce")
                values = values.loc[np.isfinite(values.to_numpy(dtype=float))]
                if not values.empty:
                    record[column] = float(values.mean())
            records.append(record)
        return records

    def count_payload(records: list[dict[str, Any]]) -> dict[str, int]:
        total = len(records)
        settled_count = sum(record["settled"] for record in records)
        legacy_count = sum(record["legacy"] for record in records)
        qualifying_count = sum(record["qualifying"] for record in records)
        return {
            "total": total,
            "settled": settled_count,
            "pending": total - settled_count,
            "legacy": legacy_count,
            "qualifying": qualifying_count,
        }

    overall_records = collapsed_records(frame, with_horizon=False)
    overall = count_payload(overall_records)
    result.update(
        {
            "snapshot_count": overall["total"],
            "total_snapshot_count": overall["total"],
            "settled_snapshot_count": overall["settled"],
            "pending_snapshot_count": overall["pending"],
            "legacy_snapshot_count": overall["legacy"],
            "qualifying_snapshot_count": overall["qualifying"],
            "total_cohort_count": overall["total"],
            "settled_cohort_count": overall["settled"],
            "pending_cohort_count": overall["pending"],
            "legacy_cohort_count": overall["legacy"],
            "qualifying_cohort_count": overall["qualifying"],
        }
    )

    for horizon, group in frame.groupby("_horizon", sort=True, observed=True):
        records = collapsed_records(group, with_horizon=True)
        counts = count_payload(records)
        payload: dict[str, Any] = {
            "total_snapshots": counts["total"],
            "settled_snapshots": counts["settled"],
            "pending_snapshots": counts["pending"],
            "legacy_snapshots": counts["legacy"],
            "qualifying_snapshots": counts["qualifying"],
            "total_cohorts": counts["total"],
            "settled_cohorts": counts["settled"],
            "pending_cohorts": counts["pending"],
            "legacy_cohorts": counts["legacy"],
            "qualifying_cohorts": counts["qualifying"],
        }
        settled_records = [record for record in records if record["settled"]]
        for column in metric_columns:
            values = [record[column] for record in settled_records if column in record]
            if values:
                payload[f"{column}_mean"] = float(np.mean(values))
        payload["status"] = (
            "collecting"
            if counts["settled"] < 10
            else "enough_for_initial_review"
        )
        result["horizons"][str(int(horizon))] = payload
    return result
