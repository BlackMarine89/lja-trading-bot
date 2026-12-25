"""
Exit tuning experiment — temporary TRAILING_STOP disable (50-trade window).

Forensic audit showed TRAILING_STOP capture ~7% with 92% leakage.
This module tracks closes while trailing is experimentally disabled.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "exit_tuning_experiment.json"


def _enabled() -> bool:
    return bool(getattr(config, "EXIT_TUNING_TRAILING_DISABLED", False))


def experiment_target() -> int:
    return max(1, int(getattr(config, "EXIT_TUNING_EXPERIMENT_TARGET", 50) or 50))


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "active": False,
        "completed": False,
        "started_at": None,
        "completed_at": None,
        "closes": 0,
        "target": experiment_target(),
        "exit_counts": {},
        "pnl_quote": 0.0,
        "wins": 0,
        "losses": 0,
        "notes": "trailing_disabled_experiment",
    }


def load_state(path: Path | None = None) -> dict[str, Any]:
    p = path or _STATE_PATH
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        raw.setdefault("version", 1)
        raw.setdefault("exit_counts", {})
        return raw
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def ensure_started() -> dict[str, Any]:
    st = load_state()
    if not _enabled():
        return st
    if st.get("completed"):
        return st
    if st.get("started_at") and st.get("active"):
        return st
    st.update(
        {
            "active": True,
            "completed": False,
            "started_at": time.time(),
            "target": experiment_target(),
        }
    )
    save_state(st)
    log.warning(
        "[EXIT_TUNING] trailing DISABLED experiment started target=%s trades",
        experiment_target(),
    )
    return st


def trailing_disabled_experiment() -> bool:
    """True while trailing must stay off for the experiment window."""
    if not _enabled():
        return False
    st = ensure_started()
    if st.get("completed"):
        return False
    if int(st.get("closes", 0) or 0) >= experiment_target():
        return False
    return True


def record_experiment_close(
    *,
    pair: str = "",
    pnl_quote: float = 0.0,
    won: bool = False,
    exit_reason: str = "",
) -> dict[str, Any]:
    if not _enabled():
        return {}
    st = ensure_started()
    if st.get("completed"):
        return st
    st["closes"] = int(st.get("closes", 0) or 0) + 1
    st["pnl_quote"] = round(float(st.get("pnl_quote", 0) or 0) + float(pnl_quote or 0), 4)
    if won:
        st["wins"] = int(st.get("wins", 0) or 0) + 1
    else:
        st["losses"] = int(st.get("losses", 0) or 0) + 1
    bucket = str(exit_reason or "UNKNOWN").upper()
    counts = dict(st.get("exit_counts") or {})
    counts[bucket] = int(counts.get(bucket, 0) or 0) + 1
    st["exit_counts"] = counts
    target = experiment_target()
    if int(st["closes"]) >= target:
        st["completed"] = True
        st["active"] = False
        st["completed_at"] = time.time()
        log.warning(
            "[EXIT_TUNING] experiment COMPLETE closes=%s pnl=%.2f — trailing may re-enable",
            st["closes"],
            float(st.get("pnl_quote", 0) or 0),
        )
    save_state(st)
    return st


def dashboard_snapshot() -> dict[str, Any]:
    st = load_state()
    target = experiment_target()
    n = int(st.get("closes", 0) or 0)
    return {
        "enabled": _enabled(),
        "trailing_disabled_now": trailing_disabled_experiment(),
        "closes": n,
        "target": target,
        "remaining": max(0, target - n),
        "completed": bool(st.get("completed")),
        "pnl_quote": round(float(st.get("pnl_quote", 0) or 0), 2),
        "wins": int(st.get("wins", 0) or 0),
        "losses": int(st.get("losses", 0) or 0),
        "exit_counts": dict(st.get("exit_counts") or {}),
        "profit_floor_min_peak_pct": float(getattr(config, "PROFIT_FLOOR_MIN_PEAK_PCT", 0.01) or 0.01),
        "trailing_only_after_profit_watch_arm": bool(
            getattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", False)
        ),
    }
