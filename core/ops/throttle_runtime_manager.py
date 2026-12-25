"""
Shadow throttle runtime persistence — cooldowns and exploration pacing survive restart.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config
from core.ops.paths_layout import DIR_DATA_SHADOW
from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

THROTTLE_RUNTIME_PATH = DIR_DATA_SHADOW / "throttle_runtime.json"


def _default_payload() -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": 0.0,
        "last_entry_by_pair": {},
        "last_entry_global": 0.0,
        "exploratory_open": 0,
        "exploratory_by_regime": {},
        "exploratory_by_pair": [],
        "last_exploratory_ts": {},
        "pair_regime": {},
    }


class ThrottleRuntimeManager:
    def __init__(self, path: str | None = None) -> None:
        self._path = path or str(THROTTLE_RUNTIME_PATH)

    def load(self) -> dict[str, Any]:
        data = load_json_safe(self._path, _default_payload())
        out = _default_payload()
        out.update(data)
        return out

    def capture_from_module(self) -> dict[str, Any]:
        from core.ml import shadow_throttle as sth

        return {
            "version": 1,
            "updated_at": time.time(),
            "last_entry_by_pair": dict(getattr(sth, "_LAST_ENTRY_BY_PAIR", {}) or {}),
            "last_entry_global": float(getattr(sth, "_LAST_ENTRY_GLOBAL", 0) or 0),
            "exploratory_open": int(getattr(sth, "_EXPLORATORY_OPEN", 0) or 0),
            "exploratory_by_regime": dict(getattr(sth, "_EXPLORATORY_BY_REGIME", {}) or {}),
            "exploratory_by_pair": sorted(getattr(sth, "_EXPLORATORY_BY_PAIR", set()) or []),
            "last_exploratory_ts": dict(getattr(sth, "_LAST_EXPLORATORY_TS", {}) or {}),
            "pair_regime": dict(getattr(sth, "_PAIR_REGIME", {}) or {}),
        }

    def apply_to_module(self, data: dict[str, Any]) -> None:
        from core.ml import shadow_throttle as sth

        sth._LAST_ENTRY_BY_PAIR.clear()
        sth._LAST_ENTRY_BY_PAIR.update(dict(data.get("last_entry_by_pair") or {}))
        sth._LAST_ENTRY_GLOBAL = float(data.get("last_entry_global") or 0)
        sth._EXPLORATORY_OPEN = int(data.get("exploratory_open") or 0)
        sth._EXPLORATORY_BY_REGIME.clear()
        sth._EXPLORATORY_BY_REGIME.update(dict(data.get("exploratory_by_regime") or {}))
        sth._EXPLORATORY_BY_PAIR.clear()
        sth._EXPLORATORY_BY_PAIR.update(set(data.get("exploratory_by_pair") or []))
        sth._LAST_EXPLORATORY_TS.clear()
        sth._LAST_EXPLORATORY_TS.update(dict(data.get("last_exploratory_ts") or {}))
        sth._PAIR_REGIME.clear()
        sth._PAIR_REGIME.update(dict(data.get("pair_regime") or {}))

    def persist(self, *, force: bool = False) -> bool:
        if not bool(getattr(config, "SHADOW_THROTTLE_PERSIST_ENABLED", True)):
            return False
        payload = self.capture_from_module()
        try:
            from core.ops.persistence_debounce import get_debounced_writer

            writer = get_debounced_writer("throttle_runtime")

            def _write(p: dict[str, Any]) -> bool:
                return atomic_write_json_safe(self._path, p)

            ok = writer.write_if_due(payload, _write, force=force)
        except Exception:
            ok = atomic_write_json_safe(self._path, payload)
        if ok:
            log.info(
                "[THROTTLE_PERSIST] path=%s pairs=%s expl_open=%s",
                self._path,
                len(payload.get("last_entry_by_pair") or {}),
                payload.get("exploratory_open"),
            )
        return ok

    def restore(self) -> dict[str, Any]:
        data = self.load()
        if not data.get("last_entry_by_pair") and not data.get("exploratory_by_pair"):
            log.info("[THROTTLE_RESTORE] empty_state path=%s", self._path)
            return data
        self.apply_to_module(data)
        log.info(
            "[THROTTLE_RESTORE] path=%s pairs=%s expl_open=%s age_s=%.0f",
            self._path,
            len(data.get("last_entry_by_pair") or {}),
            data.get("exploratory_open"),
            max(0.0, time.time() - float(data.get("updated_at") or 0)),
        )
        log.info(
            "[THROTTLE_RECOVERED] cooldown_entries=%s exploratory_pairs=%s",
            len(data.get("last_entry_by_pair") or {}),
            len(data.get("exploratory_by_pair") or []),
        )
        return data


_MANAGER: ThrottleRuntimeManager | None = None


def get_throttle_runtime_manager() -> ThrottleRuntimeManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = ThrottleRuntimeManager()
    return _MANAGER


def persist_throttle_runtime(*, force: bool = False) -> bool:
    return get_throttle_runtime_manager().persist(force=force)


def restore_throttle_runtime() -> dict[str, Any]:
    return get_throttle_runtime_manager().restore()
