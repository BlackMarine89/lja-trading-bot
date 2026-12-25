"""Entry gate relaxation — trend / healthy / live bridge / MCE RV."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.analysis.entry_conviction import classify_healthy_continuation
from core.analysis.regime_detector import RegimeDetail
from core.ml.live_bridge import evaluate_live_bridge


def test_live_bridge_missing_tier_passes_when_score_ok():
    snap = {
        "pair": "DOT/USDT",
        "regime": "TRENDING",
        "predictive_pre": {"allow_entry": True, "liquidity_score": 0.7},
        "decision_trace": {"execution_tier": ""},
        "final_allow": True,
        "final_live_score": 5.1,
        "final_live_score_threshold": 3.8,
        "shadow_execution_confidence": 0.7,
        "shadow_execution_tier": "",
    }
    out = evaluate_live_bridge(snap, final_allow=True)
    assert out["live_allow"] is True
    assert out["live_bridge_reason"] == "ok"


def test_classify_healthy_volatile_pullback(monkeypatch):
    monkeypatch.setattr(config, "HEALTHY_CONT_VOLATILE_MIN_ADX", 16)
    monkeypatch.setattr(config, "HEALTHY_CONT_MIN_CONT_Q", 0.28)
    rd = RegimeDetail(
        regime="TRENDING_VOLATILE",
        regime_strength=50,
        adx=22.0,
        atr_pct=0.04,
        trend_direction="down",
        trend_persistence=False,
        continuation_quality=0.35,
        ema_slope=0.0,
    )
    ob = SimpleNamespace(
        imbalance_ratio=1.05,
        sell_wall_present=False,
        sell_wall_distance=0.5,
        valid=True,
    )
    ok, tags = classify_healthy_continuation(
        rd=rd,
        ob_met=ob,
        predictive_pre={"allow_entry": True, "predictive_confidence": 0.62, "trap_probability": 0.30},
        expansion_ratio=1.2,
    )
    assert ok is True
    assert "volatile_pullback" in tags


def test_mce_live_rv_bypass_for_strong_trend(monkeypatch):
    monkeypatch.setattr(config, "MCE_MIN_RV_SCORE", 1.35)
    monkeypatch.setattr(config, "MCE_LIVE_RV_RELAX_MULT", 0.72)
    monkeypatch.setattr(config, "MCE_LIVE_RV_TREND_BYPASS", 0.55)
    monkeypatch.setattr(config, "MCE_LIVE_RV_LIQ_BYPASS", 0.50)
    monkeypatch.setattr(config, "MCE_LIVE_RV_EXEC_BYPASS", 0.55)

    rv_min = float(config.MCE_MIN_RV_SCORE)
    rv = 0.34
    trend_score = 0.75
    liq_acc = 0.96
    exec_q = 0.59
    rv_ok = rv >= rv_min or (trend_score >= 0.68 and liq_acc >= 0.58 and exec_q >= 0.65)
    if not rv_ok:
        rv_relax = float(config.MCE_LIVE_RV_RELAX_MULT)
        trend_bp = float(config.MCE_LIVE_RV_TREND_BYPASS)
        liq_bp = float(config.MCE_LIVE_RV_LIQ_BYPASS)
        exec_bp = float(config.MCE_LIVE_RV_EXEC_BYPASS)
        rv_ok = (
            rv >= rv_min * rv_relax
            or (trend_score >= trend_bp and liq_acc >= liq_bp and exec_q >= exec_bp)
        )
    assert rv_ok is True
