"""Tests for Sector Commander V1."""

from __future__ import annotations

import config
from core.intelligence.sector_commander import (
    compute_sector_health_score,
    compute_sector_metrics,
    health_label,
    prioritize_candidates_by_sector,
    sector_commander_veto,
)
from core.intelligence.sector_commander_database import resolve_commander_sector


def _coin_rows():
    return [
        {"pair": "FET/USDT", "sector": "AI", "r15m": 0.01, "r1h": 0.02, "r4h": 0.03, "r24h": 0.05, "volume_expansion": 1.4, "vol_ratio": 1.2},
        {"pair": "RENDER/USDT", "sector": "AI", "r15m": 0.008, "r1h": 0.015, "r4h": 0.02, "r24h": 0.04, "volume_expansion": 1.3, "vol_ratio": 1.1},
        {"pair": "TAO/USDT", "sector": "AI", "r15m": 0.012, "r1h": 0.025, "r4h": 0.04, "r24h": 0.06, "volume_expansion": 1.6, "vol_ratio": 1.5},
        {"pair": "BTC/USDT", "sector": "Layer1", "r15m": 0.002, "r1h": 0.005, "r4h": 0.01, "r24h": 0.02, "volume_expansion": 1.0, "vol_ratio": 1.0},
        {"pair": "PEPE/USDT", "sector": "Meme", "r15m": -0.02, "r1h": -0.03, "r4h": -0.04, "r24h": -0.05, "volume_expansion": 0.8, "vol_ratio": 0.9},
        {"pair": "DOGE/USDT", "sector": "Meme", "r15m": -0.015, "r1h": -0.02, "r4h": -0.03, "r24h": -0.04, "volume_expansion": 0.85, "vol_ratio": 0.95},
    ]


def test_resolve_commander_sector():
    assert resolve_commander_sector("FET/USDT") == "AI"
    assert resolve_commander_sector("SUI/USDT") == "Layer1"


def test_health_label_bands():
    assert health_label(85) == "ELITE"
    assert health_label(70) == "STRONG"
    assert health_label(50) == "NEUTRAL"
    assert health_label(30) == "WEAK"
    assert health_label(10) == "CRITICAL"


def test_sector_metrics_and_health():
    metrics = compute_sector_metrics(_coin_rows())
    ai = (metrics.get("sectors") or {}).get("AI")
    assert ai is not None
    assert ai["asset_count"] == 3
    health = compute_sector_health_score(ai)
    assert 0 <= health["sector_health_score"] <= 100
    assert health["health_label"] in ("ELITE", "STRONG", "NEUTRAL", "WEAK", "CRITICAL")
    assert health["entry_score_delta"] != 0 or health["health_label"] == "NEUTRAL"


def test_sector_veto_weak_without_quality(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_COMMANDER_ENABLED", True)

    class _Eng:
        _sector_commander = {
            "sectors": {
                "Meme": {
                    "sector_health_score": 25,
                    "health_label": "WEAK",
                    "entry_score_delta": -15,
                }
            },
            "rankings": {"ordered": ["AI", "Meme"]},
        }

    blocked, reason, ctx = sector_commander_veto("PEPE/USDT", _Eng(), entry_quality=55)
    assert blocked is True
    assert "sector_commander" in reason


def test_sector_veto_exceptional_override(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_COMMANDER_ENABLED", True)

    class _Eng:
        _sector_commander = {
            "sectors": {
                "Meme": {"sector_health_score": 25, "health_label": "WEAK"},
            },
            "rankings": {"ordered": ["Meme"]},
        }

    blocked, _, _ = sector_commander_veto("PEPE/USDT", _Eng(), entry_quality=92)
    assert blocked is False


def test_prioritize_candidates_by_sector(monkeypatch):
    monkeypatch.setattr(config, "SECTOR_COMMANDER_ENABLED", True)

    class _Eng:
        _sector_commander = {
            "sectors": {
                "AI": {"sector_health_score": 80, "health_label": "STRONG"},
                "Meme": {"sector_health_score": 25, "health_label": "WEAK"},
            },
            "rankings": {"ordered": ["AI", "Meme"]},
        }

    cands = [
        {"pair": "PEPE/USDT", "adaptive_rank_score": 70, "sector_commander": {"sector_health_score": 25}},
        {"pair": "FET/USDT", "adaptive_rank_score": 60, "sector_commander": {"sector_health_score": 80}},
    ]
    ranked = prioritize_candidates_by_sector(cands, _Eng())
    assert ranked[0]["pair"] == "FET/USDT"
