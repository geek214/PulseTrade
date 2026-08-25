from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import brier_score_loss, mean_absolute_error, roc_auc_score

from pulsestock.features import FEATURE_COLUMNS
from pulsestock.metrics import ranking_report


@dataclass(frozen=True)
class ModelArtifact:
    regressor: Any
    classifier: Any
    feature_columns: list[str]
    metadata: dict[str, Any]


def _date_split(
    frame: pd.DataFrame,
    embargo_days: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    if len(dates) < 120:
        raise ValueError("at least 120 distinct trading dates are required")
    if embargo_days < 0:
        raise ValueError("embargo_days cannot be negative")

    train_boundary = max(1, int(len(dates) * 0.70))
    validation_boundary = max(train_boundary + 1, int(len(dates) * 0.85))
    train_stop = max(1, train_boundary - embargo_days)
    validation_stop = max(train_boundary + 1, validation_boundary - embargo_days)

    train_dates = set(dates[:train_stop])
    validation_dates = set(dates[train_boundary:validation_stop])
    test_dates = set(dates[validation_boundary:])
    splits = (
        frame[frame["Date"].isin(train_dates)].copy(),
        frame[frame["Date"].isin(validation_dates)].copy(),
        frame[frame["Date"].isin(test_dates)].copy(),
    )
    if any(split.empty for split in splits):
        raise ValueError("purged time split produced an empty dataset")
    return splits


def _walk_forward_splits(
    frame: pd.DataFrame,
    folds: int,
    embargo_days: int,
) -> list[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    if folds < 1:
        return []
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    validation_size = max(20, int(len(dates) * 0.05))
    test_size = max(40, int(len(dates) * 0.10))
    initial_train_end = int(len(dates) * 0.55)
    step = max(1, int(len(dates) * 0.10))
    results: list[tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = []

    for fold in range(folds):
        train_boundary = initial_train_end + fold * step
        validation_boundary = train_boundary + validation_size
        test_boundary = validation_boundary + test_size
        if test_boundary > len(dates):
            break
        train_stop = max(1, train_boundary - embargo_days)
        validation_stop = max(train_boundary + 1, validation_boundary - embargo_days)
        train_dates = set(dates[:train_stop])
        validation_dates = set(dates[train_boundary:validation_stop])
        test_dates = set(dates[validation_boundary:test_boundary])
        split = (
            frame[frame["Date"].isin(train_dates)].copy(),
            frame[frame["Date"].isin(validation_dates)].copy(),
            frame[frame["Date"].isin(test_dates)].copy(),
        )
        if not any(part.empty for part in split):
            results.append(split)
    return results


def _model_parameters(seed: int, n_estimators: int = 1200) -> dict[str, Any]:
    return {
        "n_estimators": n_estimators,
        "learning_rate": 0.025,
        "num_leaves": 31,
        "max_depth": 7,
        "min_child_samples": 100,
        "subsample": 0.85,
        "colsample_bytree": 0.80,
        "reg_alpha": 0.75,
        "reg_lambda": 3.0,
        "random_state": seed,
        "n_jobs": -1,
        "verbosity": -1,
    }


def _fit_evaluation_models(
    train: pd.DataFrame,
    validation: pd.DataFrame,
    seed: int,
) -> tuple[Any, Any]:
    regressor = lgb.LGBMRegressor(
        objective="regression_l1",
        **_model_parameters(seed),
    )
    regressor.fit(
        train[FEATURE_COLUMNS],
        train["target_rank"],
        eval_X=validation[FEATURE_COLUMNS],
        eval_y=validation["target_rank"],
        callbacks=[lgb.early_stopping(100, verbose=False)],
    )

    classifier = lgb.LGBMClassifier(
        objective="binary",
        **_model_parameters(seed + 1),
    )
    classifier.fit(
        train[FEATURE_COLUMNS],
        train["target_outperform"].astype(int),
        eval_X=validation[FEATURE_COLUMNS],
        eval_y=validation["target_outperform"].astype(int),
        callbacks=[lgb.early_stopping(100, verbose=False)],
    )
    return regressor, classifier


def _score_evaluation_rows(
    frame: pd.DataFrame,
    regressor: Any,
    classifier: Any,
    regression_weight: float,
    probability_weight: float,
) -> pd.DataFrame:
    result = frame.copy()
    result["predicted_rank"] = regressor.predict(result[FEATURE_COLUMNS])
    result["outperform_probability"] = classifier.predict_proba(
        result[FEATURE_COLUMNS]
    )[:, 1]
    result["model_score"] = (
        result.groupby("Date", observed=True)["predicted_rank"].rank(pct=True)
        * regression_weight
        + result.groupby("Date", observed=True)["outperform_probability"].rank(pct=True)
        * probability_weight
    ) / (regression_weight + probability_weight)
    return result


def _refit_production_models(
    frame: pd.DataFrame,
    seed: int,
    regressor_iterations: int,
    classifier_iterations: int,
) -> tuple[Any, Any]:
    regressor = lgb.LGBMRegressor(
        objective="regression_l1",
        **_model_parameters(seed, n_estimators=max(20, regressor_iterations)),
    )
    regressor.fit(frame[FEATURE_COLUMNS], frame["target_rank"])

    classifier = lgb.LGBMClassifier(
        objective="binary",
        **_model_parameters(seed + 1, n_estimators=max(20, classifier_iterations)),
    )
    classifier.fit(
        frame[FEATURE_COLUMNS],
        frame["target_outperform"].astype(int),
    )
    return regressor, classifier


def _aggregate_walk_forward(folds: list[dict[str, float]]) -> dict[str, float]:
    if not folds:
        return {}
    keys = [
        "rank_ic_mean",
        "rank_ic_positive_rate",
        "top_k_mean_excess_return",
        "top_k_net_excess_return_after_cost",
        "top_k_outperform_rate",
        "top_k_target_precision",
    ]
    return {
        key: float(np.nanmean([fold[key] for fold in folds]))
        for key in keys
    } | {"folds": float(len(folds))}


def train_model(
    frame: pd.DataFrame,
    artifact_path: str | Path,
    seed: int,
    minimum_train_dates: int,
    horizon_days: int = 5,
    embargo_days: int | None = None,
    regression_weight: float = 0.70,
    probability_weight: float = 0.30,
    transaction_cost_bps: float = 20.0,
    walk_forward_folds: int = 3,
    primary_top_k: int = 50,
) -> dict[str, Any]:
    if frame["Date"].nunique() < minimum_train_dates:
        raise ValueError(
            f"only {frame['Date'].nunique()} training dates are available; "
            f"{minimum_train_dates} are required"
        )
    if regression_weight < 0 or probability_weight < 0:
        raise ValueError("model weights cannot be negative")
    if regression_weight + probability_weight <= 0:
        raise ValueError("at least one model weight must be positive")

    purge = horizon_days if embargo_days is None else embargo_days
    train, validation, test = _date_split(frame, embargo_days=purge)
    regressor, classifier = _fit_evaluation_models(train, validation, seed)
    validation_scored = _score_evaluation_rows(
        validation,
        regressor,
        classifier,
        regression_weight,
        probability_weight,
    )
    test_scored = _score_evaluation_rows(
        test,
        regressor,
        classifier,
        regression_weight,
        probability_weight,
    )

    test_target = test_scored["target_outperform"].astype(int)
    test_probability = test_scored["outperform_probability"].clip(1e-6, 1 - 1e-6)
    regressor_best_iteration = int(
        regressor.best_iteration_ or regressor.n_estimators
    )
    classifier_best_iteration = int(
        classifier.best_iteration_ or classifier.n_estimators
    )

    walk_forward_reports: list[dict[str, float]] = []
    for fold_number, (fold_train, fold_validation, fold_test) in enumerate(
        _walk_forward_splits(frame, walk_forward_folds, purge),
        start=1,
    ):
        fold_regressor, fold_classifier = _fit_evaluation_models(
            fold_train,
            fold_validation,
            seed + fold_number * 10,
        )
        fold_scored = _score_evaluation_rows(
            fold_test,
            fold_regressor,
            fold_classifier,
            regression_weight,
            probability_weight,
        )
        fold_report = ranking_report(
            fold_scored,
            "model_score",
            top_k=primary_top_k,
            transaction_cost_bps=transaction_cost_bps,
        )
        fold_report["fold"] = float(fold_number)
        fold_report["test_start"] = pd.Timestamp(
            fold_test["Date"].min()
        ).date().isoformat()
        fold_report["test_end"] = pd.Timestamp(
            fold_test["Date"].max()
        ).date().isoformat()
        walk_forward_reports.append(fold_report)

    report = {
        "trained_at_utc": datetime.now(timezone.utc).isoformat(),
        "horizon_days": int(horizon_days),
        "embargo_days": int(purge),
        "target": "cross_sectional_future_excess_return_rank",
        "production_refit": True,
        "train_start": pd.Timestamp(train["Date"].min()).date().isoformat(),
        "train_end": pd.Timestamp(train["Date"].max()).date().isoformat(),
        "validation_start": pd.Timestamp(validation["Date"].min()).date().isoformat(),
        "validation_end": pd.Timestamp(validation["Date"].max()).date().isoformat(),
        "test_start": pd.Timestamp(test["Date"].min()).date().isoformat(),
        "test_end": pd.Timestamp(test["Date"].max()).date().isoformat(),
        "production_train_end": pd.Timestamp(frame["Date"].max()).date().isoformat(),
        "train_rows": int(len(train)),
        "validation_rows": int(len(validation)),
        "test_rows": int(len(test)),
        "production_rows": int(len(frame)),
        "feature_columns": FEATURE_COLUMNS,
        "regressor_best_iteration": regressor_best_iteration,
        "classifier_best_iteration": classifier_best_iteration,
        "test_rank_mae": float(
            mean_absolute_error(
                test_scored["target_rank"],
                test_scored["predicted_rank"],
            )
        ),
        "test_brier": float(brier_score_loss(test_target, test_probability)),
        "test_auc": float(roc_auc_score(test_target, test_probability))
        if test_target.nunique() > 1
        else float("nan"),
        "validation_ranking": ranking_report(
            validation_scored,
            "model_score",
            top_k=primary_top_k,
            transaction_cost_bps=transaction_cost_bps,
        ),
        "test_ranking": ranking_report(
            test_scored,
            "model_score",
            top_k=primary_top_k,
            transaction_cost_bps=transaction_cost_bps,
        ),
        "test_top5": ranking_report(
            test_scored,
            "model_score",
            top_k=5,
            transaction_cost_bps=transaction_cost_bps,
        ),
        "test_momentum_baseline": ranking_report(
            test_scored,
            "relative_ret_20",
            top_k=primary_top_k,
            transaction_cost_bps=transaction_cost_bps,
        ),
        "walk_forward": {
            "summary": _aggregate_walk_forward(walk_forward_reports),
            "fold_reports": walk_forward_reports,
        },
        "feature_importance": {
            feature: float(importance)
            for feature, importance in sorted(
                zip(FEATURE_COLUMNS, regressor.feature_importances_),
                key=lambda item: item[1],
                reverse=True,
            )
        },
    }

    production_regressor, production_classifier = _refit_production_models(
        frame,
        seed,
        regressor_best_iteration,
        classifier_best_iteration,
    )
    artifact = {
        "regressor": production_regressor,
        "classifier": production_classifier,
        "feature_columns": FEATURE_COLUMNS,
        "metadata": report,
    }
    destination = Path(artifact_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(artifact, destination)
    return report


def load_model(path: str | Path) -> ModelArtifact:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(f"model artifact not found: {source}. Run 'pulsestock train'.")
    raw = joblib.load(source)
    required = {"regressor", "classifier", "feature_columns", "metadata"}
    if not isinstance(raw, dict) or not required.issubset(raw):
        raise ValueError(f"invalid model artifact: {source}")
    return ModelArtifact(
        regressor=raw["regressor"],
        classifier=raw["classifier"],
        feature_columns=list(raw["feature_columns"]),
        metadata=dict(raw["metadata"]),
    )


def score_rows(
    rows: pd.DataFrame,
    artifact: ModelArtifact,
    regression_weight: float,
    probability_weight: float,
) -> pd.DataFrame:
    if regression_weight < 0 or probability_weight < 0:
        raise ValueError("model weights cannot be negative")
    total_weight = regression_weight + probability_weight
    if total_weight <= 0:
        raise ValueError("at least one model weight must be positive")

    result = rows.copy()
    features = artifact.feature_columns
    missing = sorted(set(features) - set(result.columns))
    if missing:
        raise ValueError(
            f"ranking data is missing {len(missing)} model features; retrain the model"
        )
    result["predicted_rank"] = artifact.regressor.predict(result[features])
    result["outperform_probability"] = artifact.classifier.predict_proba(
        result[features]
    )[:, 1]
    result["regression_percentile"] = result["predicted_rank"].rank(pct=True)
    result["probability_percentile"] = result["outperform_probability"].rank(pct=True)
    result["base_score"] = (
        regression_weight * result["regression_percentile"]
        + probability_weight * result["probability_percentile"]
    ) / total_weight
    result["model_score"] = result["base_score"]
    result["model_rank"] = result["model_score"].rank(
        ascending=False, method="first"
    ).astype(int)
    return result.sort_values(["model_score", "Symbol"], ascending=[False, True])


def score_rows_by_date(
    rows: pd.DataFrame,
    artifact: ModelArtifact,
    regression_weight: float,
    probability_weight: float,
) -> pd.DataFrame:
    weights = np.asarray([regression_weight, probability_weight], dtype=float)
    if not np.isfinite(weights).all() or (weights < 0).any():
        raise ValueError("model weights must be finite and cannot be negative")
    total_weight = float(weights.sum())
    if total_weight <= 0:
        raise ValueError("at least one model weight must be positive")

    features = list(artifact.feature_columns)
    forbidden = [
        feature
        for feature in features
        if str(feature).lower() in {"forward_return", "benchmark_forward_return"}
        or str(feature).lower().startswith("target_")
    ]
    if forbidden:
        raise ValueError(
            "model features cannot contain target or forward label columns: "
            + ", ".join(map(str, forbidden))
        )

    required = {"Date", "Symbol", *features}
    missing = sorted(required.difference(rows.columns))
    if missing:
        raise ValueError(f"ranking data is missing required columns: {missing}")

    result = rows.copy()

    def _parse_date(value: object) -> pd.Timestamp:
        try:
            return pd.Timestamp(value)
        except (TypeError, ValueError):
            return pd.NaT

    parsed_dates = result["Date"].map(_parse_date)
    if parsed_dates.isna().any():
        raise ValueError("ranking data contains invalid dates")
    result["Date"] = parsed_dates
    symbols = result["Symbol"].astype(str).str.strip()
    if result["Symbol"].isna().any() or symbols.eq("").any():
        raise ValueError("ranking data contains an invalid Symbol")

    identity = pd.DataFrame(
        {
            "Date": result["Date"],
            "Symbol": result["Symbol"].astype(str).str.strip().str.upper(),
        }
    )
    if identity.duplicated(["Date", "Symbol"]).any():
        raise ValueError("ranking data must contain unique (Date, Symbol) rows")

    feature_frame = result[features]
    predicted_rank = np.asarray(
        artifact.regressor.predict(feature_frame),
        dtype=float,
    ).reshape(-1)
    probabilities = np.asarray(
        artifact.classifier.predict_proba(feature_frame),
        dtype=float,
    )
    if predicted_rank.shape != (len(result),):
        raise ValueError("regressor predictions must match ranking rows")
    if (
        probabilities.ndim != 2
        or probabilities.shape[0] != len(result)
        or probabilities.shape[1] < 2
    ):
        raise ValueError("classifier predictions must contain two probabilities per row")
    outperform_probability = probabilities[:, 1]
    if not np.isfinite(predicted_rank).all() or not np.isfinite(
        outperform_probability
    ).all():
        raise ValueError("model predictions must be finite")

    result["predicted_rank"] = predicted_rank
    result["outperform_probability"] = outperform_probability
    result["regression_percentile"] = result.groupby(
        "Date", observed=True
    )["predicted_rank"].rank(method="average", pct=True)
    result["probability_percentile"] = result.groupby(
        "Date", observed=True
    )["outperform_probability"].rank(method="average", pct=True)
    result["base_score"] = (
        regression_weight * result["regression_percentile"]
        + probability_weight * result["probability_percentile"]
    ) / total_weight
    result["model_score"] = result["base_score"]
    result["_symbol_sort"] = result["Symbol"].astype(str).str.upper()
    result = result.sort_values(
        ["Date", "model_score", "_symbol_sort"],
        ascending=[True, False, True],
        kind="stable",
    )
    result["model_rank"] = (
        result.groupby("Date", observed=True).cumcount().add(1).astype(int)
    )
    return result.drop(columns="_symbol_sort").reset_index(drop=True)
