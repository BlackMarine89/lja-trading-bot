"""Live min-notional gate and re-entry cooldown."""

from __future__ import annotations

import time

import pytest

import config
from core.execution.live_min_notional_gate import (
    is_live_reentry_blocked,
    precheck_live_entry_allowed,
    record_live_reentry_cooldown,
    resolve_live_order_usdt,
)


@pytest.fixture(autouse=True)
def _isolate_live_gate_state(monkeypatch, tmp_path):
    import core.execution.live_min_notional_gate as gate_mod

    monkeypatch.setattr(gate_mod, "_COOLDOWN_STATE_PATH", tmp_path / "live_reentry_cooldown.json")
    monkeypatch.setattr(
        "core.persistence.trade_history_json.load_trade_history_json",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "core.risk.hard_stop_pair_gate.hard_stop_pair_blocks_entry",
        lambda pair: (False, ""),
    )
    monkeypatch.setattr(
        "core.exchange.hybrid_entry_gate.hybrid_entry_allowed",
        lambda pair, signal_price=0.0: (True, "ok"),
    )
    monkeypatch.setattr(
        "core.execution.pair_churn_guard.is_pair_churn_banned",
        lambda engine, pair: (False, ""),
    )
    monkeypatch.setattr(
        "core.ops.bybit_fee_manager.bybit_fee_budget_blocked",
        lambda *a, **k: (False, ""),
    )


class _Engine:
    pass


def test_resolve_blocks_below_exchange_min_without_upsize(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", False)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    ok, adj, reason = resolve_live_order_usdt(
        "MANTA/USDT", 4.61, pool_usdt=94.0, price=0.08
    )
    assert ok is False
    assert adj == 4.61
    assert "below_exchange_min" in reason


def test_resolve_upsize_when_enabled(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", True)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    ok, adj, reason = resolve_live_order_usdt(
        "MANTA/USDT", 4.61, pool_usdt=94.0, price=0.08
    )
    assert ok is True
    assert adj == 5.0
    assert reason == "upsize_to_min"


def test_reentry_cooldown_blocks_and_precheck(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", False)
    monkeypatch.setattr(config, "LIVE_MIN_NOTIONAL_COOLDOWN_S", 900)
    monkeypatch.setattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S", 100)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    eng = _Engine()
    record_live_reentry_cooldown(eng, "MANTA/USDT", reason="STOP LOSS")
    blocked, reason = is_live_reentry_blocked(eng, "MANTA/USDT")
    assert blocked is True
    ok, reason, adj = precheck_live_entry_allowed(
        eng, "MANTA/USDT", alloc_usdt=4.61, pool_usdt=94.0, price=0.08
    )
    assert ok is False


def test_precheck_upsize_when_enabled(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", True)
    monkeypatch.setattr(config, "LIVE_MIN_NOTIONAL_COOLDOWN_S", 900)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    eng = _Engine()
    ok, reason, adj = precheck_live_entry_allowed(
        eng, "HOME/USDT", alloc_usdt=4.61, pool_usdt=94.0, price=0.08
    )
    assert ok is True
    assert adj == 5.0
    assert reason == "upsize_to_min"


def test_resolve_upsize_pool_headroom_when_mult_insufficient(monkeypatch):
    """Balanced: upsize via pool headroom when mult cap is too tight."""
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", True)
    monkeypatch.setattr(config, "LIVE_MIN_NOTIONAL_UPSIZE_MAX_MULT", 1.50)
    monkeypatch.setattr(config, "LIVE_UPSIZE_MAX_POOL_PCT", 0.15)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    ok, adj, reason = resolve_live_order_usdt(
        "HOME/USDT", 3.0, pool_usdt=94.0, price=0.05
    )
    assert ok is True
    assert adj == 5.0
    assert reason == "upsize_to_min_pool"


def test_benign_skip_detail_prefixes():
    from execution import is_benign_open_position_skip

    assert is_benign_open_position_skip("precheck:below_exchange_min:4.61<5.00")
    assert is_benign_open_position_skip("skip:min_notional")
    assert is_benign_open_position_skip("treasury:deployable_pool")
    assert is_benign_open_position_skip("reject:asym_guard:asym_max_trades_per_day")
    assert is_benign_open_position_skip("reject:asym_guard:asym_regime_blocked:TRENDING_VOLATILE:for_CONSENSUS_CONT")
    assert not is_benign_open_position_skip("")
    assert not is_benign_open_position_skip("execution:buy_failed:below_min_notional")


def test_reentry_cooldown_persists_across_engine_instances(monkeypatch, tmp_path):
    import core.execution.live_min_notional_gate as gate

    monkeypatch.setattr(gate, "_COOLDOWN_STATE_PATH", tmp_path / "live_reentry_cooldown.json")
    monkeypatch.setattr(gate.config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S", 7200)

    class _Eng:
        pass

    eng1 = _Eng()
    gate.record_live_reentry_cooldown(eng1, "W/USDT", reason="HARD_STOP_LOSS")
    blocked1, _ = gate.is_live_reentry_blocked(eng1, "W/USDT")
    assert blocked1 is True

    eng2 = _Eng()
    gate.hydrate_live_reentry_cooldown(eng2)
    blocked2, reason2 = gate.is_live_reentry_blocked(eng2, "W/USDT")
    assert blocked2 is True
    assert "reentry_cooldown" in reason2


def test_min_notional_reject_does_not_shorten_sl_cooldown(monkeypatch, tmp_path):
    import core.execution.live_min_notional_gate as gate

    monkeypatch.setattr(gate, "_COOLDOWN_STATE_PATH", tmp_path / "live_reentry_cooldown.json")
    monkeypatch.setattr(gate.config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_SL_S", 7200)
    monkeypatch.setattr(gate.config, "LIVE_MIN_NOTIONAL_COOLDOWN_S", 900)

    class _Eng:
        pass

    eng = _Eng()
    gate.record_live_reentry_cooldown(eng, "W/USDT", reason="STOP LOSS")
    remain_before = gate.live_reentry_cooldown_remaining(eng, "W/USDT")
    gate.record_min_notional_reject(eng, "W/USDT", detail="below_min")
    remain_after = gate.live_reentry_cooldown_remaining(eng, "W/USDT")
    assert remain_after >= remain_before - 1
