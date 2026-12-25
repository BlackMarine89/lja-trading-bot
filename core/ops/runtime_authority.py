"""
Single-runtime authority — process lock, ownership validation, forensic identity.

Only one live trading runtime may hold the runtime lock at a time.
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

# Real bot: python [-u] main.py — not shell/tee/streamlit wrappers
_AUTHORITATIVE_MAIN_RE = re.compile(
    r"(?:^|\s)(?:\S*/)?(?:python\d*(?:\.\d+)?|Python)\s+(?:-u\s+)?main\.py\b",
    re.IGNORECASE,
)

import config

log = logging.getLogger(__name__)

# Set once per process at boot
INSTANCE_ID: str = ""
BOOT_UUID: str = ""
PROCESS_PID: int = os.getpid()
_HOSTNAME: str = socket.gethostname()
_USER: str = os.environ.get("USER") or os.environ.get("USERNAME") or "unknown"
_LOCK_HELD: bool = False
_ANALYTICS_LEASE_HELD: bool = False
_QUEUE_OWNER_REGISTERED: bool = False

_RUNTIME_LOCK_PATH = Path(__file__).resolve().parents[2] / "data" / "runtime" / "runtime.lock"


def _lock_path() -> Path:
    return _RUNTIME_LOCK_PATH
_ANALYTICS_LOCK_PATH = Path(__file__).resolve().parents[2] / "data" / "runtime" / "analytics_rebuild.lock"
_WORKSPACE_ROOT = Path(__file__).resolve().parents[2]


def _ensure_runtime_dir() -> None:
    _lock_path().parent.mkdir(parents=True, exist_ok=True)


def is_dev_safe_mode() -> bool:
    """Read-only / observer mode — no runtime writes or lock ownership for trading."""
    if bool(getattr(config, "DEV_SAFE_MODE", False)):
        return True
    env = (os.environ.get("DEV_SAFE_MODE") or os.environ.get("CURSOR_DEV_SAFE") or "").strip().lower()
    return env in ("1", "true", "yes", "on")


def is_observer_mode() -> bool:
    """True when this process must not own live runtime (dev safe or explicit observer)."""
    if is_dev_safe_mode():
        return True
    return (os.environ.get("RUNTIME_OBSERVER_MODE") or "").strip().lower() in ("1", "true", "yes", "on")


def authority_enforced() -> bool:
    """When false, write validation is logged but not blocked (unit tests)."""
    if is_observer_mode():
        return False
    env = (os.environ.get("RUNTIME_AUTHORITY_ENFORCE") or "1").strip().lower()
    return env not in ("0", "false", "no", "off")


def init_runtime_identity() -> dict[str, str]:
    """Generate per-process instance identity (call once at boot)."""
    global INSTANCE_ID, BOOT_UUID, PROCESS_PID
    PROCESS_PID = os.getpid()
    if not INSTANCE_ID:
        INSTANCE_ID = uuid.uuid4().hex[:12]
    if not BOOT_UUID:
        BOOT_UUID = str(uuid.uuid4())
    return {
        "instance_id": INSTANCE_ID,
        "boot_uuid": BOOT_UUID,
        "pid": str(PROCESS_PID),
    }


def forensic_fields() -> str:
    """Suffix for structured log lines."""
    init_runtime_identity()
    return f"instance_id={INSTANCE_ID} boot_uuid={BOOT_UUID} pid={PROCESS_PID}"


def log_forensic(event: str, **fields: Any) -> None:
    parts = [event, forensic_fields()]
    for k, v in sorted(fields.items()):
        parts.append(f"{k}={v}")
    log.info(" ".join(parts))


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _read_lock(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_lock_atomic(path: Path, payload: dict[str, Any]) -> bool:
    _ensure_runtime_dir()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".lock.tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(payload, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except OSError:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def _lock_stale(existing: dict[str, Any]) -> tuple[bool, str]:
    pid = int(existing.get("pid") or 0)
    if pid > 0 and not _pid_alive(pid):
        return True, "pid_dead"
    started = float(existing.get("started_at") or 0)
    stale_s = float(getattr(config, "RUNTIME_LOCK_STALE_SECONDS", 7200) or 7200)
    if started > 0 and (time.time() - started) > stale_s:
        if pid <= 0 or not _pid_alive(pid):
            return True, "lock_timeout"
    return False, ""


def enforce_single_runtime_startup_or_exit() -> None:
    """
    Hard P0 guard — refuse startup when another live runtime owner exists.

    Checks lock owner PID, boot_uuid, and authoritative main.py landscape.
    No warning-only path for an alive owner.
    """
    import sys

    init_runtime_identity()
    if is_observer_mode():
        return

    landscape = scan_process_landscape()
    auth = landscape.get("authoritative_runtimes") or []
    for proc in auth:
        if not isinstance(proc, dict):
            continue
        other_pid = int(proc.get("pid") or 0)
        if other_pid > 0 and other_pid != PROCESS_PID and _pid_alive(other_pid):
            lock = landscape.get("lock_owner") or {}
            owner_boot = lock.get("boot_uuid") if isinstance(lock, dict) else "—"
            log.critical(
                "[FATAL_RUNTIME_OWNER_EXISTS] owner_pid=%s owner_boot_uuid=%s "
                "requested_pid=%s reason=authoritative_main_alive cmd=%s",
                other_pid,
                owner_boot,
                PROCESS_PID,
                str(proc.get("cmd") or "")[:160],
            )
            try:
                from core.ops.runtime_incidents import record_incident

                record_incident(
                    "runtime_owner_violation",
                    detail="authoritative_main_alive",
                    owner_pid=other_pid,
                    requested_pid=PROCESS_PID,
                    owner_boot_uuid=owner_boot,
                )
            except Exception:
                pass
            sys.exit(4)

    if landscape.get("multi_runtime_detected"):
        pids = ",".join(str(p.get("pid")) for p in auth if isinstance(p, dict))
        log.critical(
            "[FATAL_RUNTIME_OWNER_EXISTS] owner_pid=%s owner_boot_uuid=multi "
            "requested_pid=%s reason=multi_authoritative count=%s",
            pids or "—",
            PROCESS_PID,
            landscape.get("authoritative_count"),
        )
        sys.exit(4)

    lock = get_active_lock_owner()
    if lock and bool(lock.get("alive")):
        owner_pid = int(lock.get("pid") or 0)
        if owner_pid > 0 and owner_pid != PROCESS_PID:
            log.critical(
                "[FATAL_RUNTIME_OWNER_EXISTS] owner_pid=%s owner_boot_uuid=%s "
                "requested_pid=%s reason=lock_owner_alive",
                owner_pid,
                lock.get("boot_uuid"),
                PROCESS_PID,
            )
            sys.exit(4)


def acquire_runtime_lock(
    *,
    mode: str = "live",
    runtime_type: str = "live",
    lock_path: Path | None = None,
    force_reclaim: bool = False,
) -> bool:
    """
    Acquire exclusive runtime lock. Returns False if another live owner is active.
    Observers (DEV_SAFE_MODE) never acquire.
    """
    global _LOCK_HELD
    init_runtime_identity()
    path = lock_path or _lock_path()

    if is_observer_mode():
        log.warning(
            "[RUNTIME_BOOT] observer_mode=1 %s lock_skipped=dev_safe",
            forensic_fields(),
        )
        return False

    existing = _read_lock(path)
    previous_detected = existing is not None
    if existing and not force_reclaim:
        stale, stale_reason = _lock_stale(existing)
        if not stale and _pid_alive(int(existing.get("pid") or 0)):
            log.critical(
                "[FATAL_RUNTIME_OWNER_EXISTS] owner_pid=%s owner_boot_uuid=%s "
                "requested_pid=%s reason=lock_acquire_collision %s",
                existing.get("pid"),
                existing.get("boot_uuid"),
                PROCESS_PID,
                forensic_fields(),
            )
            return False
        log.warning(
            "[RUNTIME_LOCK_STALE_RECOVERY] reason=%s existing_pid=%s existing_instance=%s %s",
            stale_reason,
            existing.get("pid"),
            existing.get("instance_id"),
            forensic_fields(),
        )

    now = time.time()
    payload = {
        "instance_id": INSTANCE_ID,
        "boot_uuid": BOOT_UUID,
        "pid": PROCESS_PID,
        "hostname": _HOSTNAME,
        "user": _USER,
        "started_at": now,
        "mode": str(mode),
        "runtime_type": str(runtime_type),
    }
    if not _write_lock_atomic(path, payload):
        log.error("[RUNTIME_LOCK] acquire_failed path=%s", path)
        return False
    _LOCK_HELD = True
    log_forensic(
        "[RUNTIME_BOOT]",
        lock_acquired=True,
        previous_lock_detected=previous_detected,
        mode=mode,
        runtime_type=runtime_type,
        lock_path=str(path),
    )
    return True


def release_runtime_lock(lock_path: Path | None = None) -> None:
    global _LOCK_HELD
    path = lock_path or _lock_path()
    if not _LOCK_HELD:
        return
    existing = _read_lock(path)
    if existing and int(existing.get("pid") or 0) == PROCESS_PID:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            log.debug("[RUNTIME_LOCK] release failed", exc_info=True)
    _LOCK_HELD = False
    log_forensic("[RUNTIME_SHUTDOWN]", lock_released=True, shutdown_at=time.time())


def get_active_lock_owner(lock_path: Path | None = None) -> dict[str, Any] | None:
    path = lock_path or _lock_path()
    data = _read_lock(path)
    if not data:
        return None
    pid = int(data.get("pid") or 0)
    if pid > 0 and not _pid_alive(pid):
        stale, _ = _lock_stale(data)
        if stale:
            return {**data, "stale": True, "alive": False}
    data["alive"] = _pid_alive(pid) if pid else False
    data["is_self"] = pid == PROCESS_PID
    return data


def is_lock_owner() -> bool:
    if is_observer_mode():
        return False
    owner = get_active_lock_owner()
    if not owner:
        return False
    return bool(owner.get("is_self")) and _LOCK_HELD


def validate_runtime_write(
    *,
    runtime_type: str,
    path: str,
    writer: str = "",
) -> bool:
    """
    Gate runtime JSON writes. Rejects non-owner or observer processes.
    """
    if not authority_enforced():
        return True
    if is_observer_mode():
        log.warning(
            "[RUNTIME_WRITE_REJECTED] reason=dev_safe_mode runtime_type=%s path=%s writer=%s %s",
            runtime_type,
            path,
            writer,
            forensic_fields(),
        )
        return False
    owner = get_active_lock_owner()
    if not owner or not owner.get("alive"):
        if not _LOCK_HELD:
            log.warning(
                "[RUNTIME_WRITE_REJECTED] reason=no_active_lock runtime_type=%s path=%s writer=%s %s",
                runtime_type,
                path,
                writer,
                forensic_fields(),
            )
            return False
    elif int(owner.get("pid") or 0) != PROCESS_PID:
        log.error(
            "[RUNTIME_WRITE_REJECTED] reason=owner_mismatch owner_pid=%s writer_pid=%s "
            "owner_instance=%s runtime_type=%s path=%s %s",
            owner.get("pid"),
            PROCESS_PID,
            owner.get("instance_id"),
            runtime_type,
            path,
            forensic_fields(),
        )
        return False
    log_forensic(
        "[RUNTIME_OWNERSHIP]",
        owner_instance=owner.get("instance_id") if owner else INSTANCE_ID,
        writer_pid=PROCESS_PID,
        runtime_type=runtime_type,
        path=path,
        write_ts=time.time(),
    )
    return True


def acquire_analytics_rebuild_lease() -> bool:
    global _ANALYTICS_LEASE_HELD
    if is_observer_mode():
        log.info("[ANALYTICS_REBUILD_BLOCKED] reason=observer_mode %s", forensic_fields())
        return False
    if not is_lock_owner() and not _LOCK_HELD:
        log.warning(
            "[ANALYTICS_REBUILD_BLOCKED] reason=not_runtime_owner %s",
            forensic_fields(),
        )
        return False
    path = _ANALYTICS_LOCK_PATH
    existing = _read_lock(path)
    if existing:
        stale, _ = _lock_stale(existing)
        if not stale and _pid_alive(int(existing.get("pid") or 0)):
            if int(existing.get("pid") or 0) != PROCESS_PID:
                log.warning(
                    "[ANALYTICS_REBUILD_BLOCKED] owner_pid=%s owner_instance=%s %s",
                    existing.get("pid"),
                    existing.get("instance_id"),
                    forensic_fields(),
                )
                return False
    payload = {
        "instance_id": INSTANCE_ID,
        "boot_uuid": BOOT_UUID,
        "pid": PROCESS_PID,
        "started_at": time.time(),
        "lease": "analytics_rebuild",
    }
    if _write_lock_atomic(path, payload):
        _ANALYTICS_LEASE_HELD = True
        return True
    return False


def release_analytics_rebuild_lease() -> None:
    global _ANALYTICS_LEASE_HELD
    path = _ANALYTICS_LOCK_PATH
    if _ANALYTICS_LEASE_HELD:
        existing = _read_lock(path)
        if existing and int(existing.get("pid") or 0) == PROCESS_PID:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
    _ANALYTICS_LEASE_HELD = False


def register_queue_owner(engine: Any, *, queue_instance_id: str) -> bool:
    global _QUEUE_OWNER_REGISTERED
    if is_observer_mode():
        return False
    if not is_lock_owner():
        log.warning(
            "[QUEUE_OWNER_REJECTED] reason=not_runtime_owner queue_instance_id=%s %s",
            queue_instance_id,
            forensic_fields(),
        )
        return False
    init_runtime_identity()
    meta = {
        "queue_instance_id": queue_instance_id,
        "owner_instance": INSTANCE_ID,
        "owner_pid": PROCESS_PID,
        "created_ts": time.time(),
    }
    setattr(engine, "_queue_owner_meta", meta)
    _QUEUE_OWNER_REGISTERED = True
    log.info(
        "[QUEUE_OWNER] queue_instance_id=%s owner_instance=%s owner_pid=%s created_ts=%.3f %s",
        queue_instance_id,
        INSTANCE_ID,
        PROCESS_PID,
        meta["created_ts"],
        f"boot_uuid={BOOT_UUID}",
    )
    return True


def validate_queue_operation(engine: Any, *, op: str) -> bool:
    if is_observer_mode():
        log.warning("[QUEUE_OP_REJECTED] op=%s reason=observer_mode %s", op, forensic_fields())
        return False
    meta = getattr(engine, "_queue_owner_meta", None)
    if not isinstance(meta, dict):
        if is_lock_owner():
            return True
        log.warning("[QUEUE_OP_REJECTED] op=%s reason=no_queue_owner %s", op, forensic_fields())
        return False
    if int(meta.get("owner_pid") or 0) != PROCESS_PID:
        log.error(
            "[QUEUE_OP_REJECTED] op=%s owner_pid=%s current_pid=%s %s",
            op,
            meta.get("owner_pid"),
            PROCESS_PID,
            forensic_fields(),
        )
        return False
    return True


def _is_shell_wrapper_cmd(cmd: str) -> bool:
    c = (cmd or "").strip()
    if not c:
        return False
    low = c.lower()
    if low.startswith(("/bin/zsh", "zsh ", "/bin/bash", "bash ", "/bin/sh ", "sh ")):
        return True
    if " -c " in c and "main.py" in c and "python" in low:
        return True
    return False


def _is_authoritative_main_cmd(cmd: str) -> bool:
    """True only for a Python process executing main.py (not shell/tee/streamlit)."""
    if not cmd or "main.py" not in cmd:
        return False
    low = cmd.lower()
    if "streamlit" in low:
        return False
    if _is_shell_wrapper_cmd(cmd):
        return False
    if "tee " in low and not _AUTHORITATIVE_MAIN_RE.search(cmd):
        return False
    return bool(_AUTHORITATIVE_MAIN_RE.search(cmd))


def _observer_role(cmd: str) -> str:
    low = (cmd or "").lower()
    if "streamlit" in low:
        return "streamlit"
    if _is_shell_wrapper_cmd(cmd):
        return "shell_wrapper"
    if "system_status_watch" in low or "watch_bot" in low:
        return "watcher"
    if "burnin_kpi" in low:
        return "burnin_watcher"
    return "observer"


def _pgrep_main_py_lines() -> list[tuple[int, str]]:
    try:
        proc = subprocess.run(
            ["pgrep", "-fl", "main.py"],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if proc.returncode not in (0, 1):
            return []
        out = (proc.stdout or "").strip()
        if not out:
            return []
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows: list[tuple[int, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        try:
            pid = int(parts[0])
        except (ValueError, IndexError):
            continue
        cmd = parts[1] if len(parts) > 1 else ""
        rows.append((pid, cmd))
    return rows


def _pid_cwd(pid: int) -> str:
    """Best-effort cwd lookup for workspace scoping (macOS via lsof)."""
    if pid <= 0:
        return ""
    try:
        proc = subprocess.run(
            ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if proc.returncode != 0:
            return ""
        for raw in (proc.stdout or "").splitlines():
            line = raw.strip()
            if line.startswith("n"):
                return line[1:]
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return ""


def _same_workspace_pid(pid: int) -> bool:
    """
    Restrict runtime classification to this workspace only.

    Prevents unrelated `python main.py` processes from other projects
    from triggering false runtime-collision alerts.
    """
    cwd = _pid_cwd(pid)
    if not cwd:
        return False
    try:
        cwd_path = Path(cwd).resolve()
        return cwd_path == _WORKSPACE_ROOT
    except OSError:
        return False


def scan_process_landscape() -> dict[str, Any]:
    """
    Classify processes for dashboard forensics.

    Collision = two or more authoritative ``python main.py`` processes alive.
    Shell/tee/zsh wrappers and Streamlit are observers only.
    """
    lock = get_active_lock_owner()
    lock_pid = int(lock.get("pid") or 0) if lock else 0
    lock_alive = bool(lock and lock.get("alive"))

    authoritative: list[dict[str, Any]] = []
    observers: list[dict[str, Any]] = []

    for pid, cmd in _pgrep_main_py_lines():
        if not _pid_alive(pid):
            continue
        if not _same_workspace_pid(pid):
            continue
        if _is_authoritative_main_cmd(cmd):
            authoritative.append(
                {
                    "pid": pid,
                    "cmd": cmd,
                    "owns_lock": lock_alive and pid == lock_pid,
                }
            )
        else:
            observers.append(
                {
                    "pid": pid,
                    "cmd": cmd,
                    "role": _observer_role(cmd),
                }
            )

    auth_count = len(authoritative)
    multi_runtime = auth_count >= 2

    connected = False
    if auth_count == 1 and lock_alive and lock_pid == authoritative[0]["pid"]:
        connected = True
    elif auth_count == 0 and lock_alive and lock_pid > 0:
        # Lock file points at a live pid that pgrep didn't classify — trust lock if pid alive
        connected = _pid_alive(lock_pid)

    return {
        "authoritative_runtimes": authoritative,
        "authoritative_count": auth_count,
        "observer_processes": observers,
        "lock_owner": lock,
        "lock_owner_pid": lock_pid,
        "connected_to_owner": connected,
        "multi_runtime_detected": multi_runtime,
    }


def detect_multi_runtime_interference() -> dict[str, Any]:
    """Dashboard helper — real collision only (≥2 python main.py), not observer/lock mismatch."""
    landscape = scan_process_landscape()
    lock = landscape.get("lock_owner")
    return {
        "multi_runtime_detected": landscape.get("multi_runtime_detected", False),
        "connected_to_owner": landscape.get("connected_to_owner", False),
        "authoritative_runtimes": landscape.get("authoritative_runtimes", []),
        "authoritative_count": landscape.get("authoritative_count", 0),
        "observer_processes": landscape.get("observer_processes", []),
        "lock_owner": lock,
        "lock_owner_pid": landscape.get("lock_owner_pid"),
        "self_is_owner": is_lock_owner(),
        "observer_mode": is_observer_mode(),
        "identity": init_runtime_identity(),
    }


def runtime_status_for_dashboard() -> dict[str, Any]:
    init_runtime_identity()
    landscape = scan_process_landscape()
    lock = landscape.get("lock_owner") or {}
    if not isinstance(lock, dict):
        lock = {}
    interference = detect_multi_runtime_interference()
    started = float(lock.get("started_at") or 0)
    lock_pid = int(lock.get("pid") or landscape.get("lock_owner_pid") or 0)
    lock_alive = bool(lock.get("alive"))
    uptime = max(0.0, time.time() - started) if started > 0 and lock_alive else 0.0

    auth = landscape.get("authoritative_runtimes") or []
    owner_instance = str(lock.get("instance_id") or "—")
    owner_mode = str(lock.get("mode") or "unknown")

    return {
        "instance_id": INSTANCE_ID,
        "boot_uuid": BOOT_UUID,
        "pid": PROCESS_PID,
        "hostname": _HOSTNAME,
        "user": _USER,
        "startup_time": started,
        "runtime_mode": owner_mode,
        "lock_owner": owner_instance,
        "lock_owner_pid": lock_pid or None,
        "lock_owner_alive": lock_alive,
        "lock_owner_instance_id": owner_instance,
        "uptime_s": round(uptime, 1),
        "self_is_owner": interference.get("self_is_owner"),
        "multi_runtime_detected": landscape.get("multi_runtime_detected", False),
        "connected_to_owner": landscape.get("connected_to_owner", False),
        "authoritative_runtimes": auth,
        "authoritative_count": landscape.get("authoritative_count", 0),
        "observer_processes": landscape.get("observer_processes", []),
        "observer_mode": interference.get("observer_mode"),
        "dev_safe_mode": is_dev_safe_mode(),
    }
