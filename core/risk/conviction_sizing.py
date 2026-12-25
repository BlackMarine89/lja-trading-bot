"""
Conviction-based dynamic position sizing from final edge and context.
"""

from __future__ import annotations

from typing import Any

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def grade_and_size(
    *,
    final_edge: float,
    trap_probability: float = 0.0,
    calibrated_confidence: float = 0.0,
    predictive_confidence: float = 0.0,
    liquidity_score: float = 0.0,
    exec_q: float = 0.0,
    portfolio_stress: float = 0.0,
    memory_expectancy: float = 0.0,
    structure_penalty: float = 0.0,
) -> dict[str, Any]:
    edge = _f(final_edge)
    trap = _f(trap_probability)
    cal = _f(calibrated_confidence) or _f(predictive_confidence)
    pred = _f(predictive_confidence)
    liq = _f(liquidity_score) or _f(exec_q)
    stress = _f(portfolio_stress)

    if edge >= float(getattr(config, "EDGE_GRADE_ELITE", 0.82) or 0.82):
        grade = "ELITE"
        mult = float(getattr(config, "EDGE_SIZE_MULT_ELITE", 1.50) or 1.50)
    elif edge >= float(getattr(config, "EDGE_GRADE_STRONG", 0.70) or 0.70):
        grade = "STRONG"
        mult = float(getattr(config, "EDGE_SIZE_MULT_STRONG", 1.00) or 1.00)
    elif edge >= float(getattr(config, "EDGE_GRADE_MODERATE", 0.58) or 0.58):
        grade = "MODERATE"
        mult = float(getattr(config, "EDGE_SIZE_MULT_MODERATE", 0.70) or 0.70)
    elif edge >= float(getattr(config, "EDGE_GRADE_SPECULATIVE", 0.45) or 0.45):
        grade = "SPECULATIVE"
        mult = float(getattr(config, "EDGE_SIZE_MULT_SPECULATIVE", 0.35) or 0.35)
    else:
        return {
            "trade_grade": "WEAK",
            "size_mult": 0.0,
            "proceed": False,
            "reject_reason": "EDGE_BELOW_MINIMUM",
        }

    if trap >= 0.70 and liq < 0.45:
        mult *= 0.5
    elif trap >= 0.55:
        mult *= 0.75
    if cal > 0 and pred > 0 and cal < pred * 0.5:
        mult *= 0.85
    if stress >= 0.65:
        mult *= float(getattr(config, "PORTFOLIO_STRESS_SIZE_MULT", 0.75) or 0.75)
    if memory_expectancy < -0.1:
        mult *= 0.8
    elif memory_expectancy > 0.12:
        mult *= 1.05
    mult *= max(0.25, 1.0 - _f(structure_penalty) * 0.5)

    mult = max(0.2, min(float(getattr(config, "EDGE_SIZE_MULT_CAP", 1.55) or 1.55), mult))

    return {
        "trade_grade": grade,
        "size_mult": round(mult, 4),
        "proceed": True,
        "reject_reason": "",
    }


def grade_position_size_mult(trade_grade: str) -> float:
    """
    Live allocation grade ladder (A/B/C) — applied at commit, not in trace-only edge_mult.

    A+ (ELITE/STRONG): 100%  |  B (MODERATE/CONSENSUS_*): 50%  |  C (SPECULATIVE): 25%
    """
    if not bool(getattr(config, "GRADE_POSITION_SIZING_ENABLED", True)):
        return 1.0
    g = str(trade_grade or "").strip().upper()
    if g in ("ELITE", "STRONG", "A", "A+"):
        return float(getattr(config, "SIZE_GRADE_A_MULT", 1.0) or 1.0)
    if g in ("MODERATE", "CONSENSUS_C", "CONSENSUS_B", "CONSENSUS_A", "B", "BORDERLINE_C"):
        return float(getattr(config, "SIZE_GRADE_B_MULT", 0.5) or 0.5)
    if g in ("SPECULATIVE", "C", "WEAK"):
        return float(getattr(config, "SIZE_GRADE_C_MULT", 0.25) or 0.25)
    return float(getattr(config, "SIZE_GRADE_B_MULT", 0.5) or 0.5)


def apply_grade_position_sizing(signal: Any, allocation_usdt: float) -> float:
    """Scale live notional by trade grade; preserves signal._grade_size_mult for audit."""
    alloc = _f(allocation_usdt)
    if alloc <= 0:
        return 0.0
    grade = str(
        getattr(signal, "trade_grade", "")
        or getattr(signal, "_trade_grade", "")
        or ""
    )
    mult = grade_position_size_mult(grade)
    try:
        signal._grade_size_mult = mult
    except Exception:
        pass
    if mult >= 0.999:
        return alloc
    return round(max(0.0, alloc * mult), 4)
