"""Create immutable daily ranking snapshots and settle forward outcomes."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from pulsestock.cli import _json_safe
from pulsestock.config import load_settings
from pulsestock.data import download_yahoo_prices
from pulsestock.forward_validation import (
    FORWARD_HORIZONS,
    aggregate_status,
    evaluate_snapshot,
    file_sha256,
    prepare_snapshot,
)
from pulsestock.pipeline import build_latest_ranking, load_validated_prices
from pulsestock.reporting import write_json
from pulsestock.safety import assert_execution_disabled
from pulsestock.universe import download_symbols, refresh_universe


ROOT = Path(__file__).resolve().parents[1]
FORWARD_ROOT = ROOT / "outputs" / "forward_validation"
SNAPSHOT_DIR = FORWARD_ROOT / "snapshots"
OUTCOME_DIR = FORWARD_ROOT / "outcomes"
SUMMARY_PATH = FORWARD_ROOT / "summary.csv"
STATUS_PATH = FORWARD_ROOT / "latest_status.json"
LOG_PATH = FORWARD_ROOT / "forward_validation_log.jsonl"


def log(payload: dict[str, Any]) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    entry = {"time_utc": datetime.now(timezone.utc).isoformat(), **payload}
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_json_safe(entry), ensure_ascii=False) + "\n")


def refresh_prices(settings) -> dict[str, Any]:
    data_config = settings.section("data")
    destination = settings.path(str(data_config["raw_path"]))
    universe = refresh_universe(settings)
    frame = download_yahoo_prices(
        symbols=download_symbols(settings),
        start=str(data_config["start"]),
        end=data_config.get("end"),
        output_path=destination,
    )
    return {
        "rows": int(len(frame)),
        "symbols": int(frame["Symbol"].nunique()),
        "as_of": pd.Timestamp(frame["Date"].max()).date().isoformat(),
        "universe_size": int(len(universe)),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="refresh Yahoo prices before creating/settling snapshots",
    )
    args = parser.parse_args()
    settings = load_settings(ROOT / "config.yaml")
    assert_execution_disabled(
        bool(settings.section("project").get("execution_enabled", False))
    )
    refresh_result: dict[str, Any] | None = None
    refresh_error: str | None = None
    if args.refresh:
        try:
            refresh_result = refresh_prices(settings)
            log({"event": "price_refresh_completed", **refresh_result})
        except Exception as exc:
            refresh_error = str(exc)
            log({"event": "price_refresh_failed", "error": refresh_error})

    prices, validation = load_validated_prices(settings)
    model_config = settings.section("model")
    artifact_path = settings.path(str(model_config["artifact_path"]))
    ranking = build_latest_ranking(settings, prices, with_chronos=False)
    snapshot = prepare_snapshot(
        ranking,
        prices,
        top_n=int(model_config["top_primary"]),
        model_sha256=file_sha256(artifact_path),
        model_horizon_days=int(model_config["horizon_days"]),
        regression_weight=float(model_config["regression_weight"]),
        probability_weight=float(model_config["probability_weight"]),
    )
    signal_date = str(snapshot["signal_date"].iloc[0])
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    OUTCOME_DIR.mkdir(parents=True, exist_ok=True)
    snapshot_path = SNAPSHOT_DIR / f"{signal_date}.csv"
    snapshot_created = False
    if not snapshot_path.exists():
        snapshot.to_csv(snapshot_path, index=False, encoding="utf-8-sig")
        snapshot_created = True
        log(
            {
                "event": "snapshot_created",
                "signal_date": signal_date,
                "rows": int(len(snapshot)),
                "path": str(snapshot_path),
            }
        )

    summary_frames: list[pd.DataFrame] = []
    for path in sorted(SNAPSHOT_DIR.glob("*.csv")):
        current = pd.read_csv(path)
        outcomes, summary = evaluate_snapshot(
            current,
            prices,
            benchmark=str(settings.section("data")["benchmark"]),
            horizons=FORWARD_HORIZONS,
            transaction_cost_bps=float(model_config["transaction_cost_bps"]),
        )
        if not outcomes.empty:
            for horizon, group in outcomes.groupby("horizon_days", observed=True):
                outcome_path = (
                    OUTCOME_DIR / f"{path.stem}_h{int(horizon):02d}.csv"
                )
                group.to_csv(outcome_path, index=False, encoding="utf-8-sig")
        summary_frames.append(summary)

    summary_all = (
        pd.concat(summary_frames, ignore_index=True)
        if summary_frames
        else pd.DataFrame()
    )
    summary_all.to_csv(SUMMARY_PATH, index=False, encoding="utf-8-sig")
    status = aggregate_status(summary_all)
    status.update(
        {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "latest_signal_date": signal_date,
            "snapshot_created": snapshot_created,
            "execution_enabled": False,
            "data_validation": validation,
            "refresh": refresh_result,
            "refresh_error": refresh_error,
        }
    )
    write_json(_json_safe(status), STATUS_PATH)
    log(
        {
            "event": "forward_validation_completed",
            "latest_signal_date": signal_date,
            "snapshot_created": snapshot_created,
            "snapshot_count": status["snapshot_count"],
        }
    )
    print(json.dumps(_json_safe(status), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
