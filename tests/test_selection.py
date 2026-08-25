from __future__ import annotations

import pandas as pd

from pulsestock.selection import apply_primary_sector_cap, sector_capped_top_n


def candidate_frame() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Symbol": [f"T{i}" for i in range(8)] + [f"H{i}" for i in range(4)],
            "Sector": ["Technology"] * 8 + ["Health Care"] * 4,
            "model_score": list(reversed(range(12))),
            "model_rank": list(range(1, 13)),
        }
    )


def test_sector_capped_top_n_enforces_limit():
    selected = sector_capped_top_n(
        candidate_frame(),
        top_n=10,
        max_sector_weight=0.60,
    )
    assert selected["Sector"].value_counts().max() == 6


def test_primary_sector_cap_moves_diversifiers_into_top_n():
    reranked = apply_primary_sector_cap(
        candidate_frame(),
        top_n=10,
        max_sector_weight=0.60,
    )
    top = reranked.head(10)
    assert top["Sector"].value_counts().max() == 6
    assert list(reranked["model_rank"]) == list(range(1, 13))
