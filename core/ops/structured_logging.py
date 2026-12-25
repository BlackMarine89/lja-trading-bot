"""
Structured component logs — mandatory fields, rotation, optional JSON lines.
"""

from __future__ import annotations

import json
import logging
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from core.ops.engine_metadata import load_metadata
from core.ops.paths_layout import STRUCTURED_LOG_DIR, ensure_directories

_CONFIGURED = False
_CYCLE_CTX: int = 0
_PAIR_CTX: str = ""

# ── Metadata TTL cache ───────────────────────────────────────────────────────
# FD-LEAK FIX: StructuredLogFormatter.format() previously called load_metadata()
# on every single log record, opening engine_metadata.json ~140 times per cycle
# (~200 000 opens over a 2 550-cycle run).  We cache the result for 60 seconds.
# Metadata only changes on dev_reset, so 60 s is more than adequate.
_META_CACHE: dict[str, Any] = {}
_META_CACHE_TS: float = 0.0
_META_CACHE_TTL: float = 60.0   # seconds


def _get_cached_metadata() -> dict[str, Any]:
    """Return engine metadata; re-reads from disk at most once per TTL window."""
    global _META_CACHE, _META_CACHE_TS
    now = time.time()
    if not _META_CACHE or (now - _META_CACHE_TS) >= _META_CACHE_TTL:
        try:
            _META_CACHE = load_metadata()
        except Exception:
            pass  # keep stale cache on transient read failure
        _META_CACHE_TS = now
    return _META_CACHE

LOG_FILES = {
    "system": "system.log",
    "health": "health.log",
    "trade": "trade.log",
    "shadow": "shadow.log",
    "reconciliation": "reconciliation.log",
    "startup": "startup.log",
    "execution": "execution.log",
}


def set_log_context(*, cycle: int | None = None, pair: str | None = None) -> None:
    global _CYCLE_CTX, _PAIR_CTX
    if cycle is not None:
        _CYCLE_CTX = int(cycle)
    if pair is not None:
        _PAIR_CTX = str(pair)


class StructuredLogFormatter(logging.Formatter):
    def __init__(self, component: str, *, as_json: bool = False) -> None:
        super().__init__()
        self.component = component
        self.as_json = as_json

    def format(self, record: logging.LogRecord) -> str:
        meta = _get_cached_metadata()  # cached; file opened at most once per 60 s
        base = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "engine_version": str(meta.get("ENGINE_VERSION", "?")),
            "dataset_epoch": int(meta.get("DATASET_EPOCH", 0) or 0),
            "component": self.component,
            "severity": record.levelname,
            "cycle": int(getattr(record, "cycle", _CYCLE_CTX) or 0),
            "pair": str(getattr(record, "pair", _PAIR_CTX) or ""),
            "event_type": str(getattr(record, "event_type", "log")),
            "message": record.getMessage(),
        }
        if self.as_json:
            return json.dumps(base, default=str)
        return (
            f"{base['timestamp']} | v={base['engine_version']} | epoch={base['dataset_epoch']} | "
            f"component={base['component']} | severity={base['severity']} | "
            f"cycle={base['cycle']} | pair={base['pair']} | event={base['event_type']} | "
            f"{base['message']}"
        )


def _component_logger(name: str, filename: str) -> logging.Logger:
    ensure_directories([STRUCTURED_LOG_DIR])
    lg = logging.getLogger(f"structured.{name}")
    if lg.handlers:
        return lg
    lg.setLevel(logging.DEBUG)
    lg.propagate = False
    as_json = bool(getattr(__import__("config"), "STRUCTURED_LOG_JSON", False))
    path = STRUCTURED_LOG_DIR / filename
    handler = RotatingFileHandler(
        path,
        maxBytes=int(getattr(__import__("config"), "STRUCTURED_LOG_MAX_BYTES", 5_000_000) or 5_000_000),
        backupCount=int(getattr(__import__("config"), "STRUCTURED_LOG_BACKUP_COUNT", 5) or 5),
        encoding="utf-8",
    )
    handler.setFormatter(StructuredLogFormatter(name, as_json=as_json))
    lg.addHandler(handler)
    return lg


def setup_structured_logging() -> dict[str, logging.Logger]:
    global _CONFIGURED
    loggers = {k: _component_logger(k, v) for k, v in LOG_FILES.items()}
    if not _CONFIGURED:
        _CONFIGURED = True
        loggers["startup"].info(
            "structured logging initialized",
            extra={"event_type": "logging_init"},
        )
    return loggers


def slog(
    component: str,
    level: int,
    message: str,
    *,
    event_type: str = "log",
    cycle: int | None = None,
    pair: str | None = None,
) -> None:
    loggers = setup_structured_logging()
    lg = loggers.get(component) or loggers["system"]
    extra = {"event_type": event_type}
    if cycle is not None:
        extra["cycle"] = cycle
    if pair is not None:
        extra["pair"] = pair
    lg.log(level, message, extra=extra)


def log_event(
    component: str,
    event_type: str,
    message: str,
    *,
    cycle: int | None = None,
    pair: str | None = None,
    **fields: Any,
) -> None:
    extra = " ".join(f"{k}={v}" for k, v in fields.items()) if fields else ""
    text = f"{message} {extra}".strip()
    slog(component, logging.INFO, text, event_type=event_type, cycle=cycle, pair=pair)
