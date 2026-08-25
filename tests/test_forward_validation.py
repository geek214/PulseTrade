import numpy as np
import pandas as pd
import pytest

from pulsestock.forward_validation import (
    aggregate_status,
    evaluate_snapshot,
    prepare_snapshot,
    qualifying_cohort_evidence,
)


def test_evaluate_snapshot_uses_trading_days_and_deducts_cost():
    dates = pd.bdate_range("2026-01-02", periods=20)
    rows = []
    for index, date in enumerate(dates):
        rows.extend(
            [
                {"Date": date, "Symbol": "SPY", "AdjClose": 100 + index},
                {"Date": date, "Symbol": "AAA", "AdjClose": 100 + index * 2},
                {"Date": date, "Symbol": "BBB", "AdjClose": 100},
            ]
        )
    prices = pd.DataFrame(rows)
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()] * 2,
            "model_rank": [1, 2],
            "Symbol": ["AAA", "BBB"],
            "model_score": [0.9, 0.1],
            "entry_price": [100.0, 100.0],
            "is_top5": [True, True],
        }
    )

    outcomes, summary = evaluate_snapshot(
        snapshot,
        prices,
        benchmark="SPY",
        horizons=(5, 10, 18),
        transaction_cost_bps=20,
    )

    five_day = summary.loc[summary["horizon_days"].eq(5)].iloc[0]
    assert bool(five_day["settled"])
    assert five_day["due_date"] == dates[5].date().isoformat()
    assert five_day["entry_convention"] == "legacy_same_close"
    assert not bool(five_day["qualifying_entry_convention"])
    aaa = outcomes.loc[
        outcomes["horizon_days"].eq(5) & outcomes["Symbol"].eq("AAA")
    ].iloc[0]
    expected = (110 / 100 - 1) - (105 / 100 - 1) - 0.002
    assert aaa["net_excess_return"] == pytest.approx(expected)
    assert aaa["entry_convention"] == "legacy_same_close"


def test_prepare_snapshot_resolves_top_rankings_at_next_session_open():
    ranking = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-02"],
            "model_rank": [1, 2],
            "Symbol": ["AAA", "BBB"],
            "Name": ["A", "B"],
            "Sector": ["Tech", "Tech"],
            "model_score": [0.9, 0.8],
            "outperform_probability": [0.7, 0.6],
            "predicted_rank": [1, 2],
        }
    )
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02", "2026-01-05", "2026-01-05"],
            "Symbol": ["AAA", "AAA", "BBB"],
            "Open": [90.0, 101.0, 202.0],
            "AdjClose": [99.0, 105.0, 205.0],
        }
    )

    snapshot = prepare_snapshot(
        ranking,
        prices,
        top_n=2,
        model_sha256="abc",
        model_horizon_days=18,
        regression_weight=0.6,
        probability_weight=0.4,
    )

    assert snapshot["entry_date"].tolist() == ["2026-01-05", "2026-01-05"]
    assert snapshot["entry_price"].tolist() == [101.0, 202.0]
    assert snapshot["entry_price_source"].tolist() == ["next_session_open"] * 2
    assert snapshot["entry_convention"].tolist() == ["next_session_open"] * 2
    assert snapshot["rejection_reason"].isna().all()


def test_new_snapshot_uses_spy_open_at_entry_and_fifth_holding_session():
    dates = pd.bdate_range("2026-01-02", periods=6)
    rows = []
    for index, date in enumerate(dates):
        rows.extend(
            [
                {
                    "Date": date,
                    "Symbol": "SPY",
                    "Open": 100.0 + index,
                    "AdjClose": 110.0 + index * 2,
                },
                {
                    "Date": date,
                    "Symbol": "AAA",
                    "Open": 50.0 + index,
                    "AdjClose": 50.0 + index * 2,
                },
            ]
        )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [50.0],
            "entry_price_source": ["next_session_open"],
            "entry_convention": ["next_session_open"],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    outcomes, summary = evaluate_snapshot(
        snapshot,
        pd.DataFrame(rows),
        benchmark="SPY",
        horizons=(5,),
        transaction_cost_bps=20,
    )

    result = summary.iloc[0]
    assert result["entry_date"] == dates[1].date().isoformat()
    assert result["due_date"] == dates[5].date().isoformat()
    # It remains readable and settled, but Task 8 cannot qualify a record
    # without its frozen experiment/catalog/cohort/cost evidence.
    assert not bool(result["qualifying_entry_convention"])
    assert outcomes.iloc[0]["net_excess_return"] == pytest.approx(0.0098811881)


def test_rejected_new_rows_reduce_coverage_and_never_contribute_return():
    dates = pd.bdate_range("2026-01-02", periods=3)
    prices = pd.DataFrame(
        [
            {"Date": date, "Symbol": symbol, "Open": 100.0, "AdjClose": value}
            for date, value in zip(dates, [100.0, 110.0, 120.0])
            for symbol in ("SPY", "AAA", "BBB")
        ]
    )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()] * 2,
            "entry_date": [dates[1].date().isoformat()] * 2,
            "entry_price": [100.0, None],
            "entry_price_source": ["next_session_open"] * 2,
            "entry_convention": ["next_session_open"] * 2,
            "rejection_reason": [None, "missing_next_session_open"],
            "model_rank": [1, 2],
            "Symbol": ["AAA", "BBB"],
            "model_score": [0.9, 0.1],
            "is_top5": [True, True],
        }
    )

    outcomes, summary = evaluate_snapshot(
        snapshot,
        prices,
        benchmark="SPY",
        horizons=(2,),
    )

    assert summary.iloc[0]["coverage"] == pytest.approx(0.5)
    assert summary.iloc[0]["rejected_row_count"] == 1
    rejected = outcomes.loc[outcomes["Symbol"].eq("BBB")].iloc[0]
    assert pd.isna(rejected["stock_return"])
    assert pd.isna(rejected["net_excess_return"])


@pytest.mark.parametrize("benchmark_open", [0.0, -1.0, np.inf, np.nan])
def test_new_snapshot_rejects_non_executable_benchmark_entry_open(benchmark_open):
    dates = pd.bdate_range("2026-01-02", periods=2)
    prices = pd.DataFrame(
        [
            {"Date": dates[0], "Symbol": "SPY", "Open": 99.0, "AdjClose": 99.0},
            {
                "Date": dates[1],
                "Symbol": "SPY",
                "Open": benchmark_open,
                "AdjClose": 100.0,
            },
            {"Date": dates[0], "Symbol": "AAA", "Open": 99.0, "AdjClose": 99.0},
            {"Date": dates[1], "Symbol": "AAA", "Open": 100.0, "AdjClose": 100.0},
        ]
    )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [100.0],
            "entry_convention": ["next_session_open"],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    with pytest.raises(ValueError, match="executable Open"):
        evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(1,))


@pytest.mark.parametrize("exit_price", [0.0, -1.0, np.inf, np.nan])
def test_non_executable_stock_exits_are_excluded_from_coverage_and_returns(exit_price):
    dates = pd.bdate_range("2026-01-02", periods=3)
    prices = pd.DataFrame(
        [
            {"Date": dates[0], "Symbol": "SPY", "Open": 99.0, "AdjClose": 99.0},
            {"Date": dates[1], "Symbol": "SPY", "Open": 100.0, "AdjClose": 100.0},
            {"Date": dates[2], "Symbol": "SPY", "Open": 101.0, "AdjClose": 101.0},
            {"Date": dates[0], "Symbol": "AAA", "Open": 99.0, "AdjClose": 99.0},
            {"Date": dates[1], "Symbol": "AAA", "Open": 100.0, "AdjClose": 100.0},
            {"Date": dates[2], "Symbol": "AAA", "Open": 101.0, "AdjClose": exit_price},
        ]
    )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [100.0],
            "entry_convention": ["next_session_open"],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    outcomes, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))

    assert summary.iloc[0]["coverage"] == 0.0
    assert pd.isna(outcomes.iloc[0]["stock_return"])
    assert pd.isna(outcomes.iloc[0]["net_excess_return"])


def test_null_benchmark_exit_on_due_session_fails_instead_of_shifting_due_date():
    dates = pd.bdate_range("2026-01-02", periods=4)
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": "SPY",
                "Open": 100.0 + index,
                "AdjClose": np.nan if index == 2 else 100.0 + index,
            }
            for index, date in enumerate(dates)
        ]
        + [
            {
                "Date": date,
                "Symbol": "AAA",
                "Open": 50.0 + index,
                "AdjClose": 50.0 + index,
            }
            for index, date in enumerate(dates)
        ]
    )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [51.0],
            "entry_convention": ["next_session_open"],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    with pytest.raises(ValueError, match="valid exit price"):
        evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))


def test_missing_benchmark_session_is_not_counted_as_a_holding_session():
    dates = pd.bdate_range("2026-01-02", periods=4)
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": "SPY",
                "Open": 100.0 + index,
                "AdjClose": 100.0 + index,
            }
            for index, date in enumerate(dates)
            if index != 2
        ]
        + [
            {
                "Date": date,
                "Symbol": "AAA",
                "Open": 50.0 + index,
                "AdjClose": 50.0 + index,
            }
            for index, date in enumerate(dates)
        ]
    )
    snapshot = pd.DataFrame(
        {
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [51.0],
            "entry_convention": ["next_session_open"],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    _, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))

    assert summary.iloc[0]["due_date"] == dates[3].date().isoformat()


def test_aggregate_status_requires_ten_settled_snapshots():
    summary = pd.DataFrame(
        {
            "signal_date": [f"2026-01-{day:02d}" for day in range(1, 11)],
            "horizon_days": [18] * 10,
            "settled": [True] * 10,
            "coverage": [1.0] * 10,
            "top50_net_excess_return": [0.01] * 10,
            "top5_net_excess_return": [0.02] * 10,
            "top50_outperform_rate": [0.55] * 10,
            "top5_outperform_rate": [0.60] * 10,
            "rank_ic": [0.05] * 10,
        }
    )

    status = aggregate_status(summary)

    assert status["horizons"]["18"]["status"] == "enough_for_initial_review"
    assert status["horizons"]["18"]["settled_snapshots"] == 10


def test_prepare_snapshot_carries_frozen_identity_cohort_cost_and_pending_fields():
    dates = pd.bdate_range("2026-01-02", periods=3)
    ranking = pd.DataFrame(
        {
            "Date": [dates[0], dates[0]],
            "model_rank": [1, 2],
            "Symbol": ["AAA", "BBB"],
            "Name": ["A", "B"],
            "Sector": ["Tech", "Health"],
            "model_score": [0.9, 0.8],
            "outperform_probability": [0.7, 0.6],
            "predicted_rank": [1, 2],
        }
    )
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": 100.0 + index,
                "AdjClose": 100.0 + index,
            }
            for index, date in enumerate(dates)
            for symbol in ("AAA", "BBB")
        ]
    )

    snapshot = prepare_snapshot(
        ranking,
        prices,
        top_n=2,
        model_sha256="model-hash",
        model_horizon_days=2,
        regression_weight=0.6,
        probability_weight=0.4,
        experiment_id="frozen-experiment",
        catalog_release_id="catalog-2026-01",
        cohort_id="cohort-2026-01-02",
        transaction_cost_bps=40.0,
    )

    required = {
        "experiment_id",
        "catalog_release_id",
        "signal_date",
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
    }
    assert required.issubset(snapshot.columns)
    assert snapshot["experiment_id"].tolist() == ["frozen-experiment"] * 2
    assert snapshot["catalog_release_id"].tolist() == ["catalog-2026-01"] * 2
    assert snapshot["cohort_id"].tolist() == ["cohort-2026-01-02"] * 2
    assert snapshot["horizon_days"].tolist() == [2, 2]
    assert snapshot["due_date"].tolist() == [dates[2].date().isoformat()] * 2
    assert snapshot["transaction_cost_bps"].tolist() == [40.0, 40.0]
    assert snapshot["settled"].tolist() == [False, False]


def test_aggregate_status_excludes_legacy_and_deduplicates_qualifying_cohorts():
    summary = pd.DataFrame(
        [
            {
                "experiment_id": "frozen-experiment",
                "catalog_release_id": "catalog-2026-01",
                "signal_date": "2026-01-02",
                "entry_date": "2026-01-05",
                "due_date": "2026-01-28",
                "cohort_id": "cohort-a",
                "horizon_days": 18,
                "entry_price_source": "next_session_open",
                "entry_convention": "next_session_open",
                "qualifying_entry_convention": True,
                "transaction_cost_bps": 40.0,
                "settled": True,
            },
            {
                # A second security in the same cohort is not independent
                # paper-evidence volume.
                "experiment_id": "frozen-experiment",
                "catalog_release_id": "catalog-2026-01",
                "signal_date": "2026-01-02",
                "entry_date": "2026-01-05",
                "due_date": "2026-01-28",
                "cohort_id": "cohort-a",
                "horizon_days": 18,
                "entry_price_source": "next_session_open",
                "entry_convention": "next_session_open",
                "qualifying_entry_convention": True,
                "transaction_cost_bps": 40.0,
                "settled": True,
            },
            {
                "signal_date": "2026-01-03",
                "horizon_days": 18,
                "entry_convention": "legacy_same_close",
                "settled": True,
            },
            {
                "experiment_id": "frozen-experiment",
                "catalog_release_id": "catalog-2026-01",
                "signal_date": "2026-01-04",
                "entry_date": "2026-01-05",
                "cohort_id": "cohort-pending",
                "horizon_days": 18,
                "entry_price_source": "next_session_open",
                "entry_convention": "next_session_open",
                "qualifying_entry_convention": True,
                "transaction_cost_bps": 40.0,
                "settled": False,
            },
        ]
    )

    status = aggregate_status(summary)

    assert status["total_snapshot_count"] == 3
    assert status["settled_snapshot_count"] == 2
    assert status["pending_snapshot_count"] == 1
    assert status["legacy_snapshot_count"] == 1
    assert status["qualifying_snapshot_count"] == 1
    assert status["qualifying_cohort_count"] == 1
    assert status["horizons"]["18"]["qualifying_snapshots"] == 1


def test_evaluate_snapshot_marks_only_rows_with_a_due_price_as_settled():
    dates = pd.bdate_range("2026-01-02", periods=3)
    prices = pd.DataFrame(
        [
            {"Date": dates[0], "Symbol": "SPY", "Open": 99.0, "AdjClose": 99.0},
            {"Date": dates[1], "Symbol": "SPY", "Open": 100.0, "AdjClose": 100.0},
            {"Date": dates[2], "Symbol": "SPY", "Open": 101.0, "AdjClose": 101.0},
            {"Date": dates[0], "Symbol": "AAA", "Open": 49.0, "AdjClose": 49.0},
            {"Date": dates[1], "Symbol": "AAA", "Open": 50.0, "AdjClose": 50.0},
            {"Date": dates[2], "Symbol": "AAA", "Open": 51.0, "AdjClose": 51.0},
            {"Date": dates[0], "Symbol": "BBB", "Open": 49.0, "AdjClose": 49.0},
            {"Date": dates[1], "Symbol": "BBB", "Open": 50.0, "AdjClose": 50.0},
            {"Date": dates[2], "Symbol": "BBB", "Open": 51.0, "AdjClose": np.nan},
        ]
    )
    snapshot = pd.DataFrame(
        {
            "experiment_id": ["frozen-experiment"] * 2,
            "catalog_release_id": ["catalog-2026-01"] * 2,
            "signal_date": [dates[0].date().isoformat()] * 2,
            "entry_date": [dates[1].date().isoformat()] * 2,
            "entry_price": [50.0, 50.0],
            "entry_price_source": ["next_session_open"] * 2,
            "entry_convention": ["next_session_open"] * 2,
            "cohort_id": ["cohort-a"] * 2,
            "horizon_days": [2, 2],
            "transaction_cost_bps": [40.0, 40.0],
            "rejection_reason": [None, None],
            "model_rank": [1, 2],
            "Symbol": ["AAA", "BBB"],
            "model_score": [0.9, 0.1],
            "is_top5": [True, True],
        }
    )

    outcomes, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))

    assert outcomes.loc[outcomes["Symbol"].eq("AAA"), "settled"].tolist() == [True]
    assert outcomes.loc[outcomes["Symbol"].eq("BBB"), "settled"].tolist() == [False]
    assert bool(summary.iloc[0]["settled"])


def test_all_rejected_new_snapshot_is_pending_evidence_not_an_evaluation_error():
    snapshot = pd.DataFrame(
        {
            "experiment_id": ["frozen-experiment"],
            "catalog_release_id": ["catalog-2026-01"],
            "signal_date": ["2026-01-02"],
            "entry_date": [None],
            "entry_price": [None],
            "entry_price_source": [None],
            "entry_convention": ["next_session_open"],
            "cohort_id": ["cohort-a"],
            "horizon_days": [18],
            "transaction_cost_bps": [40.0],
            "rejection_reason": ["missing_next_session"],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )
    prices = pd.DataFrame(
        {
            "Date": ["2026-01-02"],
            "Symbol": ["AAA"],
            "Open": [100.0],
            "AdjClose": [100.0],
        }
    )

    outcomes, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(18,))

    assert outcomes.empty
    assert not bool(summary.iloc[0]["settled"])
    assert summary.iloc[0]["rejection_reason"] == "no_valid_entries"


def test_aggregate_status_requires_explicit_cost_evidence_for_qualifying_cohorts():
    summary = pd.DataFrame(
        {
            "experiment_id": ["frozen-experiment"],
            "signal_date": ["2026-01-02"],
            "entry_date": ["2026-01-05"],
            "due_date": ["2026-01-28"],
            "cohort_id": ["cohort-without-cost"],
            "horizon_days": [18],
            "entry_convention": ["next_session_open"],
            "qualifying_entry_convention": [True],
            "settled": [True],
        }
    )

    status = aggregate_status(summary)

    assert status["settled_snapshot_count"] == 1
    assert status["qualifying_snapshot_count"] == 0


def test_aggregate_status_requires_next_session_open_source_for_qualifying_cohorts():
    summary = pd.DataFrame(
        {
            "experiment_id": ["frozen-experiment"],
            "signal_date": ["2026-01-02"],
            "entry_date": ["2026-01-05"],
            "due_date": ["2026-01-28"],
            "cohort_id": ["cohort-without-source"],
            "horizon_days": [18],
            "entry_convention": ["next_session_open"],
            "qualifying_entry_convention": [True],
            "transaction_cost_bps": [40.0],
            "settled": [True],
        }
    )

    status = aggregate_status(summary)

    assert status["settled_snapshot_count"] == 1
    assert status["qualifying_snapshot_count"] == 0


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("catalog_release_id", None),
        ("horizon_days", 5),
        ("transaction_cost_bps", True),
    ],
)
def test_task8_qualification_rejects_missing_catalog_wrong_horizon_and_boolean_cost(
    field, value
):
    record = {
        "experiment_id": "frozen-experiment",
        "catalog_release_id": "catalog-2026-01",
        "signal_date": "2026-01-02",
        "entry_date": "2026-01-05",
        "due_date": "2026-01-28",
        "cohort_id": "cohort-a",
        "horizon_days": 18,
        "entry_price_source": "next_session_open",
        "entry_convention": "next_session_open",
        "qualifying_entry_convention": True,
        "transaction_cost_bps": 40.0,
        "settled": True,
    }
    record[field] = value

    status = aggregate_status(pd.DataFrame([record]))

    assert status["settled_snapshot_count"] == 1
    assert status["qualifying_snapshot_count"] == 0
    assert status["qualifying_cohort_count"] == 0


def test_qualifying_cohort_evidence_keeps_a_complete_task8_record():
    record = {
        "experiment_id": "frozen-experiment",
        "catalog_release_id": "catalog-2026-01",
        "cohort_id": "cohort-a",
        "signal_date": "2026-01-02",
        "entry_date": "2026-01-05",
        "due_date": "2026-01-28",
        "horizon_days": 18,
        "entry_price_source": "next_session_open",
        "entry_convention": "next_session_open",
        "qualifying_entry_convention": True,
        "transaction_cost_bps": 40.0,
        "settled": True,
        "Symbol": "AAA",
    }

    evidence = qualifying_cohort_evidence(pd.DataFrame([record]))

    assert evidence.to_dict("records") == [record]


def test_qualifying_cohort_evidence_deduplicates_multiple_securities_with_one_identity():
    evidence = qualifying_cohort_evidence(
        pd.DataFrame(
            [
                {
                    "experiment_id": "frozen-experiment",
                    "catalog_release_id": "catalog-2026-01",
                    "cohort_id": "cohort-a",
                    "signal_date": "2026-01-02",
                    "entry_date": "2026-01-05",
                    "due_date": "2026-01-28",
                    "horizon_days": 18,
                    "entry_price_source": "next_session_open",
                    "entry_convention": "next_session_open",
                    "qualifying_entry_convention": True,
                    "transaction_cost_bps": 40.0,
                    "settled": True,
                    "Symbol": "AAA",
                },
                {
                    "experiment_id": "frozen-experiment",
                    "catalog_release_id": "catalog-2026-01",
                    "cohort_id": "cohort-a",
                    "signal_date": "2026-01-02",
                    "entry_date": "2026-01-05",
                    "due_date": "2026-01-28",
                    "horizon_days": 18,
                    "entry_price_source": "next_session_open",
                    "entry_convention": "next_session_open",
                    "qualifying_entry_convention": True,
                    "transaction_cost_bps": 40.0,
                    "settled": True,
                    "Symbol": "BBB",
                },
            ]
        )
    )

    assert len(evidence) == 1
    assert evidence.iloc[0]["cohort_id"] == "cohort-a"
    assert evidence.iloc[0]["signal_date"] == "2026-01-02"
    assert evidence.iloc[0]["entry_date"] == "2026-01-05"
    assert evidence.iloc[0]["due_date"] == "2026-01-28"


def test_qualifying_cohort_evidence_rejects_a_cohort_with_conflicting_identity_dates():
    evidence = qualifying_cohort_evidence(
        pd.DataFrame(
            [
                {
                    "experiment_id": "frozen-experiment",
                    "catalog_release_id": "catalog-2026-01",
                    "cohort_id": "cohort-a",
                    "signal_date": "2026-01-02",
                    "entry_date": "2026-01-05",
                    "due_date": "2026-01-28",
                    "horizon_days": 18,
                    "entry_price_source": "next_session_open",
                    "entry_convention": "next_session_open",
                    "qualifying_entry_convention": True,
                    "transaction_cost_bps": 40.0,
                    "settled": True,
                },
                {
                    "experiment_id": "frozen-experiment",
                    "catalog_release_id": "catalog-2026-01",
                    "cohort_id": "cohort-a",
                    "signal_date": "2026-01-02",
                    "entry_date": "2026-01-05",
                    "due_date": "2026-01-29",
                    "horizon_days": 18,
                    "entry_price_source": "next_session_open",
                    "entry_convention": "next_session_open",
                    "qualifying_entry_convention": True,
                    "transaction_cost_bps": 40.0,
                    "settled": True,
                },
            ]
        )
    )

    assert evidence.empty


def test_evaluate_snapshot_keeps_wrong_source_factual_but_nonqualifying():
    dates = pd.bdate_range("2026-01-02", periods=3)
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": 100.0 + index,
                "AdjClose": 100.0 + index,
            }
            for index, date in enumerate(dates)
            for symbol in ("SPY", "AAA")
        ]
    )
    snapshot = pd.DataFrame(
        {
            "experiment_id": ["frozen-experiment"],
            "catalog_release_id": ["catalog-2026-01"],
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [101.0],
            "entry_price_source": ["same_close"],
            "entry_convention": ["next_session_open"],
            "cohort_id": ["cohort-a"],
            "horizon_days": [18],
            "transaction_cost_bps": [40.0],
            "rejection_reason": [None],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )

    _, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))

    assert bool(summary.iloc[0]["settled"])
    assert not bool(summary.iloc[0]["qualifying_entry_convention"])
    assert aggregate_status(summary)["qualifying_snapshot_count"] == 0


def test_prepare_snapshot_uses_the_benchmark_calendar_for_pending_due_date():
    dates = pd.bdate_range("2026-01-02", periods=4)
    ranking = pd.DataFrame(
        {
            "Date": [dates[0]],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "Name": ["A"],
            "Sector": ["Tech"],
            "model_score": [0.9],
            "outperform_probability": [0.7],
            "predicted_rank": [1],
        }
    )
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": "SPY",
                "Open": 100.0 + index,
                "AdjClose": 100.0 + index,
            }
            for index, date in enumerate(dates)
            if index != 2
        ]
        + [
            {
                "Date": date,
                "Symbol": "AAA",
                "Open": 50.0 + index,
                "AdjClose": 50.0 + index,
            }
            for index, date in enumerate(dates)
        ]
    )

    snapshot = prepare_snapshot(
        ranking,
        prices,
        top_n=1,
        model_sha256="model-hash",
        model_horizon_days=2,
        regression_weight=0.6,
        probability_weight=0.4,
        experiment_id="frozen-experiment",
        catalog_release_id="catalog-2026-01",
        cohort_id="cohort-a",
        transaction_cost_bps=40.0,
        benchmark="SPY",
    )
    _, summary = evaluate_snapshot(snapshot, prices, benchmark="SPY", horizons=(2,))

    assert snapshot["due_date"].tolist() == [dates[3].date().isoformat()]
    assert summary.iloc[0]["due_date"] == dates[3].date().isoformat()
