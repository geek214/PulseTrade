from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from pulsestock.model import ModelArtifact, _date_split, score_rows_by_date


class _ColumnRegressor:
    def __init__(self, column: str = "regression_signal") -> None:
        self.column = column

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return frame[self.column].to_numpy(dtype=float)


class _ColumnClassifier:
    def __init__(self, column: str = "probability_signal") -> None:
        self.column = column

    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        probability = frame[self.column].to_numpy(dtype=float)
        return np.column_stack([1.0 - probability, probability])


class _FixedRegressor:
    def __init__(self, values: list[float]) -> None:
        self.values = values

    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return np.asarray(self.values[: len(frame)], dtype=float)


class _FixedClassifier:
    def __init__(self, values: list[float]) -> None:
        self.values = values

    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        probability = np.asarray(self.values[: len(frame)], dtype=float)
        return np.column_stack([1.0 - probability, probability])


def _artifact(
    *,
    features: list[str] | None = None,
    regressor: object | None = None,
    classifier: object | None = None,
) -> ModelArtifact:
    return ModelArtifact(
        regressor=regressor or _ColumnRegressor(),
        classifier=classifier or _ColumnClassifier(),
        feature_columns=features or ["regression_signal", "probability_signal"],
        metadata={"horizon_days": 18, "model_kind": "test-double"},
    )


def _score_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Date": pd.to_datetime(
                [
                    "2026-01-05",
                    "2026-01-05",
                    "2026-01-05",
                    "2026-01-06",
                    "2026-01-06",
                    "2026-01-06",
                ]
            ),
            "Symbol": ["AAA", "BBB", "CCC", "AAA", "BBB", "CCC"],
            "regression_signal": [0.0, 10.0, 20.0, 30.0, 20.0, 10.0],
            "probability_signal": [0.9, 0.2, 0.5, 0.1, 0.8, 0.4],
        }
    )


def test_purged_date_split_leaves_embargo_between_periods():
    dates = pd.bdate_range("2020-01-01", periods=200)
    frame = pd.DataFrame({"Date": dates, "value": range(len(dates))})
    train, validation, test = _date_split(frame, embargo_days=5)

    train_end_index = dates.get_loc(train["Date"].max())
    validation_start_index = dates.get_loc(validation["Date"].min())
    validation_end_index = dates.get_loc(validation["Date"].max())
    test_start_index = dates.get_loc(test["Date"].min())

    assert validation_start_index - train_end_index > 5
    assert test_start_index - validation_end_index > 5


def test_score_rows_by_date_derives_percentiles_and_ranks_within_each_date():
    """Fails if predictions from different dates share one percentile pool."""
    result = score_rows_by_date(_score_frame(), _artifact(), 0.5, 0.5)
    indexed = result.set_index(["Date", "Symbol"])

    assert indexed.loc[(pd.Timestamp("2026-01-05"), "AAA"), "regression_percentile"] == pytest.approx(1 / 3)
    assert indexed.loc[(pd.Timestamp("2026-01-05"), "AAA"), "probability_percentile"] == pytest.approx(1.0)
    assert indexed.loc[(pd.Timestamp("2026-01-05"), "AAA"), "model_score"] == pytest.approx(2 / 3)
    assert indexed.loc[(pd.Timestamp("2026-01-05"), "CCC"), "model_rank"] == 1
    assert indexed.loc[(pd.Timestamp("2026-01-05"), "AAA"), "model_rank"] == 2
    assert indexed.loc[(pd.Timestamp("2026-01-06"), "AAA"), "regression_percentile"] == pytest.approx(1.0)
    assert indexed.loc[(pd.Timestamp("2026-01-06"), "AAA"), "probability_percentile"] == pytest.approx(1 / 3)
    assert indexed.loc[(pd.Timestamp("2026-01-06"), "BBB"), "model_rank"] == 1
    assert result[["Date", "Symbol"]].values.tolist() == [
        [pd.Timestamp("2026-01-05"), "CCC"],
        [pd.Timestamp("2026-01-05"), "AAA"],
        [pd.Timestamp("2026-01-05"), "BBB"],
        [pd.Timestamp("2026-01-06"), "BBB"],
        [pd.Timestamp("2026-01-06"), "AAA"],
        [pd.Timestamp("2026-01-06"), "CCC"],
    ]


def test_score_rows_by_date_keeps_first_date_scores_when_later_date_is_added():
    """Fails if appending a date changes an earlier cross-section's evidence."""
    rows = _score_frame()
    first_only = score_rows_by_date(
        rows.loc[rows["Date"].eq(pd.Timestamp("2026-01-05"))],
        _artifact(),
        0.5,
        0.5,
    )
    combined = score_rows_by_date(rows, _artifact(), 0.5, 0.5)
    combined_first = combined.loc[
        combined["Date"].eq(pd.Timestamp("2026-01-05"))
    ]

    pd.testing.assert_frame_equal(
        first_only.reset_index(drop=True),
        combined_first.reset_index(drop=True),
    )


@pytest.mark.parametrize(
    "forbidden_feature",
    [
        "forward_return",
        "benchmark_forward_return",
        "target_rank",
        "target_future_label",
    ],
)
def test_score_rows_by_date_rejects_target_features(forbidden_feature):
    """Fails if future-derived label data can enter a frozen model input."""
    with pytest.raises(ValueError, match="target|label"):
        score_rows_by_date(
            _score_frame(),
            _artifact(features=[forbidden_feature]),
            0.5,
            0.5,
        )


def test_score_rows_by_date_rejects_duplicate_date_symbol_rows():
    """Fails if one security can occupy two positions in a daily ranking."""
    rows = pd.concat([_score_frame().iloc[:1], _score_frame().iloc[:1]])

    with pytest.raises(ValueError, match="unique|duplicate"):
        score_rows_by_date(rows, _artifact(), 0.5, 0.5)


@pytest.mark.parametrize(
    ("regressor", "classifier"),
    [
        (_FixedRegressor([0.1, np.inf]), _FixedClassifier([0.2, 0.8])),
        (_FixedRegressor([0.1, 0.2]), _FixedClassifier([0.2, np.nan])),
    ],
)
def test_score_rows_by_date_rejects_nonfinite_predictions(regressor, classifier):
    """Fails if invalid model output is converted into ranking evidence."""
    with pytest.raises(ValueError, match="finite"):
        score_rows_by_date(
            _score_frame().iloc[:2],
            _artifact(regressor=regressor, classifier=classifier),
            0.5,
            0.5,
        )


def test_score_rows_by_date_breaks_score_ties_by_uppercase_symbol_stably():
    """Fails if input row order, rather than symbol, decides tied model ranks."""
    rows = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-01-05"] * 3),
            "Symbol": ["bbb", "AAA", "aBc"],
            "regression_signal": [1.0, 1.0, 1.0],
            "probability_signal": [0.5, 0.5, 0.5],
        }
    )

    result = score_rows_by_date(rows, _artifact(), 0.5, 0.5)

    assert result["Symbol"].tolist() == ["AAA", "aBc", "bbb"]
    assert result["model_rank"].tolist() == [1, 2, 3]


def test_score_rows_by_date_does_not_mutate_rows_or_artifact():
    """Fails if scoring rewrites caller-owned rows or artifact metadata."""
    rows = _score_frame()
    expected_rows = rows.copy(deep=True)
    artifact = _artifact()
    expected_features = list(artifact.feature_columns)
    expected_metadata = dict(artifact.metadata)

    score_rows_by_date(rows, artifact, 0.5, 0.5)

    pd.testing.assert_frame_equal(rows, expected_rows)
    assert artifact.feature_columns == expected_features
    assert artifact.metadata == expected_metadata


@pytest.mark.parametrize(
    ("regression_weight", "probability_weight"),
    [(-0.1, 1.0), (1.0, -0.1), (0.0, 0.0)],
)
def test_score_rows_by_date_rejects_invalid_weights(
    regression_weight,
    probability_weight,
):
    """Fails if an undefined or sign-reversed blend can be ranked."""
    with pytest.raises(ValueError, match="weight"):
        score_rows_by_date(
            _score_frame(),
            _artifact(),
            regression_weight,
            probability_weight,
        )


@pytest.mark.parametrize("missing_column", ["Date", "Symbol", "regression_signal"])
def test_score_rows_by_date_requires_identity_and_model_feature_columns(missing_column):
    """Fails if scoring proceeds without a required identity or feature field."""
    rows = _score_frame().drop(columns=[missing_column])

    with pytest.raises(ValueError, match="missing"):
        score_rows_by_date(rows, _artifact(), 0.5, 0.5)


def test_score_rows_by_date_rejects_invalid_dates():
    """Fails if malformed session dates can form ranking groups."""
    rows = _score_frame().copy()
    rows["Date"] = rows["Date"].astype(object)
    rows.loc[0, "Date"] = "not-a-date"

    with pytest.raises(ValueError, match="date"):
        score_rows_by_date(rows, _artifact(), 0.5, 0.5)
