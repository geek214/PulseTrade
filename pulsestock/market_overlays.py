"""Point-in-time news and cross-market decision overlays."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Any, Iterable

import numpy as np
import pandas as pd

from pulsestock.config import Settings


POSITIVE_PHRASES = {
    "raises guidance": 1.0,
    "raised guidance": 1.0,
    "beats estimates": 0.8,
    "beat estimates": 0.8,
    "record revenue": 0.7,
    "profit forecast raised": 0.9,
    "fda approved": 0.8,
    "wins contract": 0.6,
    "share buyback": 0.6,
    "dividend increase": 0.5,
    "upgrade": 0.4,
}

NEGATIVE_PHRASES = {
    "cuts guidance": -1.0,
    "cut guidance": -1.0,
    "misses estimates": -0.8,
    "missed estimates": -0.8,
    "secondary offering": -0.8,
    "share offering": -0.8,
    "accounting investigation": -1.0,
    "sec investigation": -1.0,
    "fraud investigation": -1.0,
    "bankruptcy": -1.0,
    "data breach": -0.8,
    "product recall": -0.8,
    "downgrade": -0.4,
    "lawsuit": -0.35,
    "layoffs": -0.3,
}

HARD_VETO_PHRASES = {
    "bankruptcy",
    "fraud investigation",
    "accounting investigation",
    "sec investigation",
    "cuts guidance",
    "cut guidance",
    "secondary offering",
    "share offering",
    "product recall",
}


@dataclass(frozen=True)
class GlobalMarketState:
    score: float
    regime: str
    breadth: float
    asia_tech_score: float
    available_markets: int
    detail: str


def _phrase_score(title: str) -> tuple[float, list[str], bool]:
    text = re.sub(r"\s+", " ", title.lower()).strip()
    matches: list[str] = []
    score = 0.0
    for phrase, value in POSITIVE_PHRASES.items():
        if phrase in text:
            score += value
            matches.append(phrase)
    for phrase, value in NEGATIVE_PHRASES.items():
        if phrase in text:
            score += value
            matches.append(phrase)
    veto = any(phrase in text for phrase in HARD_VETO_PHRASES)
    return float(np.clip(score, -1.0, 1.0)), matches, veto


def _news_rows(path: Path) -> Iterable[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                value = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict):
                rows.append(value)
    return rows


def build_news_overlay(
    settings: Settings,
    symbols: Iterable[str],
    as_of: pd.Timestamp | None = None,
) -> pd.DataFrame:
    config = settings.section("news_overlay")
    root = settings.path(
        str(settings.section("research_archive").get("root", "data/research"))
    )
    decision_time = pd.Timestamp.now(tz="UTC") if as_of is None else pd.Timestamp(as_of)
    if decision_time.tzinfo is None:
        decision_time = decision_time.tz_localize("UTC")
    else:
        decision_time = decision_time.tz_convert("UTC")
    lookback_hours = float(config.get("lookback_hours", 72))
    half_life_hours = max(1.0, float(config.get("half_life_hours", 24)))
    earliest = decision_time - pd.Timedelta(hours=lookback_hours)

    results: list[dict[str, Any]] = []
    for raw_symbol in symbols:
        symbol = str(raw_symbol).upper()
        path = root / "companies" / symbol / "news" / "articles.jsonl"
        weighted_score = 0.0
        weight_total = 0.0
        veto = False
        event_tags: set[str] = set()
        headlines: list[tuple[pd.Timestamp, str]] = []
        seen: set[str] = set()
        for item in _news_rows(path):
            item_id = str(item.get("id") or item.get("link") or "")
            if item_id and item_id in seen:
                continue
            seen.add(item_id)
            published = pd.to_datetime(item.get("published_at_utc"), utc=True, errors="coerce")
            if pd.isna(published) or published < earliest or published > decision_time:
                continue
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            score, tags, is_veto = _phrase_score(title)
            age_hours = max(0.0, (decision_time - published).total_seconds() / 3600)
            weight = 0.5 ** (age_hours / half_life_hours)
            weighted_score += score * weight
            weight_total += weight
            veto = veto or is_veto
            event_tags.update(tags)
            headlines.append((published, title))
        news_score = weighted_score / weight_total if weight_total else 0.0
        headlines.sort(key=lambda item: item[0], reverse=True)
        results.append(
            {
                "Symbol": symbol,
                "news_score": float(np.clip(news_score, -1.0, 1.0)),
                "news_veto": bool(veto),
                "news_article_count": len(headlines),
                "news_event_tags": "|".join(sorted(event_tags)),
                "news_latest_headlines": " || ".join(
                    title for _, title in headlines[:3]
                ),
                "news_as_of_utc": decision_time.isoformat(),
            }
        )
    return pd.DataFrame(results)


def build_global_market_state(
    prices: pd.DataFrame,
    settings: Settings,
    as_of: pd.Timestamp | None = None,
) -> GlobalMarketState:
    config = settings.section("global_markets")
    configured = config.get("indices", {})
    if not isinstance(configured, dict):
        raise ValueError("global_markets.indices must be a mapping")
    cutoff = pd.Timestamp(as_of) if as_of is not None else pd.Timestamp(prices["Date"].max())
    if cutoff.tzinfo is not None:
        cutoff = cutoff.tz_convert(None)

    observations: list[tuple[str, str, float, float]] = []
    for market_name, symbol_value in configured.items():
        symbol = str(symbol_value).upper()
        group = prices.loc[
            prices["Symbol"].eq(symbol) & prices["Date"].le(cutoff)
        ].sort_values("Date")
        if len(group) < 6:
            continue
        close = pd.to_numeric(group["AdjClose"], errors="coerce").dropna()
        if len(close) < 6:
            continue
        ret_1 = float(close.iloc[-1] / close.iloc[-2] - 1)
        ret_5 = float(close.iloc[-1] / close.iloc[-6] - 1)
        observations.append((str(market_name), symbol, ret_1, ret_5))

    if not observations:
        return GlobalMarketState(0.0, "UNKNOWN", 0.5, 0.0, 0, "")

    components = [
        float(np.clip(ret_1 / 0.02, -1.0, 1.0) * 0.7 + np.clip(ret_5 / 0.05, -1.0, 1.0) * 0.3)
        for _, _, ret_1, ret_5 in observations
    ]
    score = float(np.mean(components))
    breadth = float(np.mean([ret_1 > 0 for _, _, ret_1, _ in observations]))
    tech_names = {
        str(value)
        for value in config.get("asia_tech_markets", ["Japan", "Korea", "Taiwan"])
    }
    tech_components = [
        component
        for component, (name, _, _, _) in zip(components, observations)
        if name in tech_names
    ]
    asia_tech_score = float(np.mean(tech_components)) if tech_components else score
    risk_off_threshold = float(config.get("risk_off_threshold", -0.35))
    risk_on_threshold = float(config.get("risk_on_threshold", 0.25))
    if score <= risk_off_threshold or breadth <= 0.25:
        regime = "RISK_OFF"
    elif score >= risk_on_threshold and breadth >= 0.60:
        regime = "RISK_ON"
    else:
        regime = "NEUTRAL"
    detail = "|".join(
        f"{name}:{ret_1:+.2%}/{ret_5:+.2%}"
        for name, _, ret_1, ret_5 in observations
    )
    return GlobalMarketState(
        score=score,
        regime=regime,
        breadth=breadth,
        asia_tech_score=asia_tech_score,
        available_markets=len(observations),
        detail=detail,
    )


def apply_market_overlays(
    ranking: pd.DataFrame,
    prices: pd.DataFrame,
    settings: Settings,
    as_of: pd.Timestamp | None = None,
) -> pd.DataFrame:
    news_config = settings.section("news_overlay")
    global_config = settings.section("global_markets")
    result = ranking.copy()
    existing_trade_allowed = (
        result["trade_allowed"].astype("boolean").fillna(False)
        if "trade_allowed" in result
        else pd.Series(True, index=result.index, dtype="boolean")
    )
    if bool(news_config.get("enabled", True)):
        news = build_news_overlay(settings, result["Symbol"], as_of=as_of)
        result = result.merge(news, on="Symbol", how="left")
    else:
        result["news_score"] = 0.0
        result["news_veto"] = False
        result["news_article_count"] = 0
    result["news_score"] = pd.to_numeric(result["news_score"], errors="coerce").fillna(0.0)
    result["news_veto"] = result["news_veto"].astype("boolean").fillna(False)

    state = (
        build_global_market_state(prices, settings, as_of=as_of)
        if bool(global_config.get("enabled", True))
        else GlobalMarketState(0.0, "DISABLED", 0.5, 0.0, 0, "")
    )
    result["global_market_score"] = state.score
    result["global_market_regime"] = state.regime
    result["global_market_breadth"] = state.breadth
    result["global_market_detail"] = state.detail
    result["global_markets_available"] = state.available_markets
    technology = result.get("Sector", pd.Series("", index=result.index)).astype(str).str.contains(
        "Technology|Semiconductor", case=False, regex=True
    )
    result["sector_market_score"] = np.where(
        technology,
        state.asia_tech_score,
        state.score,
    )
    news_weight = float(news_config.get("score_weight", 0.10))
    global_weight = float(global_config.get("score_weight", 0.05))
    result["decision_score"] = (
        result["model_score"]
        + news_weight * result["news_score"]
        + global_weight * result["sector_market_score"]
    )
    block_risk_off = bool(global_config.get("block_new_longs_in_risk_off", True))
    result["trade_allowed"] = existing_trade_allowed & ~result["news_veto"]
    if block_risk_off and state.regime == "RISK_OFF":
        result["trade_allowed"] = False
    result["execution_score"] = result["decision_score"] - np.where(
        result["trade_allowed"], 0.0, 1.0
    )
    result["decision_rank"] = result["execution_score"].rank(
        ascending=False, method="first"
    ).astype(int)
    return result.sort_values(
        ["trade_allowed", "execution_score", "Symbol"],
        ascending=[False, False, True],
    ).reset_index(drop=True)
