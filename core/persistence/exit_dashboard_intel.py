"""
Lightweight exit-intelligence for dashboard rows (no extra network I/O).

Uses only: Position fields + one already-fetched ticker dict per pair.
"""

from __future__ import annotations

import math
from typing import Any

from core.quote_price_format import format_idr_price


def _f(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _cfg_tp_pct() -> float:
    try:
        import config as cfg

        return float(getattr(cfg, "TAKE_PROFIT", 0.04) or 0.04)
    except Exception:
        return 0.04


def reference_initial_tp(
    entry: float, direction: str, *, initial_take_profit: float = 0.0
) -> float:
    """Baseline TP for extension display when ``initial_take_profit`` unset."""
    if initial_take_profit > 0:
        return float(initial_take_profit)
    e = max(_f(entry), 1e-12)
    pct = _cfg_tp_pct()
    if (direction or "long").strip().lower() == "short":
        return e * (1.0 - pct)
    return e * (1.0 + pct)


def tp_range_display(
    entry: float,
    direction: str,
    tp: float,
    initial_take_profit: float,
) -> str:
    """TP vs reference; uses adaptive IDR formatting (full int below 10k)."""
    if tp <= 0 or entry <= 0:
        return "—"
    ini = reference_initial_tp(entry, direction, initial_take_profit=initial_take_profit)
    d = (direction or "long").strip().lower()
    if d == "short":
        moved = abs(tp - ini) / max(ini, 1e-9) > 0.004 and tp < ini * 0.992
    else:
        moved = abs(tp - ini) / max(ini, 1e-9) > 0.004 and tp > ini * 1.008
    a, b = ini, tp

    def fmt(x: float) -> str:
        return format_idr_price(x, compact=True)

    if moved and abs(a - b) / max(entry, 1e-9) > 0.002:
        return f"{fmt(a)}→{fmt(b)}"
    return fmt(tp)


def trail_phase(pos: Any, cur: float) -> str:
    """OFF | WATCH | ARMED | ACTIVE | LOCKED — from profit watch + trailing state."""
    if bool(getattr(pos, "profit_watch_active", False)):
        return "WATCH"
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    on = bool(getattr(pos, "trailing_active", False))
    ts = _f(getattr(pos, "trailing_stop", 0))
    if on and ts > 0 and cur > 0:
        gap = (cur - ts) / max(cur, 1e-9)
        if gap <= 0.004:
            return "LOCKED"
        return "ACTIVE"
    if not on and peak >= 0.0035:
        return "ARMED"
    return "OFF"


def _spread_pct(tick: dict[str, Any], cur: float) -> float:
    if cur <= 0:
        return 0.0
    bid = _f(tick.get("bid"))
    ask = _f(tick.get("ask"))
    if bid <= 0 or ask <= 0:
        return 0.0
    return (ask - bid) / max(cur, 1e-9)


def _rng_pct(tick: dict[str, Any], cur: float) -> float:
    hi = _f(tick.get("high")) or cur
    lo = _f(tick.get("low")) or cur
    if cur <= 0:
        return 0.0
    return abs(hi - lo) / max(cur, 1e-9)


def infer_exit_plan_v2(
    pos: Any,
    tick: dict[str, Any],
    *,
    direction: str,
    cur: float,
    entry: float,
    tp: float,
    trail_ph: str,
    lifecycle: str,
    market_mode: str = "TREND",
    stale_score: float = 0.0,
) -> str:
    if lifecycle == "SAFE_MODE":
        return "EMERGENCY_EXIT"
    if lifecycle == "EXIT_PENDING":
        return "FIXED_TP"
    if lifecycle == "EXIT_READY":
        return "FIXED_TP"
    if lifecycle == "EXIT_BLOCKED":
        return "FIXED_TP"
    if lifecycle == "PARTIAL_TP":
        return "SCALE_OUT"
    if bool(getattr(pos, "partial_tp_done", False)):
        return "SCALE_OUT"
    if trail_ph in ("ACTIVE", "LOCKED"):
        if market_mode == "CHOP" and float(stale_score) > 0.32:
            return "FIXED_TP"
        return "TRAIL_EXTEND"
    regime = str(getattr(pos, "regime", "") or "").upper()
    if regime in ("TRENDING", "TRENDING_VOLATILE") and _f(getattr(pos, "peak_profit_pct", 0)) >= 0.01:
        if market_mode == "CHOP" and float(stale_score) > 0.25:
            return "FIXED_TP"
        return "HOLD_TO_RR2"
    if _rng_pct(tick, cur) >= 0.028 and cur < tp * 0.995:
        if market_mode == "CHOP" and float(stale_score) > 0.22:
            return "FIXED_TP"
        return "WAIT_BREAKOUT"
    return "FIXED_TP"


def lifecycle_advanced(
    pos: Any,
    *,
    direction: str,
    cur: float,
    entry: float,
    tp: float,
    sl: float,
    dur_min: float,
    trail_ph: str,
    tick: dict[str, Any] | None = None,
) -> str:
    if bool(getattr(pos, "safe_mode", False)):
        return "SAFE_MODE"
    if bool(getattr(pos, "pending", False)):
        return "EXIT_PENDING"
    if bool(getattr(pos, "partial_tp_done", False)):
        return "PARTIAL_TP"
    td = tick if isinstance(tick, dict) else {}
    sp = _spread_pct(td, cur)
    d = (direction or "long").strip().lower()
    try:
        import config as cfg

        base_thr = float(getattr(cfg, "EXIT_BLOCKED_SPREAD_FRAC", 0.0045) or 0.0045)
        max_block = float(getattr(cfg, "SLIPPAGE_EXIT_BLOCKED_MAX_MINUTES", 22) or 22)
    except Exception:
        base_thr = 0.0045
        max_block = 22.0
    rng = _rng_pct(td, cur)
    vol_boost = 1.0 + min(0.9, rng * 15.0)
    spread_thr = base_thr * vol_boost
    near_tp = False
    if tp > 0 and cur > 0:
        lo, hi = tp * 0.985, tp * 1.015
        near_tp = lo <= cur <= hi
    if sp >= spread_thr and tp > 0 and cur > 0 and near_tp and dur_min < max_block:
        return "EXIT_BLOCKED"
    if tp > 0 and cur > 0:
        if d != "short" and cur > tp * 1.001:
            return "EXIT_READY"
        if d == "short" and cur < tp * 0.999:
            return "EXIT_READY"
    if bool(getattr(pos, "metadata_reconstructed", False)) or _f(
        getattr(pos, "recovery_confidence", 1.0)
    ) < 0.99:
        return "HOLDING_RECOVERY"
    if trail_ph in ("ACTIVE", "LOCKED"):
        return "HOLDING_TRAIL"
    regime = str(getattr(pos, "regime", "") or "").upper()
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        return "HOLDING_TREND"
    if regime in ("HIGH_VOLATILITY", "BREAKOUT"):
        return "HOLDING_BREAKOUT"
    if d != "short" and tp > 0 and cur >= tp * 0.997:
        return "EXIT_READY"
    if d == "short" and tp > 0 and cur <= tp * 1.003:
        return "EXIT_READY"
    if dur_min < 15.0:
        return "ENTERED"
    return "HOLDING"


def build_why_holding(
    pos: Any,
    tick: dict[str, Any],
    *,
    direction: str,
    cur: float,
    entry: float,
    tp: float,
    trail_ph: str,
    lifecycle: str,
) -> str:
    parts: list[str] = []
    pqs = str(getattr(pos, "last_pqs_state", "") or "").strip()
    cq = _f(getattr(pos, "continuation_quality", 0))
    vr = _f(getattr(pos, "vol_ratio", 1.0))
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    d = (direction or "long").strip().lower()

    if lifecycle == "SAFE_MODE":
        parts.append("safe mode; manual/emergency only")
    if bool(getattr(pos, "pending", False)):
        parts.append("sell/exit order pending")
    if lifecycle == "EXIT_BLOCKED":
        parts.append("spread/microstructure blocking clean exit near TP")
    if trail_ph == "LOCKED":
        parts.append("price hugging trail (locked)")
    elif trail_ph == "ACTIVE":
        parts.append("trailing stop active")
    elif trail_ph == "ARMED":
        parts.append("trail threshold reached; not yet active")

    if peak >= 0.015:
        parts.append("momentum strong (peak profit elevated)")
    elif peak >= 0.006:
        parts.append("favorable drift vs entry")

    if _rng_pct(tick, cur) >= 0.025:
        parts.append("volatility expansion (24h range wide)")
    if vr >= 1.15:
        parts.append("volume vs avg elevated")

    if pqs in ("STRONG", "HEALTHY", "IMPROVING"):
        parts.append(f"PQS {pqs.lower().replace('_', ' ')}")
    elif pqs in ("WEAKENING", "LOW_QUALITY"):
        parts.append("PQS soft; trail logic may defer TP")

    if cq >= 0.45:
        parts.append("continuation quality high")

    sp = _spread_pct(tick, cur)
    try:
        import config as cfg

        warn_sp = float(getattr(cfg, "EXIT_INTEL_SPREAD_WARN_FRAC", 0.0022) or 0.0022)
    except Exception:
        warn_sp = 0.0022
    rng_adj = 1.0 + min(0.5, _rng_pct(tick, cur) * 10.0)
    if sp >= warn_sp * rng_adj:
        parts.append("wide bid/ask vs last (slippage guard)")

    if d != "short" and tp > 0 and cur > 0:
        if cur > tp * 1.0005:
            parts.append("TP exceeded; exit not yet observed")
        elif cur >= tp * 0.995 and cur < tp:
            parts.append("consolidating under TP")

    if bool(getattr(pos, "metadata_reconstructed", False)):
        parts.append("metadata reconstructed")

    if bool(getattr(pos, "trailing_active", False)) and _f(getattr(pos, "trailing_stop", 0)) <= 0:
        parts.append("trailing flag on but stop undefined")

    if not parts:
        parts.append("within normal exit window")

    out = "; ".join(parts[:4])
    return out[:160]


def hold_warnings(
    pos: Any,
    tick: dict[str, Any],
    *,
    direction: str,
    cur: float,
    tp: float,
    trail_ph: str,
) -> list[str]:
    w: list[str] = []
    d = (direction or "long").strip().lower()
    if d != "short" and tp > 0 and cur > tp * 1.0005:
        w.append("TP exceeded but no exit condition triggered")
    if bool(getattr(pos, "metadata_reconstructed", False)) and _f(
        getattr(pos, "recovery_confidence", 1.0)
    ) < 0.75:
        w.append("metadata weak / recovery confidence low")
    if bool(getattr(pos, "trailing_active", False)) and _f(getattr(pos, "trailing_stop", 0)) <= 0:
        w.append("trailing active but stop undefined")
    try:
        import config as cfg

        defer_sp = float(getattr(cfg, "EXIT_INTEL_SPREAD_DEFER_WARN_FRAC", 0.0042) or 0.0042)
    except Exception:
        defer_sp = 0.0042
    rng_adj = 1.0 + min(0.5, _rng_pct(tick, cur) * 10.0)
    if _spread_pct(tick, cur) >= defer_sp * rng_adj:
        w.append("spread/slippage filter may defer market exit")
    return w[:4]


def exit_confidence(
    pos: Any,
    tick: dict[str, Any],
    *,
    heat: str,
    lifecycle: str,
    trail_ph: str,
    cur: float,
    tp: float,
    direction: str,
) -> float:
    """0–1 heuristic: higher = more comfortable that hold/exit logic is coherent."""
    score = 0.52
    if heat == "green":
        score += 0.14
    elif heat == "red":
        score -= 0.08
    rc = _f(getattr(pos, "recovery_confidence", 1.0))
    if rc >= 0.99:
        score += 0.08
    elif rc < 0.75:
        score -= 0.12
    if lifecycle == "SAFE_MODE":
        score -= 0.22
    if lifecycle == "EXIT_PENDING":
        score -= 0.05
    if lifecycle == "EXIT_BLOCKED":
        score -= 0.08
    if trail_ph == "ACTIVE":
        score += 0.1
    if trail_ph == "LOCKED":
        score += 0.06
    d = (direction or "long").strip().lower()
    if d != "short" and tp > 0 and cur > tp * 1.0005:
        score -= 0.2
    if bool(getattr(pos, "trailing_active", False)) and _f(getattr(pos, "trailing_stop", 0)) <= 0:
        score -= 0.15
    if _spread_pct(tick, cur) >= 0.003:
        score -= 0.05
    return max(0.0, min(1.0, round(score, 2)))


def bundle(
    pos: Any,
    tick: dict[str, Any],
    *,
    direction: str,
    cur: float,
    entry: float,
    sl: float,
    tp: float,
    dur_min: float,
    heat: str,
    btc_ticker: dict[str, Any] | None = None,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """All exit-intel fields for one MTM row."""
    if not isinstance(tick, dict):
        tick = {}
    unreal = 0.0
    if entry > 0 and cur > 0:
        if (direction or "long").strip().lower() == "short":
            unreal = (entry - cur) / entry
        else:
            unreal = (cur - entry) / entry
    try:
        from core.risk.hold_quality_intel import analyze as hq_analyze

        hq = hq_analyze(pos, unreal, tick, btc_ticker, btc_bias)
    except Exception:
        hq = {
            "hold_decay_penalty": 0.0,
            "market_mode": "TREND",
            "market_mode_confidence": 0.0,
            "market_mode_reason": "",
            "regime_exit_mode": "TREND",
            "regime_exit_effect": "standard",
            "stale_score": 0.0,
            "stale_action": "none",
            "capital_efficiency": {"capital_efficiency_grade": "MID"},
        }
    trail_ph = trail_phase(pos, cur)
    life = lifecycle_advanced(
        pos,
        direction=direction,
        cur=cur,
        entry=entry,
        tp=tp,
        sl=sl,
        dur_min=dur_min,
        trail_ph=trail_ph,
        tick=tick,
    )
    plan = infer_exit_plan_v2(
        pos,
        tick,
        direction=direction,
        cur=cur,
        entry=entry,
        tp=tp,
        trail_ph=trail_ph,
        lifecycle=life,
        market_mode=str(hq.get("market_mode") or "TREND"),
        stale_score=float(hq.get("stale_score") or 0.0),
    )
    why = build_why_holding(
        pos, tick, direction=direction, cur=cur, entry=entry, tp=tp, trail_ph=trail_ph, lifecycle=life
    )
    tags: list[str] = []
    if str(hq.get("market_mode")) == "CHOP":
        tags.append("CHOP_MODE")
    try:
        import config as _cfg

        st_thr = float(getattr(_cfg, "STALE_POSITION_SCORE_THRESH", 0.42) or 0.42)
    except Exception:
        st_thr = 0.42
    if float(hq.get("stale_score") or 0.0) >= st_thr * 0.92:
        tags.append("STALE_POSITION")
    if tags:
        why = (why + " | " + " ".join(tags))[:160]
    warns = hold_warnings(pos, tick, direction=direction, cur=cur, tp=tp, trail_ph=trail_ph)
    xconf = exit_confidence(
        pos, tick, heat=heat, lifecycle=life, trail_ph=trail_ph, cur=cur, tp=tp, direction=direction
    )
    if hq.get("market_mode") == "CHOP":
        xconf -= 0.06 * float(hq.get("market_mode_confidence") or 0.0)
    xconf -= 0.05 * _clamp(float(hq.get("stale_score") or 0.0))
    xconf = max(0.0, min(1.0, round(xconf, 2)))
    ini_tp = _f(getattr(pos, "initial_take_profit", 0))
    tp_vis = tp_range_display(entry, direction, tp, ini_tp)
    cap = hq.get("capital_efficiency") or {}
    out = {
        "exit_plan": plan,
        "why_holding": why,
        "lifecycle": life,
        "trail_phase": trail_ph,
        "tp_range": tp_vis,
        "exit_confidence": xconf,
        "hold_warnings": warns,
        "hold_decay_penalty": float(hq.get("hold_decay_penalty") or 0.0),
        "market_mode": str(hq.get("market_mode") or "TREND"),
        "market_mode_confidence": float(hq.get("market_mode_confidence") or 0.0),
        "market_mode_reason": str(hq.get("market_mode_reason") or ""),
        "regime_exit_mode": str(hq.get("regime_exit_mode") or "TREND"),
        "regime_exit_effect": str(hq.get("regime_exit_effect") or ""),
        "stale_score": float(hq.get("stale_score") or 0.0),
        "stale_action": str(hq.get("stale_action") or ""),
        "capital_efficiency_grade": str(cap.get("capital_efficiency_grade") or "MID"),
        "pnl_per_hour_frac": float(cap.get("pnl_per_hour_frac") or 0.0),
        "hold_efficiency": float(cap.get("hold_efficiency") or 0.0),
    }
    return out
