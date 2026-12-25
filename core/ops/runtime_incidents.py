"""
Operational incident journal — restarts, safe mode, WS storms, runtime collisions.

Monitoring / ops only; does not affect trading decisions.
"""

from __future__ import annotations

import json
import logging
import tempfile
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
INCIDENTS_PATH = _REPO / "data" / "runtime" / "runtime_incidents.json"
MAX_INCIDENTS = 200
DASHBOARD_INCIDENT_LIMIT = 20


def _ensure_dir() -> None:
    INCIDENTS_PATH.parent.mkdir(parents=True, exist_ok=True)


def load_incidents() -> list[dict[str, Any]]:
    _ensure_dir()
    if not INCIDENTS_PATH.is_file():
        return []
    try:
        raw = json.loads(INCIDENTS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [x for x in raw if isinstance(x, dict)]
        if isinstance(raw, dict):
            rows = raw.get("incidents")
            if isinstance(rows, list):
                return [x for x in rows if isinstance(x, dict)]
    except (OSError, json.JSONDecodeError):
        pass
    return []


def record_incident(
    kind: str,
    *,
    detail: str = "",
    **fields: Any,
) -> dict[str, Any]:
    """Append one incident row (newest first in file)."""
    _ensure_dir()
    row: dict[str, Any] = {
        "ts": time.time(),
        "kind": str(kind),
        "detail": str(detail)[:500],
    }
    for k, v in fields.items():
        if v is not None:
            row[str(k)] = v
    rows = load_incidents()
    rows.insert(0, row)
    rows = rows[:MAX_INCIDENTS]
    payload = {"updated_at": time.time(), "incidents": rows}
    fd, tmp = tempfile.mkstemp(dir=str(INCIDENTS_PATH.parent), suffix=".inc.tmp")
    try:
        with open(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, allow_nan=False)
            f.flush()
        import os

        os.replace(tmp, INCIDENTS_PATH)
    except OSError:
        log.debug("[INCIDENT] persist failed", exc_info=True)
    log.info("[INCIDENT] kind=%s detail=%s", kind, detail[:120])
    return row


def recent_for_dashboard(limit: int = DASHBOARD_INCIDENT_LIMIT) -> list[dict[str, Any]]:
    return load_incidents()[: max(1, int(limit))]
