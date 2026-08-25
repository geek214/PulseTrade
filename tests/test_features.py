from __future__ import annotations

from pulsestock.features import FEATURE_COLUMNS, build_feature_frame, latest_feature_rows


def test_feature_frame_and_labels(synthetic_prices):
    frame = build_feature_frame(
        synthetic_prices,
        benchmark="SPY",
        horizon_days=1,
        include_labels=True,
    )
    assert set(FEATURE_COLUMNS).issubset(frame.columns)
    assert "target_excess_return" in frame.columns
    assert "target_rank" in frame.columns
    latest = latest_feature_rows(frame, benchmark="SPY")
    assert len(latest) == 5
    assert "SPY" not in set(latest["Symbol"])


def test_forward_label_uses_next_day(synthetic_prices):
    frame = build_feature_frame(
        synthetic_prices,
        benchmark="SPY",
        horizon_days=1,
        include_labels=True,
    )
    aaa = frame[frame["Symbol"] == "AAA"].sort_values("Date").reset_index(drop=True)
    expected = aaa.loc[101, "feature_close"] / aaa.loc[100, "feature_close"] - 1
    assert abs(aaa.loc[100, "forward_return"] - expected) < 1e-12


def test_target_is_future_benchmark_excess_rank(synthetic_prices):
    frame = build_feature_frame(
        synthetic_prices,
        benchmark="SPY",
        horizon_days=5,
        include_labels=True,
        target_top_quantile=0.80,
    )
    complete = frame.dropna(subset=["forward_return", "benchmark_forward_return"])
    assert (
        complete["target_excess_return"]
        - (complete["forward_return"] - complete["benchmark_forward_return"])
    ).abs().max() < 1e-12
    assert complete["target_rank"].between(0, 1).all()
    labels_per_date = complete.groupby("Date")["target_outperform"].sum()
    assert (labels_per_date >= 1).all()


def test_cross_sectional_features_vary_within_date(synthetic_prices):
    frame = build_feature_frame(
        synthetic_prices,
        benchmark="SPY",
        horizon_days=5,
        include_labels=False,
    ).dropna(subset=FEATURE_COLUMNS)
    latest = frame.loc[frame["Date"] == frame["Date"].max()]
    assert latest["cs_rank_ret_20"].nunique() > 1
    assert latest["cs_rank_beta_60"].between(0, 1).all()
