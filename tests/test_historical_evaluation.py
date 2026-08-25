from dataclasses import FrozenInstanceError

import numpy as np
import pandas as pd
import pytest

from pulsestock.historical_evaluation import (
    HistoricalEvaluationWindow,
    resolve_historical_evaluation_window,
    slice_execution_prices,
    validate_score_coverage,
)


BENCHMARK = "SPY"
TRAIN_END = "2026-06-29"


def _calendar() -> pd.DatetimeIndex:
    return pd.bdate_range("2026-06-29", "2026-08-21")


def _prices(dates=None) -> pd.DataFrame:
    observed_dates = _calendar() if dates is None else pd.DatetimeIndex(dates)
    return pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": 100.0,
                "Close": 101.0,
            }
            for date in observed_dates
            for symbol in ("SPY", "AAA")
        ]
    )


def _resolve(
    prices=None,
    *,
    metadata=None,
    evaluation_start="2026-06-30",
    evaluation_end="2026-07-28",
    horizon_days=18,
) -> HistoricalEvaluationWindow:
    return resolve_historical_evaluation_window(
        _prices() if prices is None else prices,
        benchmark=BENCHMARK,
        artifact_metadata=(
            {"production_train_end": TRAIN_END} if metadata is None else metadata
        ),
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        horizon_days=horizon_days,
    )


def _scores(window: HistoricalEvaluationWindow, names=("AAA", "BBB")) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {"Date": date, "Symbol": symbol, "model_score": float(rank)}
            for date in window.signal_dates
            for rank, symbol in enumerate(names, start=1)
        ]
    )


def test_first_strict_post_training_session_is_accepted_and_window_is_frozen():
    prices = _prices()
    metadata = {"production_train_end": TRAIN_END}
    original_prices = prices.copy(deep=True)
    original_metadata = metadata.copy()

    window = _resolve(prices, metadata=metadata)

    assert window.evaluation_start == pd.Timestamp("2026-06-30")
    assert window.evaluation_end == pd.Timestamp("2026-07-28")
    assert window.settlement_end == pd.Timestamp("2026-08-21")
    assert window.production_train_end == pd.Timestamp("2026-06-29")
    assert window.signal_dates[0] == pd.Timestamp("2026-06-30")
    assert window.signal_dates[-1] == pd.Timestamp("2026-07-28")
    assert len(window.signal_dates) == 21
    with pytest.raises(FrozenInstanceError):
        window.evaluation_end = pd.Timestamp("2026-07-29")
    pd.testing.assert_frame_equal(prices, original_prices)
    assert metadata == original_metadata


@pytest.mark.parametrize("evaluation_start", ["2026-06-29", "2026-06-28"])
def test_evaluation_start_must_be_strictly_after_model_training(evaluation_start):
    with pytest.raises(ValueError, match="overlaps model training"):
        _resolve(evaluation_start=evaluation_start)


@pytest.mark.parametrize(
    ("evaluation_start", "evaluation_end", "message"),
    [
        ("2026-6-30", "2026-07-28", "YYYY-MM-DD"),
        ("2026-06-30T00:00:00", "2026-07-28", "YYYY-MM-DD"),
        (pd.Timestamp("2026-06-30"), "2026-07-28", "YYYY-MM-DD"),
        ("2026-06-31", "2026-07-28", "YYYY-MM-DD"),
        ("2026-07-28", "2026-06-30", "ordered"),
        ("2026-07-04", "2026-07-28", "observed benchmark session"),
        ("2026-06-30", "2026-07-04", "observed benchmark session"),
    ],
)
def test_bounds_are_strict_ordered_iso_observed_sessions(
    evaluation_start, evaluation_end, message
):
    with pytest.raises(ValueError, match=message):
        _resolve(evaluation_start=evaluation_start, evaluation_end=evaluation_end)


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {"production_train_end": None},
        {"production_train_end": ""},
        {"production_train_end": "not-a-date"},
        {"production_train_end": 0},
    ],
)
def test_missing_or_invalid_production_cutoff_is_rejected(metadata):
    with pytest.raises(ValueError, match="production_train_end"):
        _resolve(metadata=metadata)


@pytest.mark.parametrize("horizon_days", [17, 19, 18.0, True])
def test_only_integer_eighteen_session_horizon_is_accepted(horizon_days):
    with pytest.raises(ValueError, match="horizon_days"):
        _resolve(horizon_days=horizon_days)


def test_settlement_uses_calendar_index_plus_eighteen_sessions():
    window = _resolve(evaluation_start="2026-07-28", evaluation_end="2026-07-28")

    assert window.signal_dates == (pd.Timestamp("2026-07-28"),)
    assert window.settlement_end == pd.Timestamp("2026-08-21")


def test_insufficient_future_benchmark_sessions_rejects_settlement():
    prices = _prices(_calendar()[:-1])

    with pytest.raises(ValueError, match="settlement"):
        _resolve(
            prices,
            evaluation_start="2026-07-28",
            evaluation_end="2026-07-28",
        )


@pytest.mark.parametrize(
    ("mutator", "message"),
    [
        (lambda frame: frame.drop(columns="Date"), "Date"),
        (lambda frame: frame.drop(columns="Symbol"), "Symbol"),
        (lambda frame: frame.assign(Symbol=""), "symbol"),
        (
            lambda frame: frame.assign(
                Date=frame["Date"].mask(frame.index == 0, "not-a-date")
            ),
            "date",
        ),
        (
            lambda frame: pd.concat(
                [frame, frame.loc[(frame["Symbol"] == "SPY")].iloc[[0]]],
                ignore_index=True,
            ),
            "duplicate benchmark date",
        ),
        (lambda frame: frame.loc[frame["Symbol"] != "SPY"].copy(), "benchmark"),
    ],
)
def test_price_calendar_rejects_missing_columns_symbols_dates_and_duplicates(
    mutator, message
):
    with pytest.raises(ValueError, match=message):
        _resolve(mutator(_prices()))


def test_score_coverage_returns_literal_integer_diagnostics_for_every_signal_date():
    window = _resolve()
    scores = _scores(window)

    diagnostics = validate_score_coverage(scores, window, top_k=2)

    assert diagnostics == {
        "signal_date_count": 21,
        "minimum_scored_names": 2,
        "maximum_scored_names": 2,
    }
    assert all(type(value) is int for value in diagnostics.values())


def test_score_coverage_rejects_a_missing_signal_date_and_an_out_of_window_date():
    window = _resolve()
    scores = _scores(window)

    with pytest.raises(ValueError, match="every signal date"):
        validate_score_coverage(
            scores.loc[scores["Date"] != window.signal_dates[0]].copy(),
            window,
            top_k=2,
        )

    extra = pd.DataFrame(
        {
            "Date": [pd.Timestamp("2026-06-29")],
            "Symbol": ["ZZZ"],
            "model_score": [3.0],
        }
    )
    with pytest.raises(ValueError, match="out-of-window"):
        validate_score_coverage(pd.concat([scores, extra]), window, top_k=2)


@pytest.mark.parametrize("top_k", [0, -1, 2.0, True])
def test_score_coverage_requires_positive_non_boolean_integer_top_k(top_k):
    window = _resolve()

    with pytest.raises(ValueError, match="top_k"):
        validate_score_coverage(_scores(window), window, top_k=top_k)


def test_score_coverage_rejects_fewer_than_top_k_distinct_names():
    window = _resolve()

    with pytest.raises(ValueError, match="top_k"):
        validate_score_coverage(_scores(window, names=("AAA",)), window, top_k=2)


@pytest.mark.parametrize("invalid_score", [np.nan, np.inf, -np.inf, "not-numeric"])
def test_score_coverage_rejects_nonfinite_scores(invalid_score):
    window = _resolve()
    scores = _scores(window)
    scores["model_score"] = scores["model_score"].astype(object)
    scores.loc[scores.index[0], "model_score"] = invalid_score

    with pytest.raises(ValueError, match="finite"):
        validate_score_coverage(scores, window, top_k=2)


def test_score_coverage_rejects_normalized_duplicate_date_symbol_keys():
    window = _resolve()
    scores = _scores(window)
    duplicate = scores.iloc[[0]].assign(Symbol=" aaa ")

    with pytest.raises(ValueError, match="duplicate"):
        validate_score_coverage(pd.concat([scores, duplicate]), window, top_k=2)


def test_score_coverage_rejects_missing_contract_columns_and_preserves_input():
    window = _resolve()
    scores = _scores(window)
    original = scores.copy(deep=True)

    for column in ("Date", "Symbol", "model_score"):
        with pytest.raises(ValueError, match=column):
            validate_score_coverage(scores.drop(columns=column), window, top_k=2)

    validate_score_coverage(scores, window, top_k=2)
    pd.testing.assert_frame_equal(scores, original)


def test_execution_slice_has_exact_inclusive_bounds_and_preserves_input():
    window = _resolve()
    prices = _prices()
    original = prices.copy(deep=True)

    sliced = slice_execution_prices(prices, window)

    assert sliced is not prices
    assert sliced["Date"].min() == pd.Timestamp("2026-06-30")
    assert sliced["Date"].max() == pd.Timestamp("2026-08-21")
    assert set(sliced["Symbol"]) == {"AAA", "SPY"}
    pd.testing.assert_frame_equal(prices, original)


def test_execution_slice_rejects_empty_or_incomplete_boundary_data():
    window = _resolve()
    prices = _prices()

    with pytest.raises(ValueError, match="empty"):
        slice_execution_prices(prices.iloc[0:0], window)

    missing_start = prices.loc[prices["Date"] != window.evaluation_start].copy()
    with pytest.raises(ValueError, match="evaluation_start"):
        slice_execution_prices(missing_start, window)

    missing_end = prices.loc[prices["Date"] != window.settlement_end].copy()
    with pytest.raises(ValueError, match="settlement_end"):
        slice_execution_prices(missing_end, window)


def test_execution_slice_excludes_foreign_only_holiday_and_uses_benchmark_sessions():
    holiday = pd.Timestamp("2026-07-03")
    us_prices = _prices().loc[lambda frame: frame["Date"] != holiday].copy()
    foreign_only = pd.DataFrame(
        [
            {
                "Date": holiday,
                "Symbol": "^HSI",
                "Open": 20_000.0,
                "Close": 20_100.0,
            }
        ]
    )
    mixed_market_prices = pd.concat([us_prices, foreign_only], ignore_index=True)

    window = _resolve(mixed_market_prices)
    sliced = slice_execution_prices(mixed_market_prices, window)

    assert window.settlement_end == pd.Timestamp("2026-08-21")
    assert holiday not in set(sliced["Date"])
    assert hasattr(window, "benchmark_session_dates")
    assert window.benchmark_session_dates[0] == pd.Timestamp("2026-06-30")
    assert window.benchmark_session_dates[-1] == pd.Timestamp("2026-08-21")
    assert tuple(pd.DatetimeIndex(sliced["Date"].unique()).sort_values()) == (
        window.benchmark_session_dates
    )
