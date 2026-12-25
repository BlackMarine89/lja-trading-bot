"""
api_logger.py — Three-stream production logging.

Streams:
  info.log    — normal operational messages (INFO and above)
  error.log   — every API error with full context (WARNING and above)
  trades.log  — trade events only (entry, exit, SL, TP)

Every API error log record includes:
  timestamp, endpoint, error_type, status_code, message, raw (truncated)

Usage:
    from core.logging.api_logger import get_logger, log_api_error, log_trade_event
    log = get_logger("my_module")
    log.info("Normal message")
    log_api_error(error, endpoint="https://...", context={"pair": "BTC/IDR"})
    log_trade_event("ENTRY", pair="BTC/IDR", price=1_354_000_000, qty=0.0001)
"""

import logging
import os
import json
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Any, Optional

from utils.error_types import ApiError


# ══════════════════════════════════════════════
# DIRECTORIES
# ══════════════════════════════════════════════
LOG_DIR = os.environ.get("LOG_DIR", "logs")
os.makedirs(LOG_DIR, exist_ok=True)


# ══════════════════════════════════════════════
# FORMATTERS
# ══════════════════════════════════════════════
_CONSOLE_FMT = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

_FILE_FMT = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(name)-20s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)


class _JSONFormatter(logging.Formatter):
    """
    Structured JSON formatter for error.log.
    Each line is a valid JSON object — easy to parse with log aggregators
    like Elasticsearch, Grafana Loki, or simple grep/jq.
    """
    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts":       datetime.now(timezone.utc).isoformat(),
            "level":    record.levelname,
            "logger":   record.name,
            "msg":      record.getMessage(),
        }
        # Extra fields injected via log_api_error()
        for key in ("endpoint", "error_type", "status_code", "raw", "context"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, ensure_ascii=False)


# ══════════════════════════════════════════════
# HANDLER FACTORY
# ══════════════════════════════════════════════
def _make_rotating_handler(
    filename:  str,
    formatter: logging.Formatter,
    level:     int = logging.DEBUG,
    max_bytes: int = 20 * 1024 * 1024,   # 20 MB
    backups:   int = 7,
) -> RotatingFileHandler:
    path = os.path.join(LOG_DIR, filename)
    h = RotatingFileHandler(path, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    h.setFormatter(formatter)
    h.setLevel(level)
    return h


# ══════════════════════════════════════════════
# DEDICATED LOGGERS (singletons)
# ══════════════════════════════════════════════
_error_logger: Optional[logging.Logger] = None
_trade_logger: Optional[logging.Logger] = None
_configured:   set[str]                 = set()

# ── Shared info.log handler ─────────────────────────────────────────────────
# FD-LEAK FIX: previously every unique name passed to get_logger() created its
# own RotatingFileHandler targeting logs/info.log, resulting in N permanently
# open FDs to the same file (one per caller module).  We now create the handler
# exactly once and share it across all named loggers.
_shared_info_handler: Optional[RotatingFileHandler] = None


def _get_shared_info_handler() -> RotatingFileHandler:
    """Return the single shared RotatingFileHandler for logs/info.log."""
    global _shared_info_handler
    if _shared_info_handler is None:
        _shared_info_handler = _make_rotating_handler(
            "info.log", _FILE_FMT, level=logging.DEBUG
        )
    return _shared_info_handler


def _get_error_logger() -> logging.Logger:
    global _error_logger
    if _error_logger is None:
        lg = logging.getLogger("_api_errors")
        lg.setLevel(logging.WARNING)
        lg.addHandler(_make_rotating_handler(
            "error.log", _JSONFormatter(), level=logging.WARNING
        ))
        lg.propagate = False
        _error_logger = lg
    return _error_logger


def _get_trade_logger() -> logging.Logger:
    global _trade_logger
    if _trade_logger is None:
        lg = logging.getLogger("_trades")
        lg.setLevel(logging.INFO)
        lg.addHandler(_make_rotating_handler(
            "trades.log", _FILE_FMT, level=logging.INFO
        ))
        lg.propagate = False
        _trade_logger = lg
    return _trade_logger


# ══════════════════════════════════════════════
# PUBLIC FACTORY
# ══════════════════════════════════════════════
def get_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """
    Return a named logger that writes to console + info.log.
    Errors also flow to error.log via log_api_error().
    """
    if name in _configured:
        return logging.getLogger(name)

    lg = logging.getLogger(name)
    lg.setLevel(level)

    if not lg.handlers:
        # Console
        ch = logging.StreamHandler()
        ch.setFormatter(_CONSOLE_FMT)
        ch.setLevel(logging.INFO)
        lg.addHandler(ch)

        # info.log — shared handler; one FD regardless of how many modules call
        # get_logger().  Previously each unique name opened a separate handle.
        lg.addHandler(_get_shared_info_handler())

    lg.propagate = False
    _configured.add(name)
    return lg


# ══════════════════════════════════════════════
# STRUCTURED ERROR LOGGING
# ══════════════════════════════════════════════
def log_api_error(
    error:    Exception,
    endpoint: str = "",
    context:  Optional[dict] = None,
    logger:   Optional[logging.Logger] = None,
) -> None:
    """
    Write a structured error record to error.log.

    Captures:
      - error type (class name)
      - human message
      - endpoint called
      - HTTP status code (if ApiError)
      - raw response body (first 500 chars)
      - any caller-supplied context (pair, cycle number, etc.)

    Also logs at WARNING level to the caller's own logger (console + info.log).
    """
    error_logger = _get_error_logger()

    if isinstance(error, ApiError):
        status   = error.status_code
        raw      = (error.raw or "")[:500]
        etype    = type(error).__name__
        endpoint = endpoint or error.endpoint
    else:
        status = 0
        raw    = ""
        etype  = type(error).__name__

    message = str(error)

    # Inject extra fields onto the LogRecord
    extra = {
        "endpoint":    endpoint,
        "error_type":  etype,
        "status_code": status,
        "raw":         raw,
        "context":     context or {},
    }

    error_logger.warning(message, extra=extra)

    # Also log to caller's own stream so it appears in console + info.log
    target = logger or get_logger("api_error")
    target.warning(
        f"[{etype}] {message}"
        + (f" | endpoint={endpoint}" if endpoint else "")
        + (f" | status={status}" if status else "")
        + (f" | ctx={context}" if context else "")
    )


# ══════════════════════════════════════════════
# TRADE EVENT LOGGING
# ══════════════════════════════════════════════
def log_trade_event(
    event:   str,
    pair:    str,
    **fields: Any,
) -> None:
    """
    Write a structured trade event to trades.log.

    Usage:
        log_trade_event("ENTRY",  pair="BTC/IDR", price=1_354_000, qty=0.001)
        log_trade_event("EXIT",   pair="BTC/IDR", price=1_420_000, reason="TP", pnl=66_000)
        log_trade_event("SIGNAL", pair="ETH/IDR", type="breakout", rsi=62.1)
    """
    parts = [f"[{event}]", f"pair={pair}"]
    for k, v in fields.items():
        if isinstance(v, float):
            parts.append(f"{k}={v:,.4f}" if v < 1_000 else f"{k}={v:,.0f}")
        else:
            parts.append(f"{k}={v}")
    _get_trade_logger().info("  ".join(parts))
