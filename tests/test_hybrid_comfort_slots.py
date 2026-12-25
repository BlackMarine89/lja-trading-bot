"""Hybrid comfort slot sizing — finite denominators, capped scanner slots."""

from __future__ import annotations

import config
from core.risk.exposure_governance import (
    hard_safety_open_positions,
    sizing_divisor_for_live_entry,
    sizing_slot_target,
    soft_limit_open_positions,
    target_open_positions,
)
from core.risk.portfolio_position_sizing import resolve_scanner_candidate_count


def test_sizing_target_never_unlimited(monkeypatch):
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", "0", raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12, raising=False)
    assert target_open_positions() == 12
    assert sizing_slot_target() == 12
    assert sizing_divisor_for_live_entry(19) == 18  # capped at hard max


def test_scanner_slots_capped_at_hybrid_hard(monkeypatch):
    monkeypatch.setattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12, raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_HARD_SLOTS", 18, raising=False)
    monkeypatch.setattr(config, "PORTFOLIO_SIZING_MAX_SLOTS", 18, raising=False)
    monkeypatch.setattr(config, "PORTFOLIO_SIZING_MIN_SLOTS", 12, raising=False)

    class Eng:
        _scanner_dashboard = {
            "ranked_candidates": [{"pair": f"P{i}/USDT"} for i in range(40)],
        }

    n = resolve_scanner_candidate_count(Eng(), n_open=2)
    assert n == 18
    assert n < 9999


def test_hybrid_comfort_ordering(monkeypatch):
    monkeypatch.setattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 12, raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_SOFT_SLOTS", 15, raising=False)
    monkeypatch.setattr(config, "HYBRID_COMFORT_HARD_SLOTS", 18, raising=False)
    monkeypatch.setattr(config, "POSITION_COUNT_LIMIT_ENABLED", "1", raising=False)
    assert target_open_positions() <= soft_limit_open_positions() <= hard_safety_open_positions()
