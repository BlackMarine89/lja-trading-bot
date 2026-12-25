"""
Dedicated thread pool for live pair screening only.

Keeps screening workers separate from OHLCV prewarm / misc tasks on the
global executor so work does not compete for the same thread slots.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import config

_SCREEN_EXECUTOR: Optional[ThreadPoolExecutor] = None
_SCREEN_LOCK = threading.Lock()
_IN_SCREEN = threading.local()


def _cpu_cores() -> int:
    try:
        return max(2, int(os.cpu_count() or 8))
    except Exception:
        return 8


def screen_pool_workers() -> int:
    """Screening pool size — defaults to (CPU cores - 2), capped by config."""
    try:
        requested = int(getattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 8) or 8)
    except (TypeError, ValueError):
        requested = 8
    try:
        cap = int(getattr(config, "PAIR_SCREEN_PARALLEL_MAX_WORKERS", requested) or requested)
    except (TypeError, ValueError):
        cap = requested
    reserve = max(1, int(getattr(config, "SCREEN_CPU_RESERVE_THREADS", 2) or 2))
    auto = max(2, _cpu_cores() - reserve)
    return max(2, min(cap, max(requested, auto)))


def get_screen_executor() -> ThreadPoolExecutor:
    global _SCREEN_EXECUTOR
    with _SCREEN_LOCK:
        if _SCREEN_EXECUTOR is None:
            n = screen_pool_workers()
            _SCREEN_EXECUTOR = ThreadPoolExecutor(
                max_workers=n,
                thread_name_prefix="jarvis_screen",
            )
        return _SCREEN_EXECUTOR


def shutdown_screen_executor(*, wait: bool = False) -> None:
    global _SCREEN_EXECUTOR
    with _SCREEN_LOCK:
        if _SCREEN_EXECUTOR is not None:
            _SCREEN_EXECUTOR.shutdown(wait=wait, cancel_futures=not wait)
            _SCREEN_EXECUTOR = None


def in_screen_executor_thread() -> bool:
    return bool(getattr(_IN_SCREEN, "active", False))


def mark_screen_executor_active(active: bool) -> None:
    _IN_SCREEN.active = active
