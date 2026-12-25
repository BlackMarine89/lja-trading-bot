"""
LiveRuntimeManager — sole writer for ``data/live/runtime_state.json``.

Live operational dashboard fields only; shadow/ML experimentation is rejected.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from core.ops.runtime_atomic import atomic_write_json, load_json_dict, stamp_runtime_envelope
from core.ops.runtime_isolation import (
    detect_live_contamination,
    log_isolation,
    log_runtime_write,
    strip_shadow_keys,
    validate_runtime_payload,
)
from core.ops.runtime_paths import LIVE_RUNTIME_STATE, ensure_runtime_dirs

log = logging.getLogger(__name__)

OWNER = "LiveRuntimeManager"


class LiveRuntimeManager:
    """Single owner for live dashboard runtime JSON."""

    def __init__(self, path: str | None = None) -> None:
        ensure_runtime_dirs()
        self._path = path or str(LIVE_RUNTIME_STATE)

    @property
    def path(self) -> str:
        return self._path

    def load(self) -> dict[str, Any]:
        return load_json_dict(self._path, {})

    def write(self, fields: dict[str, Any]) -> bool:
        """
        Merge fields into previous live runtime and atomically persist.
        Shadow keys are stripped and logged; never written to live file.
        """
        live_fields, shadow_redirect = strip_shadow_keys(dict(fields))
        if shadow_redirect:
            log_isolation(
                "LIVE_WRITE_SHADOW_KEYS_REJECTED",
                level=logging.WARNING,
                keys=",".join(sorted(shadow_redirect)),
                path=self._path,
            )

        previous = self.load()
        payload = dict(previous)
        payload.update(live_fields)
        payload["updated_at"] = time.time()
        payload = stamp_runtime_envelope(
            payload, owner=OWNER, runtime_type="live"
        )

        contaminated = detect_live_contamination(payload)
        if contaminated:
            for k in contaminated:
                payload.pop(k, None)
            log_isolation(
                "LIVE_CONTAMINATION_STRIPPED",
                level=logging.CRITICAL,
                keys=",".join(contaminated),
                path=self._path,
            )
            try:
                from core.ops.critical_alerts import push_critical_alert

                push_critical_alert(
                    "LIVE_RUNTIME shadow keys stripped: "
                    + ",".join(contaminated)
                )
            except Exception:
                pass

        if not validate_runtime_payload(
            payload, runtime_type="live", writer=OWNER, path=self._path
        ):
            log.warning(
                "[LIVE_RUNTIME] contamination blocked write path=%s", self._path
            )
            try:
                from core.ops.critical_alerts import push_critical_alert

                push_critical_alert(
                    "LIVE_RUNTIME write blocked: live/shadow payload contamination"
                )
            except Exception:
                pass
            return False

        try:
            from core.ops.runtime_authority import validate_runtime_write

            if not validate_runtime_write(
                runtime_type="live", path=self._path, writer=OWNER
            ):
                return False
        except Exception:
            log.debug("[LIVE_RUNTIME] authority check skipped", exc_info=True)

        ok = atomic_write_json(self._path, payload)
        log_runtime_write(
            runtime_type="live",
            owner=OWNER,
            path=self._path,
            ok=ok,
            cycle=int(payload.get("cycle") or 0),
        )
        if ok:
            log.info(
                "[LIVE_RUNTIME] updated path=%s cycle=%s",
                self._path,
                payload.get("cycle"),
            )
        return ok


_MANAGER: LiveRuntimeManager | None = None


def get_live_runtime_manager() -> LiveRuntimeManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = LiveRuntimeManager()
    return _MANAGER
