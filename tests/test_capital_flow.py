"""Tests for Capital Flow Intelligence."""

from __future__ import annotations

import config
from core.capital_flow.entry_integration import capital_flow_confidence_adjustment
from core.capital_flow.sector_breadth import breadth_label, compute_sector_breadth
from core.capital_flow.sector_flow import compute_capital_flow_scores, flow_score_label, volume_expansion_label
from core.capital_flow.sector_leaders import compute_sector_leaders
from core.capital_flow.sector_ranking import build_sector_ranking
from core.capital_flow.sector_registry import canonicalize_sector, resolve_registry_sector
from core.capital_flow.sector_rotation import detect_rotation, detect_sector_collapse


def test_registry_tao_is_ai() -> None:
    assert resolve_registry_sector("TAO/USDT") == "AI"
    assert canonicalize_sector("L1") == "LAYER1"


def test_breadth_labels() -> None:
    assert breadth_label(0.25) == "VERY_WEAK"
    assert breadth_label(0.75) == "VERY_STRONG"


def test_sector_breadth_from_coins() -> None:
    rows = [
        {"sector": "AI", "r1h": 0.02, "r4h": 0.03, "r24h": 0.05},
        {"sector": "AI", "r1h": -0.01, "r4h": 0.01, "r24h": 0.02},
        {"sector": "RWA", "r1h": -0.02, "r4h": -0.03, "r24h": -0.04},
    ]
    out = compute_sector_breadth(rows)
    assert out["sectors"]["AI"]["label"] in ("NEUTRAL", "STRONG", "VERY_STRONG")


def test_capital_flow_score_hot() -> None:
    breadth = {"sectors": {"AI": {"breadth": 0.8, "breadth_pct": 80, "label": "VERY_STRONG"}}}
    volume = {"sectors": {"AI": {"sector_volume_ratio": 1.8, "label": "SURGING"}}}
    leaders = {"leaders": {"AI": [{"r24h_pct": 8.0, "base": "TAO"}]}}
    momentum = {"sectors": {"AI": {"state": "ACCELERATING", "persistence": 0.9}}}
    scores = compute_capital_flow_scores(breadth, volume, leaders, momentum)
    assert scores["scores"]["AI"]["capital_flow_score"] >= 60
    assert flow_score_label(scores["scores"]["AI"]["capital_flow_score"]) in ("STRONG", "HOT")


def test_rotation_detection() -> None:
    prior = {"AI": {"capital_flow_score": 85}, "MEME": {"capital_flow_score": 32}}
    cur = {"AI": {"capital_flow_score": 60}, "MEME": {"capital_flow_score": 78}}
    rot = detect_rotation(prior, cur)
    assert rot.get("active") is True
    assert "MEME" in str(rot.get("rotation"))


def test_entry_boost_capped(monkeypatch) -> None:
    monkeypatch.setattr(config, "CAPITAL_FLOW_ENABLED", True)
    monkeypatch.setattr(config, "CAPITAL_FLOW_MAX_ENTRY_INFLUENCE", 0.15)

    class E:
        _capital_flow = {
            "enabled": True,
            "ranking": {
                "ranking": [{"sector": "AI", "rank": 1, "score": 89, "label": "HOT"}]
            },
            "leaders": {"leaders": {"AI": [{"base": "TAO", "rank": 1, "r24h_pct": 10}]}},
            "collapse_warnings": [],
        }

    base = 0.70
    adj, detail = capital_flow_confidence_adjustment(base, pair="TAO/USDT", engine=E())
    assert adj <= base * 1.151
    assert detail.get("advisory_only") is True


def test_ranking_order() -> None:
    scores = {
        "AI": {"capital_flow_score": 89, "label": "HOT"},
        "RWA": {"capital_flow_score": 31, "label": "WEAK"},
    }
    ranking = build_sector_ranking(scores, {"sectors": {}}, {"sectors": {}}, {"sectors": {}})
    assert ranking["ranking"][0]["sector"] == "AI"
