"""
Scheduled walk-forward re-optimization — runs in background, shadow-safe.

Writes recommendations to data/auto_tune/; live apply only when
WALK_FORWARD_AUTO_APPLY=1 (default off).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO, "data", "auto_tune", "walk_forward_state.json")

_lock = threading.Lock()
_running = False


def _ensure_dir() -> None:
    os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)


def load_state() -> dict[str, Any]:
    _ensure_dir()
    if not os.path.isfile(_STATE_PATH):
        return {}
    try:
        with open(_STATE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_state(payload: dict[str, Any]) -> None:
    _ensure_dir()
    with open(_STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, allow_nan=False)


def _last_completed_at(state: dict[str, Any]) -> float:
    for key in ("last_completed_at", "last_run_at", "updated_at"):
        try:
            v = float(state.get(key) or 0)
            if v > 0:
                return v
        except (TypeError, ValueError):
            pass
    return 0.0


def due_for_reopt(now: float | None = None) -> bool:
    if not bool(getattr(config, "WALK_FORWARD_REOPT_ENABLED", True)):
        return False
    ts = now if now is not None else time.time()
    interval_s = float(getattr(config, "WALK_FORWARD_REOPT_INTERVAL_DAYS", 90) or 90) * 86400.0
    last = _last_completed_at(load_state())
    if last <= 0:
        return True
    return (ts - last) >= interval_s


def _run_reopt() -> None:
    global _running
    started = time.time()
    phase = "running"
    result: dict[str, Any] | None = None
    err: str | None = None
    try:
        from core.ops.strategy_auto_tuner import run_walk_forward_reoptimization

        best = run_walk_forward_reoptimization(
            trials=int(getattr(config, "WALK_FORWARD_REOPT_TRIALS", 40) or 40),
            seed=int(getattr(config, "WALK_FORWARD_REOPT_SEED", 42) or 42),
            train_pct=float(getattr(config, "WALK_FORWARD_REOPT_TRAIN_PCT", 0.70) or 0.70),
            min_oos_trades=int(getattr(config, "WALK_FORWARD_REOPT_MIN_OOS_TRADES", 5) or 5),
            auto_apply=bool(getattr(config, "WALK_FORWARD_AUTO_APPLY", False)),
        )
        phase = "complete" if best else "failed_no_result"
        if best:
            from dataclasses import asdict

            result = asdict(best)
    except Exception as exc:
        phase = "error"
        err = str(exc)
        log.error("[WALK_FORWARD] reopt failed: %s", exc, exc_info=True)
    finally:
        payload = {
            "phase": phase,
            "last_run_at": started,
            "last_completed_at": time.time(),
            "duration_s": round(time.time() - started, 2),
            "error": err,
            "best": result,
            "interval_days": int(getattr(config, "WALK_FORWARD_REOPT_INTERVAL_DAYS", 90) or 90),
            "updated_at": time.time(),
        }
        save_state(payload)
        with _lock:
            _running = False
        log.info(
            "[WALK_FORWARD] reopt %s duration=%.1fs best_score=%s",
            phase,
            payload["duration_s"],
            (result or {}).get("score") if result else None,
        )


def maybe_run_scheduled_reopt(*, cycle: int = 0, force: bool = False) -> bool:
    """
    Trigger background re-optimization when due.

    Returns True if a new run was started.
    """
    global _running
    if not force and not due_for_reopt():
        return False
    with _lock:
        if _running:
            return False
        _running = True
    log.info("[WALK_FORWARD] starting scheduled reopt (cycle=%s force=%s)", cycle, force)
    threading.Thread(target=_run_reopt, name="walk-forward-reopt", daemon=True).start()
    return True


def status() -> dict[str, Any]:
    st = load_state()
    st["due"] = due_for_reopt()
    with _lock:
        st["running"] = _running
    return st
