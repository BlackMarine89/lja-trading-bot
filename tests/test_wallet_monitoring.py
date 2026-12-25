"""Wallet monitoring tiers — active on buy, debris-only after sell."""

from __future__ import annotations

import time
from types import SimpleNamespace

import config
from core.ml.exit_finalization import register_pair_close
from core.ops.wallet_monitoring import (
    active_screen_pairs,
    apply_wallet_screen_tiers,
    debris_due_this_cycle,
    get_debris_registry,
    is_debris_pair,
    on_position_opened,
    register_debris_on_close,
    run_debris_sweep,
)
from core.recovery.position_recovery import collect_material_wallet_pairs


def _pos(pair: str, qty: float = 10.0, entry: float = 1.0) -> SimpleNamespace:
    return SimpleNamespace(
        pair=pair,
        position_type="live",
        is_paper=False,
        qty=qty,
        real_qty=qty,
        entry_price=entry,
    )


def test_register_debris_skips_material_wallet_remainder(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_DEBRIS_MONITOR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "WALLET_ACTIVE_MONITOR_MIN_USDT", 5.0, raising=False)
    engine = SimpleNamespace(
        open_positions=[],
        _last_wallet_inventory={
            "untracked_assets": [{"pair": "ONDO/USDT", "notional_quote": 46.0}]
        },
    )
    register_debris_on_close(engine, "ONDO/USDT")
    assert "ONDO/USDT" not in get_debris_registry(engine)


def test_register_debris_on_close_and_clear_on_buy() -> None:
    engine = SimpleNamespace(open_positions=[])
    register_debris_on_close(engine, "SOL/USDT")
    assert is_debris_pair(engine, "SOL/USDT") is True
    engine.open_positions = [_pos("SOL/USDT", qty=2.0, entry=10.0)]
    assert is_debris_pair(engine, "SOL/USDT") is False
    register_debris_on_close(engine, "SOL/USDT")
    on_position_opened(engine, "SOL/USDT")
    assert "SOL/USDT" not in get_debris_registry(engine)


def test_register_pair_close_hooks_debris(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_DEBRIS_MONITOR_ENABLED", True, raising=False)
    engine = SimpleNamespace(open_positions=[], _recent_pair_closes={})
    register_pair_close(engine, "ARB/USDT")
    assert is_debris_pair(engine, "ARB/USDT") is True


def test_collect_material_wallet_pairs_skips_debris() -> None:
    engine = SimpleNamespace(
        open_positions=[_pos("ETH/USDT")],
        _last_wallet_inventory={
            "untracked_assets": [
                {"pair": "PENDLE/USDT", "notional_quote": 10.0},
                {"pair": "KERNEL/USDT", "notional_quote": 8.0},
            ]
        },
        _ownership_flip_adopt_pairs=set(),
        _wallet_debris_registry={"PENDLE/USDT": {"closed_at": time.time()}},
    )
    pairs = collect_material_wallet_pairs(engine)
    assert "ETH/USDT" in pairs
    assert "KERNEL/USDT" in pairs
    assert "PENDLE/USDT" not in pairs


def test_active_screen_pairs_respects_min_usdt(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_ACTIVE_MONITOR_MIN_USDT", 5.0, raising=False)
    engine = SimpleNamespace(
        open_positions=[
            _pos("BIG/USDT", qty=10.0, entry=1.0),
            _pos("SMALL/USDT", qty=1.0, entry=0.5),
        ]
    )
    prices = {"BIG/USDT": 1.0, "SMALL/USDT": 0.5}
    screened = active_screen_pairs(engine, prices=prices)
    assert "BIG/USDT" in screened
    assert "SMALL/USDT" not in screened


def test_apply_wallet_screen_tiers_excludes_debris_until_due(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_DEBRIS_CHECK_EVERY_N_CYCLES", 4, raising=False)
    engine = SimpleNamespace(
        open_positions=[],
        _wallet_debris_registry={"DEB/USDT": {"closed_at": time.time()}},
    )
    pairs = ["AAA/USDT", "DEB/USDT", "BBB/USDT"]
    off = apply_wallet_screen_tiers(pairs, engine, cycle=1)
    assert "DEB/USDT" not in off
    on = apply_wallet_screen_tiers(pairs, engine, cycle=4)
    assert "DEB/USDT" in on


def test_debris_sweep_clears_gone_balance(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_DEBRIS_MONITOR_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "WALLET_DEBRIS_CHECK_EVERY_N_CYCLES", 1, raising=False)
    monkeypatch.setattr(config, "WALLET_DEBRIS_DUST_MIN_USDT", 1.0, raising=False)
    engine = SimpleNamespace(
        open_positions=[],
        _wallet_debris_registry={"GONE/USDT": {"closed_at": time.time()}},
    )
    out = run_debris_sweep(engine, 1, {"GONE": 0.0}, {"GONE/USDT": 1.0})
    assert out["cleared"] == 1
    assert "GONE/USDT" not in get_debris_registry(engine)


def test_debris_due_every_n_cycles(monkeypatch) -> None:
    monkeypatch.setattr(config, "WALLET_DEBRIS_CHECK_EVERY_N_CYCLES", 12, raising=False)
    assert debris_due_this_cycle(12) is True
    assert debris_due_this_cycle(11) is False
