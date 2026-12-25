"""Unit tests for exit dashboard heuristics (no I/O)."""

from __future__ import annotations

from dataclasses import dataclass

from core.persistence import exit_dashboard_intel as edi


@dataclass
class _P:
    safe_mode: bool = False
    pending: bool = False
    partial_tp_done: bool = False
    trailing_active: bool = False
    trailing_stop: float = 0.0
    peak_profit_pct: float = 0.0
    regime: str = "SIDEWAYS"
    metadata_reconstructed: bool = False
    recovery_confidence: float = 1.0
    last_pqs_state: str = ""
    continuation_quality: float = 0.0
    vol_ratio: float = 1.0
    hold_minutes: float = 120.0


def test_trail_phase_off_armed_active_locked() -> None:
    p = _P(trailing_active=False, peak_profit_pct=0.004)
    assert edi.trail_phase(p, cur=100.0) == "ARMED"
    p2 = _P(trailing_active=True, trailing_stop=98.0)
    assert edi.trail_phase(p2, cur=100.0) == "ACTIVE"
    p3 = _P(trailing_active=True, trailing_stop=99.7)
    assert edi.trail_phase(p3, cur=100.0) == "LOCKED"


def test_lifecycle_exit_pending() -> None:
    p = _P(pending=True)
    assert (
        edi.lifecycle_advanced(
            p,
            direction="long",
            cur=100,
            entry=95,
            tp=110,
            sl=90,
            dur_min=60,
            trail_ph="OFF",
            tick={"bid": 99.5, "ask": 100.5},
        )
        == "EXIT_PENDING"
    )


def test_tp_range_display_extension() -> None:
    s = edi.tp_range_display(1000.0, "long", 1100.0, 1040.0)
    assert "→" in s


def test_bundle_has_keys() -> None:
    p = _P(regime="TRENDING", peak_profit_pct=0.02)
    tick = {"last": 100, "high": 102, "low": 99, "bid": 99.8, "ask": 100.2}
    b = edi.bundle(
        p,
        tick,
        direction="long",
        cur=100.0,
        entry=98.0,
        sl=92.0,
        tp=108.0,
        dur_min=120.0,
        heat="yellow",
    )
    for k in (
        "exit_plan",
        "why_holding",
        "lifecycle",
        "trail_phase",
        "tp_range",
        "exit_confidence",
        "hold_warnings",
        "market_mode",
        "hold_decay_penalty",
        "stale_score",
        "capital_efficiency_grade",
    ):
        assert k in b
