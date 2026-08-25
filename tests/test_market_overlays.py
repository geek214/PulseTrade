from __future__ import annotations

import json

import pandas as pd

from pulsestock.config import Settings
from pulsestock.market_overlays import (
    build_global_market_state,
    build_news_overlay,
)


def settings_for_overlay(tmp_path):
    return Settings(
        root=tmp_path,
        values={
            "research_archive": {"root": "data/research"},
            "news_overlay": {
                "lookback_hours": 72,
                "half_life_hours": 24,
            },
            "global_markets": {
                "indices": {
                    "China": "^SSEC",
                    "HongKong": "^HSI",
                    "Japan": "^N225",
                    "Korea": "^KS11",
                    "Singapore": "^STI",
                    "Taiwan": "^TWII",
                },
                "asia_tech_markets": ["Japan", "Korea", "Taiwan"],
                "risk_off_threshold": -0.35,
                "risk_on_threshold": 0.25,
            },
        },
    )


def test_news_overlay_is_point_in_time_and_can_veto(tmp_path):
    settings = settings_for_overlay(tmp_path)
    path = tmp_path / "data/research/companies/AAA/news/articles.jsonl"
    path.parent.mkdir(parents=True)
    rows = [
        {
            "id": "known",
            "symbol": "AAA",
            "title": "AAA cuts guidance after weak demand",
            "published_at_utc": "2026-07-29T12:00:00Z",
        },
        {
            "id": "future",
            "symbol": "AAA",
            "title": "AAA raises guidance",
            "published_at_utc": "2026-07-30T12:00:00Z",
        },
    ]
    path.write_text(
        "\n".join(json.dumps(row) for row in rows),
        encoding="utf-8",
    )
    result = build_news_overlay(
        settings,
        ["AAA"],
        as_of=pd.Timestamp("2026-07-30T00:00:00Z"),
    ).iloc[0]
    assert result["news_article_count"] == 1
    assert bool(result["news_veto"])
    assert result["news_score"] < 0


def test_global_overlay_uses_requested_asian_markets(tmp_path):
    settings = settings_for_overlay(tmp_path)
    dates = pd.date_range("2026-07-20", periods=6, freq="D")
    rows = []
    for symbol in settings.section("global_markets")["indices"].values():
        for date, close in zip(dates, [100, 99, 98, 97, 96, 95]):
            rows.append(
                {
                    "Date": date,
                    "Symbol": symbol,
                    "AdjClose": close,
                }
            )
    state = build_global_market_state(pd.DataFrame(rows), settings)
    assert state.available_markets == 6
    assert state.regime == "RISK_OFF"
    assert state.breadth == 0.0
