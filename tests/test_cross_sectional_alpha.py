"""Tests for Cross-Sectional Alpha Engine."""

from __future__ import annotations

from core.intelligence import cross_sectional_alpha as csa


def _rows():
    return [
        {
            "pair": "FET/USDT",
            "sector": "AI",
            "r24h": 0.12,
            "r4h": 0.05,
            "r1h": 0.02,
            "volume_expansion": 2.1,
            "vol_ratio": 1.8,
        },
        {
            "pair": "RENDER/USDT",
            "sector": "AI",
            "r24h": 0.08,
            "r4h": 0.04,
            "r1h": 0.015,
            "volume_expansion": 1.6,
            "vol_ratio": 1.4,
        },
        {
            "pair": "DOGE/USDT",
            "sector": "MEME",
            "r24h": -0.03,
            "r4h": -0.01,
            "r1h": -0.005,
            "volume_expansion": 0.9,
            "vol_ratio": 0.8,
        },
    ]


def test_relative_strength_ranks_leader():
    rs = csa.compute_relative_strength_universe(_rows())
    assert rs["FET/USDT"]["relative_strength_rank"] == 1
    assert rs["DOGE/USDT"]["relative_strength_rank"] == 3
    assert rs["FET/USDT"]["relative_strength_percentile"] >= rs["DOGE/USDT"]["relative_strength_percentile"]


def test_rs_percentile_adjustment_tiers():
    assert csa.rs_percentile_adjustment(95) == 15
    assert csa.rs_percentile_adjustment(85) == 10
    assert csa.rs_percentile_adjustment(5) == -20


def test_sector_breadth_states():
    breadth = csa.compute_sector_breadth_alpha(_rows())
    assert breadth["AI"]["sector_state"] == "STRONG"
    assert breadth["MEME"]["sector_state"] == "WEAK"


def test_leader_follower_bonus_on_laggard_breakout():
    lf = csa.compute_leader_follower_alpha(_rows())
    assert lf["FET/USDT"]["is_sector_leader"] is True
    render = lf.get("RENDER/USDT", {})
    assert render.get("sector_leader") == "FET/USDT"
    assert render.get("leader_follower_bonus", 0) >= 0


def test_alpha_composite_and_class():
    score = csa.compute_alpha_composite(90, 90, 80)
    assert score >= 85
    assert csa.alpha_class_from_score(score) == "ALPHA_ELITE"


def test_ranking_boost_applies_adjustment():
    class _Eng:
        pass

    eng = _Eng()
    eng._cross_sectional_alpha = {
        "pairs": {
            "FET/USDT": {
                "alpha_adjustment": 20,
                "alpha_score": 85,
                "alpha_class": "ALPHA_ELITE",
                "sector": "AI",
            }
        }
    }
    out = csa.apply_cross_sectional_ranking_boost(
        {"pair": "FET/USDT", "consensus_score": 60, "adaptive_rank_score": 60},
        eng,
    )
    assert out["adaptive_rank_score"] == 80
    assert out["alpha_class"] == "ALPHA_ELITE"


def test_sector_weak_veto(monkeypatch):
    import config

    monkeypatch.setattr(config, "CROSS_SECTIONAL_SECTOR_BLOCK_BREADTH_PCT", 25)

    class _Eng:
        _cross_sectional_alpha = {
            "pairs": {
                "DOGE/USDT": {
                    "sector_breadth_pct": 20,
                    "sector": "MEME",
                    "alpha_class": "ALPHA_WEAK",
                    "alpha_score": 40,
                }
            }
        }

    veto, reason, _ = csa.cross_sectional_entry_veto(
        "DOGE/USDT", _Eng(), entry_quality=70, conviction_score=50
    )
    assert veto is True
    assert "sector_weak" in reason
