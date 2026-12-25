"""Microstructure entry gate + entry gate calibration."""

from __future__ import annotations

from types import SimpleNamespace

import config
from core.risk.microstructure_entry_gate import microstructure_blocks_entry


def test_microstructure_blocks_low_exec_quality(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "MICROSTRUCTURE_MIN_EXEC_QUALITY", 0.35)
    monkeypatch.setattr(config, "MICROSTRUCTURE_MAX_TRAP", 0.45)
    monkeypatch.setattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", False)
    sig = SimpleNamespace(
        trap_at_entry=0.2,
        exec_quality_at_entry=0.1,
        spread_at_entry=0.05,
    )
    blocked, reason = microstructure_blocks_entry(sig)
    assert blocked is True
    assert "exec_quality" in reason


def test_microstructure_blocks_high_trap(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "MICROSTRUCTURE_MAX_TRAP", 0.45)
    monkeypatch.setattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", False)
    sig = SimpleNamespace(
        trap_at_entry=0.55,
        exec_quality_at_entry=0.6,
        spread_at_entry=0.05,
    )
    blocked, reason = microstructure_blocks_entry(sig)
    assert blocked is True
    assert "trap" in reason


def test_microstructure_blocks_wide_spread(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "MICROSTRUCTURE_MAX_SPREAD_PCT", 0.12)
    monkeypatch.setattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", False)
    sig = SimpleNamespace(
        trap_at_entry=0.2,
        exec_quality_at_entry=0.6,
        spread_at_entry=0.25,
    )
    blocked, reason = microstructure_blocks_entry(sig)
    assert blocked is True
    assert "spread" in reason


def test_microstructure_passes_good_metrics(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", False)
    sig = SimpleNamespace(
        trap_at_entry=0.25,
        exec_quality_at_entry=0.55,
        spread_at_entry=0.06,
    )
    blocked, _ = microstructure_blocks_entry(sig)
    assert blocked is False


def test_microstructure_unpopulated_rejected(monkeypatch):
    monkeypatch.setattr(config, "MICROSTRUCTURE_ENTRY_GATE_ENABLED", True)
    monkeypatch.setattr(config, "MICROSTRUCTURE_REQUIRE_POPULATED", True)
    sig = SimpleNamespace(trap_at_entry=0, exec_quality_at_entry=0, spread_at_entry=0)
    blocked, reason = microstructure_blocks_entry(sig, {})
    assert blocked is True
    assert reason == "microstructure_unpopulated"
