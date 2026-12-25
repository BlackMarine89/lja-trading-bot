"""Tests for conditional tripwire entry pause."""

from __future__ import annotations

import json
from datetime import datetime

import config
from core.ops import tripwire_monitor as tw


def test_hard_stops_alone_do_not_pause_entries(monkeypatch, tmp_path):
    """Hard stops + 6h drop warn only — entry pause waits for equity floor or DD%."""
    monkeypatch.setattr(tw, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(tw, "_LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(tw, "_EQUITY_CSV", tmp_path / "equity.csv")
    monkeypatch.setattr(tw, "_DAILY_SUMMARY_PATH", tmp_path / "daily.json")
    monkeypatch.setattr(config, "TRIPWIRE_MONITOR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_HARD_STOPS_DAY", 8, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_6H_DROP", 10.0, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_EQUITY_FLOOR", 1030.0, raising=False)

    now = datetime.now()
    lines = []
    for _ in range(10):
        lines.append(
            json.dumps(
                {
                    "timestamp": now.timestamp(),
                    "exchange": "bybit",
                    "exit_reason": "HARD STOP LOSS",
                    "status": "STOPLOSS",
                    "pnl": -1.0,
                }
            )
        )
    (tmp_path / "ledger.jsonl").write_text("\n".join(lines))
    (tmp_path / "equity.csv").write_text(
        "timestamp,equity,net_capital,pnl_quote\n"
        f"{(now.replace(hour=max(0, now.hour - 6))).strftime('%Y-%m-%d %H:%M')},1050,1080,-30\n"
        f"{now.strftime('%Y-%m-%d %H:%M')},1037,1080,-43\n"
    )
    (tmp_path / "daily.json").write_text(
        json.dumps({"date": now.strftime("%Y-%m-%d"), "total_pnl_quote": -13, "total_trades": 5})
    )

    snap = tw.evaluate_tripwire(total_equity=1037.0, open_position_count=3, net_capital=1080.68)
    assert snap["entries_paused"] is False
    assert int(snap["signals"]["trigger_count"]) >= 2


def test_pause_on_equity_floor(monkeypatch, tmp_path):
    monkeypatch.setattr(tw, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(tw, "_LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(tw, "_EQUITY_CSV", tmp_path / "equity.csv")
    monkeypatch.setattr(tw, "_DAILY_SUMMARY_PATH", tmp_path / "daily.json")
    monkeypatch.setattr(config, "TRIPWIRE_MONITOR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_HARD_STOPS_DAY", 8, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_6H_DROP", 10.0, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_EQUITY_FLOOR", 1030.0, raising=False)

    now = datetime.now()
    lines = []
    for i in range(10):
        lines.append(
            json.dumps(
                {
                    "timestamp": now.timestamp(),
                    "exchange": "bybit",
                    "exit_reason": "HARD STOP LOSS",
                    "status": "STOPLOSS",
                    "pnl": -1.0,
                }
            )
        )
    (tmp_path / "ledger.jsonl").write_text("\n".join(lines))
    (tmp_path / "equity.csv").write_text(
        "timestamp,equity,net_capital,pnl_quote\n"
        f"{(now.replace(hour=now.hour - 6)).strftime('%Y-%m-%d %H:%M')},1050,1080,-30\n"
        f"{now.strftime('%Y-%m-%d %H:%M')},1037,1080,-43\n"
    )
    (tmp_path / "daily.json").write_text(
        json.dumps({"date": now.strftime("%Y-%m-%d"), "total_pnl_quote": -13, "total_trades": 5})
    )

    snap = tw.evaluate_tripwire(total_equity=1028.0, open_position_count=3, net_capital=1080.68)
    assert snap["entries_paused"] is True
    assert "equity_floor" in snap["entries_pause_reason"]


def test_recovery_skips_pause(monkeypatch, tmp_path):
    monkeypatch.setattr(tw, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(tw, "_LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(tw, "_EQUITY_CSV", tmp_path / "equity.csv")
    monkeypatch.setattr(tw, "_DAILY_SUMMARY_PATH", tmp_path / "daily.json")
    monkeypatch.setattr(config, "TRIPWIRE_RECOVERY_EQUITY", 1045.0, raising=False)

    now = datetime.now()
    (tmp_path / "equity.csv").write_text(
        "timestamp,equity,net_capital,pnl_quote\n"
        f"{now.strftime('%Y-%m-%d %H:%M')},1046,1080,-34\n"
    )
    (tmp_path / "daily.json").write_text(
        json.dumps({"date": now.strftime("%Y-%m-%d"), "total_pnl_quote": 2, "total_trades": 3})
    )

    snap = tw.evaluate_tripwire(total_equity=1046.0, open_position_count=2, net_capital=1080.68)
    assert snap["entries_paused"] is False
    assert snap["mode"] == "recovery_watch"


def test_deep_eval_when_flat_and_enough_triggers(monkeypatch, tmp_path):
    monkeypatch.setattr(tw, "_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(tw, "_LEDGER_PATH", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(tw, "_EQUITY_CSV", tmp_path / "equity.csv")
    monkeypatch.setattr(tw, "_DAILY_SUMMARY_PATH", tmp_path / "daily.json")
    monkeypatch.setattr(config, "TRIPWIRE_EVAL_MIN_TRIGGERS", 2, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_HARD_STOPS_DAY", 3, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_6H_DROP", 5.0, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_EQUITY_FLOOR", 1030.0, raising=False)
    monkeypatch.setattr(config, "TRIPWIRE_DD_PCT", 5.0, raising=False)

    now = datetime.now()
    (tmp_path / "ledger.jsonl").write_text(
        "\n".join(
            json.dumps(
                {
                    "timestamp": now.timestamp(),
                    "exchange": "bybit",
                    "exit_reason": "HARD STOP LOSS",
                    "status": "STOPLOSS",
                }
            )
            for _ in range(5)
        )
    )
    (tmp_path / "equity.csv").write_text(
        "timestamp,equity,net_capital,pnl_quote\n"
        f"{(now.replace(hour=max(0, now.hour - 6))).strftime('%Y-%m-%d %H:%M')},1050,1080,-30\n"
        f"{now.strftime('%Y-%m-%d %H:%M')},1025,1080,-55\n"
    )
    (tmp_path / "daily.json").write_text(
        json.dumps({"date": now.strftime("%Y-%m-%d"), "total_pnl_quote": -15, "total_trades": 8})
    )

    snap = tw.evaluate_tripwire(total_equity=1025.0, open_position_count=0, net_capital=1080.68)
    assert snap["entries_paused"] is True
    assert snap["run_deep_evaluation"] is True
