"""
Debounced JSON persistence — reduce write storms on hot paths.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)


def _payload_hash(data: dict[str, Any]) -> str:
    try:
        blob = json.dumps(data, sort_keys=True, default=str, separators=(",", ":"))
    except (TypeError, ValueError):
        blob = str(data)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class DebouncedWriter:
    """
    Persist only when payload changed or min_interval elapsed.
    """

    def __init__(
        self,
        name: str,
        *,
        min_interval_s: float = 5.0,
        force_every_s: float = 120.0,
    ) -> None:
        self.name = name
        self.min_interval_s = min_interval_s
        self.force_every_s = force_every_s
        self._last_hash = ""
        self._last_write = 0.0
        self._last_force = 0.0

    def should_write(self, data: dict[str, Any], *, force: bool = False) -> bool:
        if force:
            return True
        now = time.time()
        h = _payload_hash(data)
        if h != self._last_hash:
            return True
        if (now - self._last_write) >= self.force_every_s:
            return True
        if (now - self._last_write) >= self.min_interval_s and h != self._last_hash:
            return True
        log.debug(
            "[PERSISTENCE_DEBOUNCE_SKIP] writer=%s age=%.1fs same_hash=%s",
            self.name,
            now - self._last_write,
            h == self._last_hash,
        )
        return False

    def write_if_due(
        self,
        data: dict[str, Any],
        write_fn: Callable[[dict[str, Any]], bool],
        *,
        force: bool = False,
    ) -> bool:
        if not self.should_write(data, force=force):
            log.info(
                "[PERSISTENCE_DEBOUNCE_SKIP] target=%s unchanged interval=%.0fs",
                self.name,
                self.min_interval_s,
            )
            return False
        ok = bool(write_fn(data))
        if ok:
            self._last_hash = _payload_hash(data)
            self._last_write = time.time()
            if force:
                self._last_force = self._last_write
        return ok


_WRITERS: dict[str, DebouncedWriter] = {}


def get_debounced_writer(
    target: str,
    *,
    min_interval_s: float | None = None,
) -> DebouncedWriter:
    if target not in _WRITERS:
        import config

        default_iv = float(getattr(config, "RUNTIME_PERSIST_DEBOUNCE_S", 8.0) or 8.0)
        _WRITERS[target] = DebouncedWriter(
            target,
            min_interval_s=min_interval_s if min_interval_s is not None else default_iv,
            force_every_s=float(getattr(config, "RUNTIME_PERSIST_FORCE_EVERY_S", 90.0) or 90.0),
        )
    return _WRITERS[target]
