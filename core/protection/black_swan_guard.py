"""
Black-swan guard — fast, lagging-free crash protection.

Detects a sudden market crash from two signals and, when active, the entry path
halts ALL new buys and the breakeven-ratchet locks aggressively. It NEVER sells
on its own (no auto-flatten) — existing positions are left to their stops /
ratchet; force-liquidation stays a human decision.

Signals (either trips it):
  1. BTC velocity  — BTC dropped >= BLACK_SWAN_BTC_DROP_PCT from its rolling
                     peak within the last BLACK_SWAN_BTC_WINDOW_S seconds.
                     Fed in real time from the WS tick stream (on_realtime_price).
  2. Breadth floor — market breadth <= BLACK_SWAN_BREADTH_FLOOR (optional;
                     default 0 = off, since crypto breadth is often low normally).

Once tripped it LATCHES active for BLACK_SWAN_COOLDOWN_S after the last trigger
so it does not flap during a volatile recovery.

Config-gated (BLACK_SWAN_GUARD_ENABLED, default off). All entry points are
defensive — they never raise into the WS thread.
"""
from __future__ import annotations

import json
import os
import threading
import time
from collections import deque

import config

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STATE_PATH = os.path.join(_REPO, "data", "analytics", "black_swan_state.json")

_lock = threading.Lock()
_btc_hist: deque[tuple[float, float]] = deque()   # (ts, price)
_breadth: float | None = None
_last_trigger: float = 0.0
_last_reasons: list[str] = []
_last_write: float = 0.0


def _enabled() -> bool:
    return bool(getattr(config, "BLACK_SWAN_GUARD_ENABLED", False))


def _window_s() -> float:
    return float(getattr(config, "BLACK_SWAN_BTC_WINDOW_S", 300) or 300)


def _drop_thr() -> float:
    return float(getattr(config, "BLACK_SWAN_BTC_DROP_PCT", 0.05) or 0.05)


def _breadth_floor() -> float:
    return float(getattr(config, "BLACK_SWAN_BREADTH_FLOOR", 0.0) or 0.0)


def _cooldown_s() -> float:
    return float(getattr(config, "BLACK_SWAN_COOLDOWN_S", 900) or 900)


def _btc_drop_from_peak() -> float:
    """Largest drop from the rolling-window peak to the latest price (fraction)."""
    with _lock:
        if len(_btc_hist) < 2:
            return 0.0
        peak = max(p for _, p in _btc_hist)
        last = _btc_hist[-1][1]
    if peak <= 0:
        return 0.0
    return max(0.0, (peak - last) / peak)


def note_btc(price: float) -> None:
    """Feed a BTC price tick (called from the WS thread). Cheap + non-throwing."""
    if not _enabled():
        return
    try:
        px = float(price or 0.0)
    except (TypeError, ValueError):
        return
    if px <= 0:
        return
    now = time.time()
    with _lock:
        _btc_hist.append((now, px))
        cutoff = now - _window_s()
        while _btc_hist and _btc_hist[0][0] < cutoff:
            _btc_hist.popleft()
    _evaluate()


def note_breadth(breadth: float | None) -> None:
    """Feed the latest market breadth (called once per cycle from main loop)."""
    global _breadth
    try:
        _breadth = float(breadth) if breadth is not None else None
    except (TypeError, ValueError):
        _breadth = None


def _evaluate() -> None:
    global _last_trigger, _last_reasons
    if not _enabled():
        return
    reasons: list[str] = []
    drop = _btc_drop_from_peak()
    if drop >= _drop_thr():
        reasons.append(f"BTC −{drop * 100:.1f}% in {int(_window_s() // 60)}m")
    bf = _breadth_floor()
    if bf > 0 and _breadth is not None and _breadth <= bf:
        reasons.append(f"breadth {_breadth:.3f}≤{bf:.3f}")
    if reasons:
        _last_trigger = time.time()
        _last_reasons = reasons
    _maybe_write_state(drop)


def is_active() -> bool:
    """True while a crash is detected or within the post-trigger cooldown."""
    if not _enabled():
        return False
    _evaluate()
    if _last_trigger <= 0:
        return False
    return (time.time() - _last_trigger) < _cooldown_s()


# Alias: when active, the breakeven-ratchet should lock aggressively.
def aggressive_lock() -> bool:
    return is_active()


def state() -> dict:
    """Snapshot for the dashboard / logging."""
    active = is_active()
    drop = _btc_drop_from_peak()
    return {
        "enabled": _enabled(),
        "active": active,
        "btc_drop_pct": round(drop * 100, 2),
        "drop_threshold_pct": round(_drop_thr() * 100, 2),
        "breadth": _breadth,
        "reasons": _last_reasons if active else [],
        "last_trigger": _last_trigger,
        "cooldown_s": _cooldown_s(),
        "samples": len(_btc_hist),
    }


def _maybe_write_state(drop: float) -> None:
    global _last_write
    now = time.time()
    if now - _last_write < 5.0:
        return
    _last_write = now
    try:
        os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)
        with open(_STATE_PATH, "w") as f:
            json.dump(state(), f)
    except OSError:
        pass
