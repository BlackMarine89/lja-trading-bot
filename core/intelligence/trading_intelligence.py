"""
Trading Intelligence Orchestrator — unified entry for memory, veto, opportunity, calibration.

Called from main._evaluate_pair; preserves backward compatibility when disabled.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def evaluate_entry_intelligence(
    *,
    pair: str,
    df_primary: Optional[pd.DataFrame],
    df_trend: Optional[pd.DataFrame],
    ob_met: Any,
    predictive_pre: dict[str, Any],
    cex: dict[str, Any],
    mce: dict[str, Any],
    regime: str,
    btc_bias: str,
    engine: Any,
    rd_detail: Any = None,
    raw_ml_score: float = 0.0,
) -> dict[str, Any]:
    """
    Run intelligence stack for one pair evaluation cycle.

    Returns merged snapshot for runtime dashboard + decision hints.
    """
    if not bool(getattr(config, "TRADING_INTELLIGENCE_ENABLED", True)):
        return {"enabled": False}

    from core.behavior.trade_quality_memory import evaluate_pair_memory
    from core.portfolio.portfolio_intelligence import analyze_portfolio
    from core.protection.adaptive_veto_engine import evaluate_adaptive_veto
    from core.scanner.opportunity_scanner import score_opportunity
    from core.ml.confidence_calibrator import calibrate_confidence

    open_pos = list(getattr(engine, "open_positions", []) or [])
    equity = float(getattr(engine, "_last_equity_quote", 0) or 0)
    port = analyze_portfolio(open_pos, btc_bias=btc_bias, equity_quote=equity)

    setup_type = "continuation"
    if mce:
        st = str(mce.get("momentum_state", "")).upper()
        if st == "OVEREXTENDED":
            setup_type = "volatility_expansion"
        elif "EARLY" in st:
            setup_type = "pullback"

    memory = evaluate_pair_memory(
        pair,
        regime=regime,
        setup_type=setup_type,
        btc_bias=btc_bias,
    )

    uncertainty = 0.0
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    if pre.get("hard_veto"):
        uncertainty = 0.4
    uncertainty += float(port.get("correlation_stress") or 0) * 0.35
    uncertainty += float(port.get("concentration_risk") or 0) * 0.25
    uncertainty = min(0.85, uncertainty)

    cal = calibrate_confidence(
        raw_ml_score or float(pre.get("predictive_confidence") or 0.5),
        pair=pair,
        regime=regime,
        market_uncertainty=uncertainty,
    )

    opp = score_opportunity(pair, df_primary, df_trend, ob_met=ob_met)

    veto = evaluate_adaptive_veto(
        pair=pair,
        predictive_pre=pre,
        cex=cex,
        mce=mce,
        ob_met=ob_met,
        df_primary=df_primary,
        memory=memory,
        portfolio=port,
        btc_bias=btc_bias,
        open_positions=len(open_pos),
    )

    combined_penalty = (
        float(veto.get("adaptive_penalty") or 0)
        + max(0.0, -float(memory.get("final_memory_adjustment") or 0))
    )
    combined_boost = max(0.0, float(memory.get("final_memory_adjustment") or 0))

    allow_entry = veto.get("decision") != "BLOCK"
    if not allow_entry:
        log.info(
            "[INTELLIGENCE_DECISION] pair=%s BLOCK veto_p=%.2f reason=adaptive_veto "
            "memory_adj=%+.3f calibrated=%.2f opportunity=%.2f",
            pair,
            float(veto.get("veto_probability") or 0),
            float(memory.get("final_memory_adjustment") or 0),
            float(cal.get("calibrated_confidence") or 0),
            float(opp.get("opportunity_score") or 0),
        )
    else:
        log.info(
            "[INTELLIGENCE_DECISION] pair=%s %s veto_p=%.2f penalty=%.3f boost=%.3f "
            "calibrated=%.2f opportunity=%.2f memory_conf=%.2f",
            pair,
            veto.get("decision"),
            float(veto.get("veto_probability") or 0),
            combined_penalty,
            combined_boost,
            float(cal.get("calibrated_confidence") or 0),
            float(opp.get("opportunity_score") or 0),
            float(memory.get("memory_confidence") or 0),
        )

    return {
        "enabled": True,
        "pair": pair,
        "allow_entry": allow_entry,
        "veto": veto,
        "memory": memory,
        "calibration": cal,
        "opportunity": opp,
        "portfolio": port,
        "combined_penalty": round(combined_penalty, 4),
        "combined_boost": round(combined_boost, 4),
        "calibrated_confidence": cal.get("calibrated_confidence"),
    }


def build_intelligence_dashboard_snapshot(engine: Any) -> dict[str, Any]:
    """Aggregate layers for runtime_state.json (no heavy recompute)."""
    from core.behavior.trade_quality_memory import dashboard_snapshot as mem_dash
    from core.analytics.post_trade_analytics import get_analytics_for_dashboard
    from core.ml.adaptive_feedback_engine import dashboard_snapshot as fb_dash

    last = getattr(engine, "_last_intelligence", None)
    if not isinstance(last, dict):
        last = {}
    by_pair = getattr(engine, "_intelligence_by_pair", None)
    if not isinstance(by_pair, dict):
        by_pair = {}

    analytics = {}
    try:
        if bool(getattr(config, "POST_ANALYTICS_BACKGROUND", True)):
            analytics = get_analytics_for_dashboard()
    except Exception:
        log.debug("[INTELLIGENCE] analytics snapshot skipped", exc_info=True)

    win_lessons = {}
    lose_lessons = {}
    try:
        from core.ml.win_lesson_engine import dashboard_snapshot as win_lesson_dash

        win_lessons = win_lesson_dash()
    except Exception:
        log.debug("[INTELLIGENCE] win_lesson snapshot skipped", exc_info=True)
    try:
        from core.ml.lose_lesson_engine import dashboard_snapshot as lose_lesson_dash

        lose_lessons = lose_lesson_dash()
    except Exception:
        log.debug("[INTELLIGENCE] lose_lesson snapshot skipped", exc_info=True)

    return {
        "last": last,
        "by_pair": dict(list(by_pair.items())[-20:]),
        "trade_quality_memory": mem_dash(),
        "win_lessons": win_lessons,
        "lose_lessons": lose_lessons,
        "post_trade_analytics": analytics,
        "adaptive_feedback": fb_dash(),
    }
