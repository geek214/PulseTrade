from __future__ import annotations

import pandas as pd
import pytest

from pulsestock.metrics import ranking_report


def test_ranking_report_deducts_configured_cost():
    frame = pd.DataFrame(
        {
            "Date": [pd.Timestamp("2026-01-02")] * 3,
            "score": [3.0, 2.0, 1.0],
            "target_rank": [1.0, 0.5, 0.1],
            "target_excess_return": [0.03, 0.01, -0.02],
            "target_outperform": [1.0, 0.0, 0.0],
        }
    )
    report = ranking_report(
        frame,
        "score",
        top_k=1,
        transaction_cost_bps=20,
    )
    assert report["top_k_mean_excess_return"] == 0.03
    assert report["top_k_net_excess_return_after_cost"] == pytest.approx(0.028)
    assert report["metric_scope"] == "predictive_cross_section"
    assert "not realized portfolio returns" in report["metric_scope_warning"]
