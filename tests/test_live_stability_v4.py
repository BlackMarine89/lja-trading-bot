"""Live stability patch V4 — runtime guard, incidents, watchdog, funnel."""

from __future__ import annotations

import json
import os
import time
from unittest.mock import patch

import pytest

from core.ops import runtime_authority as ra
from core.ops import runtime_incidents as ri
from core.ops import runtime_watchdog as rw


@pytest.fixture(autouse=True)
def _isolate_paths(tmp_path, monkeypatch):
    lock = tmp_path / "runtime.lock"
    incidents = tmp_path / "runtime_incidents.json"
    state = tmp_path / "live" / "runtime_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(ra, "_RUNTIME_LOCK_PATH", lock)
    monkeypatch.setattr(ra, "_ANALYTICS_LOCK_PATH", tmp_path / "analytics.lock")
    monkeypatch.setattr(ri, "INCIDENTS_PATH", incidents)
    monkeypatch.setattr(rw, "_RUNTIME_LOCK_PATH", lock)
    monkeypatch.setattr(rw, "_WATCHDOG_STATE_PATH", tmp_path / "watchdog_state.json")
    ra._LOCK_HELD = False
    ra.INSTANCE_ID = ""
    ra.BOOT_UUID = ""
    yield


def test_fatal_exit_when_lock_owner_alive(monkeypatch):
    ra.init_runtime_identity()
    other_pid = 424242
    payload = {
        "instance_id": "other",
        "boot_uuid": "boot-other",
        "pid": other_pid,
        "hostname": "t",
        "user": "t",
        "started_at": time.time(),
        "mode": "live",
        "runtime_type": "live",
    }
    ra._RUNTIME_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    ra._RUNTIME_LOCK_PATH.write_text(json.dumps(payload), encoding="utf-8")

    def _alive(pid: int) -> bool:
        return pid == other_pid

    with patch.object(ra, "_pid_alive", side_effect=_alive):
        with patch.object(
            ra,
            "scan_process_landscape",
            return_value={"authoritative_runtimes": [], "multi_runtime_detected": False},
        ):
            with pytest.raises(SystemExit) as exc:
                ra.enforce_single_runtime_startup_or_exit()
    assert exc.value.code == 4


def test_record_and_load_incidents():
    ri.record_incident("test_kind", detail="hello", foo=1)
    rows = ri.load_incidents()
    assert rows[0]["kind"] == "test_kind"
    assert rows[0]["detail"] == "hello"
    assert rows[0]["foo"] == 1


def test_watchdog_detects_stale_state(tmp_path, monkeypatch):
    live = tmp_path / "live_state.json"
    live.write_text(json.dumps({"cycle": 10, "updated_at": time.time() - 500}), encoding="utf-8")
    monkeypatch.setattr(rw, "_live_state_path", lambda: live)
    ra.init_runtime_identity()
    ra.acquire_runtime_lock(mode="live", runtime_type="live")
    h = rw.collect_health()
    assert "state_stale" in h.get("failures", [])
