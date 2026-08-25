from __future__ import annotations

import pandas as pd

from pulsestock.fundamentals import build_fundamental_events, enrich_with_fundamentals
from pulsestock.features import build_feature_frame


def _facts() -> pd.DataFrame:
    rows = []
    for filed, end, revenue, income, assets, liabilities, equity, cash in [
        ("2022-02-15", "2021-12-31", 100.0, 10.0, 80.0, 40.0, 40.0, 15.0),
        ("2023-02-15", "2022-12-31", 120.0, 18.0, 100.0, 50.0, 50.0, 20.0),
    ]:
        for concept, value in [
            ("Revenues", revenue),
            ("NetIncomeLoss", income),
            ("NetCashProvidedByUsedInOperatingActivities", 25.0),
            ("PaymentsToAcquirePropertyPlantAndEquipment", 5.0),
        ]:
            rows.append({"concept": concept, "value": value, "filed": filed, "period_start": end[:4] + "-01-01", "period_end": end, "form": "10-K", "unit": "USD"})
        for concept, value in [
            ("Assets", assets), ("Liabilities", liabilities), ("StockholdersEquity", equity), ("CashAndCashEquivalentsAtCarryingValue", cash)
        ]:
            rows.append({"concept": concept, "value": value, "filed": filed, "period_start": None, "period_end": end, "form": "10-K", "unit": "USD"})
    return pd.DataFrame(rows)


def test_fundamental_events_use_next_business_day_and_growth():
    events = build_fundamental_events(_facts(), "AAA")
    assert events["available_date"].min() == pd.Timestamp("2022-02-16")
    latest = events.iloc[-1]
    assert abs(latest["fundamental_revenue_growth_yoy"] - 0.2) < 1e-12
    assert abs(latest["fundamental_net_margin"] - 0.15) < 1e-12


def test_asof_join_does_not_use_filing_before_available_date():
    events = build_fundamental_events(_facts(), "AAA")
    frame = pd.DataFrame({"Date": pd.to_datetime(["2022-02-15", "2022-02-16"]), "Symbol": ["AAA", "AAA"]})
    enriched = enrich_with_fundamentals(frame, events).sort_values("Date")
    assert enriched.iloc[0]["fundamental_available"] == 0
    assert enriched.iloc[1]["fundamental_available"] == 1
    assert set(events["Symbol"]) == {"AAA"}
