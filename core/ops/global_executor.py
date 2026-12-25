"""
Process-wide ThreadPoolExecutor — avoids per-call pool creation overhead.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Optional

import config

_EXECUTOR: Optional[ThreadPoolExecutor] = None
_EXECUTOR_LOCK = threading.Lock()
_IN_EXECUTOR = threading.local()


def _max_workers() -> int:
    """Auxiliary pool — OHLCV prewarm and other short tasks (not live screening)."""
    try:
        w = int(getattr(config, "GLOBAL_EXECUTOR_MAX_WORKERS", 6) or 6)
    except (TypeError, ValueError):
        w = 6
    try:
        prewarm = int(getattr(config, "SCREENING_PREWARM_MAX_INFLIGHT", 6) or 6)
    except (TypeError, ValueError):
        prewarm = 6
    floor = max(2, int(prewarm))
    return max(2, min(16, max(int(w), floor)))


def get_global_executor() -> ThreadPoolExecutor:
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is None:
            _EXECUTOR = ThreadPoolExecutor(
                max_workers=_max_workers(),
                thread_name_prefix="jarvis_global",
            )
        return _EXECUTOR


def shutdown_global_executor(*, wait: bool = False) -> None:
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        if _EXECUTOR is not None:
            _EXECUTOR.shutdown(wait=wait, cancel_futures=not wait)
            _EXECUTOR = None


def in_global_executor_thread() -> bool:
    return bool(getattr(_IN_EXECUTOR, "active", False))


def mark_global_executor_active(active: bool) -> None:
    _IN_EXECUTOR.active = active
