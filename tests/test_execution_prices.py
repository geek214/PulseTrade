import numpy as np
import pandas as pd
import pytest

from pulsestock.execution_prices import resolve_next_session_entries


def test_resolver_uses_next_observed_session_open_after_friday_signal():
    signals = pd.DataFrame(
        {"Symbol": ["aaa"], "signal_date": ["2026-01-02"]}
    )
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-06"],
            "Symbol": ["AAA", "AAA"],
            "Open": [99.0, 101.5],
        }
    )

    resolved = resolve_next_session_entries(signals, prices)

    row = resolved.iloc[0]
    assert row["Symbol"] == "AAA"
    assert row["signal_date"] == "2026-01-02"
    assert row["entry_date"] == "2026-01-06"
    assert row["entry_price"] == pytest.approx(101.5)
    assert row["entry_price_source"] == "next_session_open"
    assert row["entry_convention"] == "next_session_open"
    assert pd.isna(row["rejection_reason"])


def test_resolver_uses_common_session_and_rejects_missing_symbol_open_without_shifting():
    signals = pd.DataFrame(
        {"Symbol": ["AAA", "BBB"], "Date": ["2026-01-02", "2026-01-02"]}
    )
    prices = pd.DataFrame(
        {
            "Date": [
                "2026-01-05",
                "2026-01-05",
                "2026-01-06",
                "2026-01-06",
            ],
            "Symbol": ["AAA", "BBB", "AAA", "BBB"],
            "Open": [101.0, np.nan, 102.0, 103.0],
        }
    )

    resolved = resolve_next_session_entries(signals, prices)

    aaa, bbb = resolved.iloc
    assert aaa["entry_date"] == "2026-01-05"
    assert aaa["entry_price"] == pytest.approx(101.0)
    assert pd.isna(aaa["rejection_reason"])
    assert bbb["entry_date"] == "2026-01-05"
    assert pd.isna(bbb["entry_price"])
    assert bbb["rejection_reason"] == "missing_next_session_open"


def test_resolver_rejects_signal_with_no_future_market_session():
    signals = pd.DataFrame({"Symbol": ["AAA"], "signal_date": ["2026-01-05"]})
    prices = pd.DataFrame(
        {"Date": ["2026-01-05"], "Symbol": ["AAA"], "Open": [101.0]}
    )

    resolved = resolve_next_session_entries(signals, prices)

    row = resolved.iloc[0]
    assert pd.isna(row["entry_date"])
    assert pd.isna(row["entry_price"])
    assert row["rejection_reason"] == "missing_next_session"


@pytest.mark.parametrize("open_price", [0.0, -1.0, np.inf, np.nan])
def test_resolver_rejects_non_executable_next_session_open(open_price):
    signals = pd.DataFrame({"Symbol": ["AAA"], "signal_date": ["2026-01-02"]})
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-05"],
            "Symbol": ["AAA", "AAA"],
            "Open": [100.0, open_price],
        }
    )

    resolved = resolve_next_session_entries(signals, prices)

    row = resolved.iloc[0]
    assert row["entry_date"] == "2026-01-05"
    assert pd.isna(row["entry_price"])
    assert row["rejection_reason"] == "missing_next_session_open"


def test_resolver_fails_closed_for_duplicate_price_rows_and_disagreeing_signal_dates():
    signals = pd.DataFrame(
        {
            "Symbol": ["AAA"],
            "signal_date": ["2026-01-02"],
            "Date": ["2026-01-03"],
        }
    )
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-05", "2026-01-05"],
            "Symbol": ["AAA", "AAA"],
            "Open": [101.0, 102.0],
        }
    )

    with pytest.raises(ValueError, match="disagree"):
        resolve_next_session_entries(signals, prices)

    with pytest.raises(ValueError, match="duplicate"):
        resolve_next_session_entries(
            signals.drop(columns="Date"),
            prices,
        )


def test_resolver_does_not_mutate_inputs():
    signals = pd.DataFrame({"Symbol": ["aaa"], "Date": ["2026-01-02"]})
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-05"],
            "Symbol": ["AAA", "AAA"],
            "Open": [100.0, 101.0],
        }
    )
    original_signals = signals.copy(deep=True)
    original_prices = prices.copy(deep=True)

    resolve_next_session_entries(signals, prices)

    pd.testing.assert_frame_equal(signals, original_signals)
    pd.testing.assert_frame_equal(prices, original_prices)


def test_resolver_preserves_non_default_signal_index_when_assigning_open_prices():
    signals = pd.DataFrame(
        {
            "Symbol": ["AAA", "BBB"],
            "signal_date": ["2026-01-02", "2026-01-02"],
        },
        index=[101, 203],
    )
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-05", "2026-01-05"],
            "Symbol": ["AAA", "AAA", "BBB"],
            "Open": [99.0, 101.0, 202.0],
        }
    )

    resolved = resolve_next_session_entries(signals, prices)

    assert resolved.index.tolist() == [101, 203]
    assert resolved["entry_price"].tolist() == [101.0, 202.0]
    assert resolved["rejection_reason"].isna().all()
