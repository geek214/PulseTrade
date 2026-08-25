"""Sequential, report-first candidate training queue.

Every round writes a standalone report before the next round starts.  It never
touches the production artifact; promotion remains a separate human-reviewed
decision after all candidates are compared.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from pulsestock.cli import _json_safe
from pulsestock.config import load_settings
from pulsestock.features import build_feature_frame, training_rows
from pulsestock.fundamentals import load_or_build_fundamental_events
from pulsestock.model import train_model
from pulsestock.pipeline import load_validated_prices
from pulsestock.reporting import write_json


ROOT = Path(__file__).resolve().parents[1]
QUEUE_ID = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
OUTPUT_DIR = ROOT / "outputs" / "long_training" / QUEUE_ID
LOG_PATH = OUTPUT_DIR / "queue_log.jsonl"

ROUNDS = [
    {"name": "h10_q75_seed11", "horizon_days": 10, "quantile": 0.75, "seed": 11},
    {"name": "h10_q75_seed73", "horizon_days": 10, "quantile": 0.75, "seed": 73},
    {"name": "h10_q70_seed42", "horizon_days": 10, "quantile": 0.70, "seed": 42},
    {"name": "h10_q80_seed42", "horizon_days": 10, "quantile": 0.80, "seed": 42},
    {"name": "h7_q75_seed42", "horizon_days": 7, "quantile": 0.75, "seed": 42},
    {"name": "h15_q75_seed42", "horizon_days": 15, "quantile": 0.75, "seed": 42},
]


def log(payload: dict[str, object]) -> None:
    entry = {"time_utc": datetime.now(timezone.utc).isoformat(), **payload}
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_json_safe(entry), ensure_ascii=False) + "\n")
        handle.flush()


def compact_metrics(report: dict[str, object]) -> dict[str, object]:
    test = report["test_ranking"]
    top5 = report["test_top5"]
    walk = report["walk_forward"]["summary"]
    return {
        "test_top50_net": test["top_k_net_excess_return_after_cost"],
        "test_top5_net": top5["top_k_net_excess_return_after_cost"],
        "test_rank_ic": test["rank_ic_mean"],
        "walk_top50_net": walk["top_k_net_excess_return_after_cost"],
        "walk_rank_ic": walk["rank_ic_mean"],
        "walk_top50_precision": walk["top_k_target_precision"],
    }


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    settings = load_settings(ROOT / "config.yaml")
    data_config = settings.section("data")
    model_config = settings.section("model")
    prices, validation = load_validated_prices(settings)
    fundamentals = load_or_build_fundamental_events(settings)
    excluded = {str(item).upper() for item in data_config.get("exclude_from_ranking", [])}
    log({"event": "queue_started", "queue_id": QUEUE_ID, "round_count": len(ROUNDS)})

    completed: list[dict[str, object]] = []
    for number, spec in enumerate(ROUNDS, start=1):
        log({"event": "round_started", "round": number, **spec})
        try:
            features = build_feature_frame(
                prices,
                benchmark=str(data_config["benchmark"]),
                horizon_days=int(spec["horizon_days"]),
                include_labels=True,
                target_top_quantile=float(spec["quantile"]),
                fundamental_events=fundamentals,
            )
            frame = training_rows(features, benchmark=str(data_config["benchmark"]))
            frame = frame.loc[~frame["Symbol"].isin(excluded)].reset_index(drop=True)
            report = train_model(
                frame=frame,
                artifact_path=OUTPUT_DIR / f"round_{number:02d}_{spec['name']}.joblib",
                seed=int(spec["seed"]),
                minimum_train_dates=int(model_config["minimum_train_dates"]),
                horizon_days=int(spec["horizon_days"]),
                embargo_days=int(spec["horizon_days"]),
                regression_weight=float(model_config["regression_weight"]),
                probability_weight=float(model_config["probability_weight"]),
                transaction_cost_bps=float(model_config["transaction_cost_bps"]),
                walk_forward_folds=int(model_config["walk_forward_folds"]),
                primary_top_k=int(model_config["top_primary"]),
            )
            payload = {
                "queue_id": QUEUE_ID,
                "round": number,
                "specification": spec,
                "data_validation": validation,
                "report": report,
            }
            report_path = OUTPUT_DIR / f"round_{number:02d}_{spec['name']}.json"
            write_json(_json_safe(payload), report_path)
            metrics = compact_metrics(report)
            completed.append({"round": number, **spec, "report_path": str(report_path), **metrics})
            log({"event": "round_completed", "round": number, "report_path": str(report_path), **spec, **metrics})
        except Exception as exc:
            log({"event": "round_failed", "round": number, **spec, "error": str(exc)})

    completed.sort(
        key=lambda item: (
            float(item["walk_top50_net"]),
            float(item["test_top5_net"]),
            float(item["walk_rank_ic"]),
        ),
        reverse=True,
    )
    summary = {
        "queue_id": QUEUE_ID,
        "completed_at_utc": datetime.now(timezone.utc).isoformat(),
        "selection_rule": "walk-forward Top50 net return, then test Top5 net return, then walk-forward Rank IC",
        "promotion": "none; all artifacts are candidates pending comparison with production",
        "completed_rounds": completed,
    }
    write_json(_json_safe(summary), OUTPUT_DIR / "summary.json")
    log({"event": "queue_completed", "completed_rounds": len(completed), "best": completed[0] if completed else None})
    print(json.dumps(_json_safe(summary), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
