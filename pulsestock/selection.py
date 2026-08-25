from __future__ import annotations

import math

import pandas as pd


def sector_capped_top_n(
    frame: pd.DataFrame,
    top_n: int,
    max_sector_weight: float,
    score_column: str = "model_score",
    sector_column: str = "Sector",
) -> pd.DataFrame:
    if top_n < 1:
        raise ValueError("top_n must be positive")
    if not 0 < max_sector_weight <= 1:
        raise ValueError("max_sector_weight must be between 0 and 1")
    if score_column not in frame:
        raise ValueError(f"missing score column: {score_column}")
    if sector_column not in frame:
        return frame.nlargest(min(top_n, len(frame)), score_column).copy()

    limit = min(top_n, len(frame))
    maximum_per_sector = max(1, math.floor(limit * max_sector_weight))
    ranked = frame.sort_values(
        [score_column, "Symbol"],
        ascending=[False, True],
    )
    selected_indices: list[object] = []
    sector_counts: dict[str, int] = {}

    for index, row in ranked.iterrows():
        sector = str(row.get(sector_column) or "Unknown")
        if sector_counts.get(sector, 0) >= maximum_per_sector:
            continue
        selected_indices.append(index)
        sector_counts[sector] = sector_counts.get(sector, 0) + 1
        if len(selected_indices) >= limit:
            break

    if len(selected_indices) < limit:
        selected_set = set(selected_indices)
        for index in ranked.index:
            if index not in selected_set:
                selected_indices.append(index)
                if len(selected_indices) >= limit:
                    break
    return ranked.loc[selected_indices].copy()


def apply_primary_sector_cap(
    frame: pd.DataFrame,
    top_n: int,
    max_sector_weight: float,
    score_column: str = "model_score",
) -> pd.DataFrame:
    ranked = frame.sort_values(
        [score_column, "Symbol"],
        ascending=[False, True],
    ).copy()
    ranked["raw_model_rank"] = ranked[score_column].rank(
        ascending=False,
        method="first",
    ).astype(int)
    selected = sector_capped_top_n(
        ranked,
        top_n=top_n,
        max_sector_weight=max_sector_weight,
        score_column=score_column,
    )
    selected_indices = set(selected.index)
    remainder = ranked.loc[~ranked.index.isin(selected_indices)]
    result = pd.concat([selected, remainder], axis=0).reset_index(drop=True)
    result["model_rank"] = range(1, len(result) + 1)
    result["sector_cap_applied"] = (
        result.index < min(top_n, len(result))
    ) & (result["model_rank"] != result["raw_model_rank"])
    return result
