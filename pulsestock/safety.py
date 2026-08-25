"""Explicit execution boundary for PulseStock v0.1.

This release performs research, ranking, and risk-plan generation only. It deliberately
contains no authenticated brokerage or Binance client and cannot place, modify, or cancel
orders.
"""

import os


LIVE_CONFIRMATION_VALUE = "I_UNDERSTAND_LIVE_TRADING"


def assert_execution_disabled(execution_enabled: bool) -> None:
    if execution_enabled:
        raise RuntimeError(
            "Order execution is not implemented in PulseStock v0.1. "
            "Keep project.execution_enabled=false."
        )


def assert_live_execution_authorized(
    execution_enabled: bool,
    execution_config: dict[str, object],
) -> None:
    """Require three independent gates before any live order can be submitted."""
    if not execution_enabled:
        raise RuntimeError("project.execution_enabled is false")
    if str(execution_config.get("mode", "paper")).lower() != "live":
        raise RuntimeError("execution.mode must be live")
    if execution_config.get("live_enabled") is not True:
        raise RuntimeError("execution.live_enabled must be true")
    if os.environ.get("PULSESTOCK_LIVE_TRADING") != LIVE_CONFIRMATION_VALUE:
        raise RuntimeError(
            "PULSESTOCK_LIVE_TRADING confirmation is missing; live trading remains blocked"
        )
