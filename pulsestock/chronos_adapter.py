from __future__ import annotations

import os
from pathlib import Path
from typing import Hashable

import numpy as np
import pandas as pd


def resolve_model_source(model_id: str, cache_dir: str | Path) -> tuple[str, dict[str, object]]:
    cache = Path(cache_dir)
    model_cache_name = "models--" + model_id.replace("/", "--")
    snapshots = cache / model_cache_name / "snapshots"
    if snapshots.exists():
        local_snapshots = sorted(
            (
                path
                for path in snapshots.iterdir()
                if path.is_dir() and (path / "config.json").exists()
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        if local_snapshots:
            return str(local_snapshots[0]), {"local_files_only": True}
    return model_id, {"cache_dir": str(cache)}


def _quantile_column(frame: pd.DataFrame, value: float) -> Hashable:
    candidates = [
        str(value),
        f"{value:.1f}",
        f"q{int(value * 100)}",
        f"quantile_{value}",
    ]
    for candidate in candidates:
        if candidate in frame.columns:
            return candidate
    numeric_matches = [
        column
        for column in frame.columns
        if str(column).replace(".", "", 1).isdigit()
        and abs(float(column) - value) < 1e-9
    ]
    if numeric_matches:
        return numeric_matches[0]
    raise ValueError(
        f"Chronos output does not contain quantile {value}; columns={list(frame.columns)}"
    )


def forecast_candidates(
    prices: pd.DataFrame,
    symbols: list[str],
    model_id: str,
    context_length: int,
    cache_dir: str | Path,
    prediction_length: int = 1,
) -> pd.DataFrame:
    if prediction_length < 1:
        raise ValueError("prediction_length must be at least 1")
    try:
        from chronos import Chronos2Pipeline
    except ImportError as exc:
        raise RuntimeError(
            "Chronos could not be imported from the active Python environment. "
            f"Import error: {exc}. Run '.venv\\Scripts\\python -m pip "
            "install -r requirements-chronos.txt' if the package is absent."
        ) from exc

    cache = Path(cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HOME", str(cache.resolve()))

    selected = prices.loc[prices["Symbol"].isin(symbols)].copy()
    selected = selected.sort_values(["Symbol", "Date"])
    selected = selected.groupby("Symbol", group_keys=False, observed=True).tail(
        context_length
    )
    context = selected[["Symbol", "Date", "AdjClose"]].rename(
        columns={"Symbol": "id", "Date": "timestamp", "AdjClose": "target"}
    )
    context["target"] = pd.to_numeric(context["target"], errors="coerce")
    context = context.dropna(subset=["target"])

    model_source, load_options = resolve_model_source(model_id, cache)
    pipeline = Chronos2Pipeline.from_pretrained(
        model_source,
        device_map="cpu",
        **load_options,
    )
    forecast = pipeline.predict_df(
        context,
        prediction_length=prediction_length,
        quantile_levels=[0.1, 0.5, 0.9],
        id_column="id",
        timestamp_column="timestamp",
        target="target",
        freq="B",
    )
    q10_column = _quantile_column(forecast, 0.1)
    q50_column = _quantile_column(forecast, 0.5)
    q90_column = _quantile_column(forecast, 0.9)
    last_forecast = forecast.sort_values(["id", "timestamp"]).groupby(
        "id", observed=True
    ).tail(1)
    last_close = context.groupby("id", observed=True)["target"].last()

    result = last_forecast[["id", q10_column, q50_column, q90_column]].copy()
    result["last_close"] = result["id"].map(last_close)
    result["chronos_q10_return"] = result[q10_column] / result["last_close"] - 1
    result["chronos_median_return"] = result[q50_column] / result["last_close"] - 1
    result["chronos_q90_return"] = result[q90_column] / result["last_close"] - 1
    result["chronos_uncertainty"] = (
        result["chronos_q90_return"] - result["chronos_q10_return"]
    )
    result["chronos_score"] = (
        result["chronos_median_return"].rank(pct=True) * 0.7
        + (1.0 - result["chronos_uncertainty"].rank(pct=True)) * 0.3
    )
    return result.rename(columns={"id": "Symbol"})[
        [
            "Symbol",
            "chronos_q10_return",
            "chronos_median_return",
            "chronos_q90_return",
            "chronos_uncertainty",
            "chronos_score",
        ]
    ]


def blend_chronos(
    scores: pd.DataFrame,
    chronos_scores: pd.DataFrame,
    blend_weight: float,
) -> pd.DataFrame:
    if not 0 <= blend_weight <= 1:
        raise ValueError("Chronos blend_weight must be between 0 and 1")
    result = scores.merge(chronos_scores, on="Symbol", how="left")
    result["chronos_score"] = result["chronos_score"].fillna(0.5)
    result["model_score"] = (
        (1 - blend_weight) * result["base_score"]
        + blend_weight * result["chronos_score"]
    )
    result["model_rank"] = result["model_score"].rank(
        ascending=False, method="first"
    ).astype(int)
    return result.sort_values(["model_score", "Symbol"], ascending=[False, True])
