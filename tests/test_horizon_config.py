from __future__ import annotations

from pathlib import Path

from pulsestock.config import Settings, model_config_for_horizon


def test_model_config_applies_horizon_override():
    settings = Settings(
        root=Path("."),
        values={
            "model": {
                "horizon_days": 18,
                "artifact_path": "artifacts/h18.joblib",
                "embargo_days": 10,
                "horizons": {
                    "1": {
                        "artifact_path": "artifacts/h1.joblib",
                        "embargo_days": 1,
                    }
                },
            }
        },
    )
    one_day = model_config_for_horizon(settings, 1)
    eighteen_day = model_config_for_horizon(settings, 18)
    assert one_day["artifact_path"] == "artifacts/h1.joblib"
    assert one_day["embargo_days"] == 1
    assert eighteen_day["artifact_path"] == "artifacts/h18.joblib"
    assert eighteen_day["horizon_days"] == 18
