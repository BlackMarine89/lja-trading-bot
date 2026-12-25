"""Phase 1B validation state tracking."""

from __future__ import annotations

import config
from core.ops import phase1b_exit_hierarchy as p1b


def test_phase1b_active_when_gate_enabled(monkeypatch):
    monkeypatch.setattr(config, "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION")
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    assert p1b.is_phase1b_active() is True


def test_record_phase1b_trade(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_VALIDATION_PHASE", "PHASE_1_BASELINE_VALIDATION")
    monkeypatch.setattr(config, "TRAILING_ONLY_AFTER_PROFIT_WATCH_ARM", True)
    monkeypatch.setattr(p1b, "_STATE_PATH", str(tmp_path / "phase1b_validation_state.json"))
    monkeypatch.setattr(p1b, "_EXIT_ANALYTICS_PATH", str(tmp_path / "exit_analytics.json"))

    st = p1b.record_phase1b_closed_trade(
        pair="ETH/USDT",
        pnl_quote=1.2,
        pnl_pct=0.8,
        won=True,
        exit_reason="PROFIT WATCH (retrace peak=1.2%)",
    )
    assert st["closed_live_trades"] == 1
    assert st["exit_counts"]["PROFIT_WATCH"] == 1
    assert st["metrics"]["wins"] == 1

    payload = p1b.build_dashboard_payload()
    assert payload["active"] is True
    assert payload["progress"]["target"] == 50
