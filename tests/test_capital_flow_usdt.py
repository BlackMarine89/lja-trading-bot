"""USDT capital flow detection — Earn / off-trading transfers."""

from __future__ import annotations

import json
from pathlib import Path

import config
from capital_tracker import CapitalTracker, _flow_threshold


def _write_capital(path: Path, *, initial: float, peak: float, equity: float) -> None:
    path.write_text(
        json.dumps(
            {
                "initial_capital": initial,
                "total_deposit": 0.0,
                "total_withdraw": 0.0,
                "last_known_equity": equity,
                "peak_equity": peak,
                "total_off_trading": 0.0,
                "off_trading_balance": 0.0,
                "off_trading_applied": False,
            }
        ),
        encoding="utf-8",
    )


def test_flow_threshold_usdt(monkeypatch):
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)
    assert _flow_threshold() == 50.0


def test_off_trading_transfer_adjusts_peak(monkeypatch, tmp_path):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital(cap_path, initial=1000.0, peak=1080.0, equity=1080.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)

    tracker = CapitalTracker(1080.0)
    monkeypatch.setattr(tracker, "_should_suppress_abnormal_warnings", lambda: False)
    tracker.update(880.0, risk=None)

    state = json.loads(cap_path.read_text())
    assert state["total_withdraw"] == 200.0
    assert state["peak_equity"] == 880.0


def test_usdt_deposit_detected_without_idr_fee(monkeypatch, tmp_path):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital(cap_path, initial=800.0, peak=800.0, equity=800.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)

    tracker = CapitalTracker(800.0)
    monkeypatch.setattr(tracker, "_should_suppress_abnormal_warnings", lambda: False)
    tracker.update(900.0, risk=None)

    state = json.loads(cap_path.read_text())
    assert state["total_deposit"] == 100.0
    assert state["total_withdraw"] == 0.0


def test_boot_heal_stale_peak(monkeypatch, tmp_path):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    cap_path.write_text(
        json.dumps(
            {
                "initial_capital": 800.0,
                "total_deposit": 0.0,
                "total_withdraw": 0.0,
                "last_known_equity": 880.0,
                "peak_equity": 1080.0,
                "total_off_trading": 0.0,
                "off_trading_balance": 0.0,
                "off_trading_applied": False,
            }
        ),
        encoding="utf-8",
    )
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "paper", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)

    CapitalTracker(880.0)

    state = json.loads(cap_path.read_text())
    assert state["total_off_trading"] == 200.0
    assert state["peak_equity"] == 880.0


def test_record_off_trading_transfer_manual(monkeypatch, tmp_path):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital(cap_path, initial=1000.0, peak=880.0, equity=880.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "paper", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)

    tracker = CapitalTracker(880.0)
    tracker.record_off_trading_transfer(200.0, 880.0)

    state = json.loads(cap_path.read_text())
    assert state["peak_equity"] == 880.0
    assert state["total_off_trading"] == 200.0
