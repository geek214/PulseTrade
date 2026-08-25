"""Train and safely promote the blind-test-approved 18-day model."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import shutil
import sys

from pulsestock.cli import _json_safe
from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.fundamentals import load_or_build_fundamental_events
from pulsestock.model import load_model, train_model
from pulsestock.pipeline import load_validated_prices
from pulsestock.reporting import write_json
from pulsestock.safety import assert_execution_disabled


ROOT = Path(__file__).resolve().parents[1]
BLIND_REPORT = ROOT / "outputs" / "final_blind_test_optimized_h18.json"
PRODUCTION_ARTIFACT = ROOT / "artifacts" / "lightgbm_ranker.joblib"
HORIZON_DAYS = 18
TARGET_QUANTILE = 0.75
REGRESSION_WEIGHT = 0.20
PROBABILITY_WEIGHT = 0.80
SEED = 13218


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def write_promotion_report(
    *,
    run_id: str,
    decision: dict[str, object],
    validation: dict[str, object],
    candidate_path: Path,
    backup_path: Path,
    training_report: dict[str, object],
) -> Path:
    promotion = {
        "promoted_at_utc": datetime.now(timezone.utc).isoformat(),
        "blind_report": str(BLIND_REPORT),
        "blind_decision": decision,
        "data_validation": validation,
        "configuration": {
            "horizon_days": HORIZON_DAYS,
            "target_top_quantile": TARGET_QUANTILE,
            "regression_weight": REGRESSION_WEIGHT,
            "probability_weight": PROBABILITY_WEIGHT,
            "seed": SEED,
        },
        "candidate_artifact": str(candidate_path),
        "candidate_sha256": sha256(candidate_path),
        "backup_artifact": str(backup_path),
        "backup_sha256": sha256(backup_path),
        "production_artifact": str(PRODUCTION_ARTIFACT),
        "production_sha256": sha256(PRODUCTION_ARTIFACT),
        "training_report": training_report,
    }
    output = ROOT / "outputs" / f"model_promotion_h18_{run_id}.json"
    write_json(_json_safe(promotion), output)
    return output


def main() -> None:
    blind = json.loads(BLIND_REPORT.read_text(encoding="utf-8"))
    decision = blind.get("decision", {})
    if not decision.get("passed"):
        raise RuntimeError("final blind test did not pass; promotion refused")
    if decision.get("recommended_model") != "candidate_h18_q75":
        raise RuntimeError("blind test did not recommend candidate_h18_q75")

    settings = load_settings(ROOT / "config.yaml")
    assert_execution_disabled(
        bool(settings.section("project").get("execution_enabled", False))
    )
    data_config = settings.section("data")
    model_config = settings.section("model")
    prices, validation = load_validated_prices(settings)

    if "--finalize-existing" in sys.argv:
        candidates = sorted(
            (ROOT / "artifacts" / "candidates").glob(
                "optimized_h18_q75_*.joblib"
            )
        )
        backups = sorted(
            (ROOT / "artifacts" / "backups").glob(
                "lightgbm_ranker_pre_h18_*.joblib"
            )
        )
        if not candidates or not backups:
            raise FileNotFoundError("candidate or backup artifact is missing")
        candidate_path = candidates[-1]
        run_id = candidate_path.stem.removeprefix("optimized_h18_q75_")
        matching_backups = [path for path in backups if run_id in path.stem]
        if not matching_backups:
            raise FileNotFoundError("matching backup artifact is missing")
        backup_path = matching_backups[-1]
        if sha256(candidate_path) != sha256(PRODUCTION_ARTIFACT):
            raise RuntimeError("production artifact does not match staged candidate")
        artifact = load_model(candidate_path)
        output = write_promotion_report(
            run_id=run_id,
            decision=decision,
            validation=validation,
            candidate_path=candidate_path,
            backup_path=backup_path,
            training_report=artifact.metadata,
        )
        print(json.dumps({"status": "finalized", "report": str(output)}, indent=2))
        return

    fundamentals = load_or_build_fundamental_events(settings)
    features = build_feature_frame(
        prices,
        benchmark=str(data_config["benchmark"]),
        horizon_days=HORIZON_DAYS,
        include_labels=True,
        target_top_quantile=TARGET_QUANTILE,
        fundamental_events=fundamentals,
    )
    frame = training_rows(features, benchmark=str(data_config["benchmark"]))
    excluded = {
        str(item).upper() for item in data_config.get("exclude_from_ranking", [])
    }
    frame = frame.loc[~frame["Symbol"].isin(excluded)].reset_index(drop=True)

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate_dir = ROOT / "artifacts" / "candidates"
    backup_dir = ROOT / "artifacts" / "backups"
    candidate_dir.mkdir(parents=True, exist_ok=True)
    backup_dir.mkdir(parents=True, exist_ok=True)
    candidate_path = candidate_dir / f"optimized_h18_q75_{run_id}.joblib"
    backup_path = backup_dir / f"lightgbm_ranker_pre_h18_{run_id}.joblib"
    temporary_path = PRODUCTION_ARTIFACT.with_suffix(".joblib.promoting")

    report = train_model(
        frame=frame,
        artifact_path=candidate_path,
        seed=SEED,
        minimum_train_dates=int(model_config["minimum_train_dates"]),
        horizon_days=HORIZON_DAYS,
        embargo_days=HORIZON_DAYS,
        regression_weight=REGRESSION_WEIGHT,
        probability_weight=PROBABILITY_WEIGHT,
        transaction_cost_bps=float(model_config["transaction_cost_bps"]),
        walk_forward_folds=int(model_config["walk_forward_folds"]),
        primary_top_k=int(model_config["top_primary"]),
    )
    artifact = load_model(candidate_path)
    if artifact.metadata.get("horizon_days") != HORIZON_DAYS:
        raise RuntimeError("staged artifact horizon metadata is invalid")
    if len(artifact.feature_columns) != len(report["feature_columns"]):
        raise RuntimeError("staged artifact feature metadata is invalid")

    if not PRODUCTION_ARTIFACT.exists():
        raise FileNotFoundError(PRODUCTION_ARTIFACT)
    shutil.copy2(PRODUCTION_ARTIFACT, backup_path)
    shutil.copy2(candidate_path, temporary_path)
    os.replace(temporary_path, PRODUCTION_ARTIFACT)

    promoted = load_model(PRODUCTION_ARTIFACT)
    if promoted.metadata.get("horizon_days") != HORIZON_DAYS:
        raise RuntimeError("promoted artifact failed verification")
    output = write_promotion_report(
        run_id=run_id,
        decision=decision,
        validation=validation,
        candidate_path=candidate_path,
        backup_path=backup_path,
        training_report=report,
    )
    print(json.dumps({"status": "promoted", "report": str(output)}, indent=2))


if __name__ == "__main__":
    main()
