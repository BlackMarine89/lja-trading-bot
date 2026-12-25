"""
Mark-to-market unrealized PnL for open positions (dashboard / runtime_state only).

Uses ``data.fetch_ticker`` — failures return zeros and log; never raises to callers.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

import config
from core.quote_price_format import price_ladder_detail

log = logging.getLogger(__name__)


def _f(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def _gaya_pair_aman(pair: str):
    try:
        from core.brain import gaya_adaptif as _ga
        return _ga.gaya_pair(pair)
    except Exception:
        return None


def _heat_zone(
    direction: str,
    cur: Any,
    sl: Any,
    tp: Any,
    entry: Any = 0.0,
) -> str:
    """
    green = nearer TP, yellow = mid, red = nearer SL (long/short aware).

    ``entry`` guards malformed rows (e.g. zero entry from bad recovery).
    Never raises — returns ``yellow`` on any failure.
    """
    try:
        cur = _f(cur)
        sl = _f(sl)
        tp = _f(tp)
        entry = _f(entry)
        if cur <= 0 or tp <= 0:
            return "yellow"
        if entry <= 0:
            return "yellow"
        d = (direction or "long").strip().lower()
        if d == "short":
            if sl > 0 and tp > 0 and sl <= tp:
                return "yellow"
            dt_tp = max(0.0, cur - tp)
            dt_sl = max(0.0, sl - cur)
        else:
            if sl > 0 and tp > 0 and sl >= tp:
                return "yellow"
            dt_tp = max(0.0, tp - cur)
            dt_sl = max(0.0, cur - sl)
        s = dt_tp + dt_sl
        if s <= 0:
            return "yellow"
        u_sl = dt_sl / s
        if u_sl >= 0.61:
            return "red"
        if u_sl <= 0.39:
            return "green"
        return "yellow"
    except Exception:
        log.warning("[MTM] heat_zone failed; using neutral yellow", exc_info=True)
        return "yellow"


def _dist_to_tp_label(direction: str, cur: Any, tp: Any, entry: Any) -> str:
    """Compact distance-to-TP hint for terminal (%, entry-scaled). Never raises."""
    try:
        cur = _f(cur)
        tp = _f(tp)
        entry = _f(entry)
        d = (direction or "long").strip().lower()
        if cur <= 0 or entry <= 0 or tp <= 0:
            return "—"
        if d == "short":
            if cur <= tp:
                return "AT/TP"
            pct = (cur - tp) / max(entry, 1e-12) * 100.0
        else:
            if cur >= tp:
                return "AT/TP"
            pct = (tp - cur) / max(entry, 1e-12) * 100.0
        if pct >= 100.0:
            return ">100%"
        return f"{pct:.1f}%"
    except Exception:
        log.warning("[MTM] dist_to_tp_label failed; using dash", exc_info=True)
        return "—"


def _trail_label(pos: Any) -> str:
    if not bool(getattr(pos, "trailing_active", False)):
        return "OFF"
    ts = _f(getattr(pos, "trailing_stop", 0))
    if ts > 0:
        if ts >= 1e6:
            return f"ON@{ts/1e6:.2f}M"
        if ts >= 1e3:
            return f"ON@{ts/1e3:.1f}k"
        return f"ON@{ts:.0f}"
    return "ON"


def _trail_label_safe(pos: Any) -> str:
    try:
        return _trail_label(pos)
    except Exception:
        log.warning("[MTM] trail_label failed; using OFF", exc_info=True)
        return "OFF"


def _fallback_exit_intel() -> dict[str, Any]:
    """Minimal exit-intel row when per-position analytics fail."""
    return {
        "exit_plan": "FIXED_TP",
        "why_holding": "row analytics unavailable (safe fallback)",
        "lifecycle": "HOLDING",
        "trail_phase": "OFF",
        "tp_range": "—",
        "exit_confidence": 0.5,
        "hold_warnings": [],
    }


def _tp_eta_minutes(
    direction: str,
    cur: float,
    entry: float,
    tp: float,
    dur_min: float,
    high: float,
    low: float,
) -> float | None:
    """
    Volatility-adjusted crude ETA (minutes) to reach TP if momentum continues.

    Lightweight heuristic only — not a forecast guarantee.
    """
    if cur <= 0 or entry <= 0 or tp <= 0 or dur_min <= 0:
        return None
    d = (direction or "long").strip().lower()
    hrs = max(dur_min / 60.0, 1.0 / 60.0)
    if d == "short":
        mom = (entry - cur) / hrs
        remain = max(0.0, cur - tp)
        if mom <= 0 or remain <= 0:
            return None
        eta_h = remain / mom
    else:
        mom = (cur - entry) / hrs
        remain = max(0.0, tp - cur)
        if mom <= 0 or remain <= 0:
            return None
        eta_h = remain / mom
    rng = abs(_f(high) - _f(low))
    vol_mult = 1.0 + min(2.0, rng / max(cur, 1e-9))
    eta_m = eta_h * 60.0 * vol_mult
    if not math.isfinite(eta_m) or eta_m > 7 * 24 * 60:
        return None
    return round(eta_m, 0)


def _age_label(duration_minutes: float) -> str:
    m = max(0.0, float(duration_minutes or 0))
    if m < 60:
        return f"{m:.0f}m"
    h = int(m // 60)
    rm = int(round(m - h * 60))
    if h < 48:
        return f"{h}h{rm:02d}m" if rm else f"{h}h"
    d = h // 24
    rh = h % 24
    return f"{d}d{rh}h"


def compute_unrealized_open_positions(engine: Any) -> tuple[list[dict[str, Any]], float]:
    """
    Return (position_rows, total_unrealized_pnl_quote).

    Each row includes: pair, entry, current_price, take_profit, stop_loss, dist_to_tp,
    heat_zone, trail_status, lifecycle, age_label, unrealized PnL, optional tp_eta_display.
    """
    rows: list[dict[str, Any]] = []
    total_u = 0.0
    try:
        import data as d
        from core.persistence.exit_dashboard_intel import bundle as exit_intel_bundle
        from execution import _unwrap_position

        price_cache: dict[str, dict[str, Any]] = {}
        now = time.time()
        btc_pair = str(getattr(config, "BTC_PAIR", "BTC/IDR") or "BTC/IDR")
        btc_bias = str(getattr(engine, "current_btc_bias", "neutral") or "neutral")
        try:
            if btc_pair not in price_cache:
                price_cache[btc_pair] = d.fetch_ticker(btc_pair) or {}
        except Exception:
            log.debug("[MTM] btc ticker failed", exc_info=True)
            price_cache[btc_pair] = {}
        btc_tick = price_cache.get(btc_pair) or {}

        n_open = len(getattr(engine, "open_positions", []) or [])
        try:
            from core.risk.exposure_governance import soft_limit_open_positions

            slots_max = int(soft_limit_open_positions())
        except Exception:
            from core.risk.risk import effective_max_open_positions

            slots_max = int(effective_max_open_positions())
        weakest_pair, weakest_sc = "", -1.0
        for raw0 in getattr(engine, "open_positions", []) or []:
            p0 = _unwrap_position(raw0) or raw0
            if p0 is None:
                continue
            sc = float(getattr(p0, "last_pqs_score", -1.0) or -1.0)
            if sc < 0:
                continue
            pr0 = str(getattr(p0, "pair", "") or "")
            if not pr0:
                continue
            if weakest_sc < 0 or sc < weakest_sc:
                weakest_sc, weakest_pair = sc, pr0

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if pos is None or not getattr(pos, "pair", None):
                continue
            pair = str(getattr(pos, "pair", ""))
            qty = _f(getattr(pos, "qty", 0))
            entry = _f(getattr(pos, "entry_price", 0))
            direction = str(getattr(pos, "direction", "long") or "long").strip().lower()
            opened = _f(getattr(pos, "opened_at", now))
            dur_min = max(0.0, (now - opened) / 60.0) if opened > 0 else 0.0
            conf = _f(getattr(pos, "recovery_confidence", 1.0) or 1.0)
            if conf != conf or math.isinf(conf):
                conf = 1.0

            if pair not in price_cache:
                try:
                    t = d.fetch_ticker(pair)
                    if not isinstance(t, dict):
                        t = {}
                    price_cache[pair] = t
                except Exception:
                    log.debug("[MTM] ticker failed pair=%s", pair, exc_info=True)
                    price_cache[pair] = {}
            tick = price_cache.get(pair) or {}
            cur = _f(tick.get("last") or tick.get("bid") or tick.get("close"))
            hi = _f(tick.get("high")) or cur
            lo = _f(tick.get("low")) or cur

            if entry <= 0 or qty <= 0 or cur <= 0:
                upnl = 0.0
                upct = 0.0
            else:
                if direction == "short":
                    upnl = qty * (entry - cur)
                else:
                    upnl = qty * (cur - entry)
                notional = abs(qty * entry)
                upct = (upnl / notional * 100.0) if notional > 0 else 0.0

            total_u += upnl
            sl = _f(getattr(pos, "stop_loss", 0))
            tp = _f(getattr(pos, "take_profit", 0))
            heat = "yellow"
            dist_lbl = "—"
            trail_lbl = "OFF"
            intel = _fallback_exit_intel()
            eta_m = None
            try:
                heat = _heat_zone(direction, cur, sl, tp, entry)
                intel = exit_intel_bundle(
                    pos,
                    tick,
                    direction=direction,
                    cur=cur,
                    entry=entry,
                    sl=sl,
                    tp=tp,
                    dur_min=dur_min,
                    heat=heat,
                    btc_ticker=btc_tick,
                    btc_bias=btc_bias,
                )
                try:
                    from core.risk.hold_quality_intel import rotation_eval as hq_rotation

                    intel.update(
                        hq_rotation(
                            slots_used=n_open,
                            slots_max=slots_max,
                            weakest_pair=weakest_pair,
                            weakest_pqs=weakest_sc,
                            market_mode=str(intel.get("market_mode") or "TREND"),
                            chop_conf=float(
                                intel.get("market_mode_confidence") or 0.0
                            ),
                        )
                    )
                except Exception:
                    pass
                dist_lbl = _dist_to_tp_label(direction, cur, tp, entry)
                trail_lbl = _trail_label_safe(pos)
                eta_m = _tp_eta_minutes(
                    direction, cur, entry, tp, dur_min, hi, lo
                )
            except Exception as row_analytics_err:
                log.warning(
                    "[MTM] row analytics failed pair=%s: %s",
                    pair,
                    row_analytics_err,
                    exc_info=True,
                )
            eta_disp: str | None
            if eta_m is None:
                eta_disp = None
            elif eta_m >= 1440:
                eta_disp = f"{eta_m/1440:.1f}d"
            elif eta_m >= 60:
                eta_disp = f"{eta_m/60:.1f}h"
            else:
                eta_disp = f"{eta_m:.0f}m"

            ac_row: dict[str, str] = {}
            try:
                from core.analysis.asset_classifier import classify_pair

                aci = classify_pair(pair)
                ac_row = {
                    "asset_class": aci.asset_class,
                    "strategy_type": aci.strategy_profile,
                    "risk_profile": aci.risk_profile,
                }
            except Exception:
                pass

            strategy_name = str(getattr(pos, "strategy_name", "") or "")
            experiment_arm = str(getattr(pos, "experiment_arm", "") or "")
            ml_lane = False
            try:
                from core.ml.full_ml_exit_model import is_full_ml_position

                ml_lane = bool(is_full_ml_position(pos))
            except Exception:
                ml_lane = (
                    experiment_arm.strip().upper() == "FULL_ML"
                    or strategy_name.strip().upper() == "FULL_ML"
                )

            row: dict[str, Any] = {
                "pair": pair,
                "direction": direction,
                "strategy_name": strategy_name,
                "experiment_arm": experiment_arm,
                "ml_lane": ml_lane,
                "regime": str(getattr(pos, "regime", "") or ""),
                "signal_score": int(getattr(pos, "signal_score", 0) or 0),
                "final_score": round(_f(getattr(pos, "final_score", 0)), 4),
                "btc_bias": str(getattr(pos, "btc_bias", "") or ""),
                "continuation_quality": round(_f(getattr(pos, "continuation_quality", 0)), 3),
                "vol_ratio": round(_f(getattr(pos, "vol_ratio", 1)), 3),
                "last_pqs_score": round(_f(getattr(pos, "last_pqs_score", -1)), 3)
                if _f(getattr(pos, "last_pqs_score", -1)) >= 0
                else None,
                "last_pqs_state": str(getattr(pos, "last_pqs_state", "") or ""),
                "trade_grade": str(getattr(pos, "trade_grade", "") or ""),
                **ac_row,
                "qty": round(qty, 12),
                "entry": round(entry, 8),
                "current_price": round(cur, 8),
                "take_profit": round(tp, 8),
                "stop_loss": round(sl, 8),
                "dist_to_tp": dist_lbl,
                "heat_zone": heat,
                "trailing_active": bool(getattr(pos, "trailing_active", False)),
                "trailing_stop": round(_f(getattr(pos, "trailing_stop", 0)), 8),
                "trail_status": trail_lbl,
                "age_label": _age_label(dur_min),
                "safe_mode": bool(getattr(pos, "safe_mode", False)),
                "metadata_reconstructed": bool(
                    getattr(pos, "metadata_reconstructed", False)
                ),
                "metadata_restored": bool(
                    getattr(pos, "metadata_reconstructed", False)
                ),
                "recovery_confidence": round(conf, 4),
                "confidence": round(conf, 4),
                "recovered": bool(getattr(pos, "recovered", False)),
                "recovery_source": str(getattr(pos, "recovery_source", "") or ""),
                "recovery_grace_remaining": round(
                    max(
                        0.0,
                        float(getattr(pos, "recovery_grace_until", 0) or 0) - time.time(),
                    ),
                    0,
                ),
                "recovery_protected": bool(getattr(pos, "recovery_protected", False)),
                "market_revalidated": bool(getattr(pos, "market_revalidated", False)),
                "recovery_state": str(getattr(pos, "recovery_state", "") or ""),
                "recovery_elapsed_seconds": round(
                    max(0.0, time.time() - float(getattr(pos, "recovered_at", 0) or 0)),
                    1,
                )
                if getattr(pos, "recovered_at", 0)
                else 0.0,
                "recovery_failsafe_active": bool(
                    getattr(pos, "recovery_failsafe_active", False)
                ),
                "validation_fail_reasons": list(
                    getattr(pos, "validation_fail_reasons", []) or []
                )[:4],
                "suppressed_exit_count": int(
                    getattr(pos, "recovery_suppressed_exit_count", 0) or 0
                ),
                "entry_inference": str(getattr(pos, "entry_inference", "") or ""),
                "trap_at_entry": float(getattr(pos, "trap_at_entry", 0) or 0),
                "exec_quality_at_entry": float(
                    getattr(pos, "exec_quality_at_entry", 0) or 0
                ),
                "spread_at_entry": float(getattr(pos, "spread_at_entry", 0) or 0),
                "direction": direction,
                "gaya": _gaya_pair_aman(pair),
                "eksplorasi": bool(getattr(pos, "eksplorasi", False)),
                "direction_bias": str(getattr(pos, "direction_bias", "") or ""),
                "continuation_exhausted": bool(
                    getattr(pos, "continuation_exhausted", False)
                ),
                "entry_amount_quote": round(abs(qty * entry), 2) if entry > 0 and qty > 0 else None,
                "current_notional_quote": round(abs(qty * cur), 2) if cur > 0 and qty > 0 else None,
                "unrealized_pnl_quote": round(upnl, 2),
                "unrealized_pnl_pct": round(upct, 4),
                "duration_minutes": round(dur_min, 2),
                "tp_eta_minutes": eta_m,
                "tp_eta_display": eta_disp,
                "price_detail": price_ladder_detail(pair, entry, cur, tp),
            }
            row.update(intel)
            try:
                from core.risk.position_health import score_position_health

                row.update(score_position_health(pair=pair, row=row))
            except Exception:
                log.debug("[MTM] position health skipped pair=%s", pair, exc_info=True)
            rows.append(row)
    except Exception:
        log.exception("[MTM] compute_unrealized_open_positions failed")
        return [], 0.0
    return rows, round(total_u, 2)
