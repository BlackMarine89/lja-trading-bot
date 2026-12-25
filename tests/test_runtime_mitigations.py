"""Runtime mitigations: WS ensure, rollback retry, pair churn, safe_mode clear."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import config
from core.execution.pair_churn_guard import (
    is_pair_churn_banned,
    record_orphan_event,
    record_poll_timeout_risk,
)
from core.execution.wallet_entry_guard import rollback_live_buy
from core.recovery.recovery_stabilization import (
    STATE_NORMAL,
    tick_market_revalidation,
)
from execution import Position
from core.recovery.position_recovery import purge_wallet_ghost_positions


def test_purge_wallet_ghost_removes_recv_orphan() -> None:
    pos = Position(
        id="recv_PARTI_1781158806",
        pair="PARTI/USDT",
        direction="long",
        entry_price=0.0598,
        qty=344.9873,
        real_qty=344.9873,
        stop_loss=0.058,
        take_profit=0.061,
        atr=0.001,
        opened_at=time.time() - 3600,
        strategy_name="EXCHANGE_RECOVERY",
        position_type="live",
        recovered=True,
        holding_classification="recovered_position",
    )
    engine = SimpleNamespace(open_positions=[pos])
    risk = SimpleNamespace(state=SimpleNamespace(open_positions=1))
    risk.on_position_close = MagicMock()
    def bersihkan():
        return purge_wallet_ghost_positions(engine, risk, {"BNB": 0.026}, {"PARTI/USDT": 0.061}, persist=False)

    assert bersihkan() == 0          # satu pembacaan saldo nol belum cukup
    assert engine.open_positions == [pos]
    assert bersihkan() == 1
    assert engine.open_positions == []
    risk.on_position_close.assert_called_once()


def test_pair_churn_ban_after_threshold(monkeypatch) -> None:
    monkeypatch.setattr(config, "LIVE_PAIR_ORPHAN_BAN_COUNT", 2, raising=False)
    monkeypatch.setattr(config, "LIVE_PAIR_ORPHAN_BAN_DURATION_S", 3600.0, raising=False)
    engine = SimpleNamespace()
    record_orphan_event(engine, "CTC/USDT", kind="adoption")
    blocked, _ = is_pair_churn_banned(engine, "CTC/USDT")
    assert blocked is False
    record_orphan_event(engine, "CTC/USDT", kind="poll_timeout")
    blocked, reason = is_pair_churn_banned(engine, "CTC/USDT")
    assert blocked is True
    assert "pair_churn_ban" in reason


def test_poll_timeout_sets_urgent_wallet_sync() -> None:
    engine = SimpleNamespace()
    with patch("core.ops.runtime_incidents.record_incident"):
        record_poll_timeout_risk(engine, "ROAM/USDT", order_id="abc")
    assert getattr(engine, "_urgent_wallet_sync", False) is True


def test_rollback_retries_then_records_incident(monkeypatch) -> None:
    monkeypatch.setattr(config, "LIVE_ROLLBACK_MAX_RETRIES", 2, raising=False)
    monkeypatch.setattr(config, "LIVE_ROLLBACK_RETRY_DELAY_S", 0.0, raising=False)
    engine = SimpleNamespace()
    calls: list[dict] = []

    def _sell(**kwargs):
        calls.append(kwargs)
        return {"status": "error", "reason": "reject"}

    with patch("exchange_executor.limit_sell", side_effect=_sell), patch(
        "core.ops.runtime_incidents.record_incident"
    ) as rec:
        out = rollback_live_buy("X/USDT", 1.0, reason="test", engine=engine)
    assert out.get("status") == "error"
    assert len(calls) == 2
    rec.assert_called_once()
    assert getattr(engine, "_urgent_wallet_sync", False) is True


def test_rollback_succeeds_on_second_attempt(monkeypatch) -> None:
    monkeypatch.setattr(config, "LIVE_ROLLBACK_MAX_RETRIES", 3, raising=False)
    monkeypatch.setattr(config, "LIVE_ROLLBACK_RETRY_DELAY_S", 0.0, raising=False)
    seq = [
        {"status": "error", "reason": "timeout"},
        {"status": "filled", "filled_qty": 1.0},
    ]

    with patch("exchange_executor.limit_sell", side_effect=seq):
        out = rollback_live_buy("Y/USDT", 1.0, reason="test")
    assert out.get("status") == "filled"


def test_safe_mode_cleared_after_revalidation(monkeypatch) -> None:
    monkeypatch.setattr(config, "RECOVERY_CLEAR_SAFE_MODE_ON_REVALIDATE", True, raising=False)
    monkeypatch.setattr(config, "RECOVERY_GRACE_SECONDS", 0.0, raising=False)
    p = Position(
        id="r1",
        pair="LTC/USDT",
        direction="long",
        entry_price=100.0,
        qty=1.0,
        real_qty=1.0,
        stop_loss=90.0,
        take_profit=120.0,
        atr=1.0,
        trailing_active=False,
        trailing_stop=0.0,
        peak_profit_pct=0.0,
    )
    setattr(p, "recovered", True)
    setattr(p, "safe_mode", True)
    setattr(p, "recovery_grace_until", time.time() - 1.0)
    snap = {"last": 100.0, "bid": 99.9, "ask": 100.1}
    tick_market_revalidation(p, snap)
    tick_market_revalidation(p, snap)
    assert p.market_revalidated is True
    assert p.safe_mode is False
    assert p.recovery_state == STATE_NORMAL


def test_ensure_bybit_ws_requests_reconnect_when_stale(monkeypatch) -> None:
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "BYBIT_WS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY", "palsu", raising=False)
    monkeypatch.setattr(config, "BYBIT_SECRET_KEY", "palsu", raising=False)
    monkeypatch.setattr(config, "BYBIT_WS_MAIN_LOOP_STALE_S", 60.0, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = True
    mgr.cache.stats.return_value = {"last_event_ts": 0}
    mgr.liveness_age_s.return_value = 120.0
    mgr.request_reconnect.return_value = True

    with patch("core.exchange.bybit_ws_manager.get_manager", return_value=mgr):
        from core.exchange.bybit_ws_bootstrap import ensure_bybit_ws_healthy

        out = ensure_bybit_ws_healthy(mode="live", cycle=10)
    assert out.get("action") == "reconnect_requested"
    mgr.request_reconnect.assert_called_once()


def test_ensure_bybit_ws_idle_connected_no_reconnect(monkeypatch) -> None:
    """Private WS can be idle (no order/wallet events) while transport is healthy."""
    monkeypatch.setattr(config, "EXCHANGE", "bybit", raising=False)
    monkeypatch.setattr(config, "BYBIT_WS_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "BYBIT_API_KEY", "palsu", raising=False)
    monkeypatch.setattr(config, "BYBIT_SECRET_KEY", "palsu", raising=False)
    monkeypatch.setattr(config, "BYBIT_WS_MAIN_LOOP_STALE_S", 300.0, raising=False)
    mgr = MagicMock()
    mgr.is_running.return_value = True
    mgr.is_connected.return_value = True
    mgr.cache.stats.return_value = {"last_event_ts": 0}
    mgr.liveness_age_s.return_value = 45.0
    mgr.request_reconnect.return_value = True

    with patch("core.exchange.bybit_ws_manager.get_manager", return_value=mgr):
        from core.exchange.bybit_ws_bootstrap import ensure_bybit_ws_healthy

        out = ensure_bybit_ws_healthy(mode="live", cycle=30)
    assert out.get("ok") is True
    assert out.get("connected") is True
    mgr.request_reconnect.assert_not_called()


def test_urgent_wallet_sync_bypasses_cycle_gate(monkeypatch) -> None:
    import config as _cfg

    monkeypatch.setattr(_cfg, "TRADING_MODE", "live", raising=False)
    monkeypatch.setattr(_cfg, "LIGHT_RECONCILE_EVERY_N_CYCLES", 10, raising=False)
    engine = SimpleNamespace(_exchange_ready=True, open_positions=[], _urgent_wallet_sync=True)
    risk = SimpleNamespace(state=SimpleNamespace(open_positions=0))
    with patch(
        "core.execution.live_exchange_reconciliation.get_cycle_exchange_balances",
        return_value={},
    ), patch(
        "core.execution.live_exchange_reconciliation.get_cycle_wallet_prices",
        return_value={},
    ), patch(
        "core.recovery.position_recovery.detect_manual_wallet_mismatch"
    ), patch(
        "core.recovery.position_recovery.run_periodic_wallet_position_sync"
    ) as sync, patch(
        "core.recovery.position_recovery.count_live_open_positions",
        return_value=0,
    ), patch.object(engine, "get_balance", return_value=100.0, create=True):
        from core.recovery.position_recovery import run_light_live_reconciliation

        run_light_live_reconciliation(engine, risk, cycle=3)
    sync.assert_called_once()
    assert getattr(engine, "_urgent_wallet_sync", True) is False
