from __future__ import annotations

from datetime import datetime

import pandas as pd

from pulsestock.binance_stocks import (
    load_binance_stock_pool,
    merge_binance_stock_pool,
)
from pulsestock.chronos_adapter import blend_chronos, forecast_candidates
from pulsestock.company_metadata import enrich_company_metadata
from pulsestock.config import Settings, model_config_for_horizon
from pulsestock.data import load_prices, validate_prices
from pulsestock.features import (
    build_feature_frame,
    latest_feature_rows,
    training_rows,
)
from pulsestock.fundamentals import load_or_build_fundamental_events
from pulsestock.market_overlays import apply_market_overlays
from pulsestock.model import load_model, score_rows, score_rows_by_date
from pulsestock.selection import apply_primary_sector_cap
from pulsestock.stock_catalog_runtime import load_active_stock_catalog
from pulsestock.universe import (
    build_active_model_universe,
    download_symbols,
    load_universe,
)


def _active_model_universe(
    settings: Settings,
) -> tuple[pd.DataFrame, dict[str, object]]:
    return build_active_model_universe(
        load_universe(settings),
        load_active_stock_catalog(settings),
    )


def _filter_active_model_prices(
    prices: pd.DataFrame,
    active_universe: pd.DataFrame,
    support_symbols: set[str] | None = None,
) -> pd.DataFrame:
    active_symbols = set(active_universe["Symbol"]) | (support_symbols or set())
    result = prices.loc[
        prices["Symbol"].astype(str).str.strip().str.upper().isin(active_symbols)
    ].copy()
    result["Symbol"] = result["Symbol"].astype(str).str.strip().str.upper()
    return result


def load_validated_prices(settings: Settings) -> tuple[pd.DataFrame, dict[str, object]]:
    data_config = settings.section("data")
    prices = load_prices(settings.path(str(data_config["raw_path"])))
    requested = set(download_symbols(settings))
    prices = prices.loc[
        prices["Symbol"].isin(requested)
        & prices["Date"].ge(pd.Timestamp(str(data_config["start"])))
    ].copy()
    if data_config.get("end"):
        prices = prices.loc[
            prices["Date"].lt(pd.Timestamp(str(data_config["end"])))
        ].copy()
    validation = validate_prices(
        prices,
        minimum_history_rows=int(data_config["minimum_history_rows"]),
        benchmark=str(data_config["benchmark"]),
    )
    eligible = set(validation["eligible_symbols"])
    return prices.loc[prices["Symbol"].isin(eligible)].copy(), validation


def build_training_dataset(
    settings: Settings,
    prices: pd.DataFrame,
    horizon_days: int | None = None,
) -> pd.DataFrame:
    data_config = settings.section("data")
    model_config = model_config_for_horizon(settings, horizon_days)
    research_config = settings.section("research_features")
    active_universe, diagnostics = _active_model_universe(settings)
    prices = _filter_active_model_prices(
        prices,
        active_universe,
        {str(data_config["benchmark"]).strip().upper()},
    )
    fundamental_events = (
        load_or_build_fundamental_events(settings)
        if bool(research_config.get("enabled", False))
        else None
    )
    features = build_feature_frame(
        prices,
        benchmark=str(data_config["benchmark"]),
        horizon_days=int(model_config["horizon_days"]),
        include_labels=True,
        target_top_quantile=float(model_config.get("target_top_quantile", 0.80)),
        fundamental_events=fundamental_events,
    )
    result = training_rows(features, benchmark=str(data_config["benchmark"]))
    active_symbols = set(active_universe["Symbol"])
    result = result.loc[result["Symbol"].isin(active_symbols)].copy()
    excluded = {str(item).upper() for item in data_config.get("exclude_from_ranking", [])}
    result = result.loc[~result["Symbol"].isin(excluded)].reset_index(drop=True)
    result.attrs["model_universe_diagnostics"] = diagnostics
    return result


def build_latest_ranking(
    settings: Settings,
    prices: pd.DataFrame,
    with_chronos: bool = False,
    horizon_days: int | None = None,
    with_overlays: bool = True,
) -> pd.DataFrame:
    data_config = settings.section("data")
    model_config = model_config_for_horizon(settings, horizon_days)
    chronos_config = settings.section("chronos")
    research_config = settings.section("research_features")
    active_universe, diagnostics = _active_model_universe(settings)
    prices = _filter_active_model_prices(
        prices,
        active_universe,
        {str(data_config["benchmark"]).strip().upper()},
    )
    fundamental_events = (
        load_or_build_fundamental_events(settings)
        if bool(research_config.get("enabled", False))
        else None
    )
    features = build_feature_frame(
        prices,
        benchmark=str(data_config["benchmark"]),
        horizon_days=int(model_config["horizon_days"]),
        include_labels=False,
        target_top_quantile=float(model_config.get("target_top_quantile", 0.80)),
        fundamental_events=fundamental_events,
    )
    latest = latest_feature_rows(features, benchmark=str(data_config["benchmark"]))
    active_symbols = set(active_universe["Symbol"])
    latest = latest.loc[latest["Symbol"].isin(active_symbols)].reset_index(drop=True)
    excluded = {str(item).upper() for item in data_config.get("exclude_from_ranking", [])}
    latest = latest.loc[~latest["Symbol"].isin(excluded)].reset_index(drop=True)
    artifact = load_model(settings.path(str(model_config["artifact_path"])))
    artifact_horizon = int(artifact.metadata.get("horizon_days", model_config["horizon_days"]))
    if artifact_horizon != int(model_config["horizon_days"]):
        raise ValueError(
            f"model artifact horizon is {artifact_horizon} days, but "
            f"{model_config['horizon_days']} days was requested"
        )
    validation_metrics = artifact.metadata.get("test_ranking", {})
    validation_rank_ic = float(validation_metrics.get("rank_ic_mean", float("nan")))
    validation_net_return = float(
        validation_metrics.get(
            "top_k_net_excess_return_after_cost",
            float("nan"),
        )
    )
    model_validated = (
        pd.notna(validation_rank_ic)
        and pd.notna(validation_net_return)
        and validation_rank_ic
        >= float(model_config.get("minimum_validation_rank_ic", 0.0))
        and validation_net_return
        >= float(model_config.get("minimum_validation_net_excess_return", 0.0))
    )
    ranking = score_rows(
        latest,
        artifact,
        regression_weight=float(model_config["regression_weight"]),
        probability_weight=float(model_config["probability_weight"]),
    )
    if with_chronos:
        candidate_limit = int(chronos_config["candidate_limit"])
        candidate_symbols = ranking.head(candidate_limit)["Symbol"].tolist()
        chronos_scores = forecast_candidates(
            prices=prices,
            symbols=candidate_symbols,
            model_id=str(chronos_config["model_id"]),
            context_length=int(chronos_config["context_length"]),
            cache_dir=settings.path(str(chronos_config["cache_dir"])),
            prediction_length=int(model_config["horizon_days"]),
        )
        ranking = blend_chronos(
            ranking,
            chronos_scores,
            blend_weight=float(chronos_config["blend_weight"]),
        )
    metadata_columns = [
        column for column in active_universe.columns if column != "UniverseRank"
    ]
    ranking = ranking.merge(
        active_universe[metadata_columns],
        on="Symbol",
        how="left",
    )
    ranking["canonical_release_id"] = diagnostics["canonical_release_id"]
    ranking["catalog_observed_at_utc"] = diagnostics["catalog_observed_at_utc"]
    ranking = enrich_company_metadata(ranking)
    ranking["base_model_rank"] = ranking["model_rank"]
    ranking["model_horizon_days"] = int(model_config["horizon_days"])
    ranking["validation_rank_ic"] = validation_rank_ic
    ranking["validation_net_excess_return"] = validation_net_return
    ranking["model_validated_for_trade"] = bool(model_validated)
    if bool(model_config.get("require_validated_model_for_trade", True)):
        ranking["trade_allowed"] = bool(model_validated)

    binance_config = settings.section("binance_stocks")
    if bool(binance_config.get("enabled", True)):
        canonical_can_buy = (
            ranking.set_index("Symbol")["CanBuy"].copy()
            if "CanBuy" in ranking.columns
            else None
        )
        if canonical_can_buy is not None:
            ranking = ranking.drop(columns=["CanBuy"])
        ranking = merge_binance_stock_pool(
            ranking,
            load_binance_stock_pool(settings),
            require_buyable=bool(binance_config.get("require_buyable_pool", False)),
        )
        if canonical_can_buy is not None:
            ranking["CanBuy"] = ranking["Symbol"].map(canonical_can_buy)
        ranking["binance_verified_for_trade"] = (
            ranking["binance_pool_available"].astype("boolean").fillna(False)
            & ranking["BinanceCanBuy"].astype("boolean").fillna(False)
        )
        if "trade_allowed" in ranking:
            ranking["trade_allowed"] = (
                ranking["trade_allowed"].astype("boolean").fillna(False)
                & ranking["binance_verified_for_trade"]
            )
    if with_overlays:
        ranking = apply_market_overlays(ranking, prices, settings)
        score_column = "execution_score"
    else:
        ranking["decision_score"] = ranking["model_score"]
        ranking["execution_score"] = ranking["model_score"]
        if "trade_allowed" not in ranking:
            ranking["trade_allowed"] = True
        score_column = "model_score"
    ranking = apply_primary_sector_cap(
        ranking,
        top_n=int(model_config["top_primary"]),
        max_sector_weight=float(model_config.get("max_sector_weight", 0.40)),
        score_column=score_column,
    )
    return ranking


def _strict_iso_date(value: str, field_name: str) -> pd.Timestamp:
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError(f"{field_name} must use strict YYYY-MM-DD format")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must use strict YYYY-MM-DD format"
        ) from exc
    if parsed.strftime("%Y-%m-%d") != value:
        raise ValueError(f"{field_name} must use strict YYYY-MM-DD format")
    return pd.Timestamp(parsed)


def build_historical_ranking(
    settings: Settings,
    prices: pd.DataFrame,
    *,
    evaluation_start: str,
    evaluation_end: str,
    horizon_days: int = 18,
) -> pd.DataFrame:
    start = _strict_iso_date(evaluation_start, "evaluation_start")
    end = _strict_iso_date(evaluation_end, "evaluation_end")
    if end < start:
        raise ValueError("evaluation_end must be on or after evaluation_start")

    data_config = settings.section("data")
    model_config = model_config_for_horizon(settings, horizon_days)
    research_config = settings.section("research_features")
    benchmark = str(data_config["benchmark"]).strip().upper()
    active_universe, diagnostics = _active_model_universe(settings)
    filtered_prices = _filter_active_model_prices(
        prices,
        active_universe,
        {benchmark},
    )
    fundamental_events = (
        load_or_build_fundamental_events(settings)
        if bool(research_config.get("enabled", False))
        else None
    )
    features = build_feature_frame(
        filtered_prices,
        benchmark=benchmark,
        horizon_days=int(model_config["horizon_days"]),
        include_labels=True,
        target_top_quantile=float(model_config.get("target_top_quantile", 0.80)),
        fundamental_events=fundamental_events,
    ).copy()

    artifact = load_model(settings.path(str(model_config["artifact_path"])))
    try:
        artifact_horizon = int(artifact.metadata["horizon_days"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("model artifact does not declare a valid horizon") from exc
    requested_horizon = int(model_config["horizon_days"])
    if artifact_horizon != requested_horizon:
        raise ValueError(
            f"model artifact horizon is {artifact_horizon} days, but "
            f"{requested_horizon} days was requested"
        )

    features["Date"] = pd.to_datetime(features["Date"], errors="raise")
    features["Symbol"] = features["Symbol"].astype(str).str.strip().str.upper()
    active_symbols = set(active_universe["Symbol"])
    excluded = {
        str(item).strip().upper()
        for item in data_config.get("exclude_from_ranking", [])
    }
    historical = features.loc[
        features["Date"].between(start, end, inclusive="both")
        & features["Symbol"].isin(active_symbols)
        & features["Symbol"].ne(benchmark)
        & ~features["Symbol"].isin(excluded)
    ].copy()
    historical = historical.dropna(subset=artifact.feature_columns)
    if historical.empty:
        raise ValueError("no complete historical ranking rows exist in the interval")

    ranking = score_rows_by_date(
        historical,
        artifact,
        regression_weight=float(model_config["regression_weight"]),
        probability_weight=float(model_config["probability_weight"]),
    )
    metadata_columns = [
        column for column in active_universe.columns if column != "UniverseRank"
    ]
    ranking = ranking.merge(
        active_universe[metadata_columns],
        on="Symbol",
        how="left",
        validate="many_to_one",
    )
    ranking["canonical_release_id"] = diagnostics["canonical_release_id"]
    ranking["catalog_observed_at_utc"] = diagnostics["catalog_observed_at_utc"]
    ranking = enrich_company_metadata(ranking)
    ranking["model_horizon_days"] = requested_horizon
    ranking.attrs["model_universe_diagnostics"] = diagnostics
    return ranking
