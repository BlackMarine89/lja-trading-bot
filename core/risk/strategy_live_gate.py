"""
Per-strategy live entry gates — unified check for ranking + live_commit.

EARLY_MOMENTUM, MEAN_REV, and BREAKOUT can be shadow-only via config.
TREND uses SKIP_TREND_STRATEGY_* at routing time; CONSENSUS uses regime gate.
"""

from __future__ import annotations

import config


def is_strategy_live_committable(strategy: str, regime: str) -> tuple[bool, str]:
    """
    True when this strategy/regime may commit live.

    Returns (committable, reason_code).
    """
    s = str(strategy or "").upper()
    r = str(regime or "")

    try:
        from core.risk.early_momentum_live_gate import is_early_momentum_live_blocked

        blocked, reason = is_early_momentum_live_blocked(s, r)
        if blocked:
            return False, reason
    except Exception:
        pass

    if s == "MEAN_REV" and not bool(getattr(config, "MEAN_REV_LIVE_ENABLED", False)):
        return False, "mean_rev_live_disabled"
    if s == "BREAKOUT" and not bool(getattr(config, "BREAKOUT_LIVE_ENABLED", False)):
        return False, "breakout_live_disabled"

    return True, ""
