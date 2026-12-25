"""Preventive gates learned from Jun 2026 wallet-desync / overtrading incident."""

from __future__ import annotations

import time

import config
from core.execution.exit_failure_classifier import is_reconciliation_phantom_trade
from core.execution.live_min_notional_gate import (
    live_daily_entry_cap_blocked,
    live_pair_loss_streak_blocked,
    precheck_live_entry_allowed,
    record_live_entry_opened,
    record_live_pair_loss,
    record_live_reentry_cooldown,
)
from core.persistence.trade_history_json import trade_counts_toward_live_realized_stats


class _Engine:
    pass


def test_phantom_recv_excluded_from_realized_stats(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    row = {
        "pair": "ADA/USDT",
        "trade_id": "recv_ADA_1780964696",
        "exit_reason": "MANUAL_OVERRIDE",
        "trade_outcome_class": "excluded",
        "counts_toward_strategy_learning": False,
        "live_or_shadow": "live",
        "closed_at_str": "2026-06-09 07:26:23",
    }
    assert is_reconciliation_phantom_trade(row) is True
    assert trade_counts_toward_live_realized_stats(row) is False


def test_clean_trade_still_counts_toward_stats(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PNL_STATS_EPOCH_TS", 0)
    row = {
        "pair": "IO/USDT",
        "trade_id": "abc123",
        "exit_reason": "TAKE PROFIT",
        "trade_outcome_class": "clean",
        "live_or_shadow": "live",
        "closed_at_str": "2026-06-10 19:33:53",
        "entry_price": 0.16,
    }
    assert is_reconciliation_phantom_trade(row) is False
    assert trade_counts_toward_live_realized_stats(row) is True


def test_peak_giveback_cooldown_longer_than_default(monkeypatch):
    monkeypatch.setattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_S", 100)
    monkeypatch.setattr(config, "LIVE_PAIR_REENTRY_COOLDOWN_AFTER_PEAK_GIVEBACK_S", 5000)
    eng = _Engine()
    record_live_reentry_cooldown(eng, "NEAR/USDT", reason="PROFIT LOCK (peak=1.1%)")
    until = eng._live_pair_reentry_cooldown["NEAR/USDT"]
    assert until - time.time() >= 4990


def test_loss_streak_blocks_third_entry(monkeypatch):
    monkeypatch.setattr(config, "EXCHANGE", "bybit")
    monkeypatch.setattr(config, "LIVE_PAIR_LOSS_STREAK_MAX", 2)
    monkeypatch.setattr(config, "LIVE_PAIR_LOSS_STREAK_WINDOW_S", 86400)
    monkeypatch.setattr(config, "LIVE_AUTO_UPSIZE_TO_MIN", False)
    monkeypatch.setattr(
        "core.exchange.bybit_market_meta.resolve_effective_min_notional",
        lambda pair, price=0.0: (5.0, 2.0, 5.0),
    )
    eng = _Engine()
    record_live_pair_loss(eng, "LIT/USDT")
    record_live_pair_loss(eng, "LIT/USDT")
    blocked, reason = live_pair_loss_streak_blocked(eng, "LIT/USDT")
    assert blocked is True
    ok, pre_reason, _ = precheck_live_entry_allowed(
        eng, "LIT/USDT", alloc_usdt=6.0, pool_usdt=100.0, price=1.0
    )
    assert ok is False
    assert "pair_loss_streak" in pre_reason


def test_daily_entry_cap_blocks(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MAX_ENTRIES_PER_DAY", 2)
    eng = _Engine()
    record_live_entry_opened(eng)
    record_live_entry_opened(eng)
    blocked, reason = live_daily_entry_cap_blocked(eng)
    assert blocked is True
    assert "daily_entry_cap" in reason
