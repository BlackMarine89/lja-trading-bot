"""
Entry gate calibration window — track live outcomes after forensic-driven gate changes.

Replaces exit-tuning experiment dashboard (Jun 2026):
- TRENDING live score threshold raised (default 4.50)
- Microstructure hard gate (trap / exec_quality / spread)
- EARLY_MOMENTUM shadow-only
- Hard-stop pair cooldown
- Trailing conditional (TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM)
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
_STATE_PATH = _REPO / "data" / "ops" / "entry_gate_calibration.json"


def _enabled() -> bool:
    return bool(getattr(config, "ENTRY_GATE_CALIBRATION_ENABLED", True))


def calibration_target() -> int:
    return max(1, int(getattr(config, "ENTRY_GATE_CALIBRATION_TARGET", 50) or 50))


def _config_snapshot() -> dict[str, Any]:
    return {
        "live_score_threshold_trending": float(
            getattr(config, "LIVE_SCORE_THRESHOLD_TRENDING", 4.50) or 4.50
        ),
        "microstructure_gate_enabled": bool(
            getattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
        ),
        "early_momentum_live_enabled": bool(
            getattr(config, "EARLY_MOMENTUM_LIVE_ENABLED", False)
        ),
        "hard_stop_pair_cooldown_enabled": bool(
            getattr(config, "HARD_STOP_PAIR_COOLDOWN_ENABLED", True)
        ),
        "skip_trend_strategy_enabled": bool(
            getattr(config, "SKIP_TREND_STRATEGY_ENABLED", True)
        ),
        "trailing_only_after_profit_watch_arm": bool(
            getattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
        ),
        "exit_tuning_trailing_disabled": bool(
            getattr(config, "EXIT_TUNING_TRAILING_DISABLED", False)
        ),
    }


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "phase": "entry_gate_calibration",
        "active": False,
        "completed": False,
        "started_at": None,
        "completed_at": None,
        "closes": 0,
        "target": calibration_target(),
        "exit_counts": {},
        "hard_stop_count": 0,
        "pnl_quote": 0.0,
        "wins": 0,
        "losses": 0,
        "notes": "structure_to_execution_quality_gate_calibration",
        "config_snapshot": _config_snapshot(),
        "prior_exit_tuning_archived": None,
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
        raw.setdefault("hard_stop_count", 0)
        return raw
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def archive_exit_tuning_experiment() -> dict[str, Any] | None:
    """Move completed exit-tuning state to archive and disable trailing-off experiment."""
    src = _REPO / "data" / "ops" / "exit_tuning_experiment.json"
    if not src.is_file():
        return None
    try:
        old = json.loads(src.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(old, dict):
        return None
    ts = time.strftime("%Y%m%d_%H%M%S")
    archive = _REPO / "data" / "ops" / f"exit_tuning_experiment_archived_{ts}.json"
    old["archived_at"] = time.time()
    old["archived_reason"] = "replaced_by_entry_gate_calibration"
    archive.write_text(json.dumps(old, indent=2), encoding="utf-8")
    reset = {
        "version": 1,
        "active": False,
        "completed": True,
        "started_at": old.get("started_at"),
        "completed_at": time.time(),
        "closes": int(old.get("closes", 0) or 0),
        "target": int(old.get("target", 50) or 50),
        "exit_counts": dict(old.get("exit_counts") or {}),
        "pnl_quote": round(float(old.get("pnl_quote", 0) or 0), 4),
        "wins": int(old.get("wins", 0) or 0),
        "losses": int(old.get("losses", 0) or 0),
        "notes": "archived_replaced_by_entry_gate_calibration",
        "archive_path": str(archive.relative_to(_REPO)),
    }
    save_exit_tuning_reset(reset)
    log.warning(
        "[ENTRY_GATE_CALIB] archived exit tuning closes=%s pnl=%.2f -> %s",
        reset["closes"],
        float(reset.get("pnl_quote", 0) or 0),
        archive.name,
    )
    return {"archive": str(archive), "summary": reset}


def save_exit_tuning_reset(state: dict[str, Any]) -> None:
    p = _REPO / "data" / "ops" / "exit_tuning_experiment.json"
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
    if not st.get("prior_exit_tuning_archived"):
        st["prior_exit_tuning_archived"] = archive_exit_tuning_experiment()
    st.update(
        {
            "active": True,
            "completed": False,
            "started_at": time.time(),
            "target": calibration_target(),
            "config_snapshot": _config_snapshot(),
        }
    )
    save_state(st)
    log.warning(
        "[ENTRY_GATE_CALIB] started target=%s trending_thresh=%.2f micro_gate=%s",
        calibration_target(),
        float(getattr(config, "LIVE_SCORE_THRESHOLD_TRENDING", 4.50) or 4.50),
        bool(getattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)),
    )
    return st


def calibration_active() -> bool:
    if not _enabled():
        return False
    st = ensure_started()
    if st.get("completed"):
        return False
    return int(st.get("closes", 0) or 0) < calibration_target()


def record_calibration_close(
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
    if "HARD" in bucket and "STOP" in bucket:
        st["hard_stop_count"] = int(st.get("hard_stop_count", 0) or 0) + 1
    target = calibration_target()
    if int(st["closes"]) >= target:
        st["completed"] = True
        st["active"] = False
        st["completed_at"] = time.time()
        log.warning(
            "[ENTRY_GATE_CALIB] COMPLETE closes=%s pnl=%.2f hs=%s",
            st["closes"],
            float(st.get("pnl_quote", 0) or 0),
            int(st.get("hard_stop_count", 0) or 0),
        )
    save_state(st)
    return st


def dashboard_snapshot() -> dict[str, Any]:
    st = load_state()
    if _enabled() and not st.get("started_at"):
        st = ensure_started()
    target = calibration_target()
    n = int(st.get("closes", 0) or 0)
    snap = dict(st.get("config_snapshot") or _config_snapshot())
    return {
        "phase": st.get("phase") or "entry_gate_calibration",
        "enabled": _enabled(),
        "active": bool(st.get("active")),
        "closes": n,
        "target": target,
        "remaining": max(0, target - n),
        "completed": bool(st.get("completed")),
        "pnl_quote": round(float(st.get("pnl_quote", 0) or 0), 2),
        "wins": int(st.get("wins", 0) or 0),
        "losses": int(st.get("losses", 0) or 0),
        "hard_stop_count": int(st.get("hard_stop_count", 0) or 0),
        "exit_counts": dict(st.get("exit_counts") or {}),
        "config": snap,
        "prior_exit_tuning_archived": st.get("prior_exit_tuning_archived"),
        "trailing_mode": (
            "conditional"
            if snap.get("trailing_only_after_profit_watch_arm")
            and not snap.get("exit_tuning_trailing_disabled")
            else "experiment_off"
        ),
    }
