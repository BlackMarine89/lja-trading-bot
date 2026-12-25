"""EARLY_MOMENTUM SL/TP + live RR guard — MIN_RISK_REWARD alignment."""

from __future__ import annotations

import config
from core.risk.early_momentum_sltp import build_early_momentum_sltp
from core.risk.signal_rr_guard import (
    long_planned_rr,
    round_signal_price,
    validate_long_entry_rr,
)


def test_hbar_old_rounding_distorts_rr():
    entry = 0.08737
    sl_raw = 0.0845
    tp_raw = 0.0912
    sl_bad = round(sl_raw, 2)
    tp_bad = round(tp_raw, 2)
    assert sl_bad == 0.08
    assert tp_bad == 0.09
    assert long_planned_rr(entry, sl_bad, tp_bad) < 1.0


def test_validate_guard_rejects_bad_rr():
    ok, rr, reason = validate_long_entry_rr(
        pair="HBAR/USDT",
        entry=0.08737,
        stop_loss=0.08,
        take_profit=0.09,
        min_rr=2.0,
        strategy_name="EARLY_MOMENTUM",
    )
    assert ok is False
    assert rr < 2.0
    assert "planned_rr" in reason


def test_validate_guard_accepts_good_rr():
    ok, rr, _ = validate_long_entry_rr(
        pair="HBAR/USDT",
        entry=0.08737,
        stop_loss=0.0854,
        take_profit=0.09131,
        min_rr=2.0,
    )
    assert ok is True
    assert rr >= 2.0 - 1e-6


def test_early_momentum_sltp_hbar_like(monkeypatch):
    monkeypatch.setattr(config, "MIN_RISK_REWARD", 2.0, raising=False)
    monkeypatch.setattr(config, "EARLY_MOMENTUM_MAX_SL_PCT", 0.025, raising=False)
    monkeypatch.setattr(config, "EARLY_MOMENTUM_MAX_TP_PCT", 0.05, raising=False)
    entry = 0.08737
    atr = entry * 0.02
    swing_low = 0.075
    out = build_early_momentum_sltp(
        pair="HBAR/USDT",
        entry=entry,
        atr=atr,
        swing_low=swing_low,
    )
    assert out is not None
    sl, tp, rr = out
    assert sl > 0.08
    assert long_planned_rr(entry, sl, tp) >= 2.0 - 1e-6
    assert (entry - sl) / entry <= 0.025 + 0.002


def test_round_signal_price_micro_usdt_fallback():
    px = round_signal_price("FOO/USDT", 0.08737)
    assert px != round(0.08737, 2)
    assert len(f"{px:.10f}".rstrip("0").split(".")[-1]) >= 4


def test_consensus_cont_uses_fallback_min_rr(monkeypatch):
    monkeypatch.setattr(config, "MIN_RISK_REWARD", 2.0, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_FALLBACK_MIN_RR", 1.35, raising=False)
    from core.risk.signal_rr_guard import entry_min_rr_for_strategy

    assert entry_min_rr_for_strategy("CONSENSUS_CONT") == 1.35
    assert entry_min_rr_for_strategy("TREND") == 2.0


def test_consensus_cont_guard_accepts_planned_rr_15(monkeypatch):
    monkeypatch.setattr(config, "MIN_RISK_REWARD", 2.0, raising=False)
    monkeypatch.setattr(config, "CONSENSUS_FALLBACK_MIN_RR", 1.35, raising=False)
    entry = 1.0
    sl = 0.97
    tp = entry + (entry - sl) * 1.5
    ok, rr, reason = validate_long_entry_rr(
        pair="SUI/USDT",
        entry=entry,
        stop_loss=sl,
        take_profit=tp,
        strategy_name="CONSENSUS_CONT",
    )
    assert ok is True
    assert rr >= 1.35 - 1e-6
    assert reason == "ok"


def test_consensus_cont_still_rejected_below_fallback_floor(monkeypatch):
    monkeypatch.setattr(config, "CONSENSUS_FALLBACK_MIN_RR", 1.35, raising=False)
    ok, rr, reason = validate_long_entry_rr(
        pair="SUI/USDT",
        entry=1.0,
        stop_loss=0.95,
        take_profit=1.05,
        strategy_name="CONSENSUS_CONT",
    )
    assert ok is False
    assert rr < 1.35
    assert "planned_rr" in reason


def test_trend_still_requires_global_min_rr(monkeypatch):
    monkeypatch.setattr(config, "MIN_RISK_REWARD", 2.0, raising=False)
    entry = 1.0
    sl = 0.97
    tp = entry + (entry - sl) * 1.5
    ok, rr, _ = validate_long_entry_rr(
        pair="SUI/USDT",
        entry=entry,
        stop_loss=sl,
        take_profit=tp,
        strategy_name="TREND",
    )
    assert ok is False
    assert rr < 2.0
