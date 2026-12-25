"""
200-trade audit cycle state — epoch counter, audit history, restart after audit.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

_REPO = Path(__file__).resolve().parents[2]
_EPOCH_PATH = _REPO / "data" / "ops" / "trade_audit_epoch.json"

DEFAULT_AUDIT_CYCLE_SIZE = 200


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def audit_cycle_size() -> int:
    try:
        import config

        return max(
            50,
            int(getattr(config, "TRADE_AUDIT_CYCLE_SIZE", DEFAULT_AUDIT_CYCLE_SIZE) or DEFAULT_AUDIT_CYCLE_SIZE),
        )
    except Exception:
        return DEFAULT_AUDIT_CYCLE_SIZE


def _default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "epoch": 1,
        "trade_skip_count": 0,
        "started_at": time.time(),
        "last_audit_at": None,
        "audit_history": [],
    }


def load_epoch_state(path: Path | None = None) -> dict[str, Any]:
    p = path or _EPOCH_PATH
    if not p.is_file():
        return _default_state()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return _default_state()
        raw.setdefault("version", 1)
        raw.setdefault("epoch", 1)
        raw.setdefault("trade_skip_count", 0)
        raw.setdefault("audit_history", [])
        return raw
    except Exception:
        return _default_state()


def save_epoch_state(state: dict[str, Any], path: Path | None = None) -> None:
    p = path or _EPOCH_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def slice_epoch_trades(
    trades: list[dict[str, Any]],
    state: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Trades in the current audit epoch (since last restart)."""
    st = state if state is not None else load_epoch_state()
    skip = max(0, int(st.get("trade_skip_count") or 0))
    if skip <= 0:
        return list(trades)
    if skip >= len(trades):
        return []
    return trades[skip:]


def audit_cycle_progress(
    n: int,
    *,
    cycle_size: int | None = None,
) -> dict[str, Any]:
    size = int(cycle_size or audit_cycle_size())
    n = max(0, int(n))
    pct = min(100.0, (n / size) * 100.0) if size > 0 else 0.0
    remain = max(0, size - n)
    return {
        "n": n,
        "cycle_size": size,
        "pct_complete": pct,
        "remaining": remain,
        "audit_due": n >= size,
        "ready_for_audit": n >= size,
    }


def complete_audit_cycle(
    *,
    total_trades_loaded: int,
    epoch_metrics: dict[str, Any] | None = None,
    note: str = "",
    path: Path | None = None,
) -> dict[str, Any]:
    """
    Archive current epoch metrics and restart counter for the next 200-trade batch.
    """
    st = load_epoch_state(path)
    hist = list(st.get("audit_history") or [])
    snapshot = {
        "epoch": int(st.get("epoch") or 1),
        "completed_at": time.time(),
        "trade_count": int((epoch_metrics or {}).get("n") or 0),
        "metrics": dict(epoch_metrics or {}),
        "note": str(note or "")[:240],
    }
    hist.append(snapshot)
    st["audit_history"] = hist[-24:]
    st["last_audit_at"] = snapshot["completed_at"]
    st["trade_skip_count"] = max(0, int(total_trades_loaded))
    st["epoch"] = int(st.get("epoch") or 1) + 1
    st["started_at"] = time.time()
    save_epoch_state(st, path)
    return st
