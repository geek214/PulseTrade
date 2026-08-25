"""Run leakage-aware candidate training rounds until a stop file is requested."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import time
from typing import Any

import joblib
import numpy as np
import pandas as pd
from sklearn.metrics import roc_auc_score

from pulsestock.cli import _json_safe
from pulsestock.config import load_settings
from pulsestock.features import FEATURE_COLUMNS, build_feature_frame, training_rows
from pulsestock.fundamentals import (
    FUNDAMENTAL_FEATURE_COLUMNS,
    load_or_build_fundamental_events,
)
from pulsestock.metrics import ranking_report
from pulsestock.model import _fit_evaluation_models, _score_evaluation_rows
from pulsestock.pipeline import load_validated_prices
from pulsestock.reporting import write_json
from pulsestock.research_archive import ResearchArchiveCollector
from pulsestock.safety import assert_execution_disabled
from pulsestock.universe import load_universe


ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = ROOT / "outputs" / "continuous_training"
ACTIVE_STATE_PATH = OUTPUT_ROOT / "active_session.json"

BASE_ROUNDS = [
    {"name": "h14_q75", "horizon_days": 14, "quantile": 0.75},
    {"name": "h15_q70", "horizon_days": 15, "quantile": 0.70},
    {"name": "h15_q75", "horizon_days": 15, "quantile": 0.75},
    {"name": "h15_q80", "horizon_days": 15, "quantile": 0.80},
    {"name": "h16_q75", "horizon_days": 16, "quantile": 0.75},
    {"name": "h18_q75", "horizon_days": 18, "quantile": 0.75},
]
SEEDS = [11, 42, 73, 101, 137]
RESEARCH_REFRESH_HOURS = 6
MINIMUM_ALTERNATIVE_HISTORY_DATES = 60


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"time_utc": utc_now().isoformat(), **payload}
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(_json_safe(entry), ensure_ascii=False) + "\n")
        handle.flush()


def calibration_split(
    frame: pd.DataFrame,
    embargo_days: int,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Reserve the final 20% of dates from the automatic search."""
    dates = np.array(sorted(pd.to_datetime(frame["Date"]).unique()))
    train_end = int(len(dates) * 0.55)
    early_stop_end = int(len(dates) * 0.65)
    calibration_end = int(len(dates) * 0.80)
    train_dates = set(dates[: max(1, train_end - embargo_days)])
    early_dates = set(dates[train_end : max(train_end + 1, early_stop_end - embargo_days)])
    calibration_dates = set(dates[early_stop_end:calibration_end])
    splits = (
        frame[frame["Date"].isin(train_dates)].copy(),
        frame[frame["Date"].isin(early_dates)].copy(),
        frame[frame["Date"].isin(calibration_dates)].copy(),
    )
    if any(part.empty for part in splits):
        raise ValueError("时间隔离切分产生空数据段")
    return splits


def archive_coverage(settings) -> dict[str, Any]:
    archive = settings.path(
        str(settings.section("research_archive").get("root", "data/research"))
    )
    fact_files = list((archive / "companies").glob("*/sec/fundamentals.parquet"))
    news_files = list((archive / "companies").glob("*/news/articles.jsonl"))
    intraday_files = list((archive / "companies").glob("*/intraday/bars.parquet"))

    news_dates: set[str] = set()
    for path in news_files:
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                published = json.loads(line).get("published_at_utc")
                if published:
                    news_dates.add(str(published)[:10])
            except json.JSONDecodeError:
                continue

    intraday_dates: set[str] = set()
    for path in intraday_files:
        try:
            values = pd.read_parquet(path, columns=["Datetime"])["Datetime"]
            intraday_dates.update(
                pd.to_datetime(values, utc=True).dt.date.astype(str).unique().tolist()
            )
        except Exception:
            continue

    news_ready = len(news_dates) >= MINIMUM_ALTERNATIVE_HISTORY_DATES
    intraday_ready = len(intraday_dates) >= MINIMUM_ALTERNATIVE_HISTORY_DATES
    return {
        "daily_prices": {"used_for_training": True},
        "sec_fundamentals": {
            "used_for_training": bool(fact_files),
            "company_files": len(fact_files),
            "point_in_time_rule": "披露日后的第一个工作日可用",
        },
        "news": {
            "archived_company_files": len(news_files),
            "history_dates": len(news_dates),
            "used_for_training": False,
            "readiness": "可开始生成历史特征" if news_ready else "积累中",
            "deferred_reason": (
                "覆盖门槛已达到，但仍需生成逐日历史特征并单独验证"
                if news_ready
                else f"需至少 {MINIMUM_ALTERNATIVE_HISTORY_DATES} 个历史日期后启用"
            ),
        },
        "intraday": {
            "archived_company_files": len(intraday_files),
            "history_dates": len(intraday_dates),
            "used_for_training": False,
            "readiness": "可开始生成历史特征" if intraday_ready else "积累中",
            "deferred_reason": (
                "覆盖门槛已达到，但仍需生成逐日历史特征并单独验证"
                if intraday_ready
                else f"需至少 {MINIMUM_ALTERNATIVE_HISTORY_DATES} 个历史日期后启用"
            ),
        },
        "note": (
            "当前监督模型使用日线、财报和基本面。新闻与盘中数据持续积累；"
            "覆盖门槛达到后还需生成按时间可用的历史特征，不能把今日数据回填到过去。"
        ),
    }


def refresh_research_archive(settings, log_path: Path) -> None:
    append_jsonl(log_path, {"event": "research_refresh_started"})
    try:
        manifest = ResearchArchiveCollector(settings).collect(
            workers=6,
            collect_sec=False,
            collect_news=True,
            collect_intraday=True,
        )
        append_jsonl(
            log_path,
            {
                "event": "research_refresh_completed",
                "success": manifest["success_count"],
                "partial": manifest["partial_count"],
                "failure": manifest["failure_count"],
            },
        )
    except Exception as exc:
        append_jsonl(
            log_path,
            {"event": "research_refresh_failed", "error": str(exc)},
        )


def save_candidate(
    path: Path,
    regressor: Any,
    classifier: Any,
    metadata: dict[str, Any],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(
        {
            "regressor": regressor,
            "classifier": classifier,
            "feature_columns": FEATURE_COLUMNS,
            "metadata": metadata,
        },
        path,
    )


def run_round(
    *,
    settings,
    prices: pd.DataFrame,
    fundamental_events: pd.DataFrame,
    universe: pd.DataFrame,
    round_number: int,
    specification: dict[str, Any],
    seed: int,
    source_coverage: dict[str, Any],
    session_dir: Path,
) -> dict[str, Any]:
    data_config = settings.section("data")
    model_config = settings.section("model")
    horizon = int(specification["horizon_days"])
    features = build_feature_frame(
        prices,
        benchmark=str(data_config["benchmark"]),
        horizon_days=horizon,
        include_labels=True,
        target_top_quantile=float(specification["quantile"]),
        fundamental_events=fundamental_events,
    )
    frame = training_rows(features, benchmark=str(data_config["benchmark"]))
    excluded = {
        str(item).upper() for item in data_config.get("exclude_from_ranking", [])
    }
    frame = frame.loc[~frame["Symbol"].isin(excluded)].reset_index(drop=True)
    train, early_stop, calibration = calibration_split(frame, horizon)
    regressor, classifier = _fit_evaluation_models(train, early_stop, seed)
    scored = _score_evaluation_rows(
        calibration,
        regressor,
        classifier,
        float(model_config["regression_weight"]),
        float(model_config["probability_weight"]),
    ).merge(universe, on="Symbol", how="left")

    top50 = ranking_report(
        scored,
        "model_score",
        top_k=int(model_config["top_primary"]),
        transaction_cost_bps=float(model_config["transaction_cost_bps"]),
        max_sector_weight=float(model_config["max_sector_weight"]),
    )
    top5 = ranking_report(
        scored,
        "model_score",
        top_k=int(model_config["top_final"]),
        transaction_cost_bps=float(model_config["transaction_cost_bps"]),
        max_sector_weight=float(model_config["max_sector_weight"]),
    )
    target = scored["target_outperform"].astype(int)
    auc = (
        float(roc_auc_score(target, scored["outperform_probability"]))
        if target.nunique() > 1
        else float("nan")
    )
    report = {
        "round": round_number,
        "completed_at_utc": utc_now().isoformat(),
        "specification": {**specification, "seed": seed},
        "split": {
            "train_start": pd.Timestamp(train["Date"].min()).date().isoformat(),
            "train_end": pd.Timestamp(train["Date"].max()).date().isoformat(),
            "early_stop_start": pd.Timestamp(early_stop["Date"].min()).date().isoformat(),
            "early_stop_end": pd.Timestamp(early_stop["Date"].max()).date().isoformat(),
            "calibration_start": pd.Timestamp(calibration["Date"].min()).date().isoformat(),
            "calibration_end": pd.Timestamp(calibration["Date"].max()).date().isoformat(),
            "final_20_percent_reserved": True,
        },
        "rows": {
            "train": len(train),
            "early_stop": len(early_stop),
            "calibration": len(calibration),
        },
        "calibration_auc": auc,
        "top50": top50,
        "top5": top5,
        "data_sources": source_coverage,
        "fundamental_training_coverage": float(
            frame["fundamental_available"].mean()
        ),
        "feature_count": len(FEATURE_COLUMNS),
        "production_model_changed": False,
    }
    write_json(
        _json_safe(report),
        session_dir / "rounds" / f"round_{round_number:06d}.json",
    )
    save_candidate(
        session_dir / "latest_candidate.joblib",
        regressor,
        classifier,
        report,
    )
    return report


def main() -> None:
    settings = load_settings(ROOT / "config.yaml")
    assert_execution_disabled(
        bool(settings.section("project").get("execution_enabled", False))
    )
    session_id = utc_now().strftime("%Y%m%dT%H%M%SZ")
    session_dir = OUTPUT_ROOT / session_id
    log_path = session_dir / "training_log.jsonl"
    stop_path = session_dir / "stop.requested"
    session_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "session_id": session_id,
        "pid": os.getpid(),
        "session_dir": str(session_dir),
        "started_at_utc": utc_now().isoformat(),
        "status": "运行中",
        "round": 0,
        "production_model_changed": False,
    }
    write_json(_json_safe(state), ACTIVE_STATE_PATH)
    write_json(_json_safe(state), session_dir / "state.json")
    append_jsonl(log_path, {"event": "session_started", **state})

    refresh_research_archive(settings, log_path)
    next_refresh = utc_now() + timedelta(hours=RESEARCH_REFRESH_HOURS)
    best_score: tuple[float, float, float] | None = None
    round_number = 0

    try:
        while not stop_path.exists():
            if utc_now() >= next_refresh:
                refresh_research_archive(settings, log_path)
                next_refresh = utc_now() + timedelta(hours=RESEARCH_REFRESH_HOURS)

            round_number += 1
            spec = BASE_ROUNDS[(round_number - 1) % len(BASE_ROUNDS)]
            cycle = (round_number - 1) // len(BASE_ROUNDS)
            base_seed = SEEDS[(round_number - 1) % len(SEEDS)]
            seed = base_seed + cycle * 1009
            append_jsonl(
                log_path,
                {
                    "event": "round_started",
                    "round": round_number,
                    "specification": {**spec, "seed": seed},
                },
            )
            try:
                prices, validation = load_validated_prices(settings)
                fundamental_events = load_or_build_fundamental_events(settings)
                universe = load_universe(settings)[
                    ["Symbol", "Sector"]
                ].drop_duplicates("Symbol")
                source_coverage = archive_coverage(settings)
                report = run_round(
                    settings=settings,
                    prices=prices,
                    fundamental_events=fundamental_events,
                    universe=universe,
                    round_number=round_number,
                    specification=spec,
                    seed=seed,
                    source_coverage=source_coverage,
                    session_dir=session_dir,
                )
                report["data_validation"] = validation
                write_json(
                    _json_safe(report),
                    session_dir / "rounds" / f"round_{round_number:06d}.json",
                )
                score = (
                    float(report["top50"]["top_k_net_excess_return_after_cost"]),
                    float(report["top5"]["top_k_net_excess_return_after_cost"]),
                    float(report["top50"]["rank_ic_mean"]),
                )
                if best_score is None or score > best_score:
                    best_score = score
                    shutil.copyfile(
                        session_dir / "latest_candidate.joblib",
                        session_dir / "best_candidate.joblib",
                    )
                    write_json(
                        _json_safe(report),
                        session_dir / "best_report.json",
                    )
                append_jsonl(
                    log_path,
                    {
                        "event": "round_completed",
                        "round": round_number,
                        "top50_net": score[0],
                        "top5_net": score[1],
                        "rank_ic": score[2],
                        "best_so_far": score == best_score,
                    },
                )
            except Exception as exc:
                append_jsonl(
                    log_path,
                    {
                        "event": "round_failed",
                        "round": round_number,
                        "error": str(exc),
                    },
                )

            state.update(
                {
                    "round": round_number,
                    "updated_at_utc": utc_now().isoformat(),
                    "status": "等待停止请求" if stop_path.exists() else "运行中",
                }
            )
            write_json(_json_safe(state), ACTIVE_STATE_PATH)
            write_json(_json_safe(state), session_dir / "state.json")
            time.sleep(2)
    finally:
        state.update(
            {
                "round": round_number,
                "updated_at_utc": utc_now().isoformat(),
                "status": "已停止",
            }
        )
        write_json(_json_safe(state), ACTIVE_STATE_PATH)
        write_json(_json_safe(state), session_dir / "state.json")
        append_jsonl(
            log_path,
            {"event": "session_stopped", "round": round_number},
        )


if __name__ == "__main__":
    main()
