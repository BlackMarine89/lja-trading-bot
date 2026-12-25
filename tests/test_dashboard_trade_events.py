"""Dashboard trade exit event log — forensic Recent Exits."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from core.persistence.dashboard_trade_events import (
    append_trade_exit_event,
    build_event_from_live_close,
    dedupe_exact_events,
    format_hold_duration,
    load_trade_exit_events,
    recent_exit_events_for_dashboard,
    record_shadow_close_event,
    short_close_uuid,
    sync_events_from_trade_history,
)
from core.persistence.trade_history_json import recent_trades_for_dashboard


def test_format_hold_duration():
    assert format_hold_duration(444) == "7m 24s"
    assert format_hold_duration(3661) == "01:01:01"


def test_same_pair_multiple_events(tmp_path, monkeypatch):
    p = tmp_path / "trade_exit_events.json"
    monkeypatch.setattr(
        "core.persistence.dashboard_trade_events.TRADE_EXIT_EVENTS_PATH",
        str(p),
    )
    for i in range(3):
        append_trade_exit_event(
            build_event_from_live_close(
                {
                    "pair": "SOL/USDT",
                    "trade_id": f"uuid-{i}",
                    "opened_at": time.time() - 600,
                    "closed_at": time.time(),
                    "pnl_quote": 1000.0 * (i - 1),
                    "pnl_pct": 0.5,
                    "exit_reason": "TAKE_PROFIT",
                }
            )
        )
    events = load_trade_exit_events()
    assert len(events) == 3
    recent = recent_exit_events_for_dashboard(events, limit=10)
    pairs = [r["pair"] for r in recent]
    assert pairs.count("SOL/USDT") == 3
    uuids = {r["close_uuid"] for r in recent}
    assert len(uuids) == 3


def test_no_pair_overwrite_on_append(tmp_path, monkeypatch):
    p = tmp_path / "trade_exit_events.json"
    monkeypatch.setattr(
        "core.persistence.dashboard_trade_events.TRADE_EXIT_EVENTS_PATH",
        str(p),
    )
    append_trade_exit_event(
        build_event_from_live_close(
            {
                "pair": "BTC/USDT",
                "trade_id": "first-close",
                "opened_at": time.time() - 120,
                "closed_at": time.time() - 60,
                "pnl_quote": -100,
                "pnl_pct": -0.2,
                "exit_reason": "STOP_LOSS",
            }
        )
    )
    append_trade_exit_event(
        build_event_from_live_close(
            {
                "pair": "BTC/USDT",
                "trade_id": "second-close",
                "opened_at": time.time() - 60,
                "closed_at": time.time(),
                "pnl_quote": 200,
                "pnl_pct": 0.4,
                "exit_reason": "TAKE_PROFIT",
            }
        )
    )
    loaded = load_trade_exit_events()
    assert len(loaded) == 2
    assert loaded[0]["close_uuid"] == "first-close"
    assert loaded[1]["close_uuid"] == "second-close"


def test_exact_dedupe_only_replays():
    a = {"event_id": "x1", "pair": "A", "closed_at_ts": 1.0}
    b = {"event_id": "x1", "pair": "A", "closed_at_ts": 1.0}
    c = {"event_id": "x2", "pair": "A", "closed_at_ts": 2.0}
    out, n = dedupe_exact_events([a, b, c])
    assert n == 1
    assert len(out) == 2


def test_shadow_close_event_source(tmp_path, monkeypatch, caplog):
    import logging

    p = tmp_path / "trade_exit_events.json"
    monkeypatch.setattr(
        "core.persistence.dashboard_trade_events.TRADE_EXIT_EVENTS_PATH",
        str(p),
    )
    with caplog.at_level(logging.INFO):
        record_shadow_close_event(
            {
                "pair": "WLD/USDT",
                "close_uuid": "d0a479a49a484542",
                "close_ts": time.time(),
                "opened_at": time.time() - 300,
                "hold_s": 300,
                "pnl_quote": 5000,
                "pnl_pct": 1.2,
                "exit_reason": "TRAILING_STOP",
            },
            policy_id="MOMENTUM_HUNTER",
        )
    assert "[DASHBOARD_TRADE_EVENT]" in caplog.text
    ev = load_trade_exit_events()[0]
    assert ev["source"] == "SHADOW"
    assert short_close_uuid(ev["close_uuid"]) == "d0a479a4"


def test_recent_trades_for_dashboard_hydrate(tmp_path, monkeypatch):
    ep = tmp_path / "events.json"
    monkeypatch.setattr(
        "core.persistence.dashboard_trade_events.TRADE_EXIT_EVENTS_PATH",
        str(ep),
    )
    hist = [
        {
            "pair": "ETH/USDT",
            "trade_id": "t1",
            "opened_at": "2026-06-01 10:00:00",
            "closed_at": "2026-06-01 10:07:24",
            "duration_minutes": 7.4,
            "realized_pnl_quote": 100,
            "realized_pnl_pct": 0.5,
            "exit_reason": "TAKE_PROFIT",
        },
        {
            "pair": "ETH/USDT",
            "trade_id": "t2",
            "opened_at": "2026-06-01 11:00:00",
            "closed_at": "2026-06-01 11:05:00",
            "duration_minutes": 5.0,
            "realized_pnl_quote": -50,
            "realized_pnl_pct": -0.2,
            "exit_reason": "STOP_LOSS",
        },
    ]
    sync_events_from_trade_history(hist, path=str(ep))
    recent = recent_trades_for_dashboard(hist, limit=10)
    assert len(recent) == 2
    assert recent[0]["pair"] == "ETH/USDT"
    assert "hold_label" in recent[0]
    assert recent[0].get("opened_at_display") or recent[0].get("opened_at")


def test_live_close_event_includes_regime(tmp_path, monkeypatch):
    p = tmp_path / "trade_exit_events.json"
    monkeypatch.setattr(
        "core.persistence.dashboard_trade_events.TRADE_EXIT_EVENTS_PATH",
        str(p),
    )
    ev = build_event_from_live_close(
        {
            "pair": "LINK/USDT",
            "trade_id": "abc123",
            "opened_at": time.time() - 300,
            "closed_at": time.time(),
            "pnl_quote": 0.42,
            "pnl_pct": 0.8,
            "exit_reason": "TAKE_PROFIT",
            "regime": "TRENDING_VOLATILE",
            "strategy": "CONSENSUS_CONT",
        }
    )
    assert ev["regime"] == "TRENDING_VOLATILE"
    assert ev["strategy"] == "CONSENSUS_CONT"
    append_trade_exit_event(ev)
    recent = recent_exit_events_for_dashboard(load_trade_exit_events(), limit=5)
    assert recent[0]["regime"] == "TRENDING_VOLATILE"
    assert recent[0]["strategy"] == "CONSENSUS_CONT"
