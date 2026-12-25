"""
Structure penalty engine — soft degradation instead of hard edge collapse.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _is_major_pair(pair: str) -> bool:
    p = str(pair or "").upper()
    bases = set(getattr(config, "MAJOR_CRYPTO_BASES", ()) or ())
    for b in ("BTC", "ETH", "XRP", "SOL", "BNB", "ADA", "TRX", "DOGE"):
        bases.add(b)
    for base in bases:
        if base in p:
            return True
    return False


def compute_structure_penalties(
    *,
    pair: str,
    mce: dict[str, Any],
    cex: dict[str, Any],
    predictive_pre: dict[str, Any],
    expansion: dict[str, Any],
    regime: str = "",
    ob_met: Any = None,
) -> dict[str, Any]:
    """
    Aggregate fractional penalties (0..1 each) and adjusted structure_score.

    Never returns structure_score=0 solely due to OVEREXTENDED label.
    """
    pre = predictive_pre or {}
    penalties: dict[str, float] = {}
    total_pen = 0.0

    state = str(mce.get("momentum_state") or "").upper()
    cont = _f(mce.get("continuation_score"))
    euph = _f(mce.get("euphoria_risk"))
    rv = _f(mce.get("rv_score"), 1.0)
    exp_q = _f(mce.get("expansion_quality"))
    trend = _f(mce.get("trend_alignment"))
    liq = _f(mce.get("liquidity_acceleration"))
    trap = _f(pre.get("trap_probability"))
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)

    exp_state = str(expansion.get("expansion_state") or "NEUTRAL")
    exp_pen = _f(expansion.get("structure_penalty_frac"))
    if exp_pen > 0:
        penalties["expansion"] = exp_pen
        total_pen += exp_pen

    ext_class = str(mce.get("extension_class") or expansion.get("expansion_state") or "")
    if state == "OVEREXTENDED":
        p = float(getattr(config, "STRUCTURE_PENALTY_OVEREXTENDED", 0.15) or 0.15)
        if exp_state == "HEALTHY_EXPANSION" or ext_class == "HEALTHY_TREND_EXTENSION":
            p *= float(getattr(config, "STRUCTURE_PENALTY_HEALTHY_EXT_MULT", 0.30) or 0.30)
        elif ext_class == "EARLY_OVEREXTENSION":
            p *= 0.55
        penalties["overextended"] = p
        total_pen += p
    elif state == "EUPHORIC":
        penalties["euphoric_state"] = float(getattr(config, "STRUCTURE_PENALTY_EUPHORIC", 0.18) or 0.18)
        total_pen += penalties["euphoric_state"]

    # Adaptive RV — majors and trending get reduced RV penalty
    rv_min_soft = float(getattr(config, "MCE_MIN_RV_SCORE", 1.35) or 1.35)
    if rv < rv_min_soft:
        rv_deficit = (rv_min_soft - rv) / max(rv_min_soft, 0.1)
        rv_pen = min(0.20, rv_deficit * 0.12)
        if _is_major_pair(pair):
            rv_pen *= float(getattr(config, "RV_PENALTY_MAJOR_MULT", 0.35) or 0.35)
        if "TREND" in str(regime or "").upper():
            rv_pen *= float(getattr(config, "RV_PENALTY_TREND_MULT", 0.55) or 0.55)
        if trend >= 0.62 and exec_q >= 0.65:
            rv_pen *= 0.5
        if rv_pen > 0.03:
            penalties["weak_rv"] = round(rv_pen, 4)
            total_pen += rv_pen

    if euph >= 0.55 and exp_state != "HEALTHY_EXPANSION":
        penalties["high_euphoria"] = min(0.18, euph * 0.22)
        total_pen += penalties["high_euphoria"]

    if cex.get("blocked") and trap >= 0.58 and exec_q < 0.42:
        penalties["cex_hard_context"] = float(getattr(config, "STRUCTURE_PENALTY_CEX_HARD", 0.20) or 0.20)
        total_pen += penalties["cex_hard_context"]
    elif cex.get("blocked"):
        penalties["cex_soft"] = min(0.12, _f(cex.get("penalty"), 0.08))
        total_pen += penalties["cex_soft"]

    spread_frac = _f(getattr(ob_met, "spread_pct", 0) if ob_met else 0) / 100.0
    if spread_frac > float(getattr(config, "STRUCTURE_THIN_SPREAD_FRAC", 0.008) or 0.008):
        penalties["thin_spread"] = min(
            0.20,
            spread_frac / max(float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01), 1e-6) * 0.08,
        )
        total_pen += penalties["thin_spread"]

    total_pen = min(0.45, total_pen)

    base_structure = _clamp(
        0.34 * cont + 0.22 * exp_q + 0.14 * _f(mce.get("pullback_quality"))
        + 0.16 * liq + 0.14 * trend
    )
    adjusted = _clamp(base_structure * (1.0 - total_pen))

    # Floor: strong predictive + liquidity preserves minimum structure influence
    pred = _f(pre.get("predictive_confidence"))
    if pred >= 0.68 and exec_q >= 0.62 and trap < 0.52:
        floor = 0.38 + pred * 0.22
        adjusted = max(adjusted, min(0.72, floor))

    catastrophic = (
        trap >= float(getattr(config, "STRUCTURE_CATASTROPHIC_TRAP", 0.85) or 0.85)
        and exec_q < 0.35
        and euph >= 0.75
    )

    out = {
        "structure_score_raw": round(base_structure, 4),
        "structure_score": round(adjusted, 4),
        "structure_penalty_total": round(total_pen, 4),
        "structure_penalties": penalties,
        "expansion_state": exp_state,
        "catastrophic_structure": catastrophic,
        "rv_score": round(rv, 4),
        "rv_penalty_applied": round(penalties.get("weak_rv", 0), 4),
    }

    log.info(
        "[STRUCTURE_PENALTY] pair=%s state=%s expansion=%s raw=%.2f adj=%.2f total_pen=%.2f "
        "penalties=%s catastrophic=%s",
        pair,
        state,
        exp_state,
        base_structure,
        adjusted,
        total_pen,
        penalties,
        catastrophic,
    )
    return out
