"""
Post-patch validation window — track live outcomes after risk/sizing patch (Jun 2026).

Focus after entry gate calibration completed:
- EXCHANGE_RECOVERY live OFF
- Grade position sizing (A/B/C)
- MAX_OPEN_POSITIONS reduced (12)
- Entry gates frozen (no loosening)
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "post_patch_validation.json"


def _enabled() -> bool:
    return bool(getattr(config, "POST_PATCH_VALIDATION_ENABLED", True))


def validation_target() -> int:
    return max(1, int(getattr(config, "POST_PATCH_VALIDATION_TARGET", 50) or 50))


def _config_snapshot() -> dict[str, Any]:
    return {
        "exchange_recovery_live_enabled": bool(
            getattr(config, "EXCHANGE_RECOVERY_LIVE_ENABLED", False)
        ),
        "grade_position_sizing_enabled": bool(
            getattr(config, "GRADE_POSITION_SIZING_ENABLED", False)
        ),
        "size_grade_a_mult": float(getattr(config, "SIZE_GRADE_A_MULT", 1.0) or 1.0),
        "size_grade_b_mult": float(getattr(config, "SIZE_GRADE_B_MULT", 0.5) or 0.5),
        "size_grade_c_mult": float(getattr(config, "SIZE_GRADE_C_MULT", 0.25) or 0.25),
        "max_open_positions": int(getattr(config, "MAX_OPEN_POSITIONS", 12) or 12),
        "entry_gate_calibration_enabled": bool(
            getattr(config, "ENTRY_GATE_CALIBRATION_ENABLED", False)
        ),
        "live_score_threshold_trending": float(
            getattr(config, "LIVE_SCORE_THRESHOLD_TRENDING", 4.50) or 4.50
        ),
        "microstructure_gate_enabled": bool(
            getattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
        ),
    }


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "phase": "post_patch_risk_validation",
        "active": False,
        "completed": False,
        "started_at": None,
        "completed_at": None,
        "closes": 0,
        "target": validation_target(),
        "exit_counts": {},
        "hard_stop_count": 0,
        "pnl_quote": 0.0,
        "wins": 0,
        "losses": 0,
        "excluded_exchange_recovery": 0,
        "notes": "risk_sizing_post_patch_er_off_grade_sizing_12_slots",
        "config_snapshot": _config_snapshot(),
    }


def load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return _default_state()
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else _default_state()
    except Exception:
        log.debug("[POST_PATCH_VALIDATION] load failed", exc_info=True)
        return _default_state()


def save_state(st: dict[str, Any]) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=2), encoding="utf-8")
    tmp.replace(_STATE_PATH)


def ensure_started() -> dict[str, Any]:
    st = load_state()
    if st.get("started_at") and not st.get("completed"):
        st["active"] = True
        st["config_snapshot"] = _config_snapshot()
        return st
    if st.get("completed"):
        return st
    st["started_at"] = time.time()
    st["active"] = True
    st["target"] = validation_target()
    st["config_snapshot"] = _config_snapshot()
    save_state(st)
    log.warning("[POST_PATCH_VALIDATION] window started target=%s", st["target"])
    return st


def validation_active() -> bool:
    if not _enabled():
        return False
    st = ensure_started()
    if st.get("completed"):
        return False
    return int(st.get("closes", 0) or 0) < validation_target()


def record_validation_close(
    *,
    pair: str = "",
    strategy: str = "",
    pnl_quote: float = 0.0,
    won: bool = False,
    exit_reason: str = "",
) -> dict[str, Any]:
    if not _enabled():
        return {}
    strat = str(strategy or "").strip().upper()
    if strat == "EXCHANGE_RECOVERY":
        st = load_state()
        st["excluded_exchange_recovery"] = int(st.get("excluded_exchange_recovery", 0) or 0) + 1
        save_state(st)
        return st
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
    if "HARD" in bucket and "STOP" in bucket:
        st["hard_stop_count"] = int(st.get("hard_stop_count", 0) or 0) + 1
    target = validation_target()
    if int(st["closes"]) >= target:
        st["completed"] = True
        st["active"] = False
        st["completed_at"] = time.time()
        log.warning(
            "[POST_PATCH_VALIDATION] COMPLETE closes=%s pnl=%.2f hs=%s pair=%s",
            st["closes"],
            float(st.get("pnl_quote", 0) or 0),
            int(st.get("hard_stop_count", 0) or 0),
            pair,
        )
    save_state(st)
    return st


def dashboard_snapshot() -> dict[str, Any]:
    st = load_state()
    if _enabled() and not st.get("started_at") and not st.get("completed"):
        st = ensure_started()
    target = validation_target()
    n = int(st.get("closes", 0) or 0)
    snap = dict(st.get("config_snapshot") or _config_snapshot())
    wr = (100.0 * int(st.get("wins", 0) or 0) / n) if n else 0.0
    return {
        "phase": st.get("phase") or "post_patch_risk_validation",
        "enabled": _enabled(),
        "active": bool(st.get("active")),
        "closes": n,
        "target": target,
        "remaining": max(0, target - n),
        "completed": bool(st.get("completed")),
        "pnl_quote": round(float(st.get("pnl_quote", 0) or 0), 2),
        "wins": int(st.get("wins", 0) or 0),
        "losses": int(st.get("losses", 0) or 0),
        "win_rate_pct": round(wr, 1),
        "hard_stop_count": int(st.get("hard_stop_count", 0) or 0),
        "excluded_exchange_recovery": int(st.get("excluded_exchange_recovery", 0) or 0),
        "exit_counts": dict(st.get("exit_counts") or {}),
        "config": snap,
        "checklist": {
            "exchange_recovery_off": not bool(snap.get("exchange_recovery_live_enabled")),
            "grade_sizing_on": bool(snap.get("grade_position_sizing_enabled")),
            "max_open_positions_12": int(snap.get("max_open_positions") or 0) <= 12,
            "entry_gate_frozen": not bool(snap.get("entry_gate_calibration_enabled")),
        },
    }
