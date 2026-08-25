from __future__ import annotations

import pandas as pd

from pulsestock.data import import_price_file, load_prices


def test_import_csv_accepts_common_column_names(tmp_path):
    source = tmp_path / "prices.csv"
    destination = tmp_path / "prices.parquet"
    pd.DataFrame(
        {
            "date": ["2026-01-02", "2026-01-05"],
            "ticker": ["aapl", "aapl"],
            "open": [100, 101],
            "high": [102, 103],
            "low": [99, 100],
            "close": [101, 102],
            "volume": [1000, 1200],
        }
    ).to_csv(source, index=False)
    imported = import_price_file(source, destination)
    loaded = load_prices(destination)
    assert len(imported) == 2
    assert list(loaded["Symbol"].unique()) == ["AAPL"]
    assert list(loaded["AdjClose"]) == [101, 102]
