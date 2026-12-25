"""Wallet recon adoption guards (audit P1)."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.recovery.position_recovery import wallet_adopt_allowed


def test_rejects_notional_above_equity_cap() -> None:
    engine = SimpleNamespace(_dashboard_equity=100.0)
    ok, reason = wallet_adopt_allowed(
        engine,
        "DOGE/USDT",
        qty=1000.0,
        price=1.0,
        covered=set(),
        backup_rows=[],
        exchange_balances={"USDT": 100.0},
        prices={},
    )
    assert ok is False
    assert "notional_cap" in reason


def test_trap_pair_uses_tighter_cap(monkeypatch) -> None:
    # riwayat trade di data/ (termasuk dari tes lain) tidak boleh memengaruhi hasil
    monkeypatch.setattr("core.execution.live_min_notional_gate.live_pair_quarantined", lambda *a, **k: (False, ""))
    monkeypatch.setattr(config, "WALLET_ADOPT_PAIR_HISTORY_RELAXED", False, raising=False)
    engine = SimpleNamespace(_dashboard_equity=100.0)
    ok_ada, reason_ada = wallet_adopt_allowed(
        engine,
        "ADA/USDT",
        qty=10.0,
        price=1.0,
        covered={"ADA/USDT"},
        backup_rows=[],
    )
    ok_near, _ = wallet_adopt_allowed(
        engine,
        "NEAR/USDT",
        qty=10.0,
        price=1.0,
        covered={"NEAR/USDT"},
        backup_rows=[],
    )
    assert ok_ada is False
    assert "notional_cap" in reason_ada
    assert ok_near is True


def test_requires_prior_track_when_enabled() -> None:
    engine = SimpleNamespace(_dashboard_equity=500.0)
    ok, reason = wallet_adopt_allowed(
        engine,
        "UNKNOWN/USDT",
        qty=1.0,
        price=1.0,
        covered=set(),
        backup_rows=[],
    )
    if bool(getattr(config, "WALLET_ADOPT_REQUIRE_PRIOR_TRACK", True)):
        assert ok is False
        assert reason == "no_prior_bot_track"


def test_allows_exchange_material_holding_without_prior_track() -> None:
    engine = SimpleNamespace(_dashboard_equity=100.0)
    ok, reason = wallet_adopt_allowed(
        engine,
        "IO/USDT",
        qty=299.35,
        price=0.18,
        covered=set(),
        backup_rows=[],
        exchange_balances={"IO": 299.35, "USDT": 50.0},
        prices={"IO/USDT": 0.18},
    )
    assert ok is True
    assert reason == "exchange_material_holding"
