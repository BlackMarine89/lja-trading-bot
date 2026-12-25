"""
Adaptive Veto Engine — probabilistic veto from euphoria, trap, market quality, context.

Non-destructive: produces veto_probability + penalty; hard BLOCK only above threshold.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        v = lo
    return max(lo, min(hi, v))


def _score_euphoria(
    *,
    cex: dict[str, Any],
    mce: dict[str, Any],
    df_primary: Optional[pd.DataFrame],
) -> tuple[float, dict[str, float]]:
    comp: dict[str, float] = {}
    vert = 1.0 if cex.get("vertical_candle") else 0.0
    exp_r = _f(cex.get("expansion_ratio"), 1.0)
    exp_strength = _f(cex.get("expansion_strength"))
    euph_mce = _f(mce.get("euphoria_risk"))
    ema_dist = _f(cex.get("ema_dist_atr"))
    comp["vertical"] = vert
    comp["expansion_ratio"] = _clamp((exp_r - 1.0) / 2.0)
    comp["expansion_strength"] = exp_strength
    comp["mce_euphoria"] = euph_mce
    comp["ema_extension"] = _clamp(ema_dist / 3.0)
    score = (
        0.28 * vert
        + 0.22 * comp["expansion_ratio"]
        + 0.20 * exp_strength
        + 0.18 * euph_mce
        + 0.12 * comp["ema_extension"]
    )
    return _clamp(score), comp


def _score_trap(
    *,
    predictive_pre: dict[str, Any],
    ob_met: Any,
    memory: dict[str, Any],
) -> tuple[float, dict[str, float]]:
    pre = predictive_pre or {}
    trap = _f(pre.get("trap_probability"))
    comp = {"trap_probability": trap}
    imb = 1.0
    spread_inst = 0.0
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            sp = _f(getattr(ob_met, "spread_pct", 0))
            comp["spread_pct"] = sp
            spread_inst = _clamp(sp / 0.8)
            if imb < 0.92:
                comp["imbalance_weak"] = _clamp(1.0 - imb)
        except Exception:
            pass
    mem_trap = _f(memory.get("trap_frequency"), 0.35)
    comp["memory_trap_freq"] = mem_trap
    score = (
        0.45 * trap
        + 0.20 * spread_inst
        + 0.15 * _clamp(1.0 - imb / 1.05)
        + 0.20 * mem_trap
    )
    return _clamp(score), comp


def _score_market_quality(
    *,
    mce: dict[str, Any],
    predictive_pre: dict[str, Any],
    ob_met: Any,
) -> tuple[float, dict[str, float]]:
    pre = predictive_pre or {}
    rv = _f(mce.get("rv_score"), 1.0)
    cont = _f(mce.get("continuation_score"), 0.5)
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)
    liq = _f(pre.get("liquidity_score"), 0.5)
    comp = {
        "rv_score": rv,
        "continuation_score": cont,
        "execution_quality": exec_q,
        "liquidity_score": liq,
    }
    rv_weak = 1.0 - _clamp((rv - 0.8) / 1.5)
    quality = (
        0.25 * _clamp(cont)
        + 0.25 * exec_q
        + 0.20 * liq
        + 0.15 * (1.0 - rv_weak)
        + 0.15 * _clamp(mce.get("expansion_quality"), 0.5)
    )
    if ob_met is not None and not bool(getattr(ob_met, "valid", True)):
        quality *= 0.7
    return _clamp(1.0 - quality), comp


def _score_context(
    *,
    btc_bias: str,
    portfolio: dict[str, Any],
    open_positions: int,
) -> tuple[float, dict[str, float]]:
    comp: dict[str, float] = {}
    stress = 0.0
    if str(btc_bias).lower() == "bearish":
        stress += 0.18
        comp["btc_bearish"] = 0.18
    corr = _f(portfolio.get("correlation_stress"))
    conc = _f(portfolio.get("concentration_risk"))
    comp["correlation_stress"] = corr
    comp["concentration_risk"] = conc
    stress += 0.35 * corr + 0.25 * conc
    max_pos = int(getattr(config, "MAX_OPEN_POSITIONS", 5) or 5)
    if open_positions >= max_pos:
        stress += 0.15
        comp["position_cap"] = 0.15
    return _clamp(stress), comp


def evaluate_adaptive_veto(
    *,
    pair: str,
    predictive_pre: Optional[dict[str, Any]] = None,
    cex: Optional[dict[str, Any]] = None,
    mce: Optional[dict[str, Any]] = None,
    ob_met: Any = None,
    df_primary: Optional[pd.DataFrame] = None,
    memory: Optional[dict[str, Any]] = None,
    portfolio: Optional[dict[str, Any]] = None,
    btc_bias: str = "neutral",
    open_positions: int = 0,
) -> dict[str, Any]:
    """
    Probabilistic veto evaluation.

    decision: ALLOW | PENALIZE | BLOCK
    """
    if not bool(getattr(config, "ADAPTIVE_VETO_ENABLED", True)):
        return {
            "enabled": False,
            "veto_probability": 0.0,
            "decision": "ALLOW",
            "severity": "none",
            "adaptive_penalty": 0.0,
        }

    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    cex_d = dict(cex or {})
    mce_d = dict(mce or {})
    mem = memory if isinstance(memory, dict) else {}
    port = portfolio if isinstance(portfolio, dict) else {}

    euph, euph_c = _score_euphoria(cex=cex_d, mce=mce_d, df_primary=df_primary)
    trap, trap_c = _score_trap(predictive_pre=pre, ob_met=ob_met, memory=mem)
    mkt_bad, mkt_c = _score_market_quality(mce=mce_d, predictive_pre=pre, ob_met=ob_met)
    ctx, ctx_c = _score_context(
        btc_bias=btc_bias,
        portfolio=port,
        open_positions=open_positions,
    )

    w_e = float(getattr(config, "VETO_WEIGHT_EUPHORIA", 0.30) or 0.30)
    w_t = float(getattr(config, "VETO_WEIGHT_TRAP", 0.32) or 0.32)
    w_m = float(getattr(config, "VETO_WEIGHT_MARKET", 0.23) or 0.23)
    w_c = float(getattr(config, "VETO_WEIGHT_CONTEXT", 0.15) or 0.15)

    veto_p = _clamp(w_e * euph + w_t * trap + w_m * mkt_bad + w_c * ctx)

    # Strong continuation + liquidity can relieve veto
    cont_q = _f(mce_d.get("continuation_score"))
    exec_q = _f(pre.get("execution_quality_prediction"))
    if (
        cont_q >= 0.62
        and exec_q >= 0.68
        and _f(pre.get("trap_probability")) < 0.45
        and str(mce_d.get("momentum_state", "")).upper() in ("HEALTHY_RUNNER", "EARLY_CONTINUATION")
    ):
        relief = float(getattr(config, "VETO_CONTINUATION_RELIEF", 0.18) or 0.18)
        veto_p = max(0.0, veto_p - relief)

    hard_min = float(getattr(config, "ADAPTIVE_VETO_HARD_BLOCK_MIN", 0.86) or 0.86)
    pen_min = float(getattr(config, "ADAPTIVE_VETO_PENALIZE_MIN", 0.52) or 0.52)
    max_pen = float(getattr(config, "ADAPTIVE_VETO_MAX_PENALTY", 0.14) or 0.14)

    if veto_p >= hard_min:
        decision = "BLOCK"
        severity = "high"
        penalty = max_pen
    elif veto_p >= pen_min:
        decision = "PENALIZE"
        severity = "medium"
        penalty = max_pen * ((veto_p - pen_min) / max(1e-6, hard_min - pen_min))
    else:
        decision = "ALLOW"
        severity = "low" if veto_p > 0.35 else "none"
        penalty = 0.0

    # Predictive hard veto — only catastrophic reasons force BLOCK
    hv_reason = str(pre.get("hard_veto_reason") or "")
    catastrophic_hv = {
        "exec_quality_critical",
        "liquidity_trap_critical",
        "spread_near_hard_limit",
        "trap_absolute_veto",
        "meme_trap_volatile",
    }
    if pre.get("hard_veto") and hv_reason in catastrophic_hv:
        decision = "BLOCK"
        veto_p = max(veto_p, 0.92)
        severity = "high"
    elif pre.get("hard_veto"):
        decision = "PENALIZE"
        severity = "medium"
        penalty = max(penalty, max_pen * 0.65)

    out = {
        "enabled": True,
        "pair": pair,
        "trap_probability": round(_f(pre.get("trap_probability")), 4),
        "euphoria_score": round(euph, 4),
        "continuation_quality": round(cont_q, 4),
        "market_quality_risk": round(mkt_bad, 4),
        "context_stress": round(ctx, 4),
        "veto_probability": round(veto_p, 4),
        "decision": decision,
        "severity": severity,
        "adaptive_penalty": round(penalty, 4),
        "components": {
            "euphoria": euph_c,
            "trap": trap_c,
            "market": mkt_c,
            "context": ctx_c,
        },
    }

    log.info(
        "[ADAPTIVE_VETO] pair=%s trap_probability=%.2f euphoria_score=%.2f "
        "continuation_quality=%.2f veto_probability=%.2f decision=%s severity=%s penalty=%.3f",
        pair,
        out["trap_probability"],
        euph,
        cont_q,
        veto_p,
        decision,
        severity,
        penalty,
    )
    return out
