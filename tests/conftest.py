from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


@pytest.fixture
def synthetic_prices() -> pd.DataFrame:
    random = np.random.default_rng(7)
    dates = pd.bdate_range("2020-01-01", periods=320)
    symbols = ["AAA", "BBB", "CCC", "DDD", "EEE", "SPY"]
    frames = []
    for index, symbol in enumerate(symbols):
        returns = random.normal(0.0002 + index * 0.00003, 0.012, len(dates))
        close = 100 * np.exp(np.cumsum(returns))
        open_price = close * (1 + random.normal(0, 0.002, len(dates)))
        high = np.maximum(open_price, close) * (1 + random.uniform(0.001, 0.01, len(dates)))
        low = np.minimum(open_price, close) * (1 - random.uniform(0.001, 0.01, len(dates)))
        frames.append(
            pd.DataFrame(
                {
                    "Date": dates,
                    "Symbol": symbol,
                    "Open": open_price,
                    "High": high,
                    "Low": low,
                    "Close": close,
                    "AdjClose": close,
                    "Volume": random.integers(1_000_000, 5_000_000, len(dates)),
                }
            )
        )
    return pd.concat(frames, ignore_index=True)

