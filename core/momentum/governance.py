"""
Adaptive momentum governance — relieves continuation-exhaustion blocks when MCE confirms
healthy continuation. Does not disable trap/spread/illiquidity hard safety.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import config

log = logging.getLogger(__name__)


def _mce_confirmed_healthy(mce: dict[str, Any]) -> bool:
    state = str(mce.get("momentum_state", "")).upper()
    cont = float(mce.get("continuation_score") or 0)
    trend = float(mce.get("trend_alignment") or 0)
    liq = float(mce.get("liquidity_acceleration") or 0)
    if state in ("HEALTHY_RUNNER", "EARLY_CONTINUATION"):
        return True
    if state == "OVEREXTENDED" and cont >= 0.48 and trend >= 0.55 and liq >= 0.50:
        return True
    return cont >= 0.58 and trend >= 0.62 and liq >= 0.55


def apply_mce_exhaustion_governance(
    cex: dict[str, Any],
    mce: dict[str, Any],
    *,
    spread_frac: float = 0.0,
    predictive_pre: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Merge MCE into continuation exhaustion result (non-destructive copy).

    When governance passes, hard block may become soft penalty only.
    """
    out = dict(cex or {})
    mce = dict(mce or {})
    if not bool(getattr(config, "MCE_GOVERNANCE_ENABLED", True)):
        return out
    if not mce.get("enabled", True):
        return out

    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    trap = float(pre.get("trap_probability", 0) or 0)
    spread_max = float(getattr(config, "MCE_MAX_SPREAD_FRAC", 0.012) or 0.012)
    state = str(mce.get("momentum_state", "")).upper()

    if trap >= float(getattr(config, "MCE_HARD_TRAP_BLOCK", 0.65) or 0.65):
        out["mce_governance"] = "blocked_trap"
        return out
    if float(spread_frac or 0) > spread_max * 1.35:
        out["mce_governance"] = "blocked_spread"
        return out
    if state == "EUPHORIC":
        out["mce_governance"] = "blocked_EUPHORIC"
        return out
    if state == "COLLAPSING" and not _mce_confirmed_healthy(mce):
        out["mce_governance"] = "blocked_COLLAPSING"
        return out

    if not mce.get("continuation_allow") and not _mce_confirmed_healthy(mce):
        out["mce_governance"] = "mce_no_allow"
        return out

    if not out.get("blocked") and float(out.get("penalty") or 0) <= 0:
        out["mce_governance"] = "no_exhaustion"
        out["mce"] = mce
        return out

    min_cont = float(getattr(config, "MCE_MIN_CONTINUATION_SCORE", 0.55) or 0.55)
    if float(mce.get("continuation_score") or 0) < min_cont and not _mce_confirmed_healthy(mce):
        out["mce_governance"] = "score_low"
        return out

    reasons = list(out.get("reasons") or [])
    if out.get("blocked"):
        out["blocked"] = False
        out["penalty"] = min(
            float(out.get("penalty") or 0) or 0.06,
            float(getattr(config, "MCE_EXHAUSTION_RELIEF_PENALTY", 0.05) or 0.05),
        )
        reasons.append("mce_governance_relief")
        log.info(
            "[MCE_GOVERNANCE] exhaustion hard block → soft penalty=%.3f state=%s cont=%.3f",
            float(out.get("penalty") or 0),
            mce.get("momentum_state"),
            float(mce.get("continuation_score") or 0),
        )
    elif float(out.get("penalty") or 0) > 0:
        out["penalty"] = max(
            float(getattr(config, "MCE_EXHAUSTION_RELIEF_PENALTY", 0.05) or 0.05),
            float(out.get("penalty") or 0)
            * float(getattr(config, "MCE_PENALTY_RELIEF_MULT", 0.45) or 0.45),
        )
        reasons.append("mce_penalty_relief")

    out["reasons"] = reasons
    out["mce_governance"] = "relief_applied"
    out["mce"] = mce
    return out
