"""
Live runtime watchdog — health checks and automatic recovery.

Runs as a separate supervisor process (scripts/live_runtime_watchdog.py).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_WATCHDOG_STATE_PATH = _REPO / "data" / "runtime" / "watchdog_state.json"
_RUNTIME_LOCK_PATH = _REPO / "data" / "runtime" / "runtime.lock"

STATE_STALE_S = float(getattr(config, "WATCHDOG_STATE_STALE_S", 180) or 180)
CYCLE_STALE_S = float(getattr(config, "WATCHDOG_CYCLE_STALE_S", 180) or 180)
CHECK_INTERVAL_S = float(getattr(config, "WATCHDOG_INTERVAL_S", 60) or 60)


def _live_state_path() -> Path:
    from core.ops.runtime_paths import resolve_live_runtime_path

    return resolve_live_runtime_path()


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _load_watchdog_state() -> dict[str, Any]:
    raw = _read_json(_WATCHDOG_STATE_PATH)
    return raw if isinstance(raw, dict) else {}


def _save_watchdog_state(data: dict[str, Any]) -> None:
    _WATCHDOG_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    data["updated_at"] = time.time()
    try:
        _WATCHDOG_STATE_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")
    except OSError:
        pass


def _ws_connected() -> bool:
    try:
        if False:
            return True
        from core.exchange.bybit_ws_manager import get_ws_dashboard_snapshot

        return bool(get_ws_dashboard_snapshot().get("ws_connected"))
    except Exception:
        return False


def collect_health() -> dict[str, Any]:
    """Snapshot for [WATCHDOG_HEALTH] and recovery decisions."""
    lock = _read_json(_RUNTIME_LOCK_PATH) or {}
    lock_pid = int(lock.get("pid") or 0)
    lock_valid = bool(lock_pid > 0 and _pid_alive(lock_pid))
    runtime_alive = lock_valid

    state_path = _live_state_path()
    state = _read_json(state_path) or {}
    updated = float(state.get("updated_at") or 0)
    if updated <= 0 and state_path.is_file():
        updated = float(state_path.stat().st_mtime)
    state_age = max(0.0, time.time() - updated) if updated > 0 else 999999.0

    cycle = int(state.get("cycle") or 0)
    wd = _load_watchdog_state()
    last_cycle = int(wd.get("last_cycle") or 0)
    last_cycle_ts = float(wd.get("last_cycle_ts") or 0)
    cycle_age = max(0.0, time.time() - last_cycle_ts) if last_cycle_ts > 0 else 999999.0
    cycle_frozen = cycle > 0 and cycle == last_cycle and cycle_age > CYCLE_STALE_S

    if cycle != last_cycle:
        wd["last_cycle"] = cycle
        wd["last_cycle_ts"] = time.time()
        _save_watchdog_state(wd)

    ws_ok = _ws_connected()
    failures: list[str] = []
    if not runtime_alive:
        failures.append("pid_dead")
    if state_age > STATE_STALE_S:
        failures.append("state_stale")
    if cycle_frozen:
        failures.append("cycle_frozen")
    if not lock_valid and lock_pid > 0:
        failures.append("lock_invalid")

    return {
        "runtime_alive": runtime_alive,
        "state_age": round(state_age, 1),
        "cycle_age": round(cycle_age, 1),
        "cycle": cycle,
        "pid": lock_pid,
        "lock_valid": lock_valid,
        "ws_connected": ws_ok,
        "failures": failures,
        "needs_recovery": bool(failures),
    }


def emit_watchdog_health(h: dict[str, Any]) -> None:
    log.warning(
        "[WATCHDOG_HEALTH] runtime_alive=%s state_age=%s cycle_age=%s pid=%s "
        "lock_valid=%s ws_connected=%s failures=%s",
        h.get("runtime_alive"),
        h.get("state_age"),
        h.get("cycle_age"),
        h.get("pid"),
        h.get("lock_valid"),
        h.get("ws_connected"),
        ",".join(h.get("failures") or []) or "-",
    )


def restart_runtime(*, reason: str = "watchdog") -> bool:
    """Kill stale owner if needed and spawn a fresh main.py."""
    from core.ops.runtime_incidents import record_incident

    lock = _read_json(_RUNTIME_LOCK_PATH) or {}
    pid = int(lock.get("pid") or 0)
    if pid > 0 and _pid_alive(pid):
        try:
            os.kill(pid, 15)
            time.sleep(2)
            if _pid_alive(pid):
                os.kill(pid, 9)
        except OSError:
            pass

    py = _REPO / ".venv" / "bin" / "python"
    if not py.is_file():
        py = Path(sys.executable)

    env = os.environ.copy()
    env.setdefault("DEV_SAFE_MODE", "0")
    env.setdefault("RUNTIME_OBSERVER_MODE", "0")

    log_path = _REPO / "logs" / "trading_bot_terminal.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as lf:
        proc = subprocess.Popen(
            [str(py), "-u", "main.py"],
            cwd=str(_REPO),
            env=env,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )

    record_incident(
        "watchdog_restart",
        detail=reason,
        new_pid=proc.pid,
        previous_pid=pid,
    )
    log.warning("[WATCHDOG_RECOVERY] reason=%s new_pid=%s previous_pid=%s", reason, proc.pid, pid)
    return True


def tick(*, recover: bool = True) -> dict[str, Any]:
    h = collect_health()
    emit_watchdog_health(h)
    if recover and h.get("needs_recovery"):
        restart_runtime(reason=",".join(h.get("failures") or ["unknown"]))
        h["recovered"] = True
    else:
        h["recovered"] = False
    return h


def run_forever() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    log.info("[WATCHDOG] started interval_s=%.0f", CHECK_INTERVAL_S)
    while True:
        try:
            tick(recover=True)
        except Exception as exc:
            log.error("[WATCHDOG] tick failed: %s", exc, exc_info=True)
        time.sleep(CHECK_INTERVAL_S)
