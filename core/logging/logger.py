"""
logger.py
─────────
Centralised logging configuration.
Every module calls:  log = get_logger(__name__)

File: LOG_FILE_LEVEL / LOG_LEVEL (default INFO) — full forensic detail on disk.
Console/stdout: LOG_CONSOLE_LEVEL (default WARNING) — reduces Terminal scrollback pressure.
"""

from __future__ import annotations

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

import config

_configured = False
_profile_emitted = False


def _resolve_level(name: str, default: int) -> int:
    return getattr(logging, str(name or "").strip().upper(), default)


def emit_log_profile() -> None:
    """Startup profile — WARNING so it appears on console and in file."""
    global _profile_emitted
    if _profile_emitted:
        return
    _profile_emitted = True
    file_lvl = str(getattr(config, "LOG_FILE_LEVEL", getattr(config, "LOG_LEVEL", "INFO")) or "INFO")
    console_lvl = str(getattr(config, "LOG_CONSOLE_LEVEL", "WARNING") or "WARNING")
    lg = logging.getLogger("core.logging.logger")
    lg.warning(
        "[LOG_PROFILE] console_level=%s file_level=%s",
        console_lvl.upper(),
        file_lvl.upper(),
    )
    if _resolve_level(console_lvl, logging.WARNING) <= logging.INFO:
        lg.warning("[LOG_WARNING] high_console_volume_expected=true")
    else:
        lg.warning("[LOG_WARNING] terminal_memory_protected=true")


def _configure() -> None:
    global _configured
    if _configured:
        return

    file_level = _resolve_level(
        getattr(config, "LOG_FILE_LEVEL", getattr(config, "LOG_LEVEL", "INFO")),
        logging.INFO,
    )
    console_level = _resolve_level(
        getattr(config, "LOG_CONSOLE_LEVEL", "WARNING"),
        logging.WARNING,
    )

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)-18s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(min(file_level, console_level))

    ch = logging.StreamHandler(sys.stdout)
    ch.setLevel(console_level)
    ch.setFormatter(formatter)
    root.addHandler(ch)

    log_dir = os.path.dirname(config.LOG_FILE)
    if log_dir:
        os.makedirs(log_dir, exist_ok=True)
    fh = RotatingFileHandler(
        config.LOG_FILE,
        maxBytes=10 * 1024 * 1024,
        backupCount=int(os.environ.get("LOG_BACKUP_COUNT", "60") or 60),   # 10 Okt 2026: 5 berkas hanya ~2 jam saat log 46 baris/dtk; 60 = ~600 MB
        encoding="utf-8",
    )
    fh.setLevel(file_level)
    fh.setFormatter(formatter)
    root.addHandler(fh)

    _configured = True
    emit_log_profile()


def get_logger(name: str) -> logging.Logger:
    _configure()
    return logging.getLogger(name)
