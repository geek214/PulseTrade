from __future__ import annotations

import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from pulsestock.features import build_feature_frame, latest_feature_rows, training_rows
from pulsestock.model import load_model, score_rows, train_model
from pulsestock.review import review_candidates


def synthetic_market() -> pd.DataFrame:
    random = np.random.default_rng(20260726)
    dates = pd.bdate_range("2021-01-01", periods=920)
    market_returns = random.normal(0.00025, 0.009, len(dates))
    frames: list[pd.DataFrame] = []
    for index in range(36):
        symbol = "SPY" if index == 35 else f"S{index:02d}"
        factor = 0.85 + index * 0.01
        alpha = ((index % 7) - 3) * 0.00004
        returns = factor * market_returns + random.normal(alpha, 0.006, len(dates))
        close = 50.0 * np.exp(np.cumsum(returns))
        opening = close * (1 + random.normal(0, 0.0015, len(dates)))
        high = np.maximum(opening, close) * (1 + random.uniform(0.001, 0.008, len(dates)))
        low = np.minimum(opening, close) * (1 - random.uniform(0.001, 0.008, len(dates)))
        frames.append(
            pd.DataFrame(
                {
                    "Date": dates,
                    "Symbol": symbol,
                    "Open": opening,
                    "High": high,
                    "Low": low,
                    "Close": close,
                    "AdjClose": close,
                    "Volume": random.integers(500_000, 8_000_000, len(dates)),
                }
            )
        )
    return pd.concat(frames, ignore_index=True)


def main() -> None:
    prices = synthetic_market()
    features = build_feature_frame(prices, benchmark="SPY", horizon_days=1)
    training = training_rows(features, benchmark="SPY")
    latest = latest_feature_rows(features, benchmark="SPY")
    with tempfile.TemporaryDirectory(prefix="pulsestock-smoke-") as directory:
        artifact_path = Path(directory) / "model.joblib"
        report = train_model(
            training,
            artifact_path=artifact_path,
            seed=42,
            minimum_train_dates=750,
        )
        artifact = load_model(artifact_path)
        ranking = score_rows(latest, artifact, 0.7, 0.3)
        selected_symbols = ranking.head(15)["Symbol"].tolist()
        risk_config = {
            "account_equity": 10000.0,
            "risk_per_trade_pct": 0.005,
            "atr_stop_multiplier": 1.8,
            "minimum_stop_pct": 0.015,
            "maximum_stop_pct": 0.08,
            "minimum_reward_risk": 2.0,
            "maximum_target_pct": 0.20,
            "quantity_step": 0.01,
            "correlation_penalty_weight": 0.12,
            "correlation_lookback_days": 60,
        }
        reviewed, plans = review_candidates(
            ranking,
            selected_symbols,
            prices,
            risk_config,
            top_n=5,
        )
        assert len(ranking) == 35
        assert len(reviewed) == 5
        assert len(plans) == 5
        assert (plans["stop_loss"] < plans["entry_reference"]).all()
        assert (plans["take_profit"] > plans["entry_reference"]).all()
        print("Smoke test passed")
        print(f"Test Rank IC: {report['test_ranking']['rank_ic_mean']:.4f}")
        print(
            plans[
                ["rank", "symbol", "entry_reference", "stop_loss", "take_profit"]
            ].to_string(index=False)
        )


if __name__ == "__main__":
    main()
