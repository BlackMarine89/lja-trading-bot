"""
Hold-quality, chop/stale heuristics, and capital-efficiency metrics.

Read-only: used by PQS, exit-intel bundle, and trailing math. No orders or trade persistence.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple

import config


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _intraday_trend_frac(coin_ticker: dict[str, Any]) -> float:
    """~(-1..1): negative when last sits below session mid (intraday fade proxy)."""
    last = float(coin_ticker.get("last") or 0)
    lo = float(coin_ticker.get("low") or last)
    hi = float(coin_ticker.get("high") or last)
    if last <= 0 or hi <= lo:
        return 0.0
    mid = 0.5 * (lo + hi)
    return _clamp((last - mid) / max(mid, 1e-12) / 0.02, -1.0, 1.0)


def smooth_hold_decay_penalty(hold_min: float) -> Tuple[float, float]:
    """
    Smooth hold-duration penalty applied to PQS (subtractive, capped).

    Returns:
        (decay_penalty, progress_scalar) — progress in [0,1] for dashboards.
    """
    h = max(0.0, float(hold_min))
    cap = float(getattr(config, "HOLD_DECAY_PQS_CAP", 0.2) or 0.2)
    # Milestones ~1.5h / 5h / 10h — blended tanh, no cliffs.
    s1 = math.tanh(max(0.0, (h - 90.0) / 150.0))
    s2 = math.tanh(max(0.0, (h - 300.0) / 240.0))
    s3 = math.tanh(max(0.0, (h - 600.0) / 420.0))
    raw = 0.045 * s1 + 0.065 * s2 + 0.09 * s3
    pen = min(cap, max(0.0, raw))
    prog = _clamp((s1 + s2 + s3) / 3.0)
    return pen, prog


def chop_market_assess(
    coin_ticker: dict[str, Any],
    btc_ticker: Optional[dict[str, Any]],
    btc_bias: str,
) -> Tuple[str, float, str]:
    """
    Auto CHOP vs TREND read.

    Returns (mode, confidence 0..1, compact reason).
    """
    last = float(coin_ticker.get("last") or 0)
    lo = float(coin_ticker.get("low") or last)
    hi = float(coin_ticker.get("high") or last)
    rng = (hi - lo) / max(last, 1e-12) if last > 0 else 0.0
    mom_c = _intraday_trend_frac(coin_ticker)
    score = 0.0
    bits: list[str] = []
    rmx = float(getattr(config, "CHOP_RANGE_FRAC_MAX", 0.024) or 0.024)
    if rng < rmx:
        score += 0.34
        bits.append("compressed_range")
    if abs(mom_c) < 0.22 and rng < 0.038:
        score += 0.22
        bits.append("muted_momentum")
    bb = (btc_bias or "neutral").strip().lower()
    if bb == "bullish" and mom_c < -0.32:
        score += 0.28
        bits.append("bull_bias_intraday_fade")
    if btc_ticker and bb == "bullish":
        mom_b = _intraday_trend_frac(btc_ticker)
        if mom_b < -0.18:
            score += 0.18
            bits.append("btc_intraday_fade")
    conf = _clamp(score)
    thr = float(getattr(config, "CHOP_MODE_CONFIDENCE_MIN", 0.5) or 0.5)
    if conf >= thr:
        return "CHOP", conf, "+".join(bits) if bits else "composite"
    return "TREND", _clamp(1.0 - conf * 0.5), "drift_ok"


def regime_exit_mode_label(
    btc_bias: str,
    coin_ticker: dict[str, Any],
    chop_mode: str,
    chop_conf: float,
) -> Tuple[str, str]:
    """(mode, effect_hint) for logs / dashboard."""
    mom = _intraday_trend_frac(coin_ticker)
    bb = (btc_bias or "neutral").strip().lower()
    if chop_mode == "CHOP" and chop_conf >= float(
        getattr(config, "CHOP_MODE_CONFIDENCE_MIN", 0.5) or 0.5
    ):
        return "CHOP", "tighten_trail|reduce_tp_extension|prefer_realized"
    if bb == "bullish" and mom < -0.38:
        return "WEAK_CONTINUATION", "fade_htf_bull_extension|tighten_trail"
    if bb == "bearish" and mom > 0.12:
        return "TREND", "standard_risk_off"
    return "TREND", "standard"


def stale_position_score(
    unrealized_pct: float,
    hold_min: float,
    coin_ticker: dict[str, Any],
    peak_profit_pct: float,
) -> Tuple[float, str]:
    """
    Stagnation / stale score in [0,1] + short action tag.
    """
    h = max(0.0, float(hold_min))
    last = float(coin_ticker.get("last") or 0)
    lo = float(coin_ticker.get("low") or last)
    hi = float(coin_ticker.get("high") or last)
    rng = (hi - lo) / max(last, 1e-12) if last > 0 else 0.0
    flat_pnl = 1.0 - _clamp(abs(unrealized_pct) / 0.0045, 0.0, 1.0)
    time_w = _clamp(h / 720.0, 0.0, 1.0)
    rng_comp = _clamp(1.0 - rng / 0.028, 0.0, 1.0) if rng < 0.028 else 0.15
    peak = float(peak_profit_pct or 0.0)
    give = _clamp(peak - unrealized_pct, 0.0, 0.08) / 0.08
    s = _clamp(
        0.32 * flat_pnl + 0.28 * time_w + 0.22 * rng_comp + 0.18 * give,
        0.0,
        1.0,
    )
    thr = float(getattr(config, "STALE_POSITION_SCORE_THRESH", 0.42) or 0.42)
    if s >= thr:
        return s, "tighten_trail|reduce_extension_bias"
    if s >= thr * 0.65:
        return s, "watch_stagnation"
    return s, "none"


def capital_efficiency_metrics(unrealized_pct: float, hold_min: float) -> Dict[str, Any]:
    """
    Lightweight capital-efficiency scalars (fractional pnl is dimensionless).

    pnl_per_hour_frac: rough d(unrealized_frac)/dt in 1/hour units.
    """
    hm = max(float(hold_min), 1.0)
    pph = float(unrealized_pct) * (60.0 / hm)
    den = 1.0 + hm / 420.0
    hold_eff = pph / den
    if hold_eff > 0.1:
        grade = "HIGH"
    elif hold_eff < -0.028:
        grade = "LOW"
    else:
        grade = "MID"
    return {
        "pnl_per_hour_frac": round(pph, 6),
        "hold_efficiency": round(hold_eff, 6),
        "capital_efficiency_grade": grade,
    }


def time_trail_distance_multiplier(hold_min: float) -> Tuple[float, float, float]:
    """
    Shrink trail distance for aging positions (smooth, capped).

    Returns (multiplier, 1.0 baseline, multiplier) — multiplier in (1-max_tighten, 1].
    """
    h = max(0.0, float(hold_min))
    max_tight = float(getattr(config, "TIME_TRAIL_MAX_TIGHTEN_FRAC", 0.16) or 0.16)
    u = math.tanh(max(0.0, (h - 60.0) / 520.0))
    shrink = max_tight * u
    mult = max(1.0 - max_tight, 1.0 - shrink)
    return mult, 1.0, mult


def rotation_eval(
    *,
    slots_used: int,
    slots_max: int,
    weakest_pair: str,
    weakest_pqs: float,
    market_mode: str,
    chop_conf: float,
) -> Dict[str, Any]:
    """Conservative rotation hint — does not force exits."""
    if slots_max <= 0 or slots_used < slots_max:
        return {
            "rotation_weakest_pair": weakest_pair,
            "weakness_score": round(weakest_pqs, 4),
            "replacement_candidate": "n/a",
            "rotation_allowed": False,
            "rotation_note": "slots_available",
        }
    cand = "n/a"
    allow = False
    note = "conservative_hold"
    if (
        weakest_pqs >= 0.0
        and weakest_pqs < float(getattr(config, "ROTATION_WEAK_PQS", 0.3) or 0.3)
        and (market_mode == "CHOP" or chop_conf >= 0.55)
    ):
        cand = "next_high_conviction_signal"
        allow = bool(
            float(getattr(config, "ROTATION_ALLOW_CONSERVATIVE", 0.0) or 0.0) > 0.5
        )
        note = "weak_slot_chop_guard"
    return {
        "rotation_weakest_pair": weakest_pair or "—",
        "weakness_score": round(weakest_pqs, 4),
        "replacement_candidate": cand,
        "rotation_allowed": allow,
        "rotation_note": note,
    }


def pqs_intel_penalty_total(
    decay_pen: float,
    stale_score: float,
    chop_mode: str,
    chop_conf: float,
    regime_mode: str,
) -> float:
    """Bounded extra PQS subtraction."""
    pen = float(decay_pen)
    pen += float(stale_score) * float(getattr(config, "STALE_PQS_WEIGHT", 0.14) or 0.14)
    if chop_mode == "CHOP":
        pen += float(chop_conf) * float(getattr(config, "CHOP_PQS_WEIGHT", 0.07) or 0.07)
    else:
        pen += float(chop_conf) * 0.02
    if regime_mode == "WEAK_CONTINUATION":
        pen += float(getattr(config, "WEAK_CONT_PQS_WEIGHT", 0.045) or 0.045)
    return float(_clamp(pen, 0.0, 0.38))


def analyze(
    pos: Any,
    unrealized_pct: float,
    coin_ticker: dict[str, Any],
    btc_ticker: Optional[dict[str, Any]],
    btc_bias: str,
) -> Dict[str, Any]:
    """Single call-site bundle for PQS + dashboard rows."""
    hold_min = float(getattr(pos, "hold_minutes", 0.0) or 0.0)
    decay_pen, decay_prog = smooth_hold_decay_penalty(hold_min)
    chop_mode, chop_conf, chop_reason = chop_market_assess(
        coin_ticker, btc_ticker, btc_bias
    )
    reg_mode, reg_effect = regime_exit_mode_label(
        btc_bias, coin_ticker, chop_mode, chop_conf
    )
    stale_s, stale_action = stale_position_score(
        unrealized_pct,
        hold_min,
        coin_ticker,
        float(getattr(pos, "peak_profit_pct", 0.0) or 0.0),
    )
    cap = capital_efficiency_metrics(unrealized_pct, hold_min)
    pqs_extra = pqs_intel_penalty_total(
        decay_pen, stale_s, chop_mode, chop_conf, reg_mode
    )
    return {
        "hold_minutes": round(hold_min, 2),
        "hold_decay_penalty": round(decay_pen, 4),
        "hold_decay_progress": round(decay_prog, 4),
        "market_mode": chop_mode,
        "market_mode_confidence": round(chop_conf, 4),
        "market_mode_reason": chop_reason,
        "regime_exit_mode": reg_mode,
        "regime_exit_effect": reg_effect,
        "stale_score": round(stale_s, 4),
        "stale_action": stale_action,
        "capital_efficiency": cap,
        "pqs_intel_penalty_total": round(pqs_extra, 4),
    }
