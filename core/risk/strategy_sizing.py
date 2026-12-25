"""Strategy-level position size multipliers (audit P2)."""

from __future__ import annotations

import config


def strategy_size_multiplier(strategy_name: str) -> float:
    """Return allocation multiplier for a strategy name (default 1.0)."""
    strat = str(strategy_name or "").strip().upper()
    if strat == "TREND":
        return max(0.05, float(getattr(config, "STRATEGY_SIZE_MULT_TREND", 1.0) or 1.0))
    if strat == "CONSENSUS_CONT":
        return max(0.05, float(getattr(config, "STRATEGY_SIZE_MULT_CONSENSUS_CONT", 1.0) or 1.0))
    if strat == "EARLY_MOMENTUM":
        return max(0.05, float(getattr(config, "STRATEGY_SIZE_MULT_EARLY_MOMENTUM", 1.0) or 1.0))
    return max(0.05, float(getattr(config, "STRATEGY_SIZE_MULT_DEFAULT", 1.0) or 1.0))
