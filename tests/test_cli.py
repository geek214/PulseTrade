import json
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import threading
from types import SimpleNamespace

import pandas as pd
import pytest

import pulsestock.cli as cli
from pulsestock.portfolio_backtest import PortfolioBacktestResult


TRADE_COLUMNS = [
    "trade_date",
    "signal_date",
    "cohort_id",
    "Symbol",
    "Sector",
    "event",
    "intended_notional",
    "filled_notional",
    "quantity",
    "price",
    "cost",
    "participation",
    "holding_sessions",
    "rejection_reason",
]
POSITION_COLUMNS = [
    "date",
    "cohort_id",
    "signal_date",
    "Symbol",
    "Sector",
    "quantity",
    "entry_price",
    "mark_price",
    "market_value",
    "weight",
    "unrealized_pnl",
]
NAV_COLUMNS = [
    "date",
    "cash",
    "market_value",
    "nav",
    "gross_exposure",
    "net_exposure",
    "daily_return",
]
ARTIFACT_NAMES = {
    "trades.csv",
    "positions.csv",
    "nav.csv",
    "portfolio_report.json",
    "cost_stress.json",
    "promotion_decision.json",
    "research_manifest.json",
}


def _package_payload(experiment_id: str) -> dict[str, object]:
    return {
        "trades.csv": pd.DataFrame(
            [
                {
                    "trade_date": "2026-01-05",
                    "signal_date": "2026-01-02",
                    "cohort_id": "cohort-2026-01-02",
                    "Symbol": "AAA",
                    "Sector": "Tech",
                    "event": "entry",
                    "intended_notional": 100.0,
                    "filled_notional": 100.0,
                    "quantity": 1.0,
                    "price": 100.0,
                    "cost": 0.2,
                    "participation": 0.001,
                    "holding_sessions": 1,
                    "rejection_reason": None,
                }
            ],
            columns=TRADE_COLUMNS,
        ),
        "positions.csv": pd.DataFrame(
            [
                {
                    "date": "2026-01-05",
                    "cohort_id": "cohort-2026-01-02",
                    "signal_date": "2026-01-02",
                    "Symbol": "AAA",
                    "Sector": "Tech",
                    "quantity": 1.0,
                    "entry_price": 100.0,
                    "mark_price": 101.0,
                    "market_value": 101.0,
                    "weight": 0.1,
                    "unrealized_pnl": 1.0,
                }
            ],
            columns=POSITION_COLUMNS,
        ),
        "nav.csv": pd.DataFrame(
            [
                {
                    "date": "2026-01-05",
                    "cash": 900.0,
                    "market_value": 101.0,
                    "nav": 1001.0,
                    "gross_exposure": 0.1008991009,
                    "net_exposure": 0.1008991009,
                    "daily_return": 0.001,
                }
            ],
            columns=NAV_COLUMNS,
        ),
        "portfolio_report.json": {
            "metric_scope": "realized_portfolio_path",
            "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
            "point_in_time_membership": False,
            "survivorship_bias_warning": True,
            "catalog_release_id": "catalog-2026-01",
            "forward_validation": {"snapshot_status": {}, "snapshots": []},
            "live_execution_authorized": False,
        },
        "cost_stress.json": {
            "metric_scope": "realized_portfolio_path_cost_stress",
            "cost_monotonicity_passed": True,
            "scenarios": [],
        },
        "promotion_decision.json": {
            "research_gate": {
                "state": "research_candidate",
                "passed": False,
                "failed_checks": ["synthetic"],
            },
            "paper_gate": {
                "state": "paper_validating",
                "passed": False,
                "failed_checks": ["synthetic"],
            },
            "live_execution_authorized": False,
            "research_only": True,
        },
        "research_manifest.json": {
            "experiment_id": experiment_id,
            "identity_schema_version": "pulsestock-research-manifest-v1",
            "canonical_catalog_release": "catalog-2026-01",
            "catalog_release_id": "catalog-2026-01",
            "feature_columns": ["feature_a"],
            "normalized_config": {"entry_convention": "next_session_open"},
            "evaluation_start": "2026-01-02",
            "evaluation_end": "2026-01-05",
            "excluded_config_fields": [],
            "tracked_artifacts": [
                {
                    "role": "active_catalog_manifest",
                    "identity_name": "catalog-manifest.json",
                    "sha256": "a" * 64,
                },
                {
                    "role": "canonical_catalog_artifact",
                    "identity_name": "catalog.parquet",
                    "sha256": "b" * 64,
                },
                {
                    "role": "ivv_membership_file",
                    "identity_name": "ivv.csv",
                    "sha256": "c" * 64,
                },
                {
                    "role": "model_artifact",
                    "identity_name": "model.joblib",
                    "sha256": "d" * 64,
                },
                {
                    "role": "price_input:0",
                    "identity_name": "prices.parquet",
                    "sha256": "e" * 64,
                },
            ],
            "manifest_verification": {
                "structure": True,
                "artifact_hashes": True,
                "experiment_id": True,
                "verified": True,
                "artifact:active_catalog_manifest": True,
                "artifact:canonical_catalog_artifact": True,
                "artifact:ivv_membership_file": True,
                "artifact:model_artifact": True,
                "artifact:price_input:0": True,
            },
            "cost_scenarios_bps": [20.0, 40.0, 70.0],
            "fixed_universe_disclosure": {
                "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
                "point_in_time_membership": False,
                "survivorship_bias_warning": True,
            },
            "live_execution_authorized": False,
        },
    }


def test_portfolio_validate_parser_registers_the_research_only_command():
    args = cli.build_parser().parse_args(
        [
            "--config",
            "config.yaml",
            "portfolio-validate",
            "--model",
            "artifacts/lightgbm_ranker.joblib",
            "--output",
            "outputs/portfolio_validation",
        ]
    )

    assert args.command == "portfolio-validate"
    assert args.handler is cli.command_portfolio_validate


def test_atomic_package_is_idempotent_and_has_exactly_seven_artifacts(tmp_path):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")

    published = cli._publish_research_package(output, "frozen-experiment", payload)
    before = {item.name: item.read_bytes() for item in published.iterdir()}
    repeated = cli._publish_research_package(output, "frozen-experiment", payload)

    assert repeated == published
    assert {item.name for item in published.iterdir()} == ARTIFACT_NAMES
    assert {item.name: item.read_bytes() for item in published.iterdir()} == before
    manifest = json.loads((published / "research_manifest.json").read_text("utf-8"))
    assert manifest["experiment_id"] == "frozen-experiment"
    assert manifest["live_execution_authorized"] is False
    assert set(manifest["package_artifact_sha256"]) == ARTIFACT_NAMES - {
        "research_manifest.json"
    }


@pytest.mark.parametrize("bad_artifact", ["non_finite_json", "bad_csv_schema"])
def test_atomic_package_rejects_invalid_content_without_publishing_final_directory(
    tmp_path, bad_artifact
):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")
    if bad_artifact == "non_finite_json":
        payload["portfolio_report.json"] = {"maximum_drawdown": float("nan")}
    else:
        payload["trades.csv"] = pd.DataFrame(
            [{"trade_date": "2026-01-05"}]
        )

    with pytest.raises(ValueError):
        cli._publish_research_package(output, "frozen-experiment", payload)

    assert not (output / "frozen-experiment").exists()
    assert any(path.name.endswith(".failure.json") for path in output.iterdir())


@pytest.mark.parametrize("failure_stage", ["csv_write", "json_write", "verify"])
def test_atomic_package_failure_never_exposes_a_final_experiment_directory(
    tmp_path, monkeypatch, failure_stage
):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")
    if failure_stage == "csv_write":
        original = cli._write_csv_artifact

        def fail_on_write(path, frame):
            raise OSError("synthetic CSV write failure")

        monkeypatch.setattr(cli, "_write_csv_artifact", fail_on_write)
    elif failure_stage == "json_write":
        original = cli._write_json_artifact

        def fail_on_write(path, value):
            raise OSError("synthetic JSON write failure")

        monkeypatch.setattr(cli, "_write_json_artifact", fail_on_write)
    else:
        original = cli._verify_research_package

        def fail_on_verification(*args, **kwargs):
            raise ValueError("synthetic verification failure")

        monkeypatch.setattr(cli, "_verify_research_package", fail_on_verification)

    with pytest.raises((OSError, ValueError), match="synthetic"):
        cli._publish_research_package(output, "frozen-experiment", payload)

    assert original is not None
    assert not (output / "frozen-experiment").exists()
    assert any(path.name.endswith(".failure.json") for path in output.iterdir())


def test_atomic_package_rejects_a_corrupted_existing_hash_without_overwrite(tmp_path):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")
    published = cli._publish_research_package(output, "frozen-experiment", payload)
    corrupted = published / "nav.csv"
    tampered = pd.read_csv(corrupted)
    tampered.loc[0, "nav"] = 999.0
    tampered.to_csv(corrupted, index=False, lineterminator="\n")

    with pytest.raises(ValueError, match="hash mismatch"):
        cli._publish_research_package(output, "frozen-experiment", payload)

    assert pd.read_csv(corrupted).loc[0, "nav"] == 999.0
    assert {item.name for item in published.iterdir()} == ARTIFACT_NAMES
    assert any(path.name.endswith(".failure.json") for path in output.iterdir())


def test_atomic_package_rejects_unreconciled_csv_even_with_valid_headers(tmp_path):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")
    payload["nav.csv"] = payload["nav.csv"].copy()
    payload["nav.csv"].loc[0, "nav"] = 999.0

    with pytest.raises(ValueError, match="reconciliation"):
        cli._publish_research_package(output, "frozen-experiment", payload)

    assert not (output / "frozen-experiment").exists()


def test_atomic_package_rejects_incomplete_portable_manifest(tmp_path):
    output = tmp_path / "validation"
    payload = _package_payload("frozen-experiment")
    del payload["research_manifest.json"]["fixed_universe_disclosure"]

    with pytest.raises(ValueError, match="manifest"):
        cli._publish_research_package(output, "frozen-experiment", payload)

    assert not (output / "frozen-experiment").exists()


def _update_manifest_hash(package: Path, artifact_name: str) -> None:
    manifest_path = package / "research_manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["package_artifact_sha256"][artifact_name] = cli.file_sha256(
        package / artifact_name
    )
    manifest_path.write_text(
        json.dumps(manifest, sort_keys=True, separators=(",", ":")),
        encoding="utf-8",
    )


def test_package_verifier_rejects_duplicate_json_keys_even_when_hash_is_updated(tmp_path):
    output = tmp_path / "validation"
    published = cli._publish_research_package(
        output, "frozen-experiment", _package_payload("frozen-experiment")
    )
    report_path = published / "portfolio_report.json"
    report_path.write_text(
        "{" 
        '\"metric_scope\":\"forged\",'
        '\"metric_scope\":\"realized_portfolio_path\",'
        '\"universe_method\":\"fixed_current_ivv_intersect_canonical_catalog\",'
        '\"point_in_time_membership\":false,'
        '\"survivorship_bias_warning\":true,'
        '\"catalog_release_id\":\"catalog-2026-01\",'
        '\"forward_validation\":{\"snapshot_status\":{},\"snapshots\":[]},'
        '\"live_execution_authorized\":false'
        "}",
        encoding="utf-8",
    )
    _update_manifest_hash(published, "portfolio_report.json")

    with pytest.raises(ValueError, match="duplicate|invalid JSON"):
        cli._verify_research_package(published, "frozen-experiment")


def _concurrent_publish(monkeypatch, output: Path, payloads: list[dict[str, object]]):
    barrier = threading.Barrier(len(payloads), timeout=5)
    original_replace = Path.replace
    original_rename = cli.os.rename

    def synchronized_replace(source, destination):
        if Path(destination).name == "frozen-experiment":
            barrier.wait()
        return original_replace(source, destination)

    def synchronized_rename(source, destination):
        if Path(destination).name == "frozen-experiment":
            barrier.wait()
        return original_rename(source, destination)

    monkeypatch.setattr(Path, "replace", synchronized_replace)
    monkeypatch.setattr(cli.os, "rename", synchronized_rename)

    def publish(payload):
        try:
            return cli._publish_research_package(output, "frozen-experiment", payload)
        except Exception as exc:  # asserted as the public fail-closed outcome
            return exc

    with ThreadPoolExecutor(max_workers=len(payloads)) as executor:
        return list(executor.map(publish, payloads))


def test_concurrent_equal_packages_publish_idempotently_without_overwrite(tmp_path, monkeypatch):
    output = tmp_path / "validation"
    results = _concurrent_publish(
        monkeypatch,
        output,
        [_package_payload("frozen-experiment"), _package_payload("frozen-experiment")],
    )

    assert all(isinstance(result, Path) for result in results)
    assert {result.resolve() for result in results} == {
        (output / "frozen-experiment").resolve()
    }
    assert not any(path.is_dir() and path.name.endswith(".tmp") for path in output.iterdir())


def test_concurrent_different_packages_fail_closed_without_overwrite(tmp_path, monkeypatch):
    output = tmp_path / "validation"
    first = _package_payload("frozen-experiment")
    different = _package_payload("frozen-experiment")
    different["portfolio_report.json"]["universe_method"] = "different-universe"

    results = _concurrent_publish(monkeypatch, output, [first, different])

    successes = [result for result in results if isinstance(result, Path)]
    failures = [result for result in results if isinstance(result, Exception)]
    assert len(successes) == 1
    assert len(failures) == 1
    assert isinstance(failures[0], ValueError)
    assert "match" in str(failures[0]) or "different" in str(failures[0])
    final = successes[0]
    report = json.loads((final / "portfolio_report.json").read_text("utf-8"))
    assert report["universe_method"] in {
        "fixed_current_ivv_intersect_canonical_catalog",
        "different-universe",
    }
    assert {path.name for path in final.iterdir()} == ARTIFACT_NAMES
    assert not any(path.is_dir() and path.name.endswith(".tmp") for path in output.iterdir())


def test_existing_final_must_match_the_pending_package_bytes(tmp_path):
    output = tmp_path / "validation"
    first = _package_payload("frozen-experiment")
    published = cli._publish_research_package(output, "frozen-experiment", first)
    before = {path.name: path.read_bytes() for path in published.iterdir()}
    different = _package_payload("frozen-experiment")
    different["portfolio_report.json"]["universe_method"] = "different-universe"

    with pytest.raises(ValueError, match="match|different"):
        cli._publish_research_package(output, "frozen-experiment", different)

    assert {path.name: path.read_bytes() for path in published.iterdir()} == before


def _write_command_config(tmp_path: Path) -> tuple[Path, Path, Path, Path, Path]:
    catalog_manifest = tmp_path / "catalog-manifest.json"
    catalog_artifact = tmp_path / "catalog.parquet"
    ivv = tmp_path / "ivv.csv"
    prices = tmp_path / "prices.parquet"
    model = tmp_path / "model.joblib"
    for path, contents in (
        (catalog_manifest, b"{}"),
        (catalog_artifact, b"catalog"),
        (ivv, b"Symbol\nAAA\n"),
        (prices, b"prices"),
        (model, b"model"),
    ):
        path.write_bytes(contents)
    config = tmp_path / "config.yaml"
    config.write_text(
        "\n".join(
            [
                "project:",
                "  execution_enabled: false",
                "execution:",
                "  live_enabled: false",
                "data:",
                f"  raw_path: {prices.name}",
                f"  universe_path: {ivv.name}",
                "  benchmark: SPY",
                "model:",
                "  horizon_days: 18",
                "  top_primary: 3",
                f"  artifact_path: {model.name}",
                "  horizons:",
                "    '18':",
                f"      artifact_path: {model.name}",
                "portfolio_backtest:",
                "  initial_cash: 1000.0",
                "  horizon_days: 18",
                "  primary_top_k: 1",
                "  max_sector_weight: 1.0",
                "  max_adv_participation: 0.01",
                "  cost_scenarios_bps: [20.0, 40.0, 70.0]",
                "  slippage_bps: 0.0",
            ]
        ),
        encoding="utf-8",
    )
    return config, catalog_manifest, catalog_artifact, ivv, model


@pytest.mark.parametrize(
    ("requested_top", "effective_top_k"),
    [(None, 3), (5, 5)],
)
def test_portfolio_validate_top_k_is_consistent_in_snapshot_backtest_and_manifest(
    tmp_path, monkeypatch, requested_top, effective_top_k
):
    config, catalog_manifest, catalog_artifact, _ivv, model = _write_command_config(
        tmp_path
    )
    output = tmp_path / "validation"
    before_config = config.read_text("utf-8")
    dates = pd.bdate_range("2026-01-02", periods=3)
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": 100.0 + index,
                "Close": 100.0 + index,
                "AdjClose": 100.0 + index,
                "Volume": 10_000.0,
            }
            for index, date in enumerate(dates)
            for symbol in ("SPY", "AAA")
        ]
    )
    ranking = pd.DataFrame(
        {
            "Date": [dates[0]],
            "Symbol": ["AAA"],
            "model_rank": [1],
            "model_score": [0.9],
            "Name": ["A"],
            "Sector": ["Tech"],
        }
    )
    universe = pd.DataFrame({"Symbol": ["AAA"], "Sector": ["Tech"]})
    captured: dict[str, object] = {}
    snapshot = pd.DataFrame(
        {
            "experiment_id": ["placeholder"],
            "catalog_release_id": ["catalog-2026-01"],
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "entry_price": [101.0],
            "entry_price_source": ["next_session_open"],
            "entry_convention": ["next_session_open"],
            "cohort_id": ["cohort-2026-01-02"],
            "horizon_days": [18],
            "due_date": [None],
            "transaction_cost_bps": [40.0],
            "rejection_reason": [None],
            "settled": [False],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )
    summary = pd.DataFrame(
        {
            "experiment_id": ["placeholder"],
            "catalog_release_id": ["catalog-2026-01"],
            "signal_date": [dates[0].date().isoformat()],
            "entry_date": [dates[1].date().isoformat()],
            "cohort_id": ["cohort-2026-01-02"],
            "horizon_days": [18],
            "due_date": [None],
            "entry_convention": ["next_session_open"],
            "qualifying_entry_convention": [True],
            "settled": [False],
        }
    )
    monkeypatch.setattr(
        cli,
        "load_validated_prices",
        lambda settings: (prices.copy(), {"as_of": dates[-1].date().isoformat()}),
        raising=False,
    )
    monkeypatch.setattr(
        cli,
        "build_latest_ranking",
        lambda *args, **kwargs: ranking.copy(),
        raising=False,
    )
    monkeypatch.setattr(
        cli,
        "load_active_stock_catalog",
        lambda settings: SimpleNamespace(
            release_id="catalog-2026-01",
            artifact_path=catalog_artifact,
            artifact_sha256="a" * 64,
            manifest_path=catalog_manifest,
            stock_pool=universe.copy(),
        ),
        raising=False,
    )
    monkeypatch.setattr(cli, "load_universe", lambda settings: universe.copy(), raising=False)
    monkeypatch.setattr(
        cli,
        "build_active_model_universe",
        lambda *args, **kwargs: (
            universe.copy(),
            {
                "intersection_count": 1,
                "canonical_release_id": "catalog-2026-01",
                "universe_method": "ivv_intersect_canonical_catalog",
            },
        ),
        raising=False,
    )
    monkeypatch.setattr(
        cli,
        "load_model",
        lambda path: SimpleNamespace(
            feature_columns=["feature_a"],
            metadata={
                "test_ranking": {
                    "metric_scope": "predictive_cross_section",
                    "rank_ic_mean": 0.0,
                }
            },
        ),
        raising=False,
    )
    def prepared_snapshot(*args, **kwargs):
        captured["snapshot_top_n"] = kwargs["top_n"]
        return snapshot.copy()

    monkeypatch.setattr(cli, "prepare_snapshot", prepared_snapshot, raising=False)
    monkeypatch.setattr(
        cli,
        "evaluate_snapshot",
        lambda *args, **kwargs: (pd.DataFrame(), summary.copy()),
        raising=False,
    )
    monkeypatch.setattr(
        cli,
        "aggregate_status",
        lambda value: {"qualifying_snapshot_count": 0, "qualifying_cohort_count": 0},
        raising=False,
    )
    real_backtest = cli.run_portfolio_backtest

    def captured_backtest(ranking, prices, active_universe, portfolio_config):
        captured["primary_config"] = portfolio_config
        result = real_backtest(ranking, prices, active_universe, portfolio_config)
        captured["backtest_result"] = result
        return result

    monkeypatch.setattr(cli, "run_portfolio_backtest", captured_backtest, raising=False)
    monkeypatch.setattr(
        cli,
        "portfolio_report",
        lambda *args, **kwargs: {
            "metric_scope": "realized_portfolio_path",
            "benchmark_annualized_excess_return": 0.01,
            "sharpe_ratio": 0.1,
            "maximum_drawdown": -0.01,
            "point_in_time_membership": False,
            "survivorship_bias_warning": True,
        },
        raising=False,
    )
    def captured_cost_stress(ranking, prices, active_universe, portfolio_configs):
        captured["stress_configs"] = list(portfolio_configs)
        return {
            "metric_scope": "realized_portfolio_path_cost_stress",
            "cost_monotonicity_passed": True,
            "scenarios": [],
        }

    monkeypatch.setattr(cli, "cost_stress_report", captured_cost_stress, raising=False)

    command = [
        "--config",
        str(config),
        "portfolio-validate",
        "--model",
        str(model),
        "--output",
        str(output),
    ]
    if requested_top is not None:
        command.extend(["--top", str(requested_top)])

    first = cli.main(command)
    final = next(path for path in output.iterdir() if path.is_dir())
    before = {item.name: item.read_bytes() for item in final.iterdir()}
    repeated = cli.main(command)

    assert first == 0
    assert repeated == 0
    assert config.read_text("utf-8") == before_config
    assert {item.name for item in final.iterdir()} == ARTIFACT_NAMES
    assert {item.name: item.read_bytes() for item in final.iterdir()} == before
    decision = json.loads((final / "promotion_decision.json").read_text("utf-8"))
    assert decision["live_execution_authorized"] is False
    assert captured["snapshot_top_n"] == effective_top_k
    assert captured["primary_config"].top_k == effective_top_k
    assert captured["backtest_result"].diagnostics["top_k"] == effective_top_k
    assert [config.top_k for config in captured["stress_configs"]] == [
        effective_top_k,
        effective_top_k,
        effective_top_k,
    ]
    manifest = json.loads((final / "research_manifest.json").read_text("utf-8"))
    assert manifest["normalized_config"]["portfolio_backtest"]["effective_top_k"] == effective_top_k

    failed_output = tmp_path / "reconciliation-failure"
    monkeypatch.setattr(
        cli,
        "_reconciliation_evidence",
        lambda result: {"cash": False, "trades": False, "positions": False, "nav": False},
    )
    failed = cli.main(
        [
            "--config",
            str(config),
            "portfolio-validate",
            "--model",
            str(model),
            "--output",
            str(failed_output),
        ]
    )

    assert failed == 1
    assert not any(path.is_dir() for path in failed_output.iterdir())


@pytest.mark.parametrize("invalid_top_k", [True, 0, -1, 5.0, "5"])
def test_portfolio_validate_configs_reject_invalid_explicit_top_k(
    tmp_path, invalid_top_k
):
    config, *_ = _write_command_config(tmp_path)
    settings = cli._settings(SimpleNamespace(config=str(config)))
    before_values = deepcopy(settings.values)

    with pytest.raises(ValueError, match="top_k must be a positive built-in integer"):
        cli._portfolio_configs_for_validation(settings, 18, top_k=invalid_top_k)

    assert settings.values == before_values


def test_portfolio_validate_rejects_invalid_top_before_scoring_or_publication(
    tmp_path, monkeypatch
):
    config, *_model_inputs, model = _write_command_config(tmp_path)
    output = tmp_path / "validation"
    calls = {"ranking": 0, "publication": 0}

    def counted_ranking(*args, **kwargs):
        calls["ranking"] += 1
        raise AssertionError("invalid Top-K must not score")

    def counted_publication(*args, **kwargs):
        calls["publication"] += 1
        raise AssertionError("invalid Top-K must not publish")

    monkeypatch.setattr(cli, "build_latest_ranking", counted_ranking)
    monkeypatch.setattr(cli, "_publish_research_package", counted_publication)

    exit_code = cli.main(
        [
            "--config",
            str(config),
            "portfolio-validate",
            "--model",
            str(model),
            "--output",
            str(output),
            "--top",
            "0",
        ]
    )

    assert exit_code == 1
    assert calls == {"ranking": 0, "publication": 0}
    assert not output.exists()


def test_portfolio_validate_filters_forged_task8_rows_before_the_paper_gate(
    tmp_path, monkeypatch
):
    config, catalog_manifest, catalog_artifact, _ivv, model = _write_command_config(
        tmp_path
    )
    output = tmp_path / "validation"
    as_of = pd.Timestamp("2026-07-06")
    price_dates = [pd.Timestamp("2026-01-02"), pd.Timestamp("2026-01-05"), as_of]
    prices = pd.DataFrame(
        [
            {
                "Date": date,
                "Symbol": symbol,
                "Open": 100.0 + index,
                "Close": 100.0 + index,
                "AdjClose": 100.0 + index,
                "Volume": 10_000.0,
            }
            for index, date in enumerate(price_dates)
            for symbol in ("SPY", "AAA")
        ]
    )
    ranking = pd.DataFrame(
        {
            "Date": [price_dates[0]],
            "Symbol": ["AAA"],
            "model_rank": [1],
            "model_score": [0.9],
            "Name": ["A"],
            "Sector": ["Tech"],
        }
    )
    universe = pd.DataFrame({"Symbol": ["AAA"], "Sector": ["Tech"]})
    package = _package_payload("unused")
    result = PortfolioBacktestResult(
        trades=package["trades.csv"],
        positions=package["positions.csv"],
        nav=package["nav.csv"],
        diagnostics={"final_nav": 1001.0, "total_cost": 0.2},
    )
    snapshot = pd.DataFrame(
        {
            "experiment_id": ["placeholder"],
            "catalog_release_id": ["catalog-2026-01"],
            "signal_date": [price_dates[0].date().isoformat()],
            "entry_date": [price_dates[1].date().isoformat()],
            "entry_price": [101.0],
            "entry_price_source": ["next_session_open"],
            "entry_convention": ["next_session_open"],
            "cohort_id": ["cohort-a"],
            "horizon_days": [18],
            "due_date": [None],
            "transaction_cost_bps": [40.0],
            "rejection_reason": [None],
            "settled": [False],
            "model_rank": [1],
            "Symbol": ["AAA"],
            "model_score": [0.9],
            "is_top5": [True],
        }
    )
    entries = pd.bdate_range("2026-01-05", periods=90)
    forged_records = []
    for index, entry in enumerate(entries):
        record = {
            "experiment_id": "placeholder",
            "catalog_release_id": "catalog-2026-01",
            "cohort_id": f"cohort-{index}",
            "signal_date": (entry - pd.Timedelta(days=1)).date().isoformat(),
            "entry_date": entry.date().isoformat(),
            "due_date": (entry + pd.Timedelta(days=1)).date().isoformat(),
            "horizon_days": 18,
            "entry_price_source": "next_session_open",
            "entry_convention": "next_session_open",
            "qualifying_entry_convention": True,
            "transaction_cost_bps": 40.0,
            "settled": True,
        }
        if index < 30:
            record["entry_price_source"] = "same_close"
        elif index < 60:
            record["catalog_release_id"] = None
            record["cohort_id"] = None
        else:
            record["transaction_cost_bps"] = True
        forged_records.append(record)
    forged_summary = pd.DataFrame(forged_records)
    captured_prepare_kwargs: dict[str, object] = {}

    monkeypatch.setattr(
        cli,
        "load_validated_prices",
        lambda settings: (prices.copy(), {"as_of": as_of.date().isoformat()}),
    )
    monkeypatch.setattr(cli, "build_latest_ranking", lambda *args, **kwargs: ranking.copy())
    monkeypatch.setattr(
        cli,
        "load_active_stock_catalog",
        lambda settings: SimpleNamespace(
            release_id="catalog-2026-01",
            artifact_path=catalog_artifact,
            artifact_sha256="a" * 64,
            manifest_path=catalog_manifest,
            stock_pool=universe.copy(),
        ),
    )
    monkeypatch.setattr(cli, "load_universe", lambda settings: universe.copy())
    monkeypatch.setattr(
        cli,
        "build_active_model_universe",
        lambda *args, **kwargs: (
            universe.copy(),
            {
                "intersection_count": 1,
                "canonical_release_id": "catalog-2026-01",
                "universe_method": "ivv_intersect_canonical_catalog",
            },
        ),
    )
    monkeypatch.setattr(
        cli,
        "load_model",
        lambda path: SimpleNamespace(
            feature_columns=["feature_a"],
            metadata={
                "test_ranking": {
                    "metric_scope": "predictive_cross_section",
                    "rank_ic_mean": 0.03,
                }
            },
        ),
    )

    def prepared_snapshot(*args, **kwargs):
        captured_prepare_kwargs.update(kwargs)
        return snapshot.copy()

    monkeypatch.setattr(cli, "prepare_snapshot", prepared_snapshot)
    monkeypatch.setattr(
        cli,
        "evaluate_snapshot",
        lambda *args, **kwargs: (pd.DataFrame(), forged_summary.copy()),
    )
    monkeypatch.setattr(cli, "run_portfolio_backtest", lambda *args, **kwargs: result)
    monkeypatch.setattr(
        cli,
        "portfolio_report",
        lambda *args, **kwargs: {
            "metric_scope": "realized_portfolio_path",
            "universe_method": "fixed_current_ivv_intersect_canonical_catalog",
            "benchmark_annualized_excess_return": 0.01,
            "sharpe_ratio": 0.60,
            "maximum_drawdown": -0.01,
            "point_in_time_membership": False,
            "survivorship_bias_warning": True,
        },
    )
    monkeypatch.setattr(
        cli,
        "cost_stress_report",
        lambda *args, **kwargs: {
            "metric_scope": "realized_portfolio_path_cost_stress",
            "cost_monotonicity_passed": True,
            "scenarios": [],
        },
    )

    exit_code = cli.main(
        [
            "--config",
            str(config),
            "portfolio-validate",
            "--model",
            str(model),
            "--output",
            str(output),
        ]
    )

    final = next(path for path in output.iterdir() if path.is_dir())
    decision = json.loads((final / "promotion_decision.json").read_text("utf-8"))
    assert exit_code == 0
    assert captured_prepare_kwargs["benchmark"] == "SPY"
    assert decision["paper_gate"]["state"] == "paper_validating"
    assert decision["paper_gate"]["passed"] is False


def _historical_command_fixture(
    tmp_path: Path,
    monkeypatch,
    *,
    symbol_count: int = 2,
    max_sector_weight: float = 1.0,
    same_sector: bool = False,
):
    """Set up deterministic, bounded historical inputs without real data I/O."""
    config, catalog_manifest, catalog_artifact, _ivv, model = _write_command_config(
        tmp_path
    )
    if max_sector_weight != 1.0:
        config.write_text(
            config.read_text("utf-8").replace(
                "  max_sector_weight: 1.0",
                f"  max_sector_weight: {max_sector_weight}",
            ),
            encoding="utf-8",
        )

    symbols = (
        ["AAA", "BBB"]
        if symbol_count == 2
        else [f"S{index:03d}" for index in range(symbol_count)]
    )
    signal_dates = pd.bdate_range("2026-06-30", "2026-07-28")
    signal_dates = signal_dates[signal_dates != pd.Timestamp("2026-07-03")]
    settlement_dates = pd.bdate_range("2026-07-29", "2026-08-21")
    calendar = signal_dates.append(settlement_dates)
    assert signal_dates[0] == pd.Timestamp("2026-06-30")
    assert signal_dates[-1] == pd.Timestamp("2026-07-28")
    assert calendar[-1] == pd.Timestamp("2026-08-21")

    prices = pd.DataFrame(
        [
            {
                "Date": current_date,
                "Symbol": symbol,
                "Open": 100.0 + date_index * 0.1 + symbol_index,
                "Close": 100.2 + date_index * 0.1 + symbol_index,
                "AdjClose": 100.2 + date_index * 0.1 + symbol_index,
                "Volume": 1_000_000.0,
            }
            for date_index, current_date in enumerate(calendar)
            for symbol_index, symbol in enumerate(["SPY", *symbols])
        ]
    )
    universe = pd.DataFrame(
        {
            "Symbol": symbols,
            "Sector": [
                "Tech" if same_sector or index % 2 == 0 else "Finance"
                for index in range(len(symbols))
            ],
        }
    )
    ranking = pd.DataFrame(
        [
            {
                "Date": current_date,
                "Symbol": symbol,
                "model_score": float(len(symbols) - symbol_index),
                "target_rank": float(len(symbols) - symbol_index),
                "target_excess_return": 0.02 - symbol_index * 0.001,
                "target_outperform": 1.0 if symbol_index == 0 else 0.0,
                "Sector": universe.loc[symbol_index, "Sector"],
                "Name": f"Company {symbol}",
            }
            for current_date in signal_dates
            for symbol_index, symbol in enumerate(symbols)
        ]
    )
    captured: dict[str, object] = {}
    model_artifact = SimpleNamespace(
        feature_columns=["feature_a"],
        metadata={
            "horizon_days": 18,
            "production_train_end": "2026-06-29",
        },
    )

    monkeypatch.setattr(
        cli,
        "load_validated_prices",
        lambda settings: (prices.copy(deep=True), {"as_of": "2026-08-21"}),
        raising=False,
    )
    monkeypatch.setattr(cli, "load_model", lambda path: model_artifact, raising=False)
    monkeypatch.setattr(
        cli,
        "load_active_stock_catalog",
        lambda settings: SimpleNamespace(
            release_id="catalog-2026-01",
            artifact_path=catalog_artifact,
            artifact_sha256="a" * 64,
            manifest_path=catalog_manifest,
            stock_pool=universe.copy(deep=True),
        ),
        raising=False,
    )
    monkeypatch.setattr(
        cli, "load_universe", lambda settings: universe.copy(deep=True), raising=False
    )
    monkeypatch.setattr(
        cli,
        "build_active_model_universe",
        lambda *args, **kwargs: (
            universe.copy(deep=True),
            {
                "intersection_count": len(universe),
                "canonical_release_id": "catalog-2026-01",
                "universe_method": "ivv_intersect_canonical_catalog",
            },
        ),
        raising=False,
    )

    def captured_historical_ranking(settings, passed_prices, **kwargs):
        captured["ranking_prices"] = passed_prices.copy(deep=True)
        captured["ranking_kwargs"] = dict(kwargs)
        return ranking.copy(deep=True)

    monkeypatch.setattr(
        cli,
        "build_historical_ranking",
        captured_historical_ranking,
        raising=False,
    )
    real_backtest = cli.run_portfolio_backtest
    real_portfolio_report = cli.portfolio_report
    real_cost_stress = cli.cost_stress_report

    def captured_backtest(scores, passed_prices, active_universe, portfolio_config):
        captured["primary_scores"] = scores.copy(deep=True)
        captured["primary_prices"] = passed_prices.copy(deep=True)
        captured["primary_config"] = portfolio_config
        return real_backtest(scores, passed_prices, active_universe, portfolio_config)

    def captured_portfolio_report(result, benchmark, universe_metadata):
        captured["benchmark"] = benchmark.copy(deep=True)
        return real_portfolio_report(result, benchmark, universe_metadata)

    def captured_cost_stress(scores, passed_prices, active_universe, portfolio_configs):
        captured["stress_scores"] = scores.copy(deep=True)
        captured["stress_prices"] = passed_prices.copy(deep=True)
        captured["stress_configs"] = list(portfolio_configs)
        return real_cost_stress(scores, passed_prices, active_universe, portfolio_configs)

    monkeypatch.setattr(cli, "run_portfolio_backtest", captured_backtest, raising=False)
    monkeypatch.setattr(
        cli, "portfolio_report", captured_portfolio_report, raising=False
    )
    monkeypatch.setattr(cli, "cost_stress_report", captured_cost_stress, raising=False)
    return SimpleNamespace(
        config=config,
        model=model,
        prices=prices,
        ranking=ranking,
        universe=universe,
        model_artifact=model_artifact,
        captured=captured,
    )


def _historical_command_args(inputs, output: Path, *, top: int, start: str, end: str):
    return [
        "--config",
        str(inputs.config),
        "portfolio-evaluate-history",
        "--model",
        str(inputs.model),
        "--output",
        str(output),
        "--evaluation-start",
        start,
        "--evaluation-end",
        end,
        "--top",
        str(top),
    ]


def _historical_final_directory(output: Path) -> Path:
    return next(path for path in output.iterdir() if path.is_dir())


@pytest.mark.parametrize(
    "missing_option",
    ["--model", "--output", "--evaluation-start", "--evaluation-end", "--top"],
)
def test_portfolio_evaluate_history_parser_requires_every_explicit_input(missing_option):
    arguments = [
        "portfolio-evaluate-history",
        "--model",
        "model.joblib",
        "--output",
        "outputs/history",
        "--evaluation-start",
        "2026-06-30",
        "--evaluation-end",
        "2026-07-28",
        "--top",
        "5",
    ]
    index = arguments.index(missing_option)
    del arguments[index : index + 2]

    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(arguments)

    parsed = cli.build_parser().parse_args(
        [
            "portfolio-evaluate-history",
            "--model",
            "model.joblib",
            "--output",
            "outputs/history",
            "--evaluation-start",
            "2026-06-30",
            "--evaluation-end",
            "2026-07-28",
            "--top",
            "5",
        ]
    )
    assert parsed.handler is cli.command_portfolio_evaluate_history
    assert parsed.horizon == "18"
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(
            [
                "portfolio-evaluate-history",
                "--model",
                "model.joblib",
                "--output",
                "outputs/history",
                "--evaluation-start",
                "2026-06-30",
                "--evaluation-end",
                "2026-07-28",
                "--top",
                "5",
                "--horizon",
                "1",
            ]
        )


def test_historical_overlap_rejects_before_scoring_or_publication(tmp_path, monkeypatch):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "overlap"
    calls = {"scoring": 0, "publication": 0}

    def counted_ranking(*args, **kwargs):
        calls["scoring"] += 1
        raise AssertionError("training overlap must fail before historical scoring")

    def counted_publication(*args, **kwargs):
        calls["publication"] += 1
        raise AssertionError("training overlap must fail before publication")

    monkeypatch.setattr(cli, "build_historical_ranking", counted_ranking, raising=False)
    monkeypatch.setattr(cli, "_publish_research_package", counted_publication)

    exit_code = cli.main(
        _historical_command_args(
            inputs,
            output,
            top=2,
            start="2025-06-27",
            end="2026-06-29",
        )
    )

    assert exit_code == 1
    assert calls == {"scoring": 0, "publication": 0}
    assert not output.exists()


def test_historical_command_bounds_evidence_and_research_only_package(tmp_path, monkeypatch):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "history"
    before_config = inputs.config.read_text("utf-8")
    before_prices = inputs.prices.copy(deep=True)
    before_ranking = inputs.ranking.copy(deep=True)
    before_metadata = deepcopy(inputs.model_artifact.metadata)

    first = cli.main(
        _historical_command_args(
            inputs,
            output,
            top=2,
            start="2026-06-30",
            end="2026-07-28",
        )
    )
    published = _historical_final_directory(output)
    before_files = {item.name: item.read_bytes() for item in published.iterdir()}
    repeated = cli.main(
        _historical_command_args(
            inputs,
            output,
            top=2,
            start="2026-06-30",
            end="2026-07-28",
        )
    )

    assert first == repeated == 0
    assert {item.name for item in published.iterdir()} == ARTIFACT_NAMES
    assert {item.name: item.read_bytes() for item in published.iterdir()} == before_files
    for name in ("primary_prices", "stress_prices", "benchmark"):
        frame = inputs.captured[name]
        dates = pd.to_datetime(frame["Date"])
        assert dates.min() == pd.Timestamp("2026-06-30")
        assert dates.max() == pd.Timestamp("2026-08-21")
    assert inputs.captured["ranking_kwargs"] == {
        "evaluation_start": "2026-06-30",
        "evaluation_end": "2026-07-28",
        "horizon_days": 18,
    }
    assert inputs.captured["primary_config"].top_k == 2
    assert [config.top_k for config in inputs.captured["stress_configs"]] == [2, 2, 2]

    trades = pd.read_csv(published / "trades.csv")
    nav = pd.read_csv(published / "nav.csv")
    report = json.loads((published / "portfolio_report.json").read_text("utf-8"))
    decision = json.loads((published / "promotion_decision.json").read_text("utf-8"))
    manifest = json.loads((published / "research_manifest.json").read_text("utf-8"))
    entry_keys = {
        (row.cohort_id, row.Symbol)
        for row in trades.loc[trades["event"].eq("entry")].itertuples()
    }
    exit_keys = {
        (row.cohort_id, row.Symbol)
        for row in trades.loc[trades["event"].eq("exit")].itertuples()
    }
    settled_cohorts = {
        cohort_id
        for cohort_id in {key[0] for key in entry_keys}
        if {key for key in entry_keys if key[0] == cohort_id}.issubset(exit_keys)
    }
    assert entry_keys and entry_keys == exit_keys
    assert report["evaluation_mode"] == "historical_out_of_sample"
    assert report["evaluation_start"] == "2026-06-30"
    assert report["evaluation_end"] == "2026-07-28"
    assert report["settlement_end"] == "2026-08-21"
    assert report["production_train_end"] == "2026-06-29"
    assert report["filled_entry_count"] == int(trades["event"].eq("entry").sum())
    assert report["filled_exit_count"] == int(trades["event"].eq("exit").sum())
    assert report["rejected_order_count"] == int(trades["event"].eq("rejected").sum())
    assert report["settled_cohort_count"] == len(settled_cohorts)
    assert report["forward_validation"]["snapshots"] == []
    assert decision["paper_gate"]["passed"] is False
    assert decision["paper_gate"]["state"] == "paper_validating"
    assert report["live_execution_authorized"] is False
    assert decision["live_execution_authorized"] is False
    assert decision["research_only"] is True
    assert manifest["live_execution_authorized"] is False
    assert manifest["normalized_config"]["evaluation_mode"] == "historical_out_of_sample"
    assert manifest["normalized_config"]["portfolio_backtest"]["effective_top_k"] == 2
    nav_dates = pd.to_datetime(nav["date"])
    assert nav_dates.min() == pd.Timestamp("2026-06-30")
    assert nav_dates.max() == pd.Timestamp("2026-08-21")
    assert inputs.config.read_text("utf-8") == before_config
    pd.testing.assert_frame_equal(inputs.prices, before_prices)
    pd.testing.assert_frame_equal(inputs.ranking, before_ranking)
    assert inputs.model_artifact.metadata == before_metadata


def test_historical_top_k_binds_coverage_reports_backtests_and_identity(tmp_path, monkeypatch):
    inputs = _historical_command_fixture(tmp_path, monkeypatch, symbol_count=50)
    output = tmp_path / "history"
    covered_top_k: list[int] = []
    ranked_top_k: list[int] = []
    real_coverage = cli.validate_score_coverage
    real_ranking_report = cli.ranking_report

    def captured_coverage(scores, window, **kwargs):
        covered_top_k.append(kwargs["top_k"])
        return real_coverage(scores, window, **kwargs)

    def captured_ranking_report(scores, score_column, **kwargs):
        ranked_top_k.append(kwargs["top_k"])
        return real_ranking_report(scores, score_column, **kwargs)

    monkeypatch.setattr(cli, "validate_score_coverage", captured_coverage, raising=False)
    monkeypatch.setattr(cli, "ranking_report", captured_ranking_report, raising=False)
    for top_k in (5, 50):
        assert (
            cli.main(
                _historical_command_args(
                    inputs,
                    output,
                    top=top_k,
                    start="2026-06-30",
                    end="2026-07-28",
                )
            )
            == 0
        )

    packages = [path for path in output.iterdir() if path.is_dir()]
    manifests = [json.loads((path / "research_manifest.json").read_text("utf-8")) for path in packages]
    reports = [json.loads((path / "portfolio_report.json").read_text("utf-8")) for path in packages]
    assert covered_top_k == [5, 50]
    assert ranked_top_k == [5, 50]
    assert {manifest["experiment_id"] for manifest in manifests} == {path.name for path in packages}
    assert len({manifest["experiment_id"] for manifest in manifests}) == 2
    assert {
        manifest["normalized_config"]["portfolio_backtest"]["effective_top_k"]
        for manifest in manifests
    } == {5, 50}
    assert {report["effective_top_k"] for report in reports} == {5, 50}
    assert {report["backtest_diagnostics"]["top_k"] for report in reports} == {5, 50}
    assert all(
        [config.top_k for config in inputs.captured["stress_configs"]] == [50, 50, 50]
        for _ in [None]
    )


def _historical_fake_result(event: str) -> PortfolioBacktestResult:
    trades = pd.DataFrame(columns=TRADE_COLUMNS)
    if event == "entry_only":
        trades = pd.DataFrame(
            [
                {
                    "trade_date": "2026-07-01",
                    "signal_date": "2026-06-30",
                    "cohort_id": "2026-06-30",
                    "Symbol": "AAA",
                    "Sector": "Tech",
                    "event": "entry",
                    "intended_notional": 100.0,
                    "filled_notional": 100.0,
                    "quantity": 1.0,
                    "price": 100.0,
                    "cost": 0.2,
                    "participation": 0.001,
                    "holding_sessions": 1,
                    "rejection_reason": None,
                }
            ],
            columns=TRADE_COLUMNS,
        )
    nav = pd.DataFrame(
        [
            {
                "date": current_date,
                "cash": 1000.0,
                "market_value": 0.0,
                "nav": 1000.0,
                "gross_exposure": 0.0,
                "net_exposure": 0.0,
                "daily_return": 0.0,
            }
            for current_date in ("2026-06-30", "2026-08-21")
        ],
        columns=NAV_COLUMNS,
    )
    return PortfolioBacktestResult(
        trades=trades,
        positions=pd.DataFrame(columns=POSITION_COLUMNS),
        nav=nav,
        diagnostics={"top_k": 2, "horizon_days": 18, "final_nav": 1000.0},
    )


@pytest.mark.parametrize("failure", ["missing_scores", "too_few_names", "nonfinite_label"])
def test_historical_invalid_scores_do_not_publish(tmp_path, monkeypatch, failure):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / failure
    if failure == "missing_scores":
        inputs.ranking.drop(
            inputs.ranking.index[inputs.ranking["Date"].eq(pd.Timestamp("2026-07-14"))],
            inplace=True,
        )
    elif failure == "too_few_names":
        inputs.ranking.drop(
            inputs.ranking.index[inputs.ranking["Symbol"].eq("BBB")], inplace=True
        )
    else:
        inputs.ranking.loc[0, "target_excess_return"] = float("nan")

    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 1
    )
    assert not output.exists()


@pytest.mark.parametrize("failure", ["no_fills", "entry_only", "reconciliation"])
def test_historical_invalid_execution_evidence_does_not_publish(
    tmp_path, monkeypatch, failure
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / failure
    if failure in {"no_fills", "entry_only"}:
        fake_result = _historical_fake_result(
            "empty" if failure == "no_fills" else "entry_only"
        )
        monkeypatch.setattr(
            cli, "run_portfolio_backtest", lambda *args, **kwargs: fake_result
        )
        monkeypatch.setattr(
            cli,
            "cost_stress_report",
            lambda *args, **kwargs: {
                "metric_scope": "realized_portfolio_path_cost_stress",
                "cost_monotonicity_passed": True,
                "scenarios": [],
            },
        )
    else:
        monkeypatch.setattr(
            cli,
            "_reconciliation_evidence",
            lambda *args, **kwargs: {
                "cash": False,
                "trades": False,
                "positions": False,
                "nav": False,
            },
        )

    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 1
    )
    assert not output.exists()


def test_historical_execution_evidence_counts_partial_fills_and_settled_cohorts():
    trades = pd.DataFrame(
        [
            {"cohort_id": "2026-06-30", "Symbol": "AAA", "event": "entry", "filled_notional": 50.0},
            {"cohort_id": "2026-06-30", "Symbol": "AAA", "event": "exit", "filled_notional": 51.0},
            {"cohort_id": "2026-06-30", "Symbol": "BBB", "event": "entry", "filled_notional": 100.0},
            {"cohort_id": "2026-06-30", "Symbol": "BBB", "event": "exit", "filled_notional": 101.0},
            {"cohort_id": "2026-07-01", "Symbol": "AAA", "event": "entry", "filled_notional": 100.0},
            {"cohort_id": "2026-07-01", "Symbol": "AAA", "event": "exit", "filled_notional": 102.0},
            {"cohort_id": "2026-07-01", "Symbol": "BBB", "event": "rejected", "filled_notional": 0.0},
        ]
    )

    evidence = cli._historical_execution_evidence(trades)

    assert evidence["filled_entry_count"] == 3
    assert evidence["filled_exit_count"] == 3
    assert evidence["rejected_order_count"] == 1
    assert evidence["settled_cohort_count"] == 2
    assert evidence["unmatched_entry_count"] == 0
    assert evidence["publishable"] is True


@pytest.mark.parametrize("tamper", ["top_k", "date", "mode", "identity"])
def test_historical_package_verifier_rejects_tampered_cross_fields(
    tmp_path, monkeypatch, tamper
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / tamper
    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )
    package = _historical_final_directory(output)
    report_path = package / "portfolio_report.json"
    report = json.loads(report_path.read_text("utf-8"))
    manifest_path = package / "research_manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    if tamper == "top_k":
        report["effective_top_k"] = 3
        report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
        _update_manifest_hash(package, "portfolio_report.json")
    elif tamper == "date":
        report["evaluation_start"] = "2026-07-01"
        report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
        _update_manifest_hash(package, "portfolio_report.json")
    elif tamper == "mode":
        report["evaluation_mode"] = "latest"
        report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
        _update_manifest_hash(package, "portfolio_report.json")
    else:
        manifest["normalized_config"]["model"]["top_primary"] = 999
        manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")

    with pytest.raises(ValueError):
        cli._verify_research_package(package, package.name)


def _rewrite_historical_cost_scenarios(package: Path, costs: list[float]) -> str:
    """Rewrite history cost scenarios while preserving package hash integrity."""
    stress_path = package / "cost_stress.json"
    stress = json.loads(stress_path.read_text("utf-8"))
    source_scenarios = list(stress["scenarios"])
    rewritten_scenarios = []
    for index, cost in enumerate(costs):
        scenario = deepcopy(source_scenarios[min(index, len(source_scenarios) - 1)])
        scenario["scenario_index"] = index
        scenario["label"] = f"tampered_{index}"
        scenario["round_trip_cost_bps"] = float(cost)
        scenario["cost_assumptions"]["round_trip_cost_bps"] = float(cost)
        rewritten_scenarios.append(scenario)
    stress["scenarios"] = rewritten_scenarios
    stress_path.write_text(json.dumps(stress, sort_keys=True), encoding="utf-8")
    _update_manifest_hash(package, "cost_stress.json")

    manifest_path = package / "research_manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["normalized_config"]["cost_scenarios_bps"] = list(costs)
    manifest["cost_scenarios_bps"] = list(costs)
    manifest["experiment_id"] = cli._historical_manifest_identity(manifest)
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
    return str(manifest["experiment_id"])


def test_historical_round1_paper_gate_receives_no_realized_metric_values(
    tmp_path, monkeypatch
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "paper-gate"
    captured_forward: dict[str, object] = {}
    fixture_portfolio_report = cli.portfolio_report
    real_evaluate_paper_gate = cli.evaluate_paper_gate

    def fixed_realized_report(*args, **kwargs):
        report = fixture_portfolio_report(*args, **kwargs)
        report.update(
            {
                "benchmark_annualized_excess_return": 0.123,
                "sharpe_ratio": 1.234,
                "maximum_drawdown": -0.111,
            }
        )
        return report

    def capture_paper_gate(forward_report, gate_config):
        captured_forward.update(deepcopy(forward_report))
        return real_evaluate_paper_gate(forward_report, gate_config)

    monkeypatch.setattr(cli, "portfolio_report", fixed_realized_report)
    monkeypatch.setattr(cli, "evaluate_paper_gate", capture_paper_gate)

    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )

    assert captured_forward["snapshots"] == []
    assert captured_forward["portfolio_excess_return_after_realized_costs"] is None
    assert captured_forward["sharpe_ratio"] is None
    assert captured_forward["maximum_drawdown"] is None

    report = json.loads(
        (_historical_final_directory(output) / "portfolio_report.json").read_text("utf-8")
    )
    assert report["benchmark_annualized_excess_return"] == pytest.approx(0.123)
    assert report["sharpe_ratio"] == pytest.approx(1.234)
    assert report["maximum_drawdown"] == pytest.approx(-0.111)


def test_historical_round1_package_verifier_rejects_snapshot_status(
    tmp_path, monkeypatch
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "snapshot-status"
    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )
    package = _historical_final_directory(output)

    report_path = package / "portfolio_report.json"
    report = json.loads(report_path.read_text("utf-8"))
    report["forward_validation"]["snapshot_status"] = {"forged": "future"}
    report_path.write_text(json.dumps(report, sort_keys=True), encoding="utf-8")
    _update_manifest_hash(package, "portfolio_report.json")
    manifest = json.loads((package / "research_manifest.json").read_text("utf-8"))

    with pytest.raises(ValueError, match="snapshot status"):
        cli._verify_research_package(package, manifest["experiment_id"])


@pytest.mark.parametrize(
    ("costs", "case"),
    [
        ([20.0, 40.0, 70.0, 70.0], "duplicate"),
        ([10.0, 20.0, 40.0, 70.0], "extra"),
        ([20.0, 40.0, 60.0], "missing"),
    ],
)
def test_historical_round1_package_verifier_rejects_invalid_cost_sets(
    tmp_path, monkeypatch, costs, case
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / case
    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )
    package = _historical_final_directory(output)
    experiment_id = _rewrite_historical_cost_scenarios(package, costs)

    with pytest.raises(ValueError, match="cost"):
        cli._verify_research_package(package, experiment_id)


def test_historical_round1_package_verifier_rejects_primary_cost_mismatch(
    tmp_path, monkeypatch
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "primary-cost"
    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )
    package = _historical_final_directory(output)

    manifest_path = package / "research_manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8"))
    manifest["normalized_config"]["portfolio_backtest"]["round_trip_cost_bps"] = 20.0
    manifest["experiment_id"] = cli._historical_manifest_identity(manifest)
    manifest_path.write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")

    with pytest.raises(ValueError, match="primary.*cost"):
        cli._verify_research_package(package, manifest["experiment_id"])


def test_historical_round2_excludes_foreign_holiday_from_execution_calendar(
    tmp_path, monkeypatch
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "foreign-calendar"
    holiday = pd.Timestamp("2026-07-03")
    foreign_rows = [
        {
            "Date": holiday,
            "Symbol": "^HSI",
            "Open": 20_000.0,
            "Close": 20_100.0,
            "AdjClose": 20_100.0,
            "Volume": 1_000_000.0,
        },
        {
            "Date": pd.Timestamp("2026-07-06"),
            "Symbol": "^HSI",
            "Open": 20_100.0,
            "Close": 20_200.0,
            "AdjClose": 20_200.0,
            "Volume": 1_000_000.0,
        },
    ]
    for row in foreign_rows:
        inputs.prices.loc[len(inputs.prices)] = row

    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 0
    )

    allowed_symbols = {"SPY", *inputs.universe["Symbol"]}
    for name in ("primary_prices", "stress_prices"):
        execution_prices = inputs.captured[name]
        assert set(execution_prices["Symbol"]) == allowed_symbols
        assert holiday not in set(pd.to_datetime(execution_prices["Date"]))
        assert pd.to_datetime(execution_prices["Date"]).max() == pd.Timestamp(
            "2026-08-21"
        )

    package = _historical_final_directory(output)
    trades = pd.read_csv(package / "trades.csv")
    nav = pd.read_csv(package / "nav.csv")
    positions = pd.read_csv(package / "positions.csv")
    assert holiday not in set(pd.to_datetime(nav["date"]))
    assert holiday not in set(pd.to_datetime(positions["date"]))
    assert set(
        trades.loc[
            (trades["cohort_id"] == "2026-06-30") & trades["event"].eq("exit"),
            "trade_date",
        ]
    ) == {"2026-07-27"}
    assert set(
        trades.loc[
            (trades["cohort_id"] == "2026-07-28") & trades["event"].eq("exit"),
            "trade_date",
        ]
    ) == {"2026-08-21"}
    assert set(
        trades.loc[trades["cohort_id"].eq("2026-06-30"), "holding_sessions"]
    ) == {1, 18}


def test_historical_round2_rejects_missing_eligible_mark_on_benchmark_session(
    tmp_path, monkeypatch, capsys
):
    inputs = _historical_command_fixture(tmp_path, monkeypatch)
    output = tmp_path / "missing-genuine-mark"
    genuine_session = pd.Timestamp("2026-07-06")
    inputs.prices.loc[
        inputs.prices["Date"].eq(genuine_session)
        & inputs.prices["Symbol"].eq("AAA"),
        "Close",
    ] = float("nan")

    assert (
        cli.main(
            _historical_command_args(
                inputs,
                output,
                top=2,
                start="2026-06-30",
                end="2026-07-28",
            )
        )
        == 1
    )

    assert "missing/non-finite/non-positive mark Close for AAA on 2026-07-06" in (
        capsys.readouterr().err
    )
    assert not output.exists()
