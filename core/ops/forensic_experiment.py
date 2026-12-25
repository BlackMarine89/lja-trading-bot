"""
Forensic experiment — 50-trade controlled rollout.

Experiments (run together):
  1. Block CONSENSUS_CONT + trending_volatile for the full window.
  2. A/B: first half trend-only (no consensus), second half trend+consensus.
  3. Aggressive MFE profit lock when peak >= 0.5% (via execution hooks).

State: ``data/ops/forensic_experiment.json``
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
_STATE_PATH = _REPO / "data" / "ops" / "forensic_experiment.json"
_LOG_PATH = _REPO / "data" / "ops" / "forensic_experiment.jsonl"


def _enabled() -> bool:
    return bool(getattr(config, "FORENSIC_EXPERIMENT_ENABLED", False))


def _trade_target() -> int:
    return max(10, int(getattr(config, "FORENSIC_EXPERIMENT_TRADE_TARGET", 50) or 50))


def _arm_split() -> int:
    return max(5, int(getattr(config, "FORENSIC_EXPERIMENT_ARM_SPLIT", 25) or 25))


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "active": False,
        "completed": False,
        "started_at": None,
        "completed_at": None,
        "trade_target": _trade_target(),
        "arm_split": _arm_split(),
        "total_closes": 0,
        "current_arm": "trend_only",
        "blocks": {
            "consensus_volatile": 0,
            "consensus_trend_only_arm": 0,
        },
        "mfe_aggressive_exits": 0,
        "arms": {
            "trend_only": _empty_arm_metrics(),
            "trend_plus_consensus": _empty_arm_metrics(),
        },
        "notes": "",
    }


def _empty_arm_metrics() -> dict[str, Any]:
    return {
        "n": 0,
        "wins": 0,
        "losses": 0,
        "breakeven": 0,
        "pnl_quote": 0.0,
        "strategies": {},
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
        raw.setdefault("blocks", {})
        raw.setdefault("arms", {})
        for arm in ("trend_only", "trend_plus_consensus"):
            raw["arms"].setdefault(arm, _empty_arm_metrics())
        return raw
    except Exception:
        return _default_state()


def save_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _STATE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def start_experiment(*, note: str = "") -> dict[str, Any]:
    st = _default_state()
    st["active"] = True
    st["completed"] = False
    st["started_at"] = time.time()
    st["trade_target"] = _trade_target()
    st["arm_split"] = _arm_split()
    st["notes"] = str(note or "")[:240]
    save_state(st)
    log.warning(
        "[FORENSIC_EXPERIMENT] started target=%s split=%s mfe_lock=%s",
        st["trade_target"],
        st["arm_split"],
        bool(getattr(config, "FORENSIC_MFE_AGGRESSIVE_LOCK_ENABLED", True)),
    )
    return st


def stop_experiment(*, note: str = "") -> dict[str, Any]:
    """Deactivate experiment gates — restore normal consensus routing."""
    st = load_state()
    if not bool(st.get("active")) and bool(st.get("completed")):
        return st
    st["active"] = False
    st["completed"] = True
    st["completed_at"] = time.time()
    if note:
        prev = str(st.get("notes") or "")
        st["notes"] = f"{prev} | stopped: {str(note)[:180]}".strip(" |")[:240]
    save_state(st)
    log.warning(
        "[FORENSIC_EXPERIMENT] stopped closes=%s blocks=%s",
        st.get("total_closes"),
        st.get("blocks"),
    )
    _append_event(
        {
            "event": "stop",
            "note": str(note or "")[:240],
            "total_closes": st.get("total_closes"),
            "blocks": dict(st.get("blocks") or {}),
        }
    )
    return st


def experiment_running() -> bool:
    st = load_state()
    return bool(st.get("active")) and not bool(st.get("completed"))


def _is_consensus(strategy: str) -> bool:
    s = str(strategy or "").strip().upper()
    return s in ("CONSENSUS_CONT", "CONSENSUS")


def _is_volatile_regime(regime: str) -> bool:
    r = str(regime or "").strip().upper()
    return "VOLAT" in r or "HIGH_VOL" in r


def current_arm(state: dict[str, Any] | None = None) -> str:
    st = state if state is not None else load_state()
    closes = int(st.get("total_closes") or 0)
    split = int(st.get("arm_split") or _arm_split())
    if closes < split:
        return "trend_only"
    return "trend_plus_consensus"


def check_live_entry_allowed(
    strategy: str,
    regime: str,
    *,
    path: str = "live",
) -> tuple[bool, str, str]:
    """
    Return (allowed, reject_reason, active_arm).
    When experiment inactive, always (True, '', '').
    """
    if not experiment_running():
        return True, "", ""

    st = load_state()
    arm = current_arm(st)
    strat = str(strategy or "").strip().upper()
    reg = str(regime or "")

    if _is_consensus(strat) and _is_volatile_regime(reg):
        st["blocks"]["consensus_volatile"] = int(st["blocks"].get("consensus_volatile") or 0) + 1
        save_state(st)
        _append_event(
            {
                "event": "block",
                "reason": "consensus_volatile_disabled",
                "strategy": strat,
                "regime": reg,
                "arm": arm,
                "path": path,
            }
        )
        return False, "forensic_exp:consensus_volatile_disabled", arm

    if arm == "trend_only" and _is_consensus(strat):
        st["blocks"]["consensus_trend_only_arm"] = int(
            st["blocks"].get("consensus_trend_only_arm") or 0
        ) + 1
        save_state(st)
        _append_event(
            {
                "event": "block",
                "reason": "trend_only_arm_no_consensus",
                "strategy": strat,
                "regime": reg,
                "arm": arm,
                "path": path,
            }
        )
        return False, "forensic_exp:trend_only_arm", arm

    return True, "", arm


def check_consensus_fallback_allowed(regime: str) -> tuple[bool, str]:
    ok, reason, _arm = check_live_entry_allowed("CONSENSUS_CONT", regime, path="consensus_fallback")
    return ok, reason


def record_experiment_close(trade: dict[str, Any]) -> dict[str, Any]:
    """Update experiment counters when a clean live trade closes."""
    st = load_state()
    if not bool(st.get("active")) or bool(st.get("completed")):
        return st

    if not bool(trade.get("counts_toward_strategy_learning", True)):
        oc = str(trade.get("trade_outcome_class") or "clean")
        if oc not in ("", "clean"):
            return st

    arm = str(trade.get("experiment_arm") or trade.get("_experiment_arm") or current_arm(st))
    if arm not in st["arms"]:
        arm = current_arm(st)

    metrics = st["arms"][arm]
    result = str(trade.get("result") or "").lower()
    pnl = float(trade.get("realized_pnl_quote") or trade.get("pnl_quote") or 0)
    strat = str(trade.get("strategy") or trade.get("strategy_name") or "unknown").upper()

    metrics["n"] = int(metrics.get("n") or 0) + 1
    if result == "win":
        metrics["wins"] = int(metrics.get("wins") or 0) + 1
    elif result == "loss":
        metrics["losses"] = int(metrics.get("losses") or 0) + 1
    else:
        metrics["breakeven"] = int(metrics.get("breakeven") or 0) + 1
    metrics["pnl_quote"] = round(float(metrics.get("pnl_quote") or 0) + pnl, 4)
    strategies = metrics.setdefault("strategies", {})
    if isinstance(strategies, dict):
        bucket = strategies.setdefault(strat, {"n": 0, "pnl": 0.0})
        bucket["n"] = int(bucket.get("n") or 0) + 1
        bucket["pnl"] = round(float(bucket.get("pnl") or 0) + pnl, 4)

    st["total_closes"] = int(st.get("total_closes") or 0) + 1
    st["current_arm"] = current_arm(st)

    target = int(st.get("trade_target") or _trade_target())
    if st["total_closes"] >= target:
        st["active"] = False
        st["completed"] = True
        st["completed_at"] = time.time()
        log.warning(
            "[FORENSIC_EXPERIMENT] completed closes=%s arms=%s",
            st["total_closes"],
            {k: v.get("n") for k, v in st["arms"].items()},
        )

    save_state(st)
    _append_event(
        {
            "event": "close",
            "arm": arm,
            "pair": trade.get("pair"),
            "strategy": strat,
            "regime": trade.get("regime"),
            "result": result,
            "pnl_quote": pnl,
            "total_closes": st["total_closes"],
            "completed": st["completed"],
        }
    )
    return st


def record_mfe_aggressive_exit(pair: str) -> None:
    if not experiment_running():
        return
    st = load_state()
    st["mfe_aggressive_exits"] = int(st.get("mfe_aggressive_exits") or 0) + 1
    save_state(st)
    _append_event({"event": "mfe_aggressive_exit", "pair": pair})


def mfe_aggressive_lock_params() -> tuple[bool, float, float]:
    """Global aggressive lock when forensic experiment active."""
    if not experiment_running():
        return False, 0.0, 0.0
    if not bool(getattr(config, "FORENSIC_MFE_AGGRESSIVE_LOCK_ENABLED", True)):
        return False, 0.0, 0.0
    trigger = float(getattr(config, "FORENSIC_MFE_AGGRESSIVE_LOCK_TRIGGER", 0.005) or 0.005)
    retrace = float(getattr(config, "FORENSIC_MFE_AGGRESSIVE_LOCK_RETRACE", 0.0015) or 0.0015)
    return True, trigger, retrace


def summary(state: dict[str, Any] | None = None) -> dict[str, Any]:
    st = state if state is not None else load_state()

    def _arm_view(key: str) -> dict[str, Any]:
        m = st.get("arms", {}).get(key) or {}
        n = int(m.get("n") or 0)
        w = int(m.get("wins") or 0)
        l = int(m.get("losses") or 0)
        decided = w + l
        wr = (w / decided * 100.0) if decided else 0.0
        return {
            "n": n,
            "wr": round(wr, 2),
            "pnl_quote": round(float(m.get("pnl_quote") or 0), 4),
            "wins": w,
            "losses": l,
            "breakeven": int(m.get("breakeven") or 0),
        }

    return {
        "active": bool(st.get("active")),
        "completed": bool(st.get("completed")),
        "total_closes": int(st.get("total_closes") or 0),
        "trade_target": int(st.get("trade_target") or _trade_target()),
        "current_arm": st.get("current_arm") or current_arm(st),
        "blocks": dict(st.get("blocks") or {}),
        "mfe_aggressive_exits": int(st.get("mfe_aggressive_exits") or 0),
        "trend_only": _arm_view("trend_only"),
        "trend_plus_consensus": _arm_view("trend_plus_consensus"),
    }


def _append_event(row: dict[str, Any]) -> None:
    row = dict(row)
    row["ts"] = time.time()
    try:
        _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        pass
