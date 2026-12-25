"""Single-runtime lock and write ownership."""

from __future__ import annotations

import json
import os
from unittest.mock import patch

import pytest

from core.ops import runtime_authority as ra


@pytest.fixture(autouse=True)
def _isolate_lock_paths(tmp_path, monkeypatch):
    lock = tmp_path / "runtime.lock"
    analytics = tmp_path / "analytics_rebuild.lock"
    monkeypatch.setattr(ra, "_RUNTIME_LOCK_PATH", lock)
    monkeypatch.setattr(ra, "_ANALYTICS_LOCK_PATH", analytics)
    monkeypatch.setenv("RUNTIME_AUTHORITY_ENFORCE", "1")
    monkeypatch.delenv("DEV_SAFE_MODE", raising=False)
    monkeypatch.delenv("RUNTIME_OBSERVER_MODE", raising=False)
    ra._LOCK_HELD = False
    ra._ANALYTICS_LEASE_HELD = False
    ra.INSTANCE_ID = ""
    ra.BOOT_UUID = ""
    yield


def test_acquire_and_release_lock():
    ra.init_runtime_identity()
    assert ra.acquire_runtime_lock(mode="paper", runtime_type="paper")
    assert ra.is_lock_owner()
    data = json.loads(ra._RUNTIME_LOCK_PATH.read_text(encoding="utf-8"))
    assert data["pid"] == os.getpid()
    assert data["instance_id"] == ra.INSTANCE_ID
    ra.release_runtime_lock()
    assert not ra._RUNTIME_LOCK_PATH.exists()


def test_collision_when_other_pid_alive(monkeypatch):
    ra.init_runtime_identity()
    other_pid = os.getpid()
    payload = {
        "instance_id": "other-inst",
        "boot_uuid": "other-boot",
        "pid": other_pid,
        "hostname": "test",
        "user": "test",
        "started_at": __import__("time").time(),
        "mode": "live",
        "runtime_type": "live",
    }
    ra._RUNTIME_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    ra._RUNTIME_LOCK_PATH.write_text(json.dumps(payload), encoding="utf-8")
    with patch.object(ra, "_pid_alive", return_value=True):
        assert not ra.acquire_runtime_lock(mode="live", runtime_type="live")


def test_stale_lock_recovery(monkeypatch):
    ra.init_runtime_identity()
    payload = {
        "instance_id": "dead",
        "boot_uuid": "dead-boot",
        "pid": 999999,
        "hostname": "test",
        "user": "test",
        "started_at": 1.0,
        "mode": "paper",
        "runtime_type": "paper",
    }
    ra._RUNTIME_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    ra._RUNTIME_LOCK_PATH.write_text(json.dumps(payload), encoding="utf-8")
    assert ra.acquire_runtime_lock(mode="paper", runtime_type="paper")
    assert ra.is_lock_owner()


def test_write_rejected_without_lock():
    ra.init_runtime_identity()
    ra._LOCK_HELD = False
    assert not ra.validate_runtime_write(
        runtime_type="live", path="/tmp/x.json", writer="test"
    )


def test_authoritative_main_cmd_filters_wrappers():
    from core.ops.runtime_authority import _is_authoritative_main_cmd, _is_shell_wrapper_cmd

    assert _is_shell_wrapper_cmd("/bin/zsh -c python -u main.py | tee log")
    assert not _is_authoritative_main_cmd("/bin/zsh -c python -u main.py | tee log")
    assert _is_authoritative_main_cmd(
        "/opt/homebrew/.../Python -u main.py"
    )
    assert not _is_authoritative_main_cmd(
        "streamlit run ui/streamlit/streamlit_app.py"
    )


def test_scan_single_runtime_not_collision(monkeypatch):
    ra.init_runtime_identity()
    assert ra.acquire_runtime_lock(mode="live", runtime_type="live")
    lock_pid = ra.PROCESS_PID

    def _fake_pgrep():
        return [
            (88702, "/bin/zsh -c python -u main.py | tee"),
            (lock_pid, "Python -u main.py"),
            (45288, "streamlit run ui/streamlit/streamlit_app.py"),
        ]

    monkeypatch.setattr(ra, "_pgrep_main_py_lines", _fake_pgrep)
    monkeypatch.setattr(ra, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(ra, "_same_workspace_pid", lambda _pid: True)
    landscape = ra.scan_process_landscape()
    assert landscape["authoritative_count"] == 1
    assert landscape["multi_runtime_detected"] is False
    assert landscape["connected_to_owner"] is True
    assert len(landscape["observer_processes"]) >= 1


def test_scan_two_mains_is_collision(monkeypatch):
    ra.init_runtime_identity()
    ra._LOCK_HELD = True
    payload = {
        "instance_id": "a",
        "pid": 100,
        "started_at": __import__("time").time(),
        "mode": "live",
    }
    ra._RUNTIME_LOCK_PATH.write_text(json.dumps(payload), encoding="utf-8")

    monkeypatch.setattr(
        ra,
        "_pgrep_main_py_lines",
        lambda: [(100, "Python -u main.py"), (200, "python3 -u main.py")],
    )
    monkeypatch.setattr(ra, "_pid_alive", lambda pid: pid in (100, 200))
    monkeypatch.setattr(ra, "_same_workspace_pid", lambda _pid: True)

    landscape = ra.scan_process_landscape()
    assert landscape["authoritative_count"] == 2
    assert landscape["multi_runtime_detected"] is True


def test_scan_ignores_other_workspace_processes(monkeypatch):
    ra.init_runtime_identity()
    monkeypatch.setattr(
        ra,
        "_pgrep_main_py_lines",
        lambda: [(111, "python -u main.py"), (222, "python -u main.py")],
    )
    monkeypatch.setattr(ra, "_pid_alive", lambda _pid: True)
    monkeypatch.setattr(ra, "_same_workspace_pid", lambda pid: pid == 111)
    landscape = ra.scan_process_landscape()
    assert landscape["authoritative_count"] == 1
    assert landscape["multi_runtime_detected"] is False


def test_analytics_lease_blocks_second_holder():
    ra.init_runtime_identity()
    assert ra.acquire_runtime_lock(mode="paper", runtime_type="paper")
    assert ra.acquire_analytics_rebuild_lease()
    ra._ANALYTICS_LEASE_HELD = False
    other = {
        "instance_id": "x",
        "boot_uuid": "y",
        "pid": 999999,
        "started_at": __import__("time").time(),
        "lease": "analytics_rebuild",
    }
    ra._ANALYTICS_LOCK_PATH.write_text(json.dumps(other), encoding="utf-8")
    with patch.object(ra, "_pid_alive", return_value=True):
        assert not ra.acquire_analytics_rebuild_lease()
