from __future__ import annotations

import pandas as pd

from pulsestock.company_metadata import enrich_company_metadata


def test_metadata_adds_chinese_name_and_industry_with_fallback():
    frame = pd.DataFrame(
        {
            "Symbol": ["AAPL", "UNKNOWN"],
            "Name": ["APPLE INC", "UNKNOWN HOLDINGS"],
            "Sector": ["Information Technology", "Utilities"],
        }
    )
    enriched = enrich_company_metadata(frame)
    assert enriched.loc[0, "中文名称"] == "苹果"
    assert enriched.loc[0, "产业"] == "消费电子与软件"
    assert "暂无中文名" in enriched.loc[1, "NameCN"]
    assert enriched.loc[1, "IndustryCN"] == "公用事业"
