from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from pulsestock.config import Settings
from pulsestock.model import ModelArtifact
from pulsestock.stock_catalog_runtime import ActiveStockCatalog
import pulsestock.pipeline as pipeline
from pulsestock.news.workflow_primitives import canonical_sha256


def _catalog() -> ActiveStockCatalog:
    return ActiveStockCatalog(
        release_id="canonical-2026-08-23",
        observed_at_utc=pd.Timestamp("2026-08-23T12:34:56+00:00"),
        stock_pool=pd.DataFrame(
            {
                "Symbol": ["AAA"],
                "CanBuy": [True],
                "IssuerId": ["issuer-aaa"],
                "CIK": ["cik-aaa"],
                "IdentityStatus": ["SEC_VERIFIED"],
                "NasdaqSector": ["Canonical Technology"],
                "NasdaqIndustry": ["Canonical Software"],
                "SecurityType": ["COMMON_STOCK"],
            }
        ),
        artifact_path=Path("catalog.parquet"),
        artifact_sha256="0" * 64,
        manifest_path=Path("manifest.json"),
    )


def _ivv() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "UniverseRank": [1, 2],
            "Symbol": ["AAA", "IVV_EXCLUDED"],
            "Name": ["IVV Alpha", "IVV excluded"],
            "Sector": ["Technology", "Energy"],
            "Weight": [3.0, 1.0],
        }
    )


def _settings(tmp_path, *, binance_enabled: bool = False) -> Settings:
    return Settings(
        root=tmp_path,
        values={
            "data": {
                "benchmark": "SPY",
                "exclude_from_ranking": [],
            },
            "model": {
                "horizon_days": 18,
                "artifact_path": "artifacts/model.joblib",
                "regression_weight": 0.5,
                "probability_weight": 0.5,
                "top_primary": 10,
                "max_sector_weight": 0.40,
                "require_validated_model_for_trade": True,
                "minimum_validation_rank_ic": 0.0,
                "minimum_validation_net_excess_return": 0.0,
            },
            "chronos": {},
            "research_features": {"enabled": False},
            "binance_stocks": {
                "enabled": binance_enabled,
                "require_buyable_pool": False,
            },
        },
    )


def _install_active_universe(monkeypatch) -> None:
    monkeypatch.setattr(pipeline, "load_universe", lambda _: _ivv())
    monkeypatch.setattr(
        pipeline,
        "load_active_stock_catalog",
        lambda _: _catalog(),
        raising=False,
    )


def test_build_training_dataset_excludes_direct_noncanonical_price_symbols(monkeypatch, tmp_path):
    """Fails if raw-only rows passed by a caller can become training rows."""
    _install_active_universe(monkeypatch)
    observed_prices: list[pd.DataFrame] = []

    def fake_features(prices, **_):
        observed_prices.append(prices.copy())
        return prices

    monkeypatch.setattr(pipeline, "build_feature_frame", fake_features)
    monkeypatch.setattr(pipeline, "training_rows", lambda frame, benchmark: frame)
    prices = pd.DataFrame(
        {
            "Symbol": ["AAA", "SPY", "RAW_ONLY"],
            "Date": pd.to_datetime(["2026-08-20", "2026-08-20", "2026-08-20"]),
        }
    )

    result = pipeline.build_training_dataset(_settings(tmp_path), prices)

    assert observed_prices[0]["Symbol"].tolist() == ["AAA", "SPY"]
    assert result["Symbol"].tolist() == ["AAA"]
    assert result.attrs["model_universe_diagnostics"]["intersection_count"] == 1


def test_build_latest_ranking_filters_to_canonical_symbols_and_merges_metadata(monkeypatch, tmp_path):
    """Fails if a raw-only latest row is scored or canonical identity is omitted."""
    _install_active_universe(monkeypatch)
    observed_prices: list[pd.DataFrame] = []
    monkeypatch.setattr(
        pipeline,
        "build_feature_frame",
        lambda prices, **_: observed_prices.append(prices.copy()) or prices,
    )
    monkeypatch.setattr(pipeline, "latest_feature_rows", lambda frame, benchmark: frame)
    monkeypatch.setattr(
        pipeline,
        "load_model",
        lambda _: ModelArtifact(
            regressor=object(),
            classifier=object(),
            feature_columns=[],
            metadata={"horizon_days": 18, "test_ranking": {"rank_ic_mean": 0.1, "top_k_net_excess_return_after_cost": 0.1}},
        ),
    )
    monkeypatch.setattr(
        pipeline,
        "score_rows",
        lambda rows, artifact, **_: rows.assign(model_score=[0.8] * len(rows), model_rank=range(1, len(rows) + 1)),
    )
    prices = pd.DataFrame(
        {
            "Symbol": ["AAA", "SPY", "RAW_ONLY"],
            "Date": pd.to_datetime(["2026-08-20", "2026-08-20", "2026-08-20"]),
        }
    )

    result = pipeline.build_latest_ranking(
        _settings(tmp_path), prices, with_overlays=False
    )

    assert observed_prices[0]["Symbol"].tolist() == ["AAA", "SPY"]
    assert result["Symbol"].tolist() == ["AAA"]
    assert result.loc[0, "Name"] == "IVV Alpha"
    assert result.loc[0, "Sector"] == "Technology"
    assert result.loc[0, "Weight"] == 3.0
    assert result.loc[0, "IssuerId"] == "issuer-aaa"
    assert bool(result.loc[0, "CanBuy"]) is True
    assert result.loc[0, "canonical_release_id"] == "canonical-2026-08-23"
    assert result.loc[0, "catalog_observed_at_utc"] == "2026-08-23T12:34:56+00:00"


def test_build_latest_ranking_keeps_canonical_symbol_but_blocks_raw_nonbuyable_status(monkeypatch, tmp_path):
    """Fails if a false latest raw CanBuy value cannot block a canonical ranking."""
    _install_active_universe(monkeypatch)
    monkeypatch.setattr(pipeline, "build_feature_frame", lambda prices, **_: prices)
    monkeypatch.setattr(pipeline, "latest_feature_rows", lambda frame, benchmark: frame)
    monkeypatch.setattr(
        pipeline,
        "load_model",
        lambda _: ModelArtifact(
            regressor=object(),
            classifier=object(),
            feature_columns=[],
            metadata={"horizon_days": 18, "test_ranking": {"rank_ic_mean": 0.1, "top_k_net_excess_return_after_cost": 0.1}},
        ),
    )
    monkeypatch.setattr(
        pipeline,
        "score_rows",
        lambda rows, artifact, **_: rows.assign(model_score=[0.8], model_rank=[1]),
    )
    monkeypatch.setattr(
        pipeline,
        "load_binance_stock_pool",
        lambda _: pd.DataFrame(
            {
                "Symbol": ["AAA"],
                "BinanceProduct": ["EQ_AAA"],
                "Tradability": ["BUY_SELL"],
                "CanBuy": [False],
                "CanSell": [True],
                "MinQuantity": [0.01],
                "QuantityStep": [0.01],
                "MinNotional": [5.0],
                "Sessions": ["REGULAR"],
                "BinanceUrl": ["https://example.test/AAA"],
                "PoolUpdatedAtUtc": ["2026-08-23T12:34:56+00:00"],
            }
        ),
    )
    prices = pd.DataFrame(
        {"Symbol": ["AAA"], "Date": pd.to_datetime(["2026-08-20"])}
    )

    result = pipeline.build_latest_ranking(
        _settings(tmp_path, binance_enabled=True), prices, with_overlays=False
    )

    assert result["Symbol"].tolist() == ["AAA"]
    assert bool(result.loc[0, "BinanceCanBuy"]) is False
    assert bool(result.loc[0, "trade_allowed"]) is False


class _HistoricalRegressor:
    def predict(self, frame: pd.DataFrame) -> np.ndarray:
        return frame["feature_a"].to_numpy(dtype=float)


class _HistoricalClassifier:
    def predict_proba(self, frame: pd.DataFrame) -> np.ndarray:
        probability = frame["feature_b"].to_numpy(dtype=float)
        return np.column_stack([1.0 - probability, probability])


def _historical_artifact(horizon_days: int = 18) -> ModelArtifact:
    return ModelArtifact(
        regressor=_HistoricalRegressor(),
        classifier=_HistoricalClassifier(),
        feature_columns=["feature_a", "feature_b"],
        metadata={
            "horizon_days": horizon_days,
            "test_ranking": {
                "rank_ic_mean": 0.12,
                "top_k_net_excess_return_after_cost": 0.03,
            },
            "trained_at_utc": "2026-01-01T00:00:00+00:00",
        },
    )


def _historical_catalog() -> ActiveStockCatalog:
    symbols = ["AAA", "BBB", "CCC", "CANONICAL_ONLY"]
    return ActiveStockCatalog(
        release_id="historical-canonical-2026-08-23",
        observed_at_utc=pd.Timestamp("2026-08-23T12:34:56+00:00"),
        stock_pool=pd.DataFrame(
            {
                "Symbol": symbols,
                "CanBuy": [True, True, True, True],
                "IssuerId": [f"issuer-{symbol.lower()}" for symbol in symbols],
                "CIK": [f"cik-{symbol.lower()}" for symbol in symbols],
                "IdentityStatus": ["SEC_VERIFIED"] * len(symbols),
                "NasdaqSector": ["Canonical Technology"] * len(symbols),
                "NasdaqIndustry": ["Canonical Software"] * len(symbols),
                "SecurityType": ["COMMON_STOCK"] * len(symbols),
            }
        ),
        artifact_path=Path("historical-catalog.parquet"),
        artifact_sha256="1" * 64,
        manifest_path=Path("historical-manifest.json"),
    )


def _historical_ivv() -> pd.DataFrame:
    symbols = ["AAA", "BBB", "CCC", "IVV_EXCLUDED"]
    return pd.DataFrame(
        {
            "UniverseRank": [1, 2, 3, 4],
            "Symbol": symbols,
            "Name": ["Alpha", "Beta", "Configured excluded", "IVV only"],
            "Sector": ["Technology", "Financials", "Energy", "Utilities"],
            "Weight": [4.0, 3.0, 2.0, 1.0],
        }
    )


def _historical_settings(tmp_path) -> Settings:
    settings = _settings(tmp_path, binance_enabled=True)
    settings.values["data"]["exclude_from_ranking"] = ["CCC"]
    return settings


def _historical_prices() -> pd.DataFrame:
    symbols = ["AAA", "BBB", "CCC", "IVV_EXCLUDED", "RAW_ONLY", "SPY"]
    return pd.DataFrame(
        {
            "Date": pd.to_datetime(["2025-12-31"] * len(symbols)),
            "Symbol": symbols,
            "Close": [10.0, 20.0, 30.0, 40.0, 50.0, 60.0],
        }
    )


def _historical_features() -> pd.DataFrame:
    rows: list[dict[str, object]] = []
    symbols = ["AAA", "BBB", "CCC", "IVV_EXCLUDED", "RAW_ONLY", "SPY"]
    dates = pd.to_datetime(
        ["2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07"]
    )
    date_scale = [0.1, 1.0, 10.0, 100.0]
    for date, scale in zip(dates, date_scale):
        for offset, symbol in enumerate(symbols):
            target = np.nan if date == pd.Timestamp("2026-01-07") else offset / 10
            rows.append(
                {
                    "Date": date,
                    "Symbol": symbol,
                    "feature_a": scale * (offset + 1),
                    "feature_b": 0.1 * (offset + 1),
                    "forward_return": target,
                    "benchmark_forward_return": target,
                    "target_excess_return": target,
                    "target_rank": target,
                    "target_outperform": target,
                }
            )
    return pd.DataFrame(rows)


def _install_historical_dependencies(
    monkeypatch,
    *,
    artifact_horizon: int = 18,
) -> list[pd.DataFrame]:
    monkeypatch.setattr(pipeline, "load_universe", lambda _: _historical_ivv())
    monkeypatch.setattr(
        pipeline,
        "load_active_stock_catalog",
        lambda _: _historical_catalog(),
        raising=False,
    )
    observed_feature_prices: list[pd.DataFrame] = []

    def fake_feature_frame(prices, **_):
        observed_feature_prices.append(prices.copy(deep=True))
        return _historical_features()

    monkeypatch.setattr(pipeline, "build_feature_frame", fake_feature_frame)
    monkeypatch.setattr(
        pipeline,
        "load_model",
        lambda _: _historical_artifact(artifact_horizon),
    )

    def forbidden(*_, **__):
        raise AssertionError("historical ranking called an excluded dependency")

    for name in (
        "load_binance_stock_pool",
        "merge_binance_stock_pool",
        "forecast_candidates",
        "blend_chronos",
        "apply_market_overlays",
        "latest_feature_rows",
        "apply_primary_sector_cap",
    ):
        monkeypatch.setattr(pipeline, name, forbidden)
    return observed_feature_prices


def test_build_historical_ranking_uses_exact_sessions_and_authoritative_universe(
    monkeypatch,
    tmp_path,
):
    """Fails if the interval, universe, labels, metadata, or caller input drift."""
    observed_prices = _install_historical_dependencies(monkeypatch)
    prices = _historical_prices()
    expected_prices = prices.copy(deep=True)
    settings = _historical_settings(tmp_path)
    expected_settings = {
        section: dict(values) for section, values in settings.values.items()
    }

    result = pipeline.build_historical_ranking(
        settings,
        prices,
        evaluation_start="2026-01-05",
        evaluation_end="2026-01-07",
        horizon_days=18,
    )

    assert observed_prices[0]["Symbol"].tolist() == ["AAA", "BBB", "CCC", "SPY"]
    assert result["Date"].drop_duplicates().tolist() == pd.to_datetime(
        ["2026-01-05", "2026-01-06", "2026-01-07"]
    ).tolist()
    assert set(result["Symbol"]) == {"AAA", "BBB"}
    assert len(result) == 6
    assert not result.duplicated(["Date", "Symbol"]).any()
    assert result[["feature_a", "feature_b", "model_score", "model_rank"]].notna().all().all()
    assert result.loc[
        result["Date"].eq(pd.Timestamp("2026-01-07")),
        ["forward_return", "benchmark_forward_return", "target_excess_return"],
    ].isna().all().all()
    assert result.loc[result["Symbol"].eq("AAA"), "Name"].eq("Alpha").all()
    assert result.loc[result["Symbol"].eq("BBB"), "IssuerId"].eq("issuer-bbb").all()
    assert result["canonical_release_id"].eq(
        "historical-canonical-2026-08-23"
    ).all()
    assert result["catalog_observed_at_utc"].eq(
        "2026-08-23T12:34:56+00:00"
    ).all()
    assert result.attrs["model_universe_diagnostics"]["intersection_count"] == 3
    assert result.attrs["model_universe_diagnostics"]["excluded_ivv_symbols"] == [
        "IVV_EXCLUDED"
    ]
    pd.testing.assert_frame_equal(prices, expected_prices)
    assert settings.values == expected_settings


def test_build_historical_ranking_keeps_signal_date_prefix_invariant(
    monkeypatch,
    tmp_path,
):
    """Fails if adding later evaluation dates rescales an earlier daily score."""
    _install_historical_dependencies(monkeypatch)
    prices = _historical_prices()
    settings = _historical_settings(tmp_path)

    short = pipeline.build_historical_ranking(
        settings,
        prices,
        evaluation_start="2026-01-05",
        evaluation_end="2026-01-06",
    )
    extended = pipeline.build_historical_ranking(
        settings,
        prices,
        evaluation_start="2026-01-05",
        evaluation_end="2026-01-07",
    )
    evidence_columns = [
        "Date",
        "Symbol",
        "feature_a",
        "feature_b",
        "predicted_rank",
        "outperform_probability",
        "regression_percentile",
        "probability_percentile",
        "base_score",
        "model_score",
        "model_rank",
    ]

    pd.testing.assert_frame_equal(
        short.loc[
            short["Date"].eq(pd.Timestamp("2026-01-05")), evidence_columns
        ].reset_index(drop=True),
        extended.loc[
            extended["Date"].eq(pd.Timestamp("2026-01-05")), evidence_columns
        ].reset_index(drop=True),
    )


def test_build_historical_ranking_rejects_mismatched_artifact_horizon(
    monkeypatch,
    tmp_path,
):
    """Fails if scores can be labeled with a horizon the artifact did not learn."""
    _install_historical_dependencies(monkeypatch, artifact_horizon=5)

    with pytest.raises(ValueError, match="artifact horizon is 5.*18"):
        pipeline.build_historical_ranking(
            _historical_settings(tmp_path),
            _historical_prices(),
            evaluation_start="2026-01-05",
            evaluation_end="2026-01-07",
            horizon_days=18,
        )


@pytest.mark.parametrize(
    ("evaluation_start", "evaluation_end", "message"),
    [
        ("2026-1-05", "2026-01-07", "YYYY-MM-DD"),
        ("2026-01-05T00:00:00", "2026-01-07", "YYYY-MM-DD"),
        ("2026-01-07", "2026-01-05", "evaluation_end"),
    ],
)
def test_build_historical_ranking_requires_strict_ordered_iso_bounds(
    monkeypatch,
    tmp_path,
    evaluation_start,
    evaluation_end,
    message,
):
    """Fails if malformed or reversed evaluation intervals are accepted."""
    _install_historical_dependencies(monkeypatch)

    with pytest.raises(ValueError, match=message):
        pipeline.build_historical_ranking(
            _historical_settings(tmp_path),
            _historical_prices(),
            evaluation_start=evaluation_start,
            evaluation_end=evaluation_end,
        )


# U07 ranking-input contract fixtures are deliberately synthetic.  The
# production change that should make these fail is accepting a mutable,
# reordered, or temporally invalid formal ranking input.
def _ranking_input_mapping(
    *,
    active_symbol: str = "AAA",
    universe_source_symbol: str = "AAA",
    cutoff: datetime = datetime(2026, 8, 21, 20, tzinfo=timezone.utc),
    active_price_status: str = "COMPLETE",
) -> dict[str, object]:
    feature_columns = ["feature_a", "feature_b"]
    source_rows = [
        {
            "universe_rank": 1,
            "symbol": universe_source_symbol,
            "name": "Synthetic Alpha",
            "sector": "Technology",
            "weight": 3.0,
        }
    ]
    universe_rows = [
        {
            "universe_rank": 1,
            "symbol": active_symbol,
            "sector": "Technology",
            "can_buy": True,
        }
    ]
    feature_rows = [
        {
            "signal_session_date": "2026-08-21",
            "reference_rank": 0,
            "symbol": "SPY",
            "sector": "Benchmark",
            "can_buy": False,
            "canonical_can_buy": False,
            "price_data_status": "COMPLETE",
            "fundamental_data_status": "COMPLETE",
            "feature_row_complete": True,
            "feature_values": [1.0, 2.0],
        },
        {
            "signal_session_date": "2026-08-21",
            "reference_rank": 1,
            "symbol": active_symbol,
            "sector": "Technology",
            "can_buy": True,
            "canonical_can_buy": True,
            "price_data_status": active_price_status,
            "fundamental_data_status": "COMPLETE",
            "feature_row_complete": True,
            "feature_values": [3.0, 4.0],
        },
    ]
    ranking_config = {
        "horizon_days": 18,
        "regression_weight": 0.5,
        "probability_weight": 0.5,
        "target_top_quantile": 0.8,
        "top_primary": 50,
        "max_sector_weight": 0.4,
        "require_validated_model_for_trade": True,
        "minimum_validation_rank_ic": 0.0,
        "minimum_validation_net_excess_return": 0.0,
        "with_chronos": False,
        "with_overlays": False,
        "research_features_enabled": False,
        "excluded_symbols": [],
    }
    source_manifest = {
        "schema_version": "ranking-source-manifest-v1",
        "canonical_universe_snapshot_hash": "b" * 64,
        "price_files": [
            {
                "logical_name": f"prices/{active_symbol}.parquet",
                "source_artifact_id": f"price:{active_symbol}",
                "raw_sha256": "2" * 64,
            },
            {
                "logical_name": "prices/SPY.parquet",
                "source_artifact_id": "price:SPY",
                "raw_sha256": "1" * 64,
            },
        ],
        "fundamental_files": [
            {
                "logical_name": f"companies/{active_symbol}/sec/fundamentals.parquet",
                "source_artifact_id": f"fundamental:{active_symbol}",
                "raw_sha256": "3" * 64,
            }
        ],
        "prepared_fundamental_cache_sha256": "4" * 64,
        "config_source_sha256": "5" * 64,
    }
    source_manifest["manifest_hash"] = canonical_sha256(source_manifest)
    scoring_rows = [
        row
        for row in feature_rows
        if row["feature_row_complete"] and row["price_data_status"] == "COMPLETE"
    ]
    value: dict[str, object] = {
        "schema_version": "ranking-input-snapshot-v1",
        "information_cutoff_utc": cutoff.isoformat().replace("+00:00", "Z"),
        "signal_session_date": "2026-08-21",
        "market_timezone": "America/New_York",
        "regular_session_close_local": "16:00:00",
        "benchmark_symbol": "SPY",
        "canonical_release": "synthetic-canonical-v1",
        "canonical_manifest_hash": "a" * 64,
        "canonical_universe_snapshot_hash": "b" * 64,
        "issuer_projection_hash": "c" * 64,
        "ranking_source_manifest": source_manifest,
        "ranking_source_manifest_hash": source_manifest["manifest_hash"],
        "universe_source_rows_hash": canonical_sha256(source_rows),
        "feature_pipeline_version": "synthetic-feature-pipeline-v1",
        "feature_columns": feature_columns,
        "feature_columns_hash": canonical_sha256(feature_columns),
        "model_id": "synthetic-h18",
        "model_sha256": "d" * 64,
        "resolved_config": ranking_config,
        "ranking_config_hash": canonical_sha256(ranking_config),
        "universe_source_rows": source_rows,
        "universe_rows": universe_rows,
        "feature_rows": feature_rows,
        "feature_reference_universe_hash": canonical_sha256(feature_rows),
        "scoring_matrix_hash": canonical_sha256(
            {"feature_columns": feature_columns, "rows": scoring_rows}
        ),
        "sector_metadata_hash": canonical_sha256(universe_rows),
    }
    value["snapshot_hash"] = canonical_sha256(value)
    return value


def _rehash_ranking_input_mapping(value: dict[str, object]) -> dict[str, object]:
    """Rebuild fixture hashes after one adversarial input mutation."""
    manifest = value["ranking_source_manifest"]
    manifest["manifest_hash"] = canonical_sha256(
        {key: item for key, item in manifest.items() if key != "manifest_hash"}
    )
    value["ranking_source_manifest_hash"] = manifest["manifest_hash"]
    value["universe_source_rows_hash"] = canonical_sha256(value["universe_source_rows"])
    value["feature_columns_hash"] = canonical_sha256(value["feature_columns"])
    value["ranking_config_hash"] = canonical_sha256(value["resolved_config"])
    value["feature_reference_universe_hash"] = canonical_sha256(value["feature_rows"])
    value["scoring_matrix_hash"] = canonical_sha256(
        {
            "feature_columns": value["feature_columns"],
            "rows": [
                row
                for row in value["feature_rows"]
                if row["feature_row_complete"]
                and row["price_data_status"] == "COMPLETE"
                and all(item is not None for item in row["feature_values"])
            ],
        }
    )
    value["sector_metadata_hash"] = canonical_sha256(value["universe_rows"])
    value["snapshot_hash"] = canonical_sha256(
        {key: item for key, item in value.items() if key != "snapshot_hash"}
    )
    return value


def test_ranking_input_round_trip_replays_frozen_rows_without_source_files(monkeypatch, tmp_path):
    """Fails if replay reaches mutable raw sources rather than frozen rows."""
    import pulsestock.ranking_scope as ranking_scope

    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(_ranking_input_mapping())
    path = tmp_path / "synthetic-ranking-input.json"
    ranking_scope.write_ranking_input_snapshot(snapshot, path)

    monkeypatch.setattr(
        ranking_scope,
        "file_sha256",
        lambda *_: (_ for _ in ()).throw(AssertionError("raw source read during replay")),
    )
    restored = ranking_scope.read_ranking_input_snapshot(path)

    assert restored == snapshot
    assert ranking_scope.build_ranking_identity_context(restored)["model_horizon_days"] == 18


def test_ranking_input_rejects_non_exact_source_manifest_schema():
    """Fails if an unrecorded source-manifest field can silently enter formal provenance."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    value["ranking_source_manifest"]["mtime"] = "2026-08-21T20:00:00Z"
    value["snapshot_hash"] = canonical_sha256(
        {key: item for key, item in value.items() if key != "snapshot_hash"}
    )

    with pytest.raises(ValueError, match="source manifest.*keys"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


def test_ranking_input_rejects_active_rows_not_projected_from_source_rows():
    """Fails if a ranking universe can drift away from the recorded IVV source row."""
    import pulsestock.ranking_scope as ranking_scope

    with pytest.raises(ValueError, match="universe"):
        ranking_scope.RankingInputSnapshot.from_mapping(
            _ranking_input_mapping(active_symbol="BBB", universe_source_symbol="AAA")
        )


def test_ranking_input_rejects_signal_close_after_information_cutoff():
    """Fails if a post-cutoff regular session can be represented as rankable input."""
    import pulsestock.ranking_scope as ranking_scope

    with pytest.raises(ValueError, match="information_cutoff"):
        ranking_scope.RankingInputSnapshot.from_mapping(
            _ranking_input_mapping(cutoff=datetime(2026, 8, 21, 19, 59, tzinfo=timezone.utc))
        )


def test_ranking_input_frame_keeps_reference_rows_and_filters_only_formal_scorable_rows():
    """Fails if incomplete-price rows are dropped from reference or admitted to scoring."""
    import pulsestock.ranking_scope as ranking_scope

    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(
        _ranking_input_mapping(active_price_status="MISSING")
    )

    reference = ranking_scope.ranking_input_rows_to_frame(snapshot, row_scope="reference")
    formal = ranking_scope.ranking_input_rows_to_frame(snapshot, row_scope="formal_scorable")
    reference.loc[reference["Symbol"].eq("SPY"), "feature_a"] = -99.0

    assert formal["Symbol"].tolist() == ["SPY"]
    assert ranking_scope.ranking_input_rows_to_frame(snapshot, row_scope="reference").loc[0, "feature_a"] == 1.0


def _ranking_input_mapping_with_source_active_subset() -> dict[str, object]:
    """A small 4→3 analogue of Task 0U's normalized→active relation."""
    value = _ranking_input_mapping()
    value["universe_source_rows"] = [
        {"universe_rank": 1, "symbol": "AAA", "name": "Alpha", "sector": "IVV Technology", "weight": 3.0},
        {"universe_rank": 2, "symbol": "BBB", "name": "Inactive", "sector": "IVV Energy", "weight": 2.0},
        {"universe_rank": 3, "symbol": "CCC", "name": "Charlie", "sector": "IVV Health", "weight": 1.5},
        {"universe_rank": 4, "symbol": "DDD", "name": "Delta", "sector": "IVV Finance", "weight": 1.0},
    ]
    value["universe_rows"] = [
        {"universe_rank": 1, "symbol": "AAA", "sector": "Canonical Software", "can_buy": True},
        {"universe_rank": 3, "symbol": "CCC", "sector": "Canonical Biotech", "can_buy": True},
        {"universe_rank": 4, "symbol": "DDD", "sector": "Canonical Banks", "can_buy": True},
    ]
    value["feature_rows"] = [
        {
            "signal_session_date": "2026-08-21", "reference_rank": 0, "symbol": "SPY",
            "sector": "Benchmark", "can_buy": False, "canonical_can_buy": False,
            "price_data_status": "COMPLETE", "fundamental_data_status": "COMPLETE",
            "feature_row_complete": True, "feature_values": [1.0, 2.0],
        },
        *[
            {
                "signal_session_date": "2026-08-21", "reference_rank": row["universe_rank"],
                "symbol": row["symbol"], "sector": row["sector"], "can_buy": True,
                "canonical_can_buy": True, "price_data_status": "COMPLETE",
                "fundamental_data_status": "COMPLETE", "feature_row_complete": True,
                "feature_values": [float(index + 3), float(index + 4)],
            }
            for index, row in enumerate(value["universe_rows"])
        ],
    ]
    return _rehash_ranking_input_mapping(value)


def _canonical_universe_for_ranking_input(value: dict[str, object]):
    from pulsestock.news.universe_snapshot import CanonicalUniverseRowV1, CanonicalUniverseSnapshotV1

    rows = tuple(
        CanonicalUniverseRowV1(
            universe_rank=row["universe_rank"], symbol=row["symbol"],
            issuer_name=f"Issuer {row['symbol']}", issuer_id=f"CIK:{index:010d}",
            cik=f"{index:010d}", identity_status="verified", sector=row["sector"], can_buy=True,
        )
        for index, row in enumerate(value["universe_rows"], start=1)
    )
    captured = datetime(2026, 8, 21, 19, 30, tzinfo=timezone.utc)
    created = datetime(2026, 8, 21, 20, 0, tzinfo=timezone.utc)
    payload = {
        "schema_version": "canonical-universe-snapshot-v1",
        "canonical_release": "synthetic-canonical-v1",
        "universe_captured_at_utc": "2026-08-21T19:30:00Z",
        "artifact_created_at_utc": "2026-08-21T20:00:00Z",
        "canonical_manifest_raw_sha256": "a" * 64,
        "canonical_stock_pool_raw_sha256": "6" * 64,
        "ivv_universe_raw_sha256": "7" * 64,
        "ivv_normalized_rows_hash": canonical_sha256(value["universe_source_rows"]),
        "rows": [row.to_mapping() for row in rows],
        "symbol_list_hash": canonical_sha256([row.symbol for row in rows]),
        "issuer_projection_hash": canonical_sha256(
            [{"issuer_id": row.issuer_id, "symbols": [row.symbol]} for row in rows]
        ),
    }
    return CanonicalUniverseSnapshotV1(
        schema_version="canonical-universe-snapshot-v1", canonical_release=payload["canonical_release"],
        universe_captured_at_utc=captured, artifact_created_at_utc=created,
        canonical_manifest_raw_sha256=payload["canonical_manifest_raw_sha256"],
        canonical_stock_pool_raw_sha256=payload["canonical_stock_pool_raw_sha256"],
        ivv_universe_raw_sha256=payload["ivv_universe_raw_sha256"],
        ivv_normalized_rows_hash=payload["ivv_normalized_rows_hash"], rows=rows,
        symbol_list_hash=payload["symbol_list_hash"], issuer_projection_hash=payload["issuer_projection_hash"],
        snapshot_hash=canonical_sha256(payload),
    )


def _bind_ranking_input_to_canonical_universe(value: dict[str, object], canonical) -> dict[str, object]:
    value["canonical_release"] = canonical.canonical_release
    value["canonical_manifest_hash"] = canonical.canonical_manifest_raw_sha256
    value["canonical_universe_snapshot_hash"] = canonical.snapshot_hash
    value["issuer_projection_hash"] = canonical.issuer_projection_hash
    value["ranking_source_manifest"]["canonical_universe_snapshot_hash"] = canonical.snapshot_hash
    return _rehash_ranking_input_mapping(value)


def test_ranking_input_accepts_ordered_active_subset_of_normalized_source_rows():
    """Fails if Task 0U's normalized rows are forced into a false one-to-one active relation."""
    import pulsestock.ranking_scope as ranking_scope

    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(
        _ranking_input_mapping_with_source_active_subset()
    )

    assert [row.symbol for row in snapshot.universe_source_rows] == ["AAA", "BBB", "CCC", "DDD"]
    assert [row.symbol for row in snapshot.universe_rows] == ["AAA", "CCC", "DDD"]


def test_ranking_input_rejects_out_of_order_active_subset():
    """Fails if active rows stop preserving the normalized source order."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping_with_source_active_subset()
    value["universe_rows"][0], value["universe_rows"][1] = value["universe_rows"][1], value["universe_rows"][0]
    value["feature_rows"][1], value["feature_rows"][2] = value["feature_rows"][2], value["feature_rows"][1]
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="ordered.*subset|ordered by universe_rank"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


def test_ranking_input_normalizes_nonfinite_values_but_never_scores_null_features():
    """Fails if normalized null feature values can pass the formal-scorable gate."""
    import pulsestock.ranking_scope as ranking_scope

    row = ranking_scope.FrozenFeatureRow(
        signal_session_date="2026-08-21", reference_rank=1, symbol="AAA", sector="Technology",
        can_buy=True, canonical_can_buy=True, price_data_status="COMPLETE",
        fundamental_data_status="COMPLETE", feature_row_complete=False,
        feature_values=(float("nan"), float("inf")),
    )
    value = _ranking_input_mapping()
    value["feature_rows"][1]["feature_row_complete"] = False
    value["feature_rows"][1]["feature_values"] = [3.0, None]
    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(_rehash_ranking_input_mapping(value))

    assert row.feature_values == (None, None)
    assert not ranking_scope.is_formal_scorable(row)
    assert ranking_scope.ranking_input_rows_to_frame(snapshot, row_scope="formal_scorable")["Symbol"].tolist() == ["SPY"]


def test_ranking_input_rejects_complete_flag_with_null_feature_value():
    """Fails if a contradictory complete flag can conceal a missing model input."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    value["feature_rows"][1]["feature_values"] = [3.0, None]
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="complete.*feature|feature_row_complete"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


def test_ranking_input_contextual_verifier_binds_task0u_identity_and_active_rows():
    """Fails if a self-consistent ranking snapshot is accepted against unrelated Task 0U evidence."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping_with_source_active_subset()
    canonical = _canonical_universe_for_ranking_input(value)
    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(
        _bind_ranking_input_to_canonical_universe(value, canonical)
    )

    ranking_scope.verify_ranking_input_snapshot_against_canonical_universe(snapshot, canonical)
    unrelated = deepcopy(snapshot.to_mapping())
    unrelated["canonical_release"] = "unrelated-release"
    unrelated = _rehash_ranking_input_mapping(unrelated)
    with pytest.raises(ValueError, match="canonical.*release|canonical universe"):
        ranking_scope.verify_ranking_input_snapshot_against_canonical_universe(
            ranking_scope.RankingInputSnapshot.from_mapping(unrelated), canonical
        )


@pytest.mark.parametrize("mutation", ["empty_price", "reversed_price", "cross_category_duplicate"])
def test_ranking_input_source_manifest_rejects_ambiguous_or_incomplete_sources(mutation):
    """Fails if source provenance can omit price data or encode one identity twice."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    manifest = value["ranking_source_manifest"]
    if mutation == "empty_price":
        manifest["price_files"] = []
    elif mutation == "reversed_price":
        manifest["price_files"].reverse()
    else:
        manifest["fundamental_files"] = [deepcopy(manifest["price_files"][0])]
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="price_files|source.*order|duplicate"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


@pytest.mark.parametrize("location", ["config", "source_weight", "feature_value"])
def test_ranking_input_rejects_numeric_json_strings(location):
    """Fails if exact JSON readers coerce numeric strings during formal replay."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    if location == "config":
        value["resolved_config"]["regression_weight"] = "0.5"
    elif location == "source_weight":
        value["universe_source_rows"][0]["weight"] = "3.0"
    else:
        value["feature_rows"][1]["feature_values"][0] = "3.0"
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="finite|numbers"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


@pytest.mark.parametrize("mutation", ["extra", "missing", "column_reorder", "source_hash", "config_hash", "reference_hash", "scoring_hash", "sector_hash"])
def test_ranking_input_exact_and_hash_contracts_fail_closed(mutation):
    """Fails if schema shape, feature order, or any independent frozen hash drifts."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    if mutation == "extra":
        value["extra"] = "forbidden"
    elif mutation == "missing":
        del value["model_id"]
    elif mutation == "column_reorder":
        value["feature_columns"] = ["feature_b", "feature_a"]
    else:
        key = {
            "source_hash": "universe_source_rows_hash", "config_hash": "ranking_config_hash",
            "reference_hash": "feature_reference_universe_hash", "scoring_hash": "scoring_matrix_hash",
            "sector_hash": "sector_metadata_hash",
        }[mutation]
        value[key] = "e" * 64

    with pytest.raises((TypeError, ValueError)):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


def test_ranking_input_identity_context_is_exact_immutable_mapping_and_verifier_reads_no_sources(monkeypatch):
    """Fails if replay mutates/expands identity or opens a source file to verify itself."""
    import pulsestock.ranking_scope as ranking_scope

    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(_ranking_input_mapping())
    monkeypatch.setattr(
        ranking_scope, "file_sha256",
        lambda *_: (_ for _ in ()).throw(AssertionError("mutable source read")),
    )
    context = ranking_scope.build_ranking_identity_context(snapshot)
    ranking_scope.verify_ranking_input_snapshot(snapshot)

    assert type(context).__name__ == "mappingproxy"
    assert set(context) == {
        "ranking_input_snapshot_hash", "ranking_config_hash", "feature_reference_date",
        "feature_reference_universe_hash", "feature_reference_universe_size",
        "scoring_matrix_hash", "sector_metadata_hash", "model_id", "model_sha256",
        "model_horizon_days",
    }
    with pytest.raises(TypeError):
        context["model_id"] = "mutated"


def test_ranking_input_formal_scorable_has_the_frozen_two_condition_public_contract():
    """Fails if the public helper adds conditions beyond the plan-defined two."""
    import pulsestock.ranking_scope as ranking_scope

    contradictory_but_standalone = ranking_scope.FrozenFeatureRow(
        signal_session_date="2026-08-21", reference_rank=1, symbol="AAA", sector="Technology",
        can_buy=True, canonical_can_buy=True, price_data_status="COMPLETE",
        fundamental_data_status="COMPLETE", feature_row_complete=True,
        feature_values=(1.0, None),
    )

    assert ranking_scope.is_formal_scorable(contradictory_but_standalone)


@pytest.mark.parametrize("mutation", ["horizon", "chronos", "overlays"])
def test_ranking_input_rejects_nonformal_h18_configuration(mutation):
    """Fails if formal snapshots permit non-H18, Chronos, or overlay configurations."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    if mutation == "horizon":
        value["resolved_config"]["horizon_days"] = 17
    elif mutation == "chronos":
        value["resolved_config"]["with_chronos"] = True
    else:
        value["resolved_config"]["with_overlays"] = True
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="horizon_days=18|Chronos and overlays"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


@pytest.mark.parametrize("mutation", ["bad_raw_sha", "within_category_duplicate"])
def test_ranking_source_manifest_rejects_invalid_raw_hash_and_within_category_duplicate(mutation):
    """Fails if one declared raw source has an invalid digest or duplicate identity."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    files = value["ranking_source_manifest"]["price_files"]
    if mutation == "bad_raw_sha":
        files[0]["raw_sha256"] = "not-a-sha"
    else:
        duplicate = deepcopy(files[0])
        duplicate["raw_sha256"] = "9" * 64
        files.insert(1, duplicate)
    value = _rehash_ranking_input_mapping(value)

    with pytest.raises(ValueError, match="raw_sha256|duplicate"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


@pytest.mark.parametrize(
    "mutation",
    ["release", "manifest", "universe", "issuer", "normalized_rows", "active_rows"],
)
def test_ranking_input_contextual_verifier_rejects_each_task0u_identity_drift(mutation):
    """Fails if any individual Task 0U binding can drift while ranking hashes remain self-consistent."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping_with_source_active_subset()
    canonical = _canonical_universe_for_ranking_input(value)
    value = _bind_ranking_input_to_canonical_universe(value, canonical)
    if mutation == "release":
        value["canonical_release"] = "other-release"
    elif mutation == "manifest":
        value["canonical_manifest_hash"] = "8" * 64
    elif mutation == "universe":
        value["canonical_universe_snapshot_hash"] = "8" * 64
        value["ranking_source_manifest"]["canonical_universe_snapshot_hash"] = "8" * 64
    elif mutation == "issuer":
        value["issuer_projection_hash"] = "8" * 64
    elif mutation == "normalized_rows":
        value["universe_source_rows"][1]["weight"] = 2.25
    else:
        value["universe_rows"][0]["sector"] = "Other Canonical Sector"
        value["feature_rows"][1]["sector"] = "Other Canonical Sector"
    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(_rehash_ranking_input_mapping(value))

    with pytest.raises(ValueError, match="canonical|normalized|active universe"):
        ranking_scope.verify_ranking_input_snapshot_against_canonical_universe(snapshot, canonical)


@pytest.mark.parametrize(
    ("container", "key", "operation"),
    [
        ("ranking_source_manifest.price_files.0", "extra", "add"),
        ("ranking_source_manifest", "config_source_sha256", "remove"),
        ("resolved_config", "extra", "add"),
        ("universe_source_rows.0", "weight", "remove"),
        ("universe_rows.0", "extra", "add"),
        ("feature_rows.0", "sector", "remove"),
    ],
)
def test_ranking_input_rejects_nested_extra_and_missing_schema_keys(container, key, operation):
    """Fails if any nested persisted record accepts a schema expansion or omission."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    target: dict[str, object] = value
    for part in container.split("."):
        target = target[int(part)] if part.isdigit() else target[part]
    if operation == "add":
        target[key] = "forbidden"
    else:
        del target[key]

    with pytest.raises(ValueError, match="keys must match exactly"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


@pytest.mark.parametrize(
    "mutation",
    ["manifest_hash", "manifest_link", "feature_columns_hash", "model_sha256", "snapshot_hash"],
)
def test_ranking_input_rejects_each_remaining_independent_hash_drift(mutation):
    """Fails if a declared source/model/schema/snapshot digest is stale or tampered."""
    import pulsestock.ranking_scope as ranking_scope

    value = _ranking_input_mapping()
    if mutation == "manifest_hash":
        value["ranking_source_manifest"]["manifest_hash"] = "8" * 64
    elif mutation == "manifest_link":
        value["ranking_source_manifest_hash"] = "8" * 64
    elif mutation == "feature_columns_hash":
        value["feature_columns_hash"] = "8" * 64
    elif mutation == "model_sha256":
        value["model_sha256"] = "8" * 64
    else:
        value["snapshot_hash"] = "8" * 64

    with pytest.raises(ValueError, match="hash|SHA-256"):
        ranking_scope.RankingInputSnapshot.from_mapping(value)


def test_ranking_input_rejects_invalid_scope_and_writer_never_clobbers(tmp_path):
    """Fails if the frame API accepts ambiguous scope or persisted input overwrites evidence."""
    import pulsestock.ranking_scope as ranking_scope

    snapshot = ranking_scope.RankingInputSnapshot.from_mapping(_ranking_input_mapping())
    path = tmp_path / "ranking-input.json"
    ranking_scope.write_ranking_input_snapshot(snapshot, path)
    with pytest.raises(ValueError, match="row_scope"):
        ranking_scope.ranking_input_rows_to_frame(snapshot, row_scope="complete_only")
    with pytest.raises(FileExistsError, match="already exists"):
        ranking_scope.write_ranking_input_snapshot(snapshot, path)
