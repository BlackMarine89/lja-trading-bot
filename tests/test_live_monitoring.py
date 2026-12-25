"""Phase 5 — live monitoring, heartbeat, structured gate counters."""

from __future__ import annotations

import json
from types import SimpleNamespace

from core.ops.live_monitoring import (
    LIVE_HEARTBEAT_PATH,
    bump,
    emit_heartbeat,
    emit_status_summary,
    log_execution_blocked,
    log_live_commit,
    monitor_snapshot,
    record_live_event,
)


def test_gate_counters_and_snapshot():
    engine = SimpleNamespace(mode="live", open_positions=[], _live_monitor_stats=None)
    bump(engine, "pairs_evaluated", n=3)
    bump(engine, "execution_blocked")
    snap = monitor_snapshot(engine)
    assert snap["counters"]["pairs_evaluated"] == 3
    assert snap["counters"]["execution_blocked"] == 1


def test_emit_heartbeat_writes_file(tmp_path, monkeypatch):
    hb = tmp_path / "heartbeat.json"
    monkeypatch.setattr(
        "core.ops.live_monitoring.LIVE_HEARTBEAT_PATH",
        hb,
    )
    engine = SimpleNamespace(
        mode="live",
        open_positions=[],
        _trading_enabled=True,
        _trading_eligible_after_warmup=True,
        _warmup_until=0,
        _safe_mode_active=False,
        _bot_started_at=0,
        _live_monitor_stats={},
    )
    engine.get_balance = lambda: 1_000_000.0
    ok = emit_heartbeat(engine, cycle=1, cycle_duration_s=1.2, health_payload={"ok": True})
    assert ok is True
    data = json.loads(hb.read_text(encoding="utf-8"))
    assert data["cycle"] == 1
    assert data["mode"] == "live"
    assert "monitoring" in data


def test_log_execution_blocked_increments():
    engine = SimpleNamespace(mode="live", _live_monitor_stats=None)
    log_execution_blocked(
        engine,
        pair="DOGE/IDR",
        reason="LIVE_SCORE_BELOW_THRESHOLD",
        live_allow=False,
        live_score=3.2,
    )
    snap = monitor_snapshot(engine)
    assert snap["counters"]["execution_blocked"] == 1
    assert snap["last_pair"] == "DOGE/IDR"


def test_log_live_commit_success_counter():
    engine = SimpleNamespace(mode="live", _live_monitor_stats=None)
    log_live_commit(
        engine,
        pair="XRP/IDR",
        attempted=True,
        success=True,
        score=7.1,
        threshold=4.0,
    )
    snap = monitor_snapshot(engine)
    assert snap["counters"]["live_commit_success"] == 1


def test_status_summary_does_not_raise(capsys):
    engine = SimpleNamespace(
        mode="live",
        open_positions=[],
        _trading_enabled=True,
        _trading_eligible_after_warmup=True,
        _warmup_until=0,
        _safe_mode_active=False,
        _live_monitor_stats={"execution_qualified": 2},
    )
    emit_status_summary(engine, cycle=5, risk=None)
