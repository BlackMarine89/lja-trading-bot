"""Universe Coverage V7 tests."""

from __future__ import annotations

import json
from pathlib import Path

import config
from core.ml import universe_coverage as uc


def test_coverage_record_and_counts(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SHADOW_UNIVERSE_COVERAGE_V7_ENABLED", True)
    p = tmp_path / "universe_coverage.json"
    monkeypatch.setattr(uc, "_COVERAGE_PATH", p)
    uc.invalidate_coverage_cache()

    uc.record_pair_seen("AAA/USDT")
    uc.record_pair_seen("BBB/USDT")
    uc.record_pair_evaluated("AAA/USDT")
    uc.record_pair_shadowed("AAA/USDT")

    snap = uc.coverage_snapshot(scanned=400)
    assert snap["seen"] >= 2
    assert snap["evaluated"] >= 1
    assert snap["shadowed"] >= 1
    assert p.is_file()


def test_concentration_penalty(monkeypatch):
    monkeypatch.setattr(config, "SHADOW_UNIVERSE_COVERAGE_V7_ENABLED", True)
    monkeypatch.setattr(config, "SHADOW_MAX_PAIR_SHARE_24H", 0.10)
    data = uc._empty_store()
    now = __import__("time").time()
    data["shadow_enqueue_24h"] = {
        "INJ/USDT": [now] * 31,
        "TON/USDT": [now] * 69,
    }
    monkeypatch.setattr(uc, "load_coverage", lambda: data)
    share = uc.shadow_enqueue_share_24h("INJ/USDT")
    assert share > 0.10
    pen = uc.concentration_penalty_multiplier("INJ/USDT")
    assert pen < 1.0


def test_entropy_status(monkeypatch):
    monkeypatch.setattr(config, "SHADOW_UNIVERSE_ENTROPY_RED", 0.30)
    monkeypatch.setattr(config, "SHADOW_UNIVERSE_ENTROPY_YELLOW", 0.60)
    assert uc.entropy_status(0.21) == "RED"
    assert uc.entropy_status(0.45) == "YELLOW"
    assert uc.entropy_status(0.75) == "GREEN"


def test_load_coverage_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "SHADOW_UNIVERSE_COVERAGE_V7_ENABLED", True)
    p = tmp_path / "universe_coverage.json"
    monkeypatch.setattr(uc, "_COVERAGE_PATH", p)
    uc.invalidate_coverage_cache()
    p.write_text('{"version": 1, "pair_seen_24h": {"X/USDT": [1.0]}}', encoding="utf-8")

    a = uc.load_coverage()
    b = uc.load_coverage()
    assert a is b
    assert uc.rotation_appearances("X/USDT") >= 0


def test_sector_cap_watchlist(monkeypatch):
    monkeypatch.setattr(config, "MAX_SAME_SECTOR_IN_WATCHLIST", 2)
    rows = {
        "A": {"sector": "AI"},
        "B": {"sector": "AI"},
        "C": {"sector": "AI"},
        "D": {"sector": "Meme"},
    }
    out = uc.apply_sector_cap_watchlist(["A", "B", "C", "D"], rows)
    ai_count = sum(1 for p in out[:3] if p in ("A", "B", "C"))
    assert ai_count <= 2
