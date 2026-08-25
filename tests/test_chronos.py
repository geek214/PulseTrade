from __future__ import annotations

import pandas as pd
import pytest

from pulsestock.chronos_adapter import (
    _quantile_column,
    forecast_candidates,
    resolve_model_source,
)


def test_quantile_column_accepts_float_columns():
    frame = pd.DataFrame({"id": ["A"], 0.1: [1.0], 0.5: [2.0], 0.9: [3.0]})
    assert _quantile_column(frame, 0.1) == 0.1
    assert _quantile_column(frame, 0.5) == 0.5
    assert _quantile_column(frame, 0.9) == 0.9


def test_resolve_model_source_falls_back_to_remote(tmp_path):
    source, options = resolve_model_source("amazon/chronos-2", tmp_path)
    assert source == "amazon/chronos-2"
    assert options["cache_dir"] == str(tmp_path)


def test_forecast_rejects_invalid_prediction_length(tmp_path):
    with pytest.raises(ValueError, match="prediction_length"):
        forecast_candidates(
            pd.DataFrame(),
            [],
            "amazon/chronos-2",
            32,
            tmp_path,
            prediction_length=0,
        )
