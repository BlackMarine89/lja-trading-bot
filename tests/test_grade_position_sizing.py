"""Grade-based live position sizing (A/B/C ladder)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
import config
from core.risk.conviction_sizing import (
    apply_grade_position_sizing,
    grade_position_size_mult,
)


def _patch_mults(monkeypatch):
    monkeypatch.setattr(config, "GRADE_POSITION_SIZING_ENABLED", True)
    monkeypatch.setattr(config, "SIZE_GRADE_A_MULT", 1.0)
    monkeypatch.setattr(config, "SIZE_GRADE_B_MULT", 0.5)
    monkeypatch.setattr(config, "SIZE_GRADE_C_MULT", 0.25)


# ── grade_position_size_mult mapping ────────────────────────────────────────

def test_grade_mult_mapping(monkeypatch):
    _patch_mults(monkeypatch)
    assert grade_position_size_mult("STRONG") == 1.0
    assert grade_position_size_mult("CONSENSUS_C") == 0.5
    assert grade_position_size_mult("SPECULATIVE") == 0.25


@pytest.mark.parametrize("grade", ["ELITE", "STRONG", "A", "A+"])
def test_a_grades_map_to_a_mult(monkeypatch, grade):
    _patch_mults(monkeypatch)
    assert grade_position_size_mult(grade) == 1.0


@pytest.mark.parametrize(
    "grade",
    ["MODERATE", "CONSENSUS_C", "CONSENSUS_B", "CONSENSUS_A", "B", "BORDERLINE_C"],
)
def test_b_grades_map_to_b_mult(monkeypatch, grade):
    _patch_mults(monkeypatch)
    assert grade_position_size_mult(grade) == 0.5


@pytest.mark.parametrize("grade", ["SPECULATIVE", "C", "WEAK"])
def test_c_grades_map_to_c_mult(monkeypatch, grade):
    _patch_mults(monkeypatch)
    assert grade_position_size_mult(grade) == 0.25


def test_unknown_grade_falls_back_to_b(monkeypatch):
    """Unknown / empty grade must not silently pass at full size."""
    _patch_mults(monkeypatch)
    assert grade_position_size_mult("") == 0.5
    assert grade_position_size_mult("UNKNOWN_GRADE") == 0.5


# ── apply_grade_position_sizing ─────────────────────────────────────────────

def test_apply_grade_scales_allocation(monkeypatch):
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="MODERATE")
    out = apply_grade_position_sizing(sig, 40.0)
    assert out == 20.0
    assert sig._grade_size_mult == 0.5


def test_apply_elite_no_reduction(monkeypatch):
    """ELITE trades should receive 100% of the portfolio allocation."""
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="ELITE")
    out = apply_grade_position_sizing(sig, 60.0)
    assert out == 60.0
    assert sig._grade_size_mult == 1.0


def test_apply_speculative_quarter_size(monkeypatch):
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="SPECULATIVE")
    out = apply_grade_position_sizing(sig, 100.0)
    assert out == 25.0
    assert sig._grade_size_mult == 0.25


def test_apply_zero_allocation_stays_zero(monkeypatch):
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="STRONG")
    assert apply_grade_position_sizing(sig, 0.0) == 0.0


def test_apply_negative_allocation_stays_zero(monkeypatch):
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="STRONG")
    assert apply_grade_position_sizing(sig, -10.0) == 0.0


def test_apply_stores_grade_mult_on_signal(monkeypatch):
    _patch_mults(monkeypatch)
    sig = SimpleNamespace(trade_grade="CONSENSUS_C")
    apply_grade_position_sizing(sig, 80.0)
    assert sig._grade_size_mult == 0.5


def test_disabled_returns_full_size(monkeypatch):
    monkeypatch.setattr(config, "GRADE_POSITION_SIZING_ENABLED", False)
    sig = SimpleNamespace(trade_grade="WEAK")
    assert apply_grade_position_sizing(sig, 30.0) == 30.0


def test_signal_without_trade_grade_attr(monkeypatch):
    """Signal with no trade_grade attribute falls back gracefully (B-mult)."""
    _patch_mults(monkeypatch)
    sig = SimpleNamespace()
    out = apply_grade_position_sizing(sig, 50.0)
    # default unknown grade → B_MULT = 0.5
    assert out == 25.0
