"""
Phase 1B — Exit Hierarchy Validation.

Single-variable test: TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM=1
Tracks metrics vs pre-1B baseline for 50+ closed live trades.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_STATE_PATH = os.path.join(_REPO, "data", "phase1b_validation_state.json")
_EXIT_ANALYTICS_PATH = os.path.join(_REPO, "data", "exit_analytics.json")

PHASE_1B_NAME = "PHASE_1B_EXIT_HIERARCHY_VALIDATION"

_EXIT_BUCKETS = (
    "HARD_STOP_LOSS",
    "PROFIT_WATCH",
    "TRAILING_STOP",
    "PROFIT_FLOOR_STOP",
    "SPIKE_GIVEBACK",
    "PROFIT_LOCK",
    "TAKE_PROFIT",
    "OTHER",
)


def _read_json(path: str) -> dict[str, Any]:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_json(path: str, data: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def is_phase1b_active() -> bool:
    from core.ops.phase1_validation import is_phase1_active

    if not is_phase1_active():
        return False
    return bool(getattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", False))


def phase1b_target_closed_trades() -> int:
    try:
        return max(1, int(getattr(config, "PHASE_1B_TARGET_CLOSED_TRADES", 50) or 50))
    except (TypeError, ValueError):
        return 50


def _normalize_exit_bucket(raw: str) -> str:
    from core.execution.exit_layers import normalize_exit_reason

    code = normalize_exit_reason(raw or "")
    if code in _EXIT_BUCKETS:
        return code
    if code in ("CONSENSUS_EXIT", "TIME_EXIT", "BOT_EXIT", "MANUAL_EXIT"):
        return "OTHER"
    return "OTHER"


def _snapshot_exit_analytics() -> dict[str, Any]:
    raw = _read_json(_EXIT_ANALYTICS_PATH)
    summ = raw.get("summary") if isinstance(raw.get("summary"), dict) else {}
    ranking = raw.get("exit_reason_ranking") if isinstance(raw.get("exit_reason_ranking"), list) else []
    counts: dict[str, int] = {}
    for row in ranking:
        if not isinstance(row, dict):
            continue
        reason = str(row.get("exit_reason") or "OTHER")
        counts[reason] = int(row.get("n", 0) or 0)
    return {
        "captured_at": time.time(),
        "trade_count": int(summ.get("n", summ.get("trade_count", 0)) or 0),
        "win_rate": summ.get("win_rate"),
        "profit_factor": summ.get("profit_factor"),
        "expectancy_pct": summ.get("expectancy_pct"),
        "capture_ratio_pct": round(float(summ.get("avg_capture_ratio", 0) or 0) * 100.0, 1),
        "leakage_ratio_pct": summ.get("profit_leakage_pct"),
        "exit_counts": counts,
    }


def load_state() -> dict[str, Any]:
    return _read_json(_STATE_PATH)


def save_state(st: dict[str, Any]) -> None:
    _write_json(_STATE_PATH, st)


def ensure_phase1b_started() -> dict[str, Any]:
    """Initialize Phase 1B state on first run with gate enabled."""
    st = load_state()
    if st.get("phase") == PHASE_1B_NAME and st.get("started_at"):
        return st
    baseline = _snapshot_exit_analytics()
    st = {
        "phase": PHASE_1B_NAME,
        "started_at": time.time(),
        "baseline": baseline,
        "closed_live_trades": 0,
        "complete": False,
        "exit_counts": {k: 0 for k in _EXIT_BUCKETS},
        "metrics": {
            "wins": 0,
            "losses": 0,
            "sum_pnl_pct": 0.0,
            "sum_pnl_quote": 0.0,
        },
        "config": {
            "trailing_only_after_profit_watch_arm": True,
            "profit_watch_trigger_pct": float(
                getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.01) or 0.01
            ),
            "profit_watch_retrace_pct": float(
                getattr(config, "PROFIT_WATCH_RETRACE_PCT", 0.006) or 0.006
            ),
        },
    }
    save_state(st)
    log.warning(
        "[PHASE1B] started baseline_n=%s capture=%s%% leakage=%s%% — target %s trades",
        baseline.get("trade_count"),
        baseline.get("capture_ratio_pct"),
        baseline.get("leakage_ratio_pct"),
        phase1b_target_closed_trades(),
    )
    return st


def _agg_metrics(st: dict[str, Any]) -> dict[str, Any]:
    m = st.get("metrics") if isinstance(st.get("metrics"), dict) else {}
    n = int(st.get("closed_live_trades", 0) or 0)
    wins = int(m.get("wins", 0) or 0)
    losses = int(m.get("losses", 0) or 0)
    sum_pct = float(m.get("sum_pnl_pct", 0) or 0)
    gw = float(m.get("gross_win_pct", 0) or 0)
    gl = abs(float(m.get("gross_loss_pct", 0) or 0)) or 1e-9
    return {
        "trade_count": n,
        "win_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "profit_factor": round(gw / gl, 2) if gl else None,
        "expectancy_pct": round(sum_pct / n, 4) if n else 0.0,
        "sum_pnl_pct": round(sum_pct, 4),
        "sum_pnl_quote": round(float(m.get("sum_pnl_quote", 0) or 0), 4),
        "exit_counts": dict(st.get("exit_counts") or {}),
    }


def record_phase1b_closed_trade(
    *,
    pair: str = "",
    pnl_quote: float = 0.0,
    pnl_pct: float = 0.0,
    won: bool = False,
    exit_reason: str = "",
) -> dict[str, Any]:
    if not is_phase1b_active():
        return {}
    st = ensure_phase1b_started()
    n = int(st.get("closed_live_trades", 0) or 0) + 1
    st["closed_live_trades"] = n
    st["last_closed_at"] = time.time()
    st["last_closed_pair"] = pair

    m = st.setdefault("metrics", {})
    if won:
        m["wins"] = int(m.get("wins", 0) or 0) + 1
        m["gross_win_pct"] = float(m.get("gross_win_pct", 0) or 0) + float(pnl_pct)
    else:
        m["losses"] = int(m.get("losses", 0) or 0) + 1
        m["gross_loss_pct"] = float(m.get("gross_loss_pct", 0) or 0) + float(pnl_pct)
    m["sum_pnl_pct"] = float(m.get("sum_pnl_pct", 0) or 0) + float(pnl_pct)
    m["sum_pnl_quote"] = float(m.get("sum_pnl_quote", 0) or 0) + float(pnl_quote)

    bucket = _normalize_exit_bucket(exit_reason)
    counts = st.setdefault("exit_counts", {k: 0 for k in _EXIT_BUCKETS})
    counts[bucket] = int(counts.get(bucket, 0) or 0) + 1

    target = phase1b_target_closed_trades()
    if n >= target and not st.get("complete"):
        st["complete"] = True
        st["completed_at"] = time.time()
        log.warning(
            "[PHASE1B] target reached — %s closed trades. Run mfe_mae_audit.py and compare vs baseline.",
            n,
        )
    save_state(st)
    return st


def build_dashboard_payload() -> dict[str, Any]:
    if not is_phase1b_active():
        return {"active": False}
    st = ensure_phase1b_started()
    baseline = st.get("baseline") if isinstance(st.get("baseline"), dict) else {}
    current = _agg_metrics(st)
    target = phase1b_target_closed_trades()
    closed = int(st.get("closed_live_trades", 0) or 0)

    exit_health: dict[str, Any] = {"ready": False}
    try:
        from core.ops.phase1_validation import _exit_health_metrics

        exit_health = _exit_health_metrics()
    except Exception:
        pass

    return {
        "active": True,
        "phase": PHASE_1B_NAME,
        "hypothesis": (
            "TRAILING/FLOOR premature exits drop; capture rises; leakage falls; net PnL improves"
        ),
        "directives": {
            "trailing_only_after_profit_watch_arm": True,
            "hard_stop_always_on": True,
            "profit_watch_trigger_pct": float(
                getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.01) or 0.01
            ),
            "no_entry_changes": True,
            "no_ml_changes": True,
        },
        "progress": {
            "closed_live_trades": closed,
            "target": target,
            "pct": round(min(100.0, closed / target * 100.0), 1) if target else 0,
            "complete": bool(st.get("complete")),
            "started_at": st.get("started_at"),
        },
        "baseline_pre_1b": baseline,
        "since_1b": current,
        "exit_health_all_trades": exit_health,
        "comparison_keys": [
            "win_rate",
            "profit_factor",
            "expectancy_pct",
            "capture_ratio_pct",
            "leakage_ratio_pct",
            "HARD_STOP_LOSS",
            "TRAILING_STOP",
            "PROFIT_FLOOR_STOP",
            "PROFIT_WATCH",
        ],
    }
