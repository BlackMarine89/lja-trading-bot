"""
Runtime state write bus — delegates to LiveRuntimeManager / ShadowRuntimeManager.

Legacy monolithic ``data/runtime_state.json`` is no longer written.
"""

from __future__ import annotations

import logging
from typing import Any

from core.ops.live_runtime_manager import get_live_runtime_manager
from core.ops.runtime_paths import LEGACY_RUNTIME_STATE
from core.ops.shadow_runtime_manager import get_shadow_runtime_manager

log = logging.getLogger(__name__)

LEGACY_DASHBOARD_PATH = LEGACY_RUNTIME_STATE
OWNER_DASHBOARD = "dashboard"
OWNER_LIVE_CORE = "live_core"
OWNER_SHADOW = "shadow"


class RuntimeStateBus:
    """Thin facade — one writer per runtime file via dedicated managers."""

    def write_dashboard(self, fields: dict[str, Any], *, owner: str = OWNER_DASHBOARD) -> bool:
        fields = dict(fields)
        fields["_write_owner"] = owner
        return get_live_runtime_manager().write(fields)

    def write_shadow_runtime(self, shadow_fields: dict[str, Any]) -> bool:
        return get_shadow_runtime_manager().write(dict(shadow_fields))

    def load_shadow_runtime(self) -> dict[str, Any]:
        return get_shadow_runtime_manager().load()


_BUS: RuntimeStateBus | None = None


def get_runtime_bus() -> RuntimeStateBus:
    global _BUS
    if _BUS is None:
        _BUS = RuntimeStateBus()
    return _BUS
