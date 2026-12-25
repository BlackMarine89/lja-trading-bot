"""Event-pattern memory stub — learns from expired/executed event outcomes."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "events" / "pattern_memory.json"


def _read() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return {"version": 1, "patterns": {}, "updated_at": 0}
    try:
        with open(_STATE_PATH, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {"version": 1, "patterns": {}}
    except Exception:
        return {"version": 1, "patterns": {}, "updated_at": 0}


def _write(data: dict[str, Any]) -> None:
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STATE_PATH.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, allow_nan=False)
            f.flush()
            os.replace(tmp, _STATE_PATH)
    except Exception:
        log.debug("[EVENT_PATTERN_MEMORY] write skipped", exc_info=True)


def pattern_key(event_type: str, *, session: str = "", regime: str = "") -> str:
    return f"{event_type}|{session or 'ANY'}|{regime or 'ANY'}"


def record_outcome(
    event_type: str,
    *,
    session: str = "",
    regime: str = "",
    won: bool,
    capture_pct: float = 0.0,
) -> None:
    """Append outcome to pattern bucket (bounded)."""
    st = _read()
    patterns = st.setdefault("patterns", {})
    key = pattern_key(event_type, session=session, regime=regime)
    row = patterns.setdefault(
        key,
        {"wins": 0, "losses": 0, "capture_sum": 0.0, "n": 0},
    )
    if won:
        row["wins"] = int(row.get("wins", 0)) + 1
    else:
        row["losses"] = int(row.get("losses", 0)) + 1
    row["n"] = int(row.get("n", 0)) + 1
    row["capture_sum"] = float(row.get("capture_sum", 0)) + float(capture_pct)
    st["updated_at"] = time.time()
    _write(st)


def pattern_boost(event_type: str, *, session: str = "", regime: str = "") -> float:
    """Small priority boost from historical pattern WR."""
    st = _read()
    row = (st.get("patterns") or {}).get(pattern_key(event_type, session=session, regime=regime))
    if not row or int(row.get("n", 0)) < 8:
        return 0.0
    n = int(row["n"])
    wr = int(row.get("wins", 0)) / max(1, n)
    return round((wr - 0.5) * 0.08, 4)


def dashboard_snapshot() -> dict[str, Any]:
    st = _read()
    patterns = st.get("patterns") or {}
    top = sorted(
        patterns.items(),
        key=lambda kv: int((kv[1] or {}).get("n", 0)),
        reverse=True,
    )[:8]
    return {
        "pattern_count": len(patterns),
        "updated_at": st.get("updated_at", 0),
        "top_patterns": [
            {"key": k, **v, "wr": round(int(v.get("wins", 0)) / max(1, int(v.get("n", 1))), 3)}
            for k, v in top
        ],
    }
