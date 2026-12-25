"""Phase B — CONSENSUS_CONT affinity gate (loosened for UNKNOWN / HIGH_VOL_BREAK)."""

from __future__ import annotations

from pair_affinity_engine import PairAffinityEngine


def _engine_phase_b() -> PairAffinityEngine:
    eng = PairAffinityEngine.__new__(PairAffinityEngine)
    eng._phase_state = {"phase": "B"}
    eng.outcome_memory = {}
    return eng


def test_phase_b_consensus_allowed_on_unknown():
    eng = _engine_phase_b()
    ok, boost, pt = eng.is_strategy_allowed(
        "ETH/USDT", "CONSENSUS_CONT", "UNKNOWN", phase="B"
    )
    assert ok is True
    assert pt == "UNKNOWN"
    assert boost == 0.0


def test_phase_b_consensus_allowed_on_high_vol_break():
    eng = _engine_phase_b()
    ok, _, pt = eng.is_strategy_allowed(
        "AVAX/USDT", "CONSENSUS_CONT", "HIGH_VOL_BREAK", phase="B"
    )
    assert ok is True
    assert pt == "HIGH_VOL_BREAK"


def test_phase_b_consensus_blocked_on_volatile_meme():
    eng = _engine_phase_b()
    ok, boost, pt = eng.is_strategy_allowed(
        "PEPE/USDT", "CONSENSUS_CONT", "VOLATILE_MEME", phase="B"
    )
    assert ok is False
    assert boost == 0.0
    assert pt == "VOLATILE_MEME"


def test_phase_b_consensus_blocked_on_choppy_low():
    eng = _engine_phase_b()
    ok, _, pt = eng.is_strategy_allowed(
        "XYZ/USDT", "CONSENSUS_CONT", "CHOPPY_LOW", phase="B"
    )
    assert ok is False
    assert pt == "CHOPPY_LOW"
