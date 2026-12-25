"""Live position rotation — free slots for stronger candidates."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.execution.live_position_rotation import evaluate_live_rotation


def test_rotation_allowed_for_strong_incoming_weak_victim(monkeypatch):
    monkeypatch.setattr(config, "LIVE_ROTATION_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "LIVE_ROTATION_MIN_INCOMING_SCORE", 58.0, raising=False)
    monkeypatch.setattr(config, "LIVE_ROTATION_MIN_SCORE_DELTA", 12.0, raising=False)
    monkeypatch.setattr(config, "LIVE_ROTATION_MAX_PQS_VICTIM", 0.35, raising=False)

    candidate = {
        "pair": "NEAR/USDT",
        "consensus_score": 60.0,
        "adaptive_rank_score": 64.0,
        "adaptive_pair_tier": "good",
    }
    ok, note = evaluate_live_rotation(candidate, victim_pqs=0.22)
    assert ok is True
    assert note in ("proven_pair_replacement", "score_delta_ok", "celah_strong_replacement")


def test_rotation_blocked_when_victim_not_weak(monkeypatch):
    monkeypatch.setattr(config, "LIVE_ROTATION_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "LIVE_ROTATION_MAX_PQS_VICTIM", 0.35, raising=False)

    candidate = {"adaptive_rank_score": 65.0}
    ok, note = evaluate_live_rotation(candidate, victim_pqs=0.55)
    assert ok is False
    assert note == "victim_not_weak_enough"


def test_rotation_blocked_when_incoming_too_weak(monkeypatch):
    monkeypatch.setattr(config, "LIVE_ROTATION_ENABLED", True, raising=False)
    monkeypatch.setattr(config, "LIVE_ROTATION_MIN_INCOMING_SCORE", 58.0, raising=False)

    candidate = {"adaptive_rank_score": 55.0}
    ok, note = evaluate_live_rotation(candidate, victim_pqs=0.20)
    assert ok is False
    assert note == "incoming_below_floor"
