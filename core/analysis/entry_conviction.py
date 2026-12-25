"""
Entry conviction — selective aggression without weakening hard risk gates.

Computes a 0..1 conviction score, classifies healthy continuation, applies
soft-penalty caps, and A+ setup relaxations (never overrides hard trap / meme / spread disasters).
"""

from __future__ import annotations

import math
from typing import Any, Optional

import config
from core.analysis.asset_classifier import MEME_COIN, classify_pair
from core.analysis.regime_detector import RegimeDetail


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def build_exhaustion_adaptive_context(
    *,
    predictive_pre: Optional[dict[str, Any]],
    ob_met: Any,
    rd: RegimeDetail,
    spread_pct: float,
) -> dict[str, Any]:
    """Context bundle for continuation-exhaustion penalty adaptation."""
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    trap = _f(pre.get("trap_probability"))
    exec_q = _f(pre.get("execution_quality_prediction"), 0.5)
    imbalance = 1.0
    sell_wall = False
    ob_ok = False
    if ob_met is not None:
        try:
            imbalance = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            sell_wall = bool(getattr(ob_met, "sell_wall_present", False))
            dist = _f(getattr(ob_met, "sell_wall_distance", 99.0), 99.0)
            ob_ok = bool(getattr(ob_met, "valid", False))
            aggressive_wall = sell_wall and dist <= 0.35
        except Exception:
            aggressive_wall = False
    else:
        aggressive_wall = False

    spread_soft = float(getattr(config, "CONVICTION_MAX_SPREAD_PCT", 0.45) or 0.45)
    return {
        "trap": trap,
        "exec_q": exec_q,
        "buyer_dominance": imbalance >= 1.02,
        "liquidity_ok": ob_ok and imbalance >= 0.85,
        "adx": _f(getattr(rd, "adx", 0)),
        "persist": bool(getattr(rd, "trend_persistence", False)),
        "spread_pct": float(spread_pct or 0),
        "spread_ok": float(spread_pct or 0) <= spread_soft,
        "trend_up": str(getattr(rd, "trend_direction", "")).lower() == "up",
        "aggressive_sell_wall": aggressive_wall,
        "predictive_allow": bool(pre.get("allow_entry", True)),
        "combined_conf": _f(pre.get("combined_entry_confidence", pre.get("predictive_confidence"))),
    }


def qualifies_high_quality_exhaustion_relief(ctx: dict[str, Any]) -> bool:
    """All conditions for adaptive exhaustion downgrade (Part 1)."""
    if not ctx:
        return False
    if ctx.get("aggressive_sell_wall"):
        return False
    return (
        _f(ctx.get("trap")) < float(getattr(config, "CONVICTION_TRAP_SOFT_MAX", 0.48) or 0.48)
        and _f(ctx.get("exec_q")) > float(getattr(config, "CONVICTION_EXEC_Q_MIN", 0.68) or 0.68)
        and bool(ctx.get("buyer_dominance"))
        and bool(ctx.get("liquidity_ok"))
        and _f(ctx.get("adx")) > float(getattr(config, "CONVICTION_ADX_MIN", 28) or 28)
        and bool(ctx.get("persist"))
        and bool(ctx.get("spread_ok"))
        and bool(ctx.get("predictive_allow"))
    )


def classify_healthy_continuation(
    *,
    rd: RegimeDetail,
    df_primary_row_context: Optional[dict[str, Any]] = None,
    ob_met: Any,
    predictive_pre: Optional[dict[str, Any]],
    expansion_ratio: float = 1.0,
    vertical_candle: bool = False,
) -> tuple[bool, list[str]]:
    """
    HEALTHY continuation: orderly trend participation without parabolic exhaustion signature.
    """
    reasons: list[str] = []
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}

    atr_pct = _f(getattr(rd, "atr_pct", 0.02))
    hi_vol = atr_pct >= float(getattr(config, "REGIME_ATR_HIGH_PCT", 0.025) or 0.025)

    if vertical_candle and hi_vol:
        return False, ["vertical_hot"]

    if expansion_ratio >= float(getattr(config, "HEALTHY_CONT_MAX_EXPANSION", 1.55) or 1.55):
        return False, ["range_expansion_hot"]

    cont_q = _f(getattr(rd, "continuation_quality", 0))
    regime = str(getattr(rd, "regime", ""))
    imb = 1.0
    wall = False
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            wall = bool(getattr(ob_met, "sell_wall_present", False))
            dist = _f(getattr(ob_met, "sell_wall_distance", 99), 99)
            if wall and dist < 0.25:
                return False, ["tight_sell_wall"]
        except Exception:
            pass

    trap = _f(pre.get("trap_probability"))
    if trap >= 0.55:
        return False, ["elevated_trap"]

    min_adx = float(getattr(config, "HEALTHY_CONT_MIN_ADX", 18) or 18)
    min_imb = float(getattr(config, "HEALTHY_CONT_MIN_IMBALANCE", 0.92) or 0.92)
    min_cq = float(getattr(config, "HEALTHY_CONT_MIN_CONT_Q", 0.28) or 0.28)
    max_cq = float(getattr(config, "HEALTHY_CONT_MAX_CONT_Q", 0.80) or 0.80)

    trend_up = str(getattr(rd, "trend_direction", "")).lower() == "up"
    orderly = (
        trend_up
        and _f(getattr(rd, "adx", 0)) >= min_adx
        and imb >= min_imb
        and cont_q >= min_cq
        and cont_q <= max_cq
        and regime in ("TRENDING", "TRENDING_VOLATILE")
    )
    if orderly:
        reasons.append("orderly_trend_pullback")
        return True, reasons

    volatile_min_adx = float(getattr(config, "HEALTHY_CONT_VOLATILE_MIN_ADX", 16) or 16)
    predictive_ok = bool(pre.get("allow_entry", True)) and _f(
        pre.get("predictive_confidence", pre.get("combined_entry_confidence"))
    ) >= 0.55
    volatile_pullback = (
        regime == "TRENDING_VOLATILE"
        and _f(getattr(rd, "adx", 0)) >= volatile_min_adx
        and imb >= 0.88
        and cont_q >= 0.22
        and predictive_ok
        and trap < 0.48
    )
    if volatile_pullback:
        reasons.append("volatile_pullback")
        return True, reasons

    return False, ["not_classified"]


def trade_memory_style_adjustment(
    *,
    regime: str,
    adx: float,
    continuation_quality: float,
    btc_bias: str,
) -> float:
    """
    Prefer calmer pullback continuation vs euphoric chase (cluster insight).

    Positive = boost score fraction; negative = penalty fraction.
    """
    adj = 0.0
    regime_u = (regime or "").upper()
    cq = float(continuation_quality or 0)
    if "TREND" in regime_u and adx < 28 and cq < 0.45:
        adj += float(getattr(config, "TRADE_MEMORY_CALM_PULLBACK_BONUS", 0.02) or 0.02)
    if regime_u == "TRENDING_VOLATILE" and cq > 0.75:
        adj -= float(getattr(config, "TRADE_MEMORY_EUPHORIC_CHASE_PENALTY", 0.03) or 0.03)
    if str(btc_bias or "").lower() == "bearish" and cq < 0.40:
        adj += float(getattr(config, "TRADE_MEMORY_BEAR_CALM_CONT_BONUS", 0.01) or 0.01)
    return adj


def compute_conviction_score(
    *,
    pair: str,
    rd: RegimeDetail,
    ml_confidence: float,
    predictive_pre: Optional[dict[str, Any]],
    ob_met: Any,
    spread_pct: float,
    vol_ratio: float,
    pullback: bool,
    healthy_continuation: bool,
) -> tuple[float, dict[str, Any]]:
    """Aggregate conviction 0..1 with interpretable breakdown."""
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    w_sum = 0.0
    acc = 0.0

    def add(w: float, v: float) -> None:
        nonlocal w_sum, acc
        w_sum += w
        acc += w * _f(v, 0)

    add(0.18, _f(getattr(rd, "regime_strength", 0)) / 100.0)
    add(0.14, min(1.0, _f(getattr(rd, "adx", 0)) / 40.0))
    add(0.12, 1.0 if getattr(rd, "trend_persistence", False) else 0.35)

    imb = 1.0
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
        except Exception:
            pass
    liq_score = min(1.0, max(0.0, (imb - 0.85) / 0.5))
    add(0.12, liq_score)

    spr = float(spread_pct or 0)
    spr_score = max(0.0, 1.0 - spr / max(float(getattr(config, "CONVICTION_SPREAD_REF_PCT", 0.6) or 0.6), 0.05))
    add(0.10, spr_score)

    pred_c = _f(pre.get("combined_entry_confidence", pre.get("predictive_confidence")), 0.5)
    add(0.14, pred_c)
    add(0.12, float(ml_confidence))

    if healthy_continuation:
        add(0.08, 1.0)
    if pullback:
        add(0.06, 1.0)
    if vol_ratio >= 1.0:
        add(0.04, min(1.0, (vol_ratio - 1.0) / 1.5 + 0.5))

    conviction = acc / w_sum if w_sum > 0 else 0.0
    conviction = round(max(0.0, min(1.0, conviction)), 4)

    breakdown = {
        "liquidity_imbalance": round(imb, 3),
        "spread_quality": round(spr_score, 3),
        "predictive_conf": round(pred_c, 3),
        "ml_confidence": round(float(ml_confidence), 3),
        "healthy_continuation": healthy_continuation,
        "pullback": pullback,
    }
    return conviction, breakdown


def hard_risk_blocks_conviction_override(
    pair: str,
    predictive_pre: Optional[dict[str, Any]],
) -> bool:
    """Never apply A+ relaxations when hard structural risk is present."""
    try:
        if classify_pair(pair).asset_class == MEME_COIN:
            return True
    except Exception:
        pass
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    if not bool(pre.get("allow_entry", True)):
        return True
    if bool(pre.get("hard_veto")):
        return True
    trap = _f(pre.get("trap_probability"))
    if trap >= float(getattr(config, "CONVICTION_OVERRIDE_TRAP_GUARD", 0.50) or 0.50):
        return True
    return False


def apply_soft_penalty_cap(
    components: list[float],
    *,
    hard_risk: bool,
) -> tuple[float, float]:
    """
    Sum soft penalties with an upper cap (death-by-thousand-cuts guard).

    Returns (raw_sum, capped_sum).
    """
    raw = sum(max(0.0, float(x)) for x in components)
    cap = float(getattr(config, "SOFT_PENALTY_CAP", 0.16) or 0.16)
    if hard_risk:
        return raw, raw
    return raw, min(raw, cap)


def conviction_threshold_relax(conviction: float) -> float:
    """Lower min_score slightly for extreme conviction (bounded)."""
    thr = float(getattr(config, "CONVICTION_A_PLUS_THRESHOLD", 0.82) or 0.82)
    if conviction < thr:
        return 0.0
    step = float(getattr(config, "CONVICTION_THRESHOLD_RELAX", 0.018) or 0.018)
    # Scale with how far above threshold
    excess = min(0.12, (conviction - thr) / max(1e-9, 1.0 - thr))
    return round(step * (0.5 + excess), 4)


def dampen_directional_mult(mult: float, conviction: float) -> float:
    """Pull multiplicative directional penalty toward 1.0 when conviction is very high."""
    thr = float(getattr(config, "CONVICTION_DIRECTION_DAMP_THRESHOLD", 0.78) or 0.78)
    if conviction < thr or mult >= 0.999:
        return mult
    damp = float(getattr(config, "CONVICTION_DIRECTION_DAMP_STRENGTH", 0.45) or 0.45)
    # mult is typically < 1 for bearish penalty
    return min(1.0, mult + (1.0 - mult) * damp * min(1.0, (conviction - thr) / (1.0 - thr)))
