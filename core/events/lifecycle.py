"""Event lifecycle persistence — created → observed → confirmed → executed → learned."""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from core.events.event_object import MarketEvent

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
EVENTS_DIR = _REPO / "data" / "events"
ACTIVE_PATH = EVENTS_DIR / "active.json"
EXPIRED_LOG = EVENTS_DIR / "expired.jsonl"
CONFIRMED_LOG = EVENTS_DIR / "confirmed.jsonl"
EXECUTED_LOG = EVENTS_DIR / "executed.jsonl"


def ensure_event_dirs() -> None:
    for sub in ("created", "confirmed", "executed", "expired", "cancelled", "learned"):
        (EVENTS_DIR / sub).mkdir(parents=True, exist_ok=True)
    EVENTS_DIR.mkdir(parents=True, exist_ok=True)


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, allow_nan=False)
        f.flush()
        os.replace(tmp, path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, allow_nan=False) + "\n")


def persist_active_snapshot(events: list[MarketEvent]) -> None:
    try:
        _atomic_write_json(
            ACTIVE_PATH,
            {
                "updated_at": time.time(),
                "count": len(events),
                "events": [e.to_dict() for e in events[:50]],
            },
        )
    except Exception:
        log.debug("[EVENT_LIFECYCLE] active snapshot write failed", exc_info=True)


def log_expired(event: MarketEvent) -> None:
    row = event.to_dict()
    row["lifecycle_state"] = "expired"
    row["expired_at"] = time.time()
    _append_jsonl(EXPIRED_LOG, row)


def log_confirmed(event: MarketEvent) -> None:
    row = event.to_dict()
    row["lifecycle_state"] = "confirmed"
    row["confirmed_at"] = time.time()
    _append_jsonl(CONFIRMED_LOG, row)


def log_executed(event: MarketEvent, *, pair: str = "", note: str = "") -> None:
    row = event.to_dict()
    row["lifecycle_state"] = "executed"
    row["executed_at"] = time.time()
    row["execution_note"] = note
    if pair:
        row["pair"] = pair
    _append_jsonl(EXECUTED_LOG, row)


def read_recent_expired(limit: int = 20) -> list[dict[str, Any]]:
    if not EXPIRED_LOG.is_file():
        return []
    try:
        lines = EXPIRED_LOG.read_text(encoding="utf-8").strip().split("\n")
        rows = [json.loads(l) for l in lines[-limit:] if l.strip()]
        return rows
    except Exception:
        return []
