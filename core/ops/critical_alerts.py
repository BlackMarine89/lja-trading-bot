"""
Process-wide critical alerts for dashboard / ops (no external deps).

Producers call ``push_critical_alert``; ``main`` drains into runtime_state alerts.
"""

from __future__ import annotations

import logging
from collections import deque
from typing import Deque

log = logging.getLogger(__name__)

_MAX = 32
_queue: Deque[str] = deque(maxlen=_MAX)


def push_critical_alert(message: str) -> None:
    msg = str(message or "").strip()
    if not msg:
        return
    _queue.append(msg)
    log.warning("[CRITICAL_ALERT] %s", msg)
    try:
        from core.ops.telegram_notifier import notify_critical

        notify_critical(msg)
    except Exception:
        pass


def drain_critical_alerts() -> list[str]:
    out = list(_queue)
    _queue.clear()
    return out


def peek_critical_alerts() -> list[str]:
    return list(_queue)
