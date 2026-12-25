"""
Realtime exit signal — bridge between the WS price stream and the main loop.

The trading engine has no position lock and executes all orders from the single
main-loop thread. To stay realtime *without* introducing a second order-placing
thread (which would race the main loop), the websocket thread only ever sets a
wake event here. The main loop's inter-cycle sleep waits on that event and, when
a held position's live price crosses its published stop/target level, wakes
immediately and runs the normal ``check_positions`` exit path.

Flow:
  main loop  -> publish_triggers(pair, stop=..., target=...)   (once per cycle)
  ws thread  -> on_realtime_price(pair, price)                 (every tick)
                  └─ if price breaches stop/target -> _wake.set()
  main loop  -> wait(timeout)  returns True early on breach -> immediate monitor

No order is ever placed from this module or from the websocket thread.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections import deque
from typing import Any, Optional

import config

log = logging.getLogger(__name__)

_wake = threading.Event()
_lock = threading.Lock()
# pair (UPPER) -> {"stop": float, "target": float, "ts": float}
_triggers: dict[str, dict[str, float]] = {}
# pair -> last time we fired a wake, to throttle re-wakes
_last_fire_ts: dict[str, float] = {}
# pair -> last realtime price seen on the stream (for dashboard distance calc)
_last_price: dict[str, float] = {}
# rolling stats + recent wake events for the dashboard panel
_stats: dict[str, Any] = {"total_wakes": 0, "last_wake_ts": 0.0}
_recent: deque[dict[str, Any]] = deque(maxlen=15)


def _enabled() -> bool:
    return bool(getattr(config, "REALTIME_EXIT_SIGNAL_ENABLED", True))


# ── Px-path sampler (2026-07-15) ─────────────────────────────────────────────
# Rekam (ts, pair, px) posisi terbuka ke JSONL agar hipotesis entry bisa
# divalidasi dari data sendiri. Hot path: dict check per tick, I/O hanya
# sekali per pair per interval. Fail-silent total.
_px_path_last: dict[str, float] = {}
_px_path_lock = threading.Lock()
_PX_PATH_FILE = os.path.join("data", "analytics", "position_px_path.jsonl")


def _sample_px_path(pair: str, px: float) -> None:
    try:
        interval = float(getattr(config, "PX_PATH_SAMPLE_INTERVAL_S", 300) or 300)
        if interval <= 0:
            return
        now = time.time()
        last = _px_path_last.get(pair, 0.0)
        if now - last < interval:
            return
        _px_path_last[pair] = now
        line = json.dumps({"ts": round(now, 3), "pair": pair, "px": px})
        with _px_path_lock:
            with open(_PX_PATH_FILE, "a") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


def _norm(pair: str) -> str:
    return str(pair or "").strip().upper()


def publish_triggers(pair: str, *, stop: float = 0.0, target: float = 0.0, short: bool = False) -> None:
    """Register/refresh the price levels that should wake the loop for ``pair``.

    ``stop`` is the highest protective level for a long (max of hard stop and an
    active trailing stop). ``target`` is the take-profit. Either may be 0 (skip).
    """
    p = _norm(pair)
    if not p:
        return
    with _lock:
        _triggers[p] = {
            "stop": float(stop or 0.0),
            "target": float(target or 0.0),
            "short": bool(short),
            "ts": time.time(),
        }


def clear_triggers(pair: str) -> None:
    p = _norm(pair)
    with _lock:
        _triggers.pop(p, None)
        _last_fire_ts.pop(p, None)


def sync_active_pairs(active_pairs) -> None:
    """Drop triggers for pairs that no longer have an open position."""
    keep = {_norm(p) for p in (active_pairs or [])}
    with _lock:
        for p in list(_triggers.keys()):
            if p not in keep:
                _triggers.pop(p, None)
                _last_fire_ts.pop(p, None)


def on_realtime_price(pair: str, price: float) -> bool:
    """Called from the WS thread on every tick. Returns True if it woke the loop.

    Cheap and lock-light: a dict lookup plus two comparisons. Never blocks and
    never touches engine state.
    """
    if not _enabled():
        return False
    try:
        px = float(price or 0.0)
    except (TypeError, ValueError):
        return False
    if px <= 0:
        return False
    p = _norm(pair)
    if not p:
        return False
    if p.replace("/", "").upper().startswith("BTCUSDT"):
        try:
            from core.protection import black_swan_guard
            black_swan_guard.note_btc(px)
        except Exception:
            pass
    with _lock:
        _last_price[p] = px
        t = _triggers.get(p)
    if not t:
        return False
    # ── Px-path sampler 2026-07-15: rekam jalur harga posisi terbuka ──
    # Instrumentasi utk validasi hipotesis entry (audit 15 Jul: hipotesis
    # konfirmasi tak bisa diuji krn tak ada seri harga pair yang dientry).
    # O(1) per tick; tulis 1 baris/pair per interval (default 300 s).
    _sample_px_path(p, px)
    stop = t["stop"]
    target = t["target"]
    _short = bool(t.get("short"))
    if _short:                                                         # short: stop di atas harga, target di bawah
        breached = (stop > 0 and px >= stop) or (target > 0 and px <= target)
    else:
        breached = (stop > 0 and px <= stop) or (target > 0 and px >= target)
    if not breached:
        return False
    # Per-pair wake throttle: if a stop is breached but check_positions decides
    # not to exit yet (e.g. it wants confirmation), every subsequent tick would
    # otherwise re-wake the loop and spin the CPU at tick rate. Cap re-wakes for
    # the same pair to once per interval — still effectively realtime.
    min_interval = float(
        getattr(config, "REALTIME_EXIT_WAKE_MIN_INTERVAL_S", 1.5) or 1.5
    )
    now = time.time()
    last = _last_fire_ts.get(p, 0.0)
    if now - last < min_interval:
        return False
    _last_fire_ts[p] = now
    _wake.set()
    which = "stop" if (stop > 0 and ((px >= stop) if _short else (px <= stop))) else "target"
    level = stop if which == "stop" else target
    _stats["total_wakes"] = int(_stats.get("total_wakes", 0)) + 1
    _stats["last_wake_ts"] = now
    _recent.appendleft({"ts": now, "pair": p, "kind": which, "price": px, "level": level})
    log.info(
        "[REALTIME_EXIT_SIGNAL] %s price=%.8g breached %s=%.8g — waking main loop",
        p, px, which, level,
    )
    return True


def wait(timeout: float) -> bool:
    """Block up to ``timeout`` seconds; return True if woken by a price breach."""
    woke = _wake.wait(timeout if timeout and timeout > 0 else 0.0)
    if woke:
        _wake.clear()
    return woke


def wake_now() -> None:
    """Manual wake (e.g., shutdown) — main loop will re-check then continue."""
    _wake.set()


def active_trigger_count() -> int:
    with _lock:
        return len(_triggers)


def get_last_price(pair: str) -> float:
    """Latest WS tick for ``pair`` (0 if unknown). Main-loop read only."""
    p = _norm(pair)
    if not p:
        return 0.0
    with _lock:
        return float(_last_price.get(p) or 0.0)


def snapshot() -> dict[str, dict[str, float]]:
    with _lock:
        return {k: dict(v) for k, v in _triggers.items()}


def dashboard_state() -> dict[str, Any]:
    """Serializable view for the dashboard panel: triggers + distances + stats."""
    with _lock:
        rows: list[dict[str, Any]] = []
        for pair, t in sorted(_triggers.items()):
            stop = float(t.get("stop") or 0.0)
            target = float(t.get("target") or 0.0)
            last = float(_last_price.get(pair) or 0.0)
            _sh = bool(t.get("short"))
            # jarak dalam % menuju level: long = (harga - stop)/harga, (target - harga)/harga; short = dibalik (stop di atas, target di bawah)
            stop_dist = (((stop - last) if _sh else (last - stop)) / last * 100.0) if (last > 0 and stop > 0) else None
            tgt_dist = (((last - target) if _sh else (target - last)) / last * 100.0) if (last > 0 and target > 0) else None
            rows.append({
                "pair": pair,
                "short": _sh,
                "last": last,
                "stop": stop,
                "target": target,
                "stop_dist_pct": stop_dist,
                "target_dist_pct": tgt_dist,
            })
        return {
            "enabled": _enabled(),
            "updated_at": time.time(),
            "active_count": len(_triggers),
            "total_wakes": int(_stats.get("total_wakes", 0)),
            "last_wake_ts": float(_stats.get("last_wake_ts", 0.0)),
            "triggers": rows,
            "recent_wakes": list(_recent),
        }


def write_state(path: str) -> bool:
    """Atomically write the dashboard state JSON. Never raises."""
    try:
        data = dashboard_state()
        tmp = f"{path}.tmp"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, path)
        return True
    except Exception:
        log.debug("[REALTIME_EXIT_SIGNAL] write_state failed", exc_info=True)
        return False
