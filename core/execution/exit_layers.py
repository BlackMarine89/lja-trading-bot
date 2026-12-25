"""
Layered exit architecture — separates risk, profit protection, trailing, and reward.

Layers (long):
  hard_stop_loss  — maximum acceptable loss (risk)
  profit_floor    — minimum locked profit price (profit protection)
  breakeven_floor — optional BE+fee floor (subset of profit layer)
  consensus_floor — optional consensus-specific floor
  trailing_stop   — trend-following stop (on Position.trailing_stop)
  take_profit     — reward target

Legacy ``stop_loss`` on Position is kept in sync with ``hard_stop_loss`` only.
Profit ratchets must NEVER write to ``stop_loss`` / ``hard_stop_loss``.
"""

from __future__ import annotations

import logging
import math
from typing import Any

import config

log = logging.getLogger(__name__)

# Canonical exit reason codes (trade history / analytics)
HARD_STOP_LOSS = "HARD_STOP_LOSS"
PROFIT_FLOOR_STOP = "PROFIT_FLOOR_STOP"
TRAILING_STOP = "TRAILING_STOP"
TAKE_PROFIT = "TAKE_PROFIT"
POSITION_QUALITY_EXIT = "POSITION_QUALITY_EXIT"
MAX_HOLD_LOSER = "MAX_HOLD_LOSER"
CONSENSUS_EXIT = "CONSENSUS_EXIT"
THESIS_INVALIDATED = "THESIS_INVALIDATED"
SPIKE_GIVEBACK = "SPIKE_GIVEBACK"
PROFIT_WATCH = "PROFIT_WATCH"
PROFIT_LOCK = "PROFIT_LOCK"
TIME_EXIT = "TIME_EXIT"

# ASYM_GUARD canonical exit codes
INITIAL_STOP = "INITIAL_STOP"
BE_STOP = "BE_STOP"
TRAIL_STOP = "TRAIL_STOP"
TIME_STOP = "TIME_STOP"
CATASTROPHE_STOP = "CATASTROPHE_STOP"
ENTRY_QUALITY_ABORT = "ENTRY_QUALITY_ABORT"
TREND_STALL_EXIT = "TREND_STALL_EXIT"

CANONICAL_EXIT_REASONS = frozenset(
    {
        HARD_STOP_LOSS,
        PROFIT_FLOOR_STOP,
        TRAILING_STOP,
        TAKE_PROFIT,
        POSITION_QUALITY_EXIT,
        MAX_HOLD_LOSER,
        CONSENSUS_EXIT,
        THESIS_INVALIDATED,
        SPIKE_GIVEBACK,
        PROFIT_WATCH,
        PROFIT_LOCK,
        TIME_EXIT,
        INITIAL_STOP,
        BE_STOP,
        TRAIL_STOP,
        TIME_STOP,
        CATASTROPHE_STOP,
        ENTRY_QUALITY_ABORT,
        TREND_STALL_EXIT,
        "MANUAL_EXIT",
        "MANUAL_OVERRIDE",
        "ROTATION_EXIT",
        "BOT_EXIT",
        "TESIS_BATAL",      # 23 Okt 2026: pembatal tesis (core/strategy/pembatal_tesis) — dulu tampil sebagai BOT_EXIT
        "HERMES_EXIT",      # 23 Okt 2026: exit atas keputusan tim/Ketua — dulu tampil sebagai BOT_EXIT
        # legacy aliases (read path)
        "STOP_LOSS",
    }
)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _is_long(pos: Any) -> bool:
    return str(getattr(pos, "direction", "long") or "long").strip().lower() != "short"


def trailing_only_after_profit_watch_arm_enabled() -> bool:
    """Phase 1B — TRAILING/FLOOR gated until profit watch arms at +1%."""
    return bool(getattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", False))


def is_profit_watch_armed(pos: Any) -> bool:
    """True once peak/current crossed PROFIT_WATCH_TRIGGER (profit_watch_active)."""
    return bool(getattr(pos, "profit_watch_active", False))


def _effective_peak_profit_pct(pos: Any) -> float:
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    ep = _f(getattr(pos, "entry_price", 0))
    if ep <= 0:
        return peak
    hi = _f(getattr(pos, "highest_price_seen", 0))
    if hi > ep:
        peak = max(peak, (hi - ep) / ep)
    # FIX: fallback ke trailing_stop_state kalau Position field = 0
    if peak <= 0:
        try:
            from core.brain.trailing_stop import get_trail_state
            pair = str(getattr(pos, "pair", "") or "")
            ts = get_trail_state(pair)
            if ts and ts.get("peak_pct", 0) > 0:
                peak = ts["peak_pct"] / 100.0
        except Exception:
            pass
    return peak


def _profit_floor_min_peak_pct() -> float:
    return max(0.0, _f(getattr(config, "PROFIT_FLOOR_MIN_PEAK_PCT", 0.01), 0.01))


def trailing_stop_allowed(pos: Any) -> bool:
    try:
        from core.ops.exit_tuning_experiment import trailing_disabled_experiment

        if trailing_disabled_experiment():
            return False
    except Exception:
        log.debug("[EXIT_LAYER] exit_tuning check skipped", exc_info=True)
    if not trailing_only_after_profit_watch_arm_enabled():
        return True
    return is_profit_watch_armed(pos)


def profit_floor_update_allowed(pos: Any, *, source: str = "") -> bool:
    if _effective_peak_profit_pct(pos) < _profit_floor_min_peak_pct():
        log.debug(
            "[EXIT_LAYER] profit_floor blocked pair=%s peak<%.2f%% src=%s",
            getattr(pos, "pair", "?"),
            _profit_floor_min_peak_pct() * 100.0,
            source or "?",
        )
        return False
    if not trailing_only_after_profit_watch_arm_enabled():
        return True
    return is_profit_watch_armed(pos)


def profit_floor_exit_allowed(pos: Any) -> bool:
    if _effective_peak_profit_pct(pos) < _profit_floor_min_peak_pct():
        return False
    if not trailing_only_after_profit_watch_arm_enabled():
        return True
    return is_profit_watch_armed(pos)


def disable_trailing_stop(pos: Any) -> None:
    """Clear trailing state when Phase 1B gate blocks activation."""
    if bool(getattr(pos, "trailing_active", False)) or _f(getattr(pos, "trailing_stop", 0)) > 0:
        setattr(pos, "trailing_active", False)
        setattr(pos, "trailing_stop", 0.0)
        setattr(pos, "_monitor_state_dirty", True)
        log.debug(
            "[EXIT_LAYER] trailing disabled pair=%s (await profit_watch_arm)",
            getattr(pos, "pair", "?"),
        )


def get_hard_stop_loss(pos: Any) -> float:
    hs = _f(getattr(pos, "hard_stop_loss", 0))
    if hs > 0:
        return hs
    return _f(getattr(pos, "stop_loss", 0))


def set_hard_stop_loss(pos: Any, price: float, *, source: str = "") -> None:
    """Set risk-layer stop only. Syncs legacy ``stop_loss`` field."""
    px = max(0.0, _f(price))
    setattr(pos, "hard_stop_loss", px)
    setattr(pos, "stop_loss", px)
    setattr(pos, "_monitor_state_dirty", True)
    if source:
        log.debug("[EXIT_LAYER] hard_stop_loss pair=%s px=%s src=%s", getattr(pos, "pair", "?"), px, source)


def get_profit_floor(pos: Any) -> float:
    """Effective profit floor price (max of layered floors)."""
    floors = [
        _f(getattr(pos, "profit_floor", 0)),
        _f(getattr(pos, "breakeven_floor", 0)),
        _f(getattr(pos, "consensus_floor", 0)),
    ]
    active = [x for x in floors if x > 0]
    if not active:
        return 0.0
    ep = _f(getattr(pos, "entry_price", 0))
    if ep <= 0:
        return max(active)
    if _is_long(pos):
        return max(active)
    return min(active)


def set_profit_floor(pos: Any, price: float, *, source: str = "") -> None:
    """Raise profit floor (long: only moves up). Does not touch hard_stop_loss."""
    if not profit_floor_update_allowed(pos, source=source):
        log.debug(
            "[EXIT_LAYER] profit_floor blocked pair=%s src=%s (await profit_watch_arm)",
            getattr(pos, "pair", "?"),
            source or "?",
        )
        return
    px = max(0.0, _f(price))
    if px <= 0:
        return
    ep = _f(getattr(pos, "entry_price", 0))
    cur = _f(getattr(pos, "profit_floor", 0))
    if _is_long(pos):
        if ep > 0 and px < ep:
            return
        if cur > 0 and px <= cur:
            return
    else:
        if ep > 0 and px > ep:
            return
        if cur > 0 and px >= cur:
            return
    setattr(pos, "profit_floor", px)
    setattr(pos, "_monitor_state_dirty", True)
    if source:
        log.info(
            "[EXIT_LAYER] profit_floor pair=%s floor=%s src=%s",
            getattr(pos, "pair", "?"),
            px,
            source,
        )


def set_breakeven_floor(pos: Any, price: float, *, source: str = "") -> None:
    px = max(0.0, _f(price))
    if px <= 0:
        return
    cur = _f(getattr(pos, "breakeven_floor", 0))
    if _is_long(pos) and cur > 0 and px <= cur:
        return
    setattr(pos, "breakeven_floor", px)
    set_profit_floor(pos, get_profit_floor(pos) or px, source=source or "breakeven_sync")


def migrate_legacy_stop_fields(pos: Any) -> None:
    """
    Split legacy combined stop_loss into hard_stop_loss + profit_floor on load.

    If stop_loss was ratcheted above entry (long), it was profit protection — not risk.
    """
    ep = _f(getattr(pos, "entry_price", 0))
    sl = _f(getattr(pos, "stop_loss", 0))
    hs = _f(getattr(pos, "hard_stop_loss", 0))
    pf = _f(getattr(pos, "profit_floor", 0))

    if hs <= 0 and sl > 0:
        if _is_long(pos) and ep > 0 and sl > ep:
            pf = max(pf, sl)
            min_pct = _f(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0.02), 0.02)
            hs = ep * (1.0 - min_pct) if min_pct > 0 else ep * 0.98
            setattr(pos, "profit_floor", pf)
            setattr(pos, "hard_stop_loss", hs)
            setattr(pos, "stop_loss", hs)
            log.info(
                "[EXIT_LAYER_MIGRATE] pair=%s split legacy sl=%s → hard=%s profit_floor=%s",
                getattr(pos, "pair", "?"),
                sl,
                hs,
                pf,
            )
        else:
            setattr(pos, "hard_stop_loss", sl)
    elif hs > 0 and sl <= 0:
        setattr(pos, "stop_loss", hs)

    if pf > 0 and _f(getattr(pos, "profit_floor", 0)) <= 0:
        setattr(pos, "profit_floor", pf)


def normalize_exit_reason(raw: str) -> str:
    """Map engine strings to canonical layered exit codes."""
    s = (raw or "").strip().upper()
    if not s:
        return "MANUAL_EXIT"

    if "SPIKE GIVEBACK" in s:
        return SPIKE_GIVEBACK
    if "PROFIT WATCH" in s:
        return PROFIT_WATCH
    if "PROFIT LOCK" in s or "PROFIT_LOCK" in s:
        if "MICRO" in s:
            return PROFIT_LOCK
        if "EARLY" in s:
            return CONSENSUS_EXIT
        return PROFIT_LOCK
    if "PROFIT FLOOR" in s or s == PROFIT_FLOOR_STOP:
        return PROFIT_FLOOR_STOP
    if "TAKE" in s and "PROFIT" in s:
        return TAKE_PROFIT
    if "TRAIL" in s:
        return TRAILING_STOP
    if "THESIS INVALIDATED" in s:
        return THESIS_INVALIDATED
    if "MAX HOLD LOSER" in s:
        return MAX_HOLD_LOSER
    if "PQS" in s or ("QUALITY" in s and "EXIT" in s):
        return POSITION_QUALITY_EXIT
    if "STOP" in s and "LOSS" in s:
        # Distinguish profit-floor stop vs hard stop using context in raw string
        if "FLOOR" in s or "BE " in s or "BREAKEVEN" in s:
            return PROFIT_FLOOR_STOP
        return HARD_STOP_LOSS
    if "MAX SWING" in s or "FUSE" in s or "TIME EXIT" in s or "DEADLOCK" in s:
        return TIME_EXIT
    if "ROTATION" in s:
        return "ROTATION_EXIT"
    if s in (
        "CATASTROPHE_STOP",
        "INITIAL_STOP",
        "BE_STOP",
        "TRAIL_STOP",
        "TIME_STOP",
        ENTRY_QUALITY_ABORT,
        TREND_STALL_EXIT,
    ):
        return s
    if "ENTRY_QUALITY" in s:
        return ENTRY_QUALITY_ABORT
    if "TREND_STALL" in s:
        return TREND_STALL_EXIT
    if "CATASTROPHE" in s:
        return CATASTROPHE_STOP
    if "MANUAL_OVERRIDE" in s or "EXTERNAL" in s:
        return "MANUAL_OVERRIDE"
    if "TESIS BATAL" in s or "TESIS_BATAL" in s:
        return "TESIS_BATAL"
    if "HERMES_EXIT" in s or "HERMES EXIT" in s:
        return "HERMES_EXIT"
    if s in CANONICAL_EXIT_REASONS:
        return s
    return "BOT_EXIT"


def classify_stop_touch(pos: Any, current: float) -> str:
    """
    When price hits a stop level, return HARD_STOP_LOSS vs PROFIT_FLOOR_STOP.

    Called instead of generic STOP LOSS when both layers exist.
    """
    cur = _f(current)
    ep = _f(getattr(pos, "entry_price", 0))
    hs = get_hard_stop_loss(pos)
    pf = get_profit_floor(pos)
    if cur <= 0:
        return ""
    if not _is_long(pos):
        if pf > 0 and cur >= pf:
            return PROFIT_FLOOR_STOP
        if hs > 0 and cur >= hs:
            return HARD_STOP_LOSS
        return HARD_STOP_LOSS if hs > 0 else ""

    if hs > 0 and cur <= hs:
        return HARD_STOP_LOSS
    if pf > 0 and ep > 0 and pf > ep and cur <= pf:
        return PROFIT_FLOOR_STOP
    return ""


def map_soft_exit_to_canonical(reason: str) -> str:
    """Map profit-watch / consensus soft exits to canonical codes."""
    u = (reason or "").upper()
    if not u:
        return ""
    if "PROFIT WATCH" in u:
        return PROFIT_WATCH
    if "PROFIT LOCK" in u:
        if "MICRO" in u or "EARLY" in u:
            return CONSENSUS_EXIT
        return PROFIT_LOCK
    if "SPIKE GIVEBACK" in u:
        return SPIKE_GIVEBACK
    return normalize_exit_reason(reason)
