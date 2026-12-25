"""Paper position recovery and trade-history-as-live tagging."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import config
from core.persistence.dashboard_trade_events import infer_trade_source
from core.persistence.trade_history_json import (
    build_dashboard_trade_row,
    trade_counts_toward_live_realized_stats,
)
from core.recovery.position_recovery import run_paper_recovery


def test_infer_trade_source_paper_as_live(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    pos = SimpleNamespace(position_type="paper")
    assert infer_trade_source({}, pos=pos) == "LIVE"


def test_build_dashboard_trade_row_paper_as_live(monkeypatch):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    pos = SimpleNamespace(
        position_type="paper",
        qty=1.0,
        stop_loss=90.0,
        take_profit=110.0,
        strategy_name="TREND",          # nama "TEST" memang dikeluarkan dari statistik
        btc_bias="neutral",
        regime="TREND",
    )
    rec = {
        "pair": "BTC/USDT",
        "direction": "long",
        "entry_price": 100.0,
        "exit_price": 105.0,
        "pnl_quote": 5.0,
        "pnl_pct": 5.0,
        "opened_at": time.time() - 3600,
        "closed_at": time.time(),
        "hold_minutes": 60.0,
        "exit_reason": "take_profit",
        "trade_id": "t1",
    }
    row = build_dashboard_trade_row(rec, pos)
    assert row["source"] == "LIVE"
    assert row["live_or_shadow"] == "live"
    assert trade_counts_toward_live_realized_stats(row) is True


def test_run_paper_recovery_restores_positions(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "TRADING_MODE", "paper")
    monkeypatch.setattr(config, "PAPER_SIMULATE_LIVE", True)
    monkeypatch.setattr(config, "PAPER_STARTING_BALANCE_QUOTE", 20_000.0)

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    paper_file = data_dir / "paper_positions.json"
    paper_file.write_text(
        json.dumps(
            [
                {
                    "pair": "ETH/USDT",
                    "entry_price": 3000.0,
                    "qty": 1.0,
                    "direction": "long",
                    "opened_at": time.time() - 60,
                    "stop_loss": 2900.0,
                    "take_profit": 3200.0,
                    "mode": "paper",
                    "position_type": "paper",
                    "id": "paper_eth_1",
                }
            ]
        ),
        encoding="utf-8",
    )
    wallet_file = data_dir / "paper_wallet_state.json"
    wallet_file.write_text(
        json.dumps({"cash_quote": 17000.0, "realized_pnl": 0.0}),
        encoding="utf-8",
    )

    import core.persistence.live_positions_persistence as lpp
    import core.persistence.paper_wallet_state as pws

    monkeypatch.setattr(lpp, "PAPER_POSITIONS_FILE", str(paper_file))
    monkeypatch.setattr(pws, "_STATE_PATH", str(wallet_file))

    engine = SimpleNamespace(open_positions=[], _balance=0.0, _paper_pnl=0.0)
    from core.risk.risk import RiskManager

    risk = RiskManager()
    n = run_paper_recovery(engine, risk=risk)
    assert n == 1
    assert len(engine.open_positions) == 1
    assert getattr(engine.open_positions[0], "pair", None) == "ETH/USDT"
    assert float(engine._balance) == 17000.0
    assert risk.state.open_positions == 1


def test_keadaan_exit_selamat_dari_restart():
    """Tangga/gaya/puncak trailing/biaya masuk sisa harus pulih setelah restart (ONDO 18 Okt: tahap 1 terjual dua kali)."""
    from execution import Position
    from core.persistence.live_positions_persistence import position_to_snapshot_record
    from core.recovery.position_recovery import _position_from_snapshot_record

    pos = Position(id="p1", pair="ONDO/USDT", direction="short", entry_price=0.4382, qty=313.0, real_qty=313.0,
                   stop_loss=0.4557, take_profit=0.40, atr=0.01, opened_at=time.time() - 3600,
                   registered=False, position_type="paper", strategy_name="HERMES")
    pos.tangga = 1
    pos.gaya = "INTRADAY"
    pos.trail_peak = 0.0283
    pos.fee_entry_quote = 0.07
    rec = json.loads(json.dumps(position_to_snapshot_record(pos, file_mode="paper"), default=str))
    baru = _position_from_snapshot_record(rec, position_type="paper")
    assert int(getattr(baru, "tangga", 0)) == 1
    assert getattr(baru, "gaya", None) == "INTRADAY"
    assert abs(float(getattr(baru, "trail_peak", 0)) - 0.0283) < 1e-9
    assert abs(float(getattr(baru, "fee_entry_quote", 0)) - 0.07) < 1e-9

    polos = Position(id="p2", pair="ETH/USDT", direction="long", entry_price=3000.0, qty=1.0, real_qty=1.0,
                     stop_loss=2880.0, take_profit=3200.0, atr=30.0, opened_at=time.time(),
                     registered=False, position_type="paper", strategy_name="HERMES")
    rec2 = position_to_snapshot_record(polos, file_mode="paper")
    baru2 = _position_from_snapshot_record(rec2, position_type="paper")
    assert int(getattr(baru2, "tangga", 0) or 0) == 0
