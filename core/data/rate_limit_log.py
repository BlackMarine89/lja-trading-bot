"""Rate-limited logging for repetitive API errors (429, timeouts)."""

from __future__ import annotations

import logging
import time
from typing import Optional

_log = logging.getLogger(__name__)
_last: dict[str, float] = {}
_DEFAULT_COOLDOWN = 60.0


def log_rate_limited(
    key: str,
    message: str,
    *,
    level: int = logging.WARNING,
    cooldown: Optional[float] = None,
) -> None:
    now = time.time()
    cd = float(cooldown if cooldown is not None else _DEFAULT_COOLDOWN)
    last = _last.get(key, 0.0)
    if now - last < cd:
        return
    _last[key] = now
    _log.log(level, message)
