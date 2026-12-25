"""
HealthMonitor — continuous infrastructure checks (websocket, candles, cycles, snapshots).
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config
from core.ops.health_foundation import HealthReport, run_startup_validation
from core.ops.paths_layout import DIR_HEALTH
from core.ops.safe_mode import SafeModeReason, get_safe_mode, sync_manual_safe_mode_flag
from core.ops.snapshot_manager import SnapshotManager
from core.ops.structured_logging import log_event

log = logging.getLogger(__name__)

HEALTH_STATE_PATH = DIR_HEALTH / "health_state.json"

# ── FD monitoring cadence ────────────────────────────────────────────────────
# Collect FD count every _FD_SAMPLE_EVERY_N cycles (lightweight: /proc or lsof).
# Collect full breakdown every _FD_BREAKDOWN_EVERY_N cycles (slower: lsof -F t).
_FD_SAMPLE_EVERY_N:    int = 100
_FD_BREAKDOWN_EVERY_N: int = 500


@dataclass
class HealthMonitorState:
    websocket_stale_count: int = 0
    last_cycle_duration_s: float = 0.0
    last_shadow_heartbeat: float = 0.0
    last_snapshot_at: float = 0.0
    checks: list[dict[str, Any]] = field(default_factory=list)


class HealthMonitor:
    def __init__(self) -> None:
        self.state = HealthMonitorState()
        self._snap = SnapshotManager()

    def tick(
        self,
        engine: Any,
        *,
        cycle: int = 0,
        cycle_duration_s: float = 0.0,
        risk: Any | None = None,
    ) -> dict[str, Any]:
        self.state.last_cycle_duration_s = float(cycle_duration_s or 0)
        checks: list[dict[str, Any]] = []

        sync_manual_safe_mode_flag()

        # Websocket / market tick staleness
        last_tick = float(getattr(engine, "_last_market_tick_ts", 0) or 0)
        max_ws = float(getattr(config, "HEALTH_WS_MAX_AGE_S", 120) or 120)
        ws_age = time.time() - last_tick if last_tick > 0 else 0
        ws_ok = last_tick <= 0 or ws_age <= max_ws
        checks.append({"name": "websocket", "ok": ws_ok, "age_s": round(ws_age, 1)})
        if not ws_ok:
            self.state.websocket_stale_count += 1
            if self.state.websocket_stale_count >= int(
                getattr(config, "HEALTH_WS_STALE_SAFE_THRESHOLD", 5) or 5
            ):
                get_safe_mode().enter(SafeModeReason.STALE_WEBSOCKET, detail=f"age={ws_age:.0f}s")
        else:
            self.state.websocket_stale_count = 0
            if get_safe_mode().active:
                get_safe_mode().clear(SafeModeReason.STALE_WEBSOCKET)

        # Cycle duration
        max_cycle = float(getattr(config, "HEALTH_MAX_CYCLE_DURATION_S", 45) or 45)
        cycle_ok = cycle_duration_s <= max_cycle or cycle_duration_s <= 0
        checks.append({"name": "cycle_duration", "ok": cycle_ok, "duration_s": cycle_duration_s})
        if not cycle_ok:
            get_safe_mode().enter(
                SafeModeReason.CYCLE_DURATION_EXCESS,
                detail=f"cycle={cycle_duration_s:.1f}s",
            )
        elif get_safe_mode().active:
            get_safe_mode().clear(SafeModeReason.CYCLE_DURATION_EXCESS)

        # Snapshot freshness
        snap_stale = self._snap.is_stale()
        checks.append({"name": "snapshot_fresh", "ok": not snap_stale})
        if snap_stale and int(cycle) % int(getattr(config, "SNAPSHOT_EVERY_N_CYCLES", 5) or 5) == 0:
            self._snap.save(engine, risk=risk, cycle=cycle)

        meta = self._snap.metadata()
        self.state.last_snapshot_at = float(meta.get("last_snapshot_at") or 0)

        # Shadow heartbeat
        shadow_ts = float(getattr(engine, "_shadow_lab_last_ts", 0) or 0)
        if shadow_ts > 0:
            self.state.last_shadow_heartbeat = shadow_ts
        shadow_age = time.time() - shadow_ts if shadow_ts > 0 else 0
        shadow_ok = shadow_ts <= 0 or shadow_age < float(
            getattr(config, "HEALTH_SHADOW_MAX_AGE_S", 300) or 300
        )
        checks.append({"name": "shadow_heartbeat", "ok": shadow_ok, "age_s": round(shadow_age, 1)})

        # Untracked wallet exposure (Jun 2026 desync lesson)
        if str(getattr(engine, "mode", "") or "").lower() == "live":
            try:
                from core.execution.wallet_entry_guard import summarize_untracked_wallet_exposure

                snap = summarize_untracked_wallet_exposure(engine)
                unt = float(snap.get("untracked_notional_quote") or 0)
                equity = float(getattr(engine, "_dashboard_equity", 0) or 0)
                ratio = (unt / equity) if equity > 0 else 0.0
                limit = float(
                    getattr(config, "UNTRACKED_EXPOSURE_ENTRY_BLOCK_PCT", 0.30) or 0.30
                )
                unt_ok = unt <= 0 or ratio < limit * 0.5
                checks.append(
                    {
                        "name": "wallet_untracked",
                        "ok": unt_ok,
                        "untracked_quote": round(unt, 2),
                        "ratio_pct": round(ratio * 100.0, 2),
                    }
                )
            except Exception:
                pass

        # Live ops heartbeat file (Phase 5)
        if str(getattr(engine, "mode", "") or "").lower() == "live":
            try:
                from core.ops.live_monitoring import LIVE_HEARTBEAT_PATH

                hb_age = 0.0
                hb_ok = True
                if LIVE_HEARTBEAT_PATH.is_file():
                    hb_age = time.time() - LIVE_HEARTBEAT_PATH.stat().st_mtime
                    max_hb = float(
                        getattr(config, "HEALTH_LIVE_HEARTBEAT_MAX_AGE_S", 180) or 180
                    )
                    hb_ok = hb_age <= max_hb
                else:
                    hb_ok = int(cycle) <= 2
                checks.append(
                    {
                        "name": "live_heartbeat",
                        "ok": hb_ok,
                        "age_s": round(hb_age, 1),
                    }
                )
            except Exception:
                pass

        self.state.checks = checks
        ok = all(c.get("ok", True) for c in checks)
        payload = {
            "ok": ok,
            "cycle": int(cycle),
            "checks": checks,
            "websocket_stale_count": self.state.websocket_stale_count,
            "updated_at": time.time(),
        }

        # ── FD telemetry (Patches 3–6) ───────────────────────────────────────
        fd_report: dict[str, Any] = {}
        try:
            from core.ops.fd_monitor import (
                fd_health_check,
                log_fd_breakdown,
                get_fd_report,
            )
            icycle = int(cycle)
            if icycle > 0 and icycle % _FD_SAMPLE_EVERY_N == 0:
                collect_bd = (icycle % _FD_BREAKDOWN_EVERY_N == 0)
                fd_health_check(icycle, collect_breakdown=collect_bd)
                if collect_bd:
                    log_fd_breakdown(icycle)
            fd_report = get_fd_report()
        except Exception as _fd_exc:
            log.debug("[FD_MONITOR] telemetry skipped: %s", _fd_exc)

        if fd_report:
            payload["fd_telemetry"] = fd_report

        self._persist(payload)
        get_safe_mode().apply_to_engine(engine)
        return payload

    def run_boot_checks(self, engine: Any, *, risk: Any | None = None) -> HealthReport:
        report = run_startup_validation(engine, require_exchange=(getattr(engine, "mode", "") == "live"))
        if not report.ok:
            get_safe_mode().enter(SafeModeReason.HEALTH_CHECK_FAILED)
        self._persist(report.to_dict())
        return report

    def _persist(self, data: dict[str, Any]) -> None:
        DIR_HEALTH.mkdir(parents=True, exist_ok=True)
        try:
            import tempfile
            fd, tmp = tempfile.mkstemp(
                dir=str(DIR_HEALTH), suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                fd = -1  # ownership transferred to file object
                json.dump(data, f, indent=2, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, str(HEALTH_STATE_PATH))
        except OSError:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass
            pass
