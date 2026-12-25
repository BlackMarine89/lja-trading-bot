"""Development reset utility — safety and dry-run."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.ops.dev_reset import check_position_safety, run_full_dev_reset
from core.ops.paths_layout import repo_root


def test_position_safety_aborts_with_live_positions(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(parents=True)
    live = data / "live_positions.json"
    live.write_text(
        json.dumps([{"pair": "BTC/IDR", "real_qty": 0.01, "pending": False}]),
        encoding="utf-8",
    )
    monkeypatch.setattr("core.ops.dev_reset.repo_root", lambda: tmp_path)
    safe, msgs = check_position_safety()
    assert safe is False
    assert any("ABORT" in m for m in msgs)


def test_dry_run_no_abort_on_empty(tmp_path, monkeypatch):
    monkeypatch.setattr("core.ops.dev_reset.repo_root", lambda: tmp_path)
    (tmp_path / "data").mkdir(parents=True)
    report = run_full_dev_reset(dry_run=True, force=False)
    assert report.ok is True
    assert report.aborted is False


def test_ensure_directories():
    from core.ops.paths_layout import ensure_directories

    created = ensure_directories()
    assert (repo_root() / "archive").is_dir()
    assert (repo_root() / "runtime").is_dir()
