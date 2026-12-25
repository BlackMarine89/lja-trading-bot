"""
SAFE_MODE framework — monitoring-only when infrastructure integrity fails.
"""

from __future__ import annotations

import json
import logging
import time
from enum import Enum
from pathlib import Path
from typing import Any

import config
from core.ops.paths_layout import DIR_HEALTH, repo_root

log = logging.getLogger(__name__)

SAFE_STATE_PATH = DIR_HEALTH / "safe_mode_state.json"
MANUAL_SAFE_MODE_FLAG = DIR_HEALTH / "manual_safe_mode.flag"


def manual_safe_mode_requested() -> bool:
    """Operator flag file — instant safe mode without waiting for health thresholds."""
    return MANUAL_SAFE_MODE_FLAG.is_file()


def sync_manual_safe_mode_flag(sm: SafeModeManager | None = None) -> bool:
    """Apply or release MANUAL safe mode from ``health/manual_safe_mode.flag``."""
    mgr = sm if sm is not None else get_safe_mode()
    if manual_safe_mode_requested():
        mgr.enter(SafeModeReason.MANUAL, detail="operator_flag")
        return True
    mgr.clear(SafeModeReason.MANUAL)
    return False


class SafeModeReason(str, Enum):
    RECONCILIATION_FAILURE = "reconciliation_failure"
    STALE_WEBSOCKET = "stale_websocket"
    CORRUPTED_SNAPSHOT = "corrupted_snapshot"
    EXCHANGE_DESYNC = "exchange_desync"
    FEATURE_INIT_FAILURE = "feature_init_failure"
    CYCLE_DURATION_EXCESS = "cycle_duration_excess"
    RUNTIME_INCONSISTENCY = "runtime_inconsistency"
    HEALTH_CHECK_FAILED = "health_check_failed"
    EQUITY_FLOOR = "equity_floor"
    MANUAL = "manual"


class SafeModeManager:
    def __init__(self) -> None:
        self._active = False
        self._reasons: list[str] = []
        self._since = 0.0

    @property
    def active(self) -> bool:
        return self._active

    def enter(self, reason: str | SafeModeReason, *, detail: str = "") -> None:
        r = str(reason)
        if r not in self._reasons:
            self._reasons.append(r)
        if not self._active:
            self._since = time.time()
            log.warning("[SAFE_MODE] ENTER reason=%s detail=%s", r, detail[:120])
            try:
                from core.ops.runtime_incidents import record_incident

                record_incident("safe_mode_enter", detail=detail[:200], reason=r)
            except Exception:
                pass
        self._active = True
        self._persist(detail=detail)

    def clear(self, reason: str | None = None) -> None:
        if reason:
            self._reasons = [x for x in self._reasons if x != str(reason)]
            if self._reasons:
                return
        if self._active:
            log.info("[SAFE_MODE] CLEARED")
            try:
                from core.ops.runtime_incidents import record_incident

                record_incident("safe_mode_exit", detail=reason or "all")
            except Exception:
                pass
        self._active = False
        self._reasons = []
        self._persist()

    def apply_to_engine(self, engine: Any) -> None:
        setattr(engine, "_safe_mode_active", self._active)
        setattr(engine, "_safe_mode_reasons", list(self._reasons))
        setattr(engine, "_safe_mode_trading_blocked", self._active)
        if self._active:
            setattr(engine, "_trading_enabled", False)

    def dashboard_block(self) -> dict[str, Any]:
        return {
            "safe_mode_active": self._active,
            "safe_mode_reasons": list(self._reasons),
            "safe_mode_since": self._since,
            "trading_allowed": not self._active,
        }

    def _persist(self, *, detail: str = "") -> None:
        DIR_HEALTH.mkdir(parents=True, exist_ok=True)
        try:
            with open(SAFE_STATE_PATH, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "active": self._active,
                        "reasons": self._reasons,
                        "since": self._since,
                        "detail": detail,
                        "updated_at": time.time(),
                    },
                    f,
                    indent=2,
                )
        except OSError:
            pass


_MANAGER: SafeModeManager | None = None


def get_safe_mode() -> SafeModeManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = SafeModeManager()
    return _MANAGER
