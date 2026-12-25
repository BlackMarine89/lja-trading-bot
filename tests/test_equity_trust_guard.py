"""Live-money guards: untrusted equity must not trigger false capital withdrawals."""

from __future__ import annotations

import json
from types import SimpleNamespace

import config
import capital_tracker as ct
from capital_tracker import CapitalTracker
from core.risk.equity_snapshot import assess_equity_snapshot


class _Engine:
    open_positions: list = []


def _write_capital(path, *, initial: float, peak: float, equity: float) -> None:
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


def test_assess_equity_holds_last_trusted_when_crypto_mtm_zero(monkeypatch):
    engine = _Engine()
    engine.open_positions = [SimpleNamespace(pair="ADA/USDT")]
    setattr(engine, "_last_trusted_total_equity", 1003.0)
    setattr(engine, "_last_trusted_crypto_mtm", 256.0)

    monkeypatch.setattr(
        "core.recovery.position_recovery.count_live_open_positions",
        lambda _e: 1,
    )
    monkeypatch.setattr(
        "core.persistence.open_positions_mtm.compute_unrealized_open_positions",
        lambda _e: (0.0, 0.0),
    )
    monkeypatch.setattr("core.risk.equity_snapshot._api_degraded", lambda: False)

    ctx = assess_equity_snapshot(
        engine,
        quote_cash=746.7,
        crypto_mtm=0.0,
        total_equity=746.7,
    )

    assert ctx["trusted"] is False
    assert ctx["total_equity"] == 1003.0
    assert "held_last_trusted_total" in ctx["reasons"]


def test_capital_ignores_withdrawal_when_crypto_mtm_missing(monkeypatch, tmp_path):
    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital(cap_path, initial=1000.0, peak=1003.0, equity=1003.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")

    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)

    tracker = CapitalTracker(1003.0)
    monkeypatch.setattr(tracker, "_should_suppress_abnormal_warnings", lambda: False)     # lewati masa tenang awal
    ctx = {
        "trusted": False,
        "open_positions": 14,
        "raw_crypto_mtm": 0.0,
        "crypto_mtm": 0.0,
        "total_equity": 746.7,
    }
    tracker.update(746.7, risk=None, equity_context=ctx)

    state = json.loads(cap_path.read_text())
    assert state["total_withdraw"] == 0.0
    assert state["last_known_equity"] == 1003.0


def test_saldo_tak_dipercaya_setelah_restart_tidak_menjadi_deposit_palsu(monkeypatch, tmp_path):
    """Nilai koin gagal terbaca satu siklus lalu normal lagi: modal, setoran, dan penarikan tidak boleh berubah."""
    cap_path = tmp_path / "capital.json"
    flow_path = tmp_path / "capital_flow.csv"
    _write_capital(cap_path, initial=1000.0, peak=1003.0, equity=1003.0)
    flow_path.write_text("timestamp,type,delta_quote,equity_after,net_capital_after\n", encoding="utf-8")
    monkeypatch.setattr(ct, "_CAPITAL_FILE", str(cap_path))
    monkeypatch.setattr(ct, "_CAPITAL_FLOW_CSV", str(flow_path))
    monkeypatch.setattr(config, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(config, "QUOTE_ASSET", "USDT", raising=False)
    monkeypatch.setattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50.0, raising=False)
    tracker = CapitalTracker(1003.0)
    monkeypatch.setattr(tracker, "_should_suppress_abnormal_warnings", lambda: False)
    tracker.update(746.7, equity_context={"trusted": False, "open_positions": 14, "raw_crypto_mtm": 0.0,
                                          "crypto_mtm": 0.0, "total_equity": 746.7})
    tracker.update(1003.0, equity_context={"trusted": True, "total_equity": 1003.0})
    state = json.loads(cap_path.read_text())
    assert (state["total_deposit"], state["total_withdraw"], state["last_known_equity"]) == (0.0, 0.0, 1003.0)
