"""
Synthetic diagnostic runtime — isolated from shadow_portfolios and runtime_state.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.ops.paths_layout import DIR_DATA_SHADOW
from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

SYNTHETIC_RUNTIME_PATH = DIR_DATA_SHADOW / "synthetic_runtime.json"


def _default_payload() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0.0,
        "diagnostics": [],
        "last_cycle": 0,
        "last_ok": False,
    }


class SyntheticRuntimeManager:
    """Persist synthetic enqueue diagnostics only — never mixed with live shadow book."""

    def __init__(self, path: str | None = None) -> None:
        self._path = path or str(SYNTHETIC_RUNTIME_PATH)

    def load(self) -> dict[str, Any]:
        data = load_json_safe(self._path, _default_payload())
        out = _default_payload()
        out.update(data)
        return out

    def record_diagnostic(
        self,
        *,
        pair: str,
        stage: str,
        price: float,
        cycle: int = 0,
        ok: bool = True,
        detail: dict[str, Any] | None = None,
    ) -> bool:
        data = self.load()
        entry = {
            "ts": time.time(),
            "cycle": int(cycle),
            "pair": pair,
            "stage": stage,
            "price": price,
            "ok": ok,
            "synthetic": True,
            "execution_disabled": True,
            "detail": dict(detail or {}),
        }
        diags = list(data.get("diagnostics") or [])
        diags.append(entry)
        cap = int(getattr(config, "SYNTHETIC_RUNTIME_MAX_ENTRIES", 64) or 64)
        data["diagnostics"] = diags[-cap:]
        data["last_cycle"] = int(cycle)
        data["last_ok"] = ok
        data["updated_at"] = time.time()
        ok_w = atomic_write_json_safe(self._path, data)
        if ok_w:
            log.info(
                "[SYNTHETIC_RUNTIME] recorded pair=%s stage=%s price=%s path=%s "
                "(NOT queued for execution)",
                pair,
                stage,
                price,
                self._path,
            )
        return ok_w


_MANAGER: SyntheticRuntimeManager | None = None


def get_synthetic_runtime_manager() -> SyntheticRuntimeManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = SyntheticRuntimeManager()
    return _MANAGER
