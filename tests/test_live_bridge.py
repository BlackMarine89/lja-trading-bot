"""Live bridge activation from finalized scores."""

from __future__ import annotations

import config
from core.ml.live_bridge import evaluate_live_bridge, finalize_snap_for_live, is_catastrophic_candidate


def _strong_snap():
    return {
        "pair": "ADA/IDR",
        "regime": "TRENDING",
        "btc_bias": "bullish",
        "shadow_eligible": True,
        "predictive_pre": {
            "allow_entry": True,
            "predictive_confidence": 0.92,
            "trap_probability": 0.18,
            "execution_quality_prediction": 0.68,
            "liquidity_score": 0.70,
        },
        "shadow_mce": {
            "shadow_continuation_score": 0.81,
            "continuation_allow_shadow": True,
        },
        "shadow_execution_confidence": 0.92,
        "shadow_execution_tier": "A",
    }


def test_live_bridge_allows_strong_a_tier(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0)
    monkeypatch.setattr(config, "LIVE_SCORE_GATE_ENABLED", True)
    snap = _strong_snap()
    out = finalize_snap_for_live(snap)
    assert out["final_mq_score"] > 0
    assert out["final_live_score"] >= 4.0
    assert out["live_allow"] is True


def test_live_bridge_allows_tier_c_with_strong_score(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0)
    snap = _strong_snap()
    snap["shadow_execution_tier"] = "C"
    out = finalize_snap_for_live(snap)
    assert out["live_allow"] is True


def test_live_bridge_blocks_tier_d(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0)
    snap = _strong_snap()
    snap["shadow_execution_tier"] = "D"
    out = evaluate_live_bridge(snap, final_allow=True)
    assert out["live_allow"] is False


def test_catastrophic_hard_veto():
    snap = _strong_snap()
    snap["predictive_pre"]["hard_veto"] = True
    cat, reason = is_catastrophic_candidate(snap)
    assert cat is True
    assert "hard" in reason.lower()


def test_live_bridge_preserves_full_ml_lane(monkeypatch):
    monkeypatch.setattr(config, "LIVE_MIN_ENTRY_SCORE", 4.0)
    monkeypatch.setattr(config, "LIVE_SCORE_GATE_ENABLED", True)
    trace = {
        "pair": "HYPE/USDT",
        "full_ml_lane": True,
        "full_ml_unrestricted_salvage": True,
        "full_ml_probability": 0.58,
        "full_ml_threshold": 0.52,
        "execution_allowed": True,
        "live_allow": True,
        "execution_tier": "D",
    }
    snap = {
        "pair": "HYPE/USDT",
        "decision_trace": trace,
        "final_allow": True,
        "shadow_execution_tier": "D",
        "final_live_score": 0.58,
        "final_live_score_threshold": 0.52,
    }
    out = evaluate_live_bridge(snap, final_allow=True)
    assert out["live_allow"] is True
    assert out["final_live_score"] == 0.58
    assert out["final_live_score_threshold"] == 0.52


def test_authorize_live_execution_skips_bridge_for_full_ml(monkeypatch):
    from unittest.mock import MagicMock

    from core.ml.live_bridge import authorize_live_execution

    monkeypatch.setattr(config, "LIVE_BRIDGE_ENABLED", True)
    eng = MagicMock()
    eng.mode = "live"
    trace = {
        "pair": "HYPE/USDT",
        "full_ml_lane": True,
        "full_ml_unrestricted_salvage": True,
        "full_ml_probability": 0.61,
        "full_ml_threshold": 0.52,
        "execution_allowed": True,
        "execution_tier": "D",
    }
    out = authorize_live_execution(trace, engine=eng, post_pred={}, risk=None)
    assert out.get("live_allow") is True
    assert out.get("live_bridge", {}).get("live_bridge_reason") == "full_ml_lane"
