"""
Consensus engine — specialist scores + weighted fusion (0–100).

Replaces courtroom-style sequential vetoes with probabilistic evidence aggregation.
Hard vetoes remain only for absolute infrastructure/risk blocks (spread, stale book,
critical exec quality, risk manager).
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

# Predictive reasons that stay absolute hard vetoes in consensus mode.
ABSOLUTE_PREDICTIVE_VETO_REASONS = frozenset(
    {
        "exec_quality_critical",
        "liquidity_trap_critical",
        "spread_near_hard_limit",
        "trap_absolute_veto",
        "orderbook_stale",
        "orderbook_unavailable",
    }
)

# Soft vetoes → penalty magnitude (0–1 scale applied to consensus).
SOFT_VETO_PENALTY: dict[str, float] = {
    "trap_probability_high": 0.12,
    "bearish_trend_long_block": 0.08,
    "meme_trap_volatile": 0.14,
    "high_atr_poor_exec": 0.10,
    "wall_and_spread_stress": 0.11,
    "trap_borderline_reject": 0.09,
    "tp_unlikely_stagnant": 0.07,
}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def consensus_mode_enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_MODE_ENABLED", True))


def consensus_ranking_enabled() -> bool:
    return bool(getattr(config, "CONSENSUS_RANKING_ENABLED", True)) and consensus_mode_enabled()


def is_absolute_predictive_veto(reason: str) -> bool:
    return str(reason or "").strip() in ABSOLUTE_PREDICTIVE_VETO_REASONS


def apply_consensus_veto_policy(pre: dict[str, Any]) -> dict[str, Any]:
    """
    Convert non-absolute predictive hard_veto into trap/consensus penalties.
    Called at end of assess_predictive_market_behavior when consensus mode is on.
    """
    if not consensus_mode_enabled():
        return pre
    if not pre.get("hard_veto"):
        return pre
    reason = str(pre.get("hard_veto_reason") or "")
    if is_absolute_predictive_veto(reason):
        return pre
    pen = float(SOFT_VETO_PENALTY.get(reason, 0.10) or 0.10)
    out = dict(pre)
    out["consensus_veto_penalty"] = pen
    out["soft_veto_reason"] = reason
    out["hard_veto"] = False
    out["hard_veto_reason"] = ""
    out["trap_penalty"] = max(_f(out.get("trap_penalty")), pen)
    out["allow_entry"] = True
    return out


def _btc_specialist_score(btc_bias: str, trace: dict[str, Any] | None = None) -> float:
    b = str(btc_bias or "neutral").lower()
    if b in ("bullish", "bull"):
        base = 1.0
    elif b in ("strong_neutral", "neutral"):
        base = 0.85
    else:
        base = 0.40

    # Alt decoupling: strong structure/predictive while BTC bearish → reduced penalty.
    if trace and base < 0.75:
        struct = _clamp(_f(trace.get("structure_score")))
        pred = _clamp(_f(trace.get("predictive_confidence"), 0.5))
        decouple = struct * 0.6 + pred * 0.4
        if decouple >= 0.62:
            boost = min(0.35, (decouple - 0.55) * 0.65)
            base = min(0.82, base + boost)
    return base


def _regime_specialist_score(trace: dict[str, Any], regime: str) -> tuple[float, float]:
    """Return (score, confidence) for regime specialist."""
    if not trace.get("market_permission", True):
        return 0.0, 1.0
    r = str(regime or trace.get("regime") or "").upper()
    if "TREND" in r and "VOL" not in r:
        score = 0.90
    elif "BREAKOUT" in r or "BULL" in r:
        score = 0.85
    elif "VOLAT" in r or "CHOP" in r:
        score = 0.45
    elif "LOW_PART" in r:
        score = 0.10
    else:
        score = 0.55
    mult = _f(trace.get("market_risk_multiplier"), 1.0)
    score = _clamp(score * mult)
    conf = 0.75 if trace.get("market_permission") else 0.95
    return score, conf


def build_specialist_scores(
    trace: dict[str, Any],
    *,
    predictive_pre: dict[str, Any] | None = None,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """Extract normalized specialist outputs from a decision trace."""
    pre = predictive_pre or trace.get("_predictive_pre") or {}
    regime = str(trace.get("regime") or "")
    structure = _clamp(_f(trace.get("structure_score")))
    pred_conf = _clamp(_f(trace.get("predictive_confidence"), _f(pre.get("predictive_confidence"))))
    trap = _clamp(_f(trace.get("trap_probability"), _f(pre.get("trap_probability"))))
    exec_q = _clamp(_f(trace.get("execution_quality"), _f(pre.get("execution_quality_prediction"))))
    mem_hist = _clamp(_f(trace.get("historical_confidence"), 0.5))
    mem_adj = _f(trace.get("memory_adjustment"))
    regime_score, regime_conf = _regime_specialist_score(trace, regime)

    predictive_score = _clamp(pred_conf * (1.0 - trap * 0.65))
    risk_penalty = -_clamp(trap * 0.15 + _f(pre.get("consensus_veto_penalty")) + _f(pre.get("trap_penalty")) * 0.5)

    return {
        "regime": {
            "score": round(regime_score, 4),
            "confidence": round(regime_conf, 4),
            "question": "Does market regime support trend-following?",
        },
        "mce": {
            "score": round(structure, 4),
            "question": "Is momentum structure healthy?",
        },
        "predictive": {
            "score": round(predictive_score, 4),
            "risk_penalty": round(risk_penalty, 4),
            "question": "Trap / continuation probability?",
        },
        "memory": {
            "historical_edge": round(mem_hist + _clamp(mem_adj, -0.12, 0.12), 4),
            "question": "Historical edge for this setup?",
        },
        "liquidity": {
            "execution_quality": round(exec_q, 4),
            "question": "Can we execute cleanly at this spread/depth?",
        },
        "btc": {
            "score": round(_btc_specialist_score(btc_bias, trace), 4),
            "question": "BTC context alignment?",
        },
    }


def _consensus_weights() -> dict[str, float]:
    return {
        "regime": float(getattr(config, "CONSENSUS_W_REGIME", 0.20) or 0.20),
        "mce": float(getattr(config, "CONSENSUS_W_MCE", 0.25) or 0.25),
        "predictive": float(getattr(config, "CONSENSUS_W_PREDICTIVE", 0.15) or 0.15),
        "memory": float(getattr(config, "CONSENSUS_W_MEMORY", 0.15) or 0.15),
        "liquidity": float(getattr(config, "CONSENSUS_W_LIQUIDITY", 0.15) or 0.15),
        "btc": float(getattr(config, "CONSENSUS_W_BTC", 0.10) or 0.10),
    }


def _specialist_contribution(key: str, spec: dict[str, Any]) -> float:
    if key == "memory":
        return _clamp(_f(spec.get("historical_edge"), 0.5))
    if key == "predictive":
        base = _f(spec.get("score"))
        pen = abs(min(0.0, _f(spec.get("risk_penalty"))))
        return _clamp(base - pen)
    if key == "liquidity":
        return _f(spec.get("execution_quality"))
    return _f(spec.get("score"))


def compute_atr_consensus_penalty(atr_pct: float) -> float:
    """
    Volatility penalty on consensus 0–100 scale (not a veto).

    atr_pct is fractional (0.06 = 6%):
      3% → 0, 5% → -3, 7% → -7, 9% → -12
    """
    if not bool(getattr(config, "CONSENSUS_ATR_PENALTY_ENABLED", True)):
        return 0.0
    pct = max(0.0, _f(atr_pct) * 100.0)
    if pct <= 3.0:
        return 0.0
    if pct <= 5.0:
        return -3.0 * (pct - 3.0) / 2.0
    if pct <= 7.0:
        return -3.0 - 4.0 * (pct - 5.0) / 2.0
    if pct <= 9.0:
        return -7.0 - 5.0 * (pct - 7.0) / 2.0
    extra = pct - 9.0
    return max(-18.0, -12.0 - 1.5 * extra)


def _atr_pct_from_trace(trace: dict[str, Any]) -> float:
    rd = trace.get("_rd_detail")
    if rd is not None:
        try:
            v = float(getattr(rd, "atr_pct", 0) or 0)
            if v > 0:
                return v
        except Exception:
            pass
    snap = trace.get("structure_snapshot") or {}
    spread_frac = _f(snap.get("spread_frac"))
    if spread_frac > 0:
        return spread_frac
    comps = trace.get("components") or {}
    return _f(comps.get("atr_pct"))


def consensus_fallback_min_score() -> float:
    return float(getattr(config, "CONSENSUS_FALLBACK_MIN_SCORE", 58.0) or 58.0)


def compute_consensus_score(
    specialists: dict[str, Any],
    *,
    trace: dict[str, Any] | None = None,
) -> tuple[float, dict[str, Any]]:
    """
    Weighted fusion → consensus_score 0–100 plus per-specialist breakdown.
    """
    weights = _consensus_weights()
    w_sum = sum(weights.values()) or 1.0
    breakdown: dict[str, Any] = {}
    raw = 0.0
    for key, w in weights.items():
        spec = specialists.get(key) or {}
        contrib = _specialist_contribution(key, spec)
        weighted = (w / w_sum) * contrib
        raw += weighted
        breakdown[key] = {
            "weight": round(w, 4),
            "score": round(contrib, 4),
            "weighted": round(weighted, 4),
        }

    # Penalties from structure / veto engines (already computed on trace).
    atr_pen = 0.0
    if trace:
        struct_pen = _f(trace.get("structure_penalty")) * float(
            getattr(config, "FUSION_STRUCTURE_PEN_MULT", 0.08) or 0.08
        )
        veto_pen = _f((trace.get("veto") or {}).get("adaptive_penalty"))
        raw -= struct_pen + veto_pen
        breakdown["structure_penalty"] = round(-struct_pen, 4)
        breakdown["veto_penalty"] = round(-veto_pen, 4)

        live_norm = _f(trace.get("final_live_score")) / 7.0
        if live_norm > 0:
            live_w = float(getattr(config, "CONSENSUS_LIVE_SCORE_BLEND", 0.12) or 0.12)
            raw = raw * (1.0 - live_w) + _clamp(live_norm) * live_w
            breakdown["live_score_blend"] = round(_clamp(live_norm) * live_w, 4)

        atr_pct = _atr_pct_from_trace(trace)
        atr_pen = compute_atr_consensus_penalty(atr_pct)
        if atr_pen != 0.0:
            breakdown["atr_vol_penalty"] = round(atr_pen, 2)
            breakdown["atr_pct"] = round(atr_pct * 100.0, 3)

    score_100 = round(max(0.0, min(100.0, _clamp(raw) * 100.0 + atr_pen)), 2)
    return score_100, {"weights": weights, "specialists": breakdown, "raw_0_1": round(_clamp(raw), 4)}


def consensus_min_score() -> float:
    return float(getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0)


def apply_consensus_to_trace(
    trace: dict[str, Any],
    *,
    predictive_pre: dict[str, Any] | None = None,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """Attach specialist outputs and consensus_score to a decision trace."""
    pre = predictive_pre or trace.get("_predictive_pre") or {}
    specialists = build_specialist_scores(trace, predictive_pre=pre, btc_bias=btc_bias)
    score, breakdown = compute_consensus_score(specialists, trace=trace)
    trace["specialists"] = specialists
    trace["consensus_score"] = score
    trace["consensus_breakdown"] = breakdown
    trace["consensus_min_required"] = consensus_min_score()
    trace["consensus_pass"] = score >= consensus_min_score()
    return trace


def consensus_proceeds(trace: dict[str, Any]) -> bool:
    """Whether consensus evidence supports proceeding (softens fusion binary reject)."""
    if not consensus_mode_enabled():
        return False
    return _f(trace.get("consensus_score")) >= consensus_min_score()


def consensus_fusion_bypass_size_mult(trace: dict[str, Any]) -> float:
    """Size multiplier when fusion bypassed via consensus."""
    score = _f(trace.get("consensus_score"))
    base = float(getattr(config, "CONSENSUS_BYPASS_SIZE_MULT", 0.45) or 0.45)
    if score >= 75:
        return min(0.70, base + 0.15)
    if score >= 65:
        return min(0.60, base + 0.08)
    return base
