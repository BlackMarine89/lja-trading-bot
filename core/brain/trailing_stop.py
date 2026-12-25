#!/usr/bin/env python3
"""
Trailing Stop Engine v2 — ATR-based, 1R-arm
============================================
- Arm di +1R (relatif jarak SL, bukan % tetap)
- Trail berbasis ATR (bukan % tetap)
- Hapus kunci darurat "profit >3%"

Contoh:
  Entry 100, SL 97 (3%), ATR 2%
  → 1R = 3% (jarak SL)
  → Arm di +3% (103)
  → Trail = 1x ATR = 2% dari peak
  → Peak 106 → trail stop di 104 (106 - 2%)
"""

import logging
import time

log = logging.getLogger("trailing_stop")

# Config
TRAIL_ATR_MULT = float(__import__("os").environ.get("TRAIL_ATR_MULT", "1.5"))  # trail = N x ATR
TRAIL_MIN_HOLD_S = int(__import__("os").environ.get("TRAIL_MIN_HOLD_S", "300"))
TRAIL_R_MULT = float(__import__("os").environ.get("TRAIL_R_MULT", "1.0"))  # arm di NxR

_trail_state: dict = {}


def update_trail(pair: str, pnl_pct: float, hold_s: float,
                 sl_pct: float = 0.0, atr_pct: float = 0.0) -> dict:
    """
    Update trailing stop.
    
    Args:
        pair: pair name
        pnl_pct: current PnL %
        hold_s: hold time in seconds
        sl_pct: stop loss distance % (e.g. 3.0 for 3%)
        atr_pct: ATR % (e.g. 2.0 for 2%)
    """
    now = time.time()

    if pair not in _trail_state:
        _trail_state[pair] = {
            "armed": False,
            "peak_pct": 0.0,
            "armed_at": 0.0,
            "sl_pct": sl_pct,
            "atr_pct": atr_pct,
        }

    st = _trail_state[pair]
    st["sl_pct"] = sl_pct or st["sl_pct"]
    st["atr_pct"] = atr_pct or st["atr_pct"]

    # Muat profil volatilitas pair SEJAK posisi terbuka (non-blocking, thread latar),
    # bukan baru saat trailing aktif di +1R. Tanpa ini profil terlambat siap tepat
    # saat dibutuhkan dan catatan bayangan baru muncul setelah posisi mencapai +1R.
    try:
        from core.brain import trail_bounds as _tb_pre

        if _tb_pre.mode() != "off":
            _tb_pre.get_profile(pair)
    except Exception:
        pass

    # Update peak (new_peak dipakai aturan ratchet: jarak hanya boleh MELEBAR di puncak baru)
    new_peak = pnl_pct > st["peak_pct"]
    if new_peak:
        st["peak_pct"] = pnl_pct

    # 1R = jarak SL (e.g. SL 3% → 1R = 3%)
    r_distance = st["sl_pct"] if st["sl_pct"] > 0 else 3.0
    arm_threshold = r_distance * TRAIL_R_MULT  # arm di +1R

    # Arm check: at +1R, move SL to breakeven
    if not st["armed"] and pnl_pct >= arm_threshold and hold_s >= TRAIL_MIN_HOLD_S:
        st["armed"] = True
        st["armed_at"] = now
        # TRAP-4: If SL is wide (>5%), cap arm at 5% to avoid needing +8% to arm
        _max_arm = float(__import__("os").environ.get("TRAIL_MAX_ARM_PCT", "5.0") or 5.0)
        if arm_threshold > _max_arm:
            log.info("[TRAIL] ARMED %s at +%.2f%% (capped from +%.2f%% 1R, ATR=%.2f%%)",
                     pair, pnl_pct, arm_threshold, st["atr_pct"])
        else:
            log.info("[TRAIL] ARMED %s at +%.2f%% (1R=%.2f%%, ATR=%.2f%%)",
                     pair, pnl_pct, r_distance, st["atr_pct"])

    if not st["armed"]:
        return {
            "should_exit": False, "reason": "",
            "armed": False, "peak_pct": st["peak_pct"],
            "retrace_pct": 0.0, "lock_pct": 0.0,
        }

    # Trail distance = ATR * multiplier (e.g. 1.5 x 2% = 3%)
    atr = st["atr_pct"] if st["atr_pct"] > 0 else 2.0
    legacy_dist = atr * TRAIL_ATR_MULT
    trail_dist = legacy_dist

    # ── JARAK PER PAIR (core/brain/trail_bounds.py) ──────────────────────────
    # Mode off | shadow (bawaan: hanya mencatat) | on (dipakai untuk exit).
    # Ratchet: jarak yang MENGETAT berlaku seketika; yang MELEBAR hanya di
    # puncak baru, sehingga level kunci tidak pernah turun karena penyesuaian.
    _pp_mode = "off"
    _pp_dist = None
    _pp_info = None
    try:
        from core.brain import trail_bounds as _tb

        _pp_mode = _tb.mode()
        if _pp_mode != "off":
            # max_dist = jarak lama yang SEDANG dipakai: per-pair hanya boleh mengetat.
            _res = _tb.effective_trail_dist(pair, st["sl_pct"] if st["sl_pct"] > 0 else 0.0,
                                            max_dist=legacy_dist)
            if _res:
                _pp_dist, _pp_info = _res
    except Exception:
        _pp_mode, _pp_dist, _pp_info = "off", None, None
    if _pp_mode == "on" and _pp_dist is not None:
        _prev = st.get("trail_dist_used")
        if _prev is None or _pp_dist <= _prev or new_peak:
            _used = _pp_dist
        else:
            _used = _prev
        st["trail_dist_used"] = _used
        trail_dist = _used

    # Lock = peak - trail distance
    lock_pct = max(st["peak_pct"] - trail_dist, 0)

    # Retrace from peak
    retrace_pct = ((st["peak_pct"] - pnl_pct) / st["peak_pct"] * 100) if st["peak_pct"] > 0 else 0

    # Exit conditions
    should_exit = False
    reason = ""

    if pnl_pct <= 0 and st["peak_pct"] > arm_threshold:
        should_exit = True
        reason = "TRAIL_LOSS: peak=+%.2f%% now=%.2f%%" % (st["peak_pct"], pnl_pct)
    elif pnl_pct < lock_pct:
        should_exit = True
        reason = "TRAIL_LOCK: peak=+%.2f%% now=+%.2f%% lock=+%.2f%% (ATR=%.1f%%)" % (
            st["peak_pct"], pnl_pct, lock_pct, atr)

    # ── Catatan perbandingan lama vs per-pair (hanya mode shadow/on; tidak memengaruhi exit) ──
    try:
        if _pp_dist is not None and _pp_mode in ("shadow", "on"):
            _new_d = trail_dist if _pp_mode == "on" else _pp_dist
            _lock_new = max(st["peak_pct"] - _new_d, 0)
            _lock_old = max(st["peak_pct"] - legacy_dist, 0)
            _loss = pnl_pct <= 0 and st["peak_pct"] > arm_threshold
            _exit_new = _loss or pnl_pct < _lock_new
            _exit_old = _loss or pnl_pct < _lock_old
            _div = bool(_exit_new != _exit_old)
            _was_div = bool(st.get("_shadow_div", False))
            st["_shadow_div"] = _div
            _tb.record_shadow(pair, {
                "mode": _pp_mode, "pnl_pct": round(pnl_pct, 3),
                "peak_pct": round(st["peak_pct"], 3), "sl_pct": round(st["sl_pct"], 3),
                "legacy_dist": round(legacy_dist, 3), "pair_dist": _pp_dist,
                "band": (_pp_info or {}).get("band"), "d0": (_pp_info or {}).get("d0"),
                "capped_by_legacy": (_pp_info or {}).get("capped_by_legacy"),
                "legacy_would_exit": _exit_old, "pair_would_exit": _exit_new,
                "diverge": _div,
            }, force=(_div != _was_div))
    except Exception:
        pass

    return {
        "should_exit": should_exit,
        "reason": reason,
        "armed": st["armed"],
        "peak_pct": st["peak_pct"],
        "retrace_pct": retrace_pct,
        "lock_pct": lock_pct,
        "trail_dist": round(trail_dist, 3),
        "trail_mode": _pp_mode,
    }


def cleanup_closed(pair: str) -> None:
    _trail_state.pop(pair, None)


def get_all_states() -> dict:
    return dict(_trail_state)


def reset_all() -> None:
    _trail_state.clear()