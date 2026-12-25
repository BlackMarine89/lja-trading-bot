"""Dashboard last-known-good snapshot cache."""

from __future__ import annotations

import json
import time

import pytest

from dashboard import snapshot_cache as sc


def test_runtime_is_dashboard_ready_requires_cycle_one():
    assert not sc.runtime_is_dashboard_ready({})
    assert not sc.runtime_is_dashboard_ready({"cycle": 0, "mode": "bootstrapping", "updated_at": 1.0})
    assert sc.runtime_is_dashboard_ready(
        {"cycle": 1, "mode": "LIVE", "updated_at": time.time(), "exchange_ready": True}
    )


def test_save_and_resolve_cached_state(tmp_path, monkeypatch):
    path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(sc, "_CACHE_PATH", path)

    live_boot = {"cycle": 0, "mode": "bootstrapping", "updated_at": time.time(), "positions": []}
    bundle = {
        "runtime_cycle": 42,
        "state": {
            "cycle": 42,
            "mode": "LIVE",
            "updated_at": time.time() - 60,
            "current_equity": 1000.0,
            "positions": [{"pair": "BTC/USDT", "entry": 1.0}],
        },
        "cockpit": {"equity": 1000.0, "positions": 1, "ts": time.time() - 60},
    }
    sc.save_snapshot(bundle)

    resolved = sc.resolve_state(live_boot)
    assert resolved.get("cycle") == 42
    assert resolved.get("_dashboard", {}).get("source") == "cached"
    assert len(resolved.get("positions") or []) == 1


def test_resolve_live_when_ready(tmp_path, monkeypatch):
    path = tmp_path / "last_snapshot.json"
    monkeypatch.setattr(sc, "_CACHE_PATH", path)
    sc.save_snapshot({"runtime_cycle": 1, "state": {"cycle": 1, "positions": []}})

    live = {
        "cycle": 5,
        "mode": "LIVE",
        "updated_at": time.time(),
        "exchange_ready": True,
        "current_equity": 1100.0,
        "positions": [],
    }
    out = sc.resolve_state(live)
    assert out.get("cycle") == 5
    assert out.get("_dashboard", {}).get("source") == "live"
