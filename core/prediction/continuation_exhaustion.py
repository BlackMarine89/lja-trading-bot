"""
Continuation exhaustion — late-trend churn guard (pre-indicator allocation).

Uses only OHLCV: candle extension vs ATR, distance vs session VWAP, recent impulse spike.
Observable, deterministic — not a probabilistic ML gate.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import pandas as pd

import config

log = logging.getLogger(__name__)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def assess_continuation_exhaustion(
    df_primary: pd.DataFrame,
    *,
    adaptive_context: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Returns:
      blocked: outright skip this cycle's signal generation
      penalty: subtract from final_score (before routing) when not blocked
      reasons: diagnostics for logs / dashboard
    """
    reasons: list[str] = []

    # Disabled via config for A/B parity with legacy behavior.
    if not bool(getattr(config, "CONTINUATION_EXHAUSTION_ENABLED", True)):
        return {
            "blocked": False,
            "penalty": 0.0,
            "reasons": [],
            "penalty_pre_adaptive": 0.0,
            "penalty_adaptive_applied": False,
        }

    window = max(24, int(getattr(config, "CONTINUATION_VWAP_BARS_MIN", 48) or 48))
    atr_mult_body = float(getattr(config, "CONTINUATION_ATR_BODY_BLOCK", 1.5) or 1.5)
    atr_mult_vwap = float(getattr(config, "CONTINUATION_VWAP_DIST_BLOCK_ATR", 2.0) or 2.0)
    impulse_mult = float(getattr(config, "CONTINUATION_IMPULSE_BLOCK_ATR", 3.0) or 3.0)
    penalty_soft = float(getattr(config, "CONTINUATION_EXHAUSTION_SCORE_PENALTY", 0.12) or 0.12)
    try:
        from core.ml.online_learning_feedback import continuation_penalty_multiplier

        penalty_soft *= float(continuation_penalty_multiplier())
    except Exception:
        pass

    if df_primary is None or len(df_primary) < window + 5:
        return {
            "blocked": False,
            "penalty": 0.0,
            "reasons": [],
            "penalty_pre_adaptive": 0.0,
            "penalty_adaptive_applied": False,
        }

    seg = df_primary.iloc[-window:].copy()

    prev = seg["close"].shift(1)
    tr = pd.concat(
        [
            seg["high"] - seg["low"],
            (seg["high"] - prev).abs(),
            (seg["low"] - prev).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr_s = tr.ewm(span=14, adjust=False).mean()

    atr_last = _f(atr_s.iloc[-1], 0.0)

    lo = df_primary.iloc[-1]
    o, h, l, close_px = _f(lo["open"]), _f(lo["high"]), _f(lo["low"]), _f(lo["close"])
    body = abs(close_px - o)
    rng = max(h - l, 1e-12)

    # Vertical candle (before any Series reassignment below)
    upper_wick = (h - max(o, close_px)) / rng
    lower_wick = (min(o, close_px) - l) / rng
    body_frac = body / rng
    vertical = body_frac >= 0.72 and lower_wick <= 0.12 and close_px > o

    # Session VWAP (typical price * volume weighted), fall back to SMA if volume missing.
    if "volume" in seg.columns and float(seg["volume"].sum()) > 0:
        typ = (seg["high"] + seg["low"] + seg["close"]) / 3.0
        vw = float((typ * seg["volume"]).sum() / max(seg["volume"].sum(), 1e-12))
    else:
        vw = float(seg["close"].mean())

    vwap_dist_atr = abs(close_px - vw) / max(atr_last, 1e-9)

    # Impulse over last ~5 bars (already moved hard before entry signal).
    if len(df_primary) >= 6:
        imp = abs(_f(df_primary["close"].iloc[-1]) - _f(df_primary["close"].iloc[-6]))
        impulse_atr = imp / max(atr_last, 1e-9)
    else:
        impulse_atr = 0.0

    body_atr_ratio = body / max(atr_last, 1e-9)

    blocked = False
    if body_atr_ratio >= atr_mult_body and rng > 1e-9:
        blocked = True
        reasons.append(f"body>{atr_mult_body}×ATR ({body_atr_ratio:.2f})")
    if vwap_dist_atr >= atr_mult_vwap:
        blocked = True
        reasons.append(f"vwap_dist>{atr_mult_vwap}×ATR ({vwap_dist_atr:.2f})")
    if impulse_atr >= impulse_mult:
        blocked = True
        reasons.append(f"impulse>{impulse_mult}×ATR ({impulse_atr:.2f})")

    # EMA overextension (fast vs slow on primary)
    ema_dist_atr = 0.0
    expansion_ratio = 1.0
    try:
        if len(df_primary) >= max(55, window):
            close_s = df_primary["close"].astype(float)
            ema_f = close_s.ewm(span=20, adjust=False).mean()
            ema_s = close_s.ewm(span=50, adjust=False).mean()
            ema_dist_atr = abs(_f(ema_f.iloc[-1]) - _f(ema_s.iloc[-1])) / max(atr_last, 1e-9)
            ema_block = float(getattr(config, "CONTINUATION_EMA_DIST_BLOCK_ATR", 2.2) or 2.2)
            if ema_dist_atr >= ema_block:
                blocked = True
                reasons.append(f"ema_sep>{ema_block}×ATR ({ema_dist_atr:.2f})")
    except Exception:
        pass

    expansion_strength = 0.0
    if vertical:
        expansion_strength = max(expansion_strength, 0.85)
        reasons.append("vertical_expansion_candle")

    # Multi-candle expansion: last 3 ranges vs prior 10 avg — penalty by default, not auto-death
    try:
        if len(df_primary) >= 14:
            hi_s = df_primary["high"].astype(float)
            lo_s = df_primary["low"].astype(float)
            rng_s = (hi_s - lo_s).iloc[-13:]
            recent = float(rng_s.iloc[-3:].mean())
            prior = float(rng_s.iloc[-13:-3].mean())
            expansion_ratio = recent / max(prior, 1e-12)
            exp_block = float(getattr(config, "CONTINUATION_EXPANSION_RATIO_BLOCK", 2.35) or 2.35)
            if expansion_ratio >= exp_block:
                expansion_strength = max(
                    expansion_strength,
                    _clamp((expansion_ratio - 1.0) / 2.0, 0.0, 1.0),
                )
                reasons.append(f"range_expansion>{exp_block:.2f} ({expansion_ratio:.2f})")
    except Exception:
        pass

    # Giant rejection wick on expansion bar → hard block
    giant_rejection = upper_wick >= 0.48 and body_frac < 0.45 and close_px < h * 0.92
    if giant_rejection:
        blocked = True
        reasons.append("giant_rejection_wick")

    # ATR spike exhaustion
    try:
        atr_now = float(atr_s.iloc[-1])
        atr_avg = float(atr_s.iloc[-15:-1].mean()) if len(atr_s) > 15 else atr_now
        atr_spike = atr_now / max(atr_avg, 1e-12)
        if atr_spike >= float(getattr(config, "CONTINUATION_ATR_SPIKE_BLOCK", 1.65) or 1.65):
            if not blocked:
                blocked = True
            reasons.append(f"atr_spike>{atr_spike:.2f}")
    except Exception:
        pass

    penalty = 0.0
    ctx = adaptive_context if isinstance(adaptive_context, dict) else {}
    trap_ctx = _f(ctx.get("trap"), 0.5)
    exec_q_ctx = _f(ctx.get("exec_q"), 0.5)
    liq_ok = bool(ctx.get("liquidity_ok"))
    spread_ok = bool(ctx.get("spread_ok"))
    pred_allow = bool(ctx.get("predictive_allow", True))

    # Adaptive expansion penalty (not hard veto unless safety fails)
    if expansion_strength > 0 and not blocked:
        exp_pen = min(
            0.20,
            expansion_strength
            * float(getattr(config, "CONTINUATION_EXPANSION_PENALTY_MULT", 0.12) or 0.12),
        )
        strong_ctx = (
            liq_ok
            and spread_ok
            and trap_ctx < float(getattr(config, "CONTINUATION_EXPANSION_TRAP_MAX", 0.48) or 0.48)
            and exec_q_ctx >= float(getattr(config, "CONTINUATION_EXPANSION_EXEC_Q_MIN", 0.62) or 0.62)
            and pred_allow
        )
        if strong_ctx:
            penalty = max(penalty, exp_pen)
            reasons.append("expansion_risk_penalty")
        elif trap_ctx >= 0.58 or not liq_ok:
            blocked = True
            reasons.append("expansion_hard_block_weak_context")
        else:
            penalty = max(penalty, min(0.14, exp_pen * 1.25))
            reasons.append("expansion_risk_penalty")

    # Softer exhaustion: widen body / modest VWAP stretch without hard block.
    if not blocked:
        soft_body = float(getattr(config, "CONTINUATION_ATR_BODY_PENALTY", 1.2) or 1.2)
        soft_vwap = float(getattr(config, "CONTINUATION_VWAP_DIST_PENALTY_ATR", 1.5) or 1.5)
        soft_ema = float(getattr(config, "CONTINUATION_EMA_DIST_PENALTY_ATR", 1.6) or 1.6)
        if (
            body_atr_ratio >= soft_body
            or vwap_dist_atr >= soft_vwap
            or impulse_atr >= impulse_mult * 0.82
            or ema_dist_atr >= soft_ema
        ):
            penalty = max(penalty, penalty_soft)
            reasons.append("soft_exhaustion_penalty")

    penalty_pre_adaptive = float(penalty)

    penalty_adaptive_applied = False
    if (
        adaptive_context
        and penalty > 0
        and not blocked
        and bool(getattr(config, "CONTINUATION_ADAPTIVE_PENALTY_ENABLED", True))
    ):
        try:
            from core.analysis.entry_conviction import qualifies_high_quality_exhaustion_relief

            if qualifies_high_quality_exhaustion_relief(adaptive_context):
                lo = float(getattr(config, "CONTINUATION_ADAPTIVE_PENALTY_FLOOR", 0.05) or 0.05)
                mult = float(getattr(config, "CONTINUATION_ADAPTIVE_PENALTY_MULT", 0.42) or 0.42)
                new_pen = max(lo, penalty * mult)
                if new_pen + 1e-9 < penalty:
                    penalty = round(new_pen, 5)
                    penalty_adaptive_applied = True
                    reasons.append("adaptive_exhaustion_relief")
        except Exception:
            pass

    return {
        "blocked": bool(blocked),
        "penalty": float(penalty),
        "reasons": reasons,
        "ema_dist_atr": round(ema_dist_atr, 3),
        "vertical_candle": bool(vertical),
        "expansion_ratio": round(expansion_ratio, 3),
        "expansion_strength": round(expansion_strength, 3),
        "overextended": bool(blocked or penalty > 0),
        "penalty_adaptive_applied": bool(penalty_adaptive_applied),
        "penalty_pre_adaptive": float(penalty_pre_adaptive),
    }


def log_and_format_exhaustion(pair: str, result: dict[str, Any]) -> str:
    if result.get("blocked"):
        msg = ";".join(result.get("reasons") or [])
        log.info(
            "[CONTINUATION_EXHAUSTION] %s BLOCKED code=CE_BLOCKED %s",
            pair,
            msg,
        )
        return msg
    if float(result.get("penalty") or 0) > 0:
        log.info(
            "[CONTINUATION_EXHAUSTION] %s penalty=%.3f %s",
            pair,
            float(result.get("penalty") or 0),
            ";".join(result.get("reasons") or []),
        )
    return ""
