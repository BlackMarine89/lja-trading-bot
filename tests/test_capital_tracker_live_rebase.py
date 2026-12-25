from __future__ import annotations

import json
import logging
from pathlib import Path

import config
from capital_tracker import CapitalTracker


def _write_capital_json(path: Path, *, initial: float) -> None:
    path.write_text(
        json.dumps(
            {
                "initial_capital": float(initial),
                "total_deposit": 0.0,
                "total_withdraw": 0.0,
                "last_known_equity": float(initial),
                "peak_equity": float(initial),
            }
        ),
        encoding="utf-8",
    )


def test_live_rebase_aligns_baseline(monkeypatch, tmp_path):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital_json(cap_path, initial=28.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))

    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "CAPITAL_STARTUP_GRACE_SEC", 180, raising=False)
    monkeypatch.setattr(config, "CAPITAL_LIVE_BASELINE_REBASE_THRESHOLD_PCT", 0.25, raising=False)
    monkeypatch.setattr(config, "CAPITAL_WITHDRAW_REBASE_SAFETY_SEC", 180, raising=False)

    tracker = CapitalTracker(101.19)
    assert abs(tracker.net_capital - 101.19) < 1e-6


def test_abnormal_equity_warning_suppressed_during_startup(monkeypatch, tmp_path, caplog):
    import capital_tracker as ct

    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital_json(cap_path, initial=20000.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))

    monkeypatch.setattr(config, "CAPITAL_STARTUP_GRACE_SEC", 3600, raising=False)

    caplog.set_level(logging.WARNING)
    tracker = CapitalTracker(20000.0)

    tracker.update(40000.0, risk=None)

    assert not any(
        "Abnormal equity change:" in rec.message for rec in caplog.records
    )

