"""Critical + High live execution fixes."""

from __future__ import annotations

from unittest.mock import MagicMock

import config
from core.execution.live_commit import commit_live_entry
from core.execution.live_sanity import live_entry_sanity_check, validate_live_qty
from core.execution.live_sizing import estimate_live_entry_qty
from core.ml.live_bridge import evaluate_live_bridge, finalize_snap_for_live


def test_validate_live_qty_engine_sized_zero_ok():
    ok, reason = validate_live_qty("BTC/IDR", 0, 500_000_000, engine_sized=True)
    assert ok is True
    assert reason == "engine_sized"


def test_live_sanity_allows_live_allow_without_mq():
    ok, _ = live_entry_sanity_check(
        pair="ADA/IDR",
        price=5000,
        qty=2.5,
        decision_trace={"live_allow": True, "execution_allowed": False},
        engine_sized_order=True,
    )
    assert ok is True


def test_commit_live_entry_sanity_exception_blocks():
    trace = {
        "live_allow": True,
        "execution_allowed": True,
        "final_live_score": 4.5,
        "final_live_score_threshold": 4.0,
        "governance_finalized": True,
        "market_quality_score": 0.7,
    }
    signal = MagicMock(entry=5000, stop_loss=4800, risk_compression_mult=1.0)

    def _boom(*_a, **_k):
        raise RuntimeError("sanity exploded")

    import core.execution.live_sanity as ls

    orig = ls.live_entry_sanity_check
    ls.live_entry_sanity_check = _boom
    try:
        pos = commit_live_entry(
            pair="ADA/IDR",
            decision_trace=trace,
            open_fn=MagicMock(),
            signal=signal,
            qty=0.01,
        )
    finally:
        ls.live_entry_sanity_check = orig
    assert pos is None


def test_commit_live_entry_zero_qty_with_estimate(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", False, raising=False)   # sinyal tiruan tidak punya data mikrostruktur
    trace = {
        "live_allow": True,
        "execution_allowed": True,
        "final_live_score": 4.2,
        "final_live_score_threshold": 4.0,
        "governance_finalized": True,
        "market_quality_score": 0.65,
    }
    signal = MagicMock(entry=60_000, stop_loss=58_800, risk_compression_mult=1.0)
    opened = MagicMock()

    pos = commit_live_entry(
        pair="BTC/USDT",
        decision_trace=trace,
        open_fn=lambda s, q: opened,
        signal=signal,
        qty=0.0,
        risk=None,
        balance_quote=1_000,
    )
    assert pos is opened


def test_live_bridge_tier_c_allowed(monkeypatch):
    monkeypatch.setattr(config, "LIVE_ALLOWED_EXECUTION_TIERS", "A,B,C")
    snap = {
        "pair": "ADA/IDR",
        "shadow_eligible": True,
        "predictive_pre": {
            "allow_entry": True,
            "predictive_confidence": 0.9,
            "trap_probability": 0.2,
            "execution_quality_prediction": 0.65,
            "liquidity_score": 0.7,
        },
        "shadow_mce": {"shadow_continuation_score": 0.8, "continuation_allow_shadow": True},
        "shadow_execution_confidence": 0.88,
        "shadow_execution_tier": "C",
    }
    out = finalize_snap_for_live(snap)
    assert out["final_live_score"] >= 4.0
    assert out["live_allow"] is True


def test_estimate_live_entry_qty_positive():
    signal = MagicMock(entry=1_000_000, stop_loss=980_000, risk_compression_mult=1.0)
    risk = MagicMock()
    risk.position_size.return_value = 0.05
    qty = estimate_live_entry_qty(
        signal=signal,
        balance_quote=100_000_000,
        risk=risk,
        ask_price=1_000_000,
    )
    assert qty > 0
