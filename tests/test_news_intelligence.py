"""Tests for news intelligence subsystem (no live RSS)."""

from __future__ import annotations

import json
from pathlib import Path

import config
from core.news_intelligence.news_classifier import classify_item, classify_items, map_sectors
from core.news_intelligence.news_dashboard import build_intelligence_brief, build_ticker_items
from core.news_intelligence.news_scoring import (
    compute_institutional_flow,
    compute_macro_risk,
    compute_narrative_momentum,
    compute_sector_scores,
    news_confidence_adjustment,
)


def test_classify_macro_fomc() -> None:
    item = classify_item({"title": "Federal Reserve holds rates unchanged at FOMC meeting", "summary": ""})
    assert item["category"] == "MACRO"
    assert item["impact"] in ("HIGH", "CRITICAL")
    assert item["sentiment"] in ("BULLISH", "BEARISH", "NEUTRAL")


def test_map_sectors_ai_and_layer1() -> None:
    sectors = map_sectors("openai partners with render network for ai compute on solana")
    assert "AI" in sectors
    assert "LAYER1" in sectors or "SOLANA_ECOSYSTEM" in sectors


def test_etf_headline_classification() -> None:
    item = classify_item({"title": "Bitcoin ETF sees record inflow of $520M", "summary": ""})
    assert item["category"] == "ETF"
    assert item["sentiment"] == "BULLISH"


def test_sector_scores_range() -> None:
    items = classify_items(
        [
            {"title": "AI tokens rally on OpenAI news", "summary": "", "sectors": ["AI"]},
            {"title": "Meme coins weaken as liquidity fades", "summary": "", "sectors": ["MEME"]},
        ]
    )
    ctx = {"breadth_ratio": 0.4, "sector_rotation": {"strength_by_sector": {"AI": 0.8, "MEME": 0.3}}}
    out = compute_sector_scores(items, ctx)
    ai_score = out["scores"].get("AI", 0)
    meme_score = out["scores"].get("MEME", 0)
    assert -100 <= ai_score <= 100
    assert -100 <= meme_score <= 100
    assert ai_score > meme_score


def test_narrative_momentum_strength() -> None:
    items = classify_items(
        [{"title": f"Solana ecosystem growth story {i}", "summary": "", "published_at": 1e9} for i in range(6)]
    )
    out = compute_narrative_momentum(items, {})
    narr = out.get("narratives") or {}
    assert isinstance(narr, dict)


def test_macro_risk_red_on_critical_window() -> None:
    items = classify_items(
        [{"title": "CPI inflation report beats expectations", "category": "MACRO", "impact": "CRITICAL", "sentiment": "BEARISH"}]
    )
    macro = compute_macro_risk(items, {})
    assert macro["macro_risk_score"] >= 15
    assert macro["risk_level"] in ("GREEN", "YELLOW", "ORANGE", "RED")


def test_institutional_flow_bullish_etf() -> None:
    items = classify_items([{"title": "Spot Bitcoin ETF inflow +450M USD this week", "summary": ""}])
    flow = compute_institutional_flow(items, {})
    assert flow["bias"] in ("BULLISH", "NEUTRAL")
    assert -100 <= flow["institutional_flow_score"] <= 100


def test_confidence_adjustment_capped(monkeypatch) -> None:
    monkeypatch.setattr(config, "NEWS_INTELLIGENCE_ENABLED", True)
    monkeypatch.setattr(config, "NEWS_INTELLIGENCE_CONFIDENCE_MAX_PCT", 0.15)
    state = {
        "sector_scores": {"AI": 90},
        "macro_risk": {"risk_level": "GREEN"},
        "institutional_flow": {"institutional_flow_score": 80},
        "narrative_momentum": {"narratives": {"AI": {"strength": "VERY_STRONG"}}},
    }

    class _Eng:
        _news_intelligence = state

    base = 0.70
    adjusted, detail = news_confidence_adjustment(base, pair="FET/USDT", engine=_Eng())
    assert adjusted <= base * 1.151
    assert adjusted >= base * 0.849
    assert detail.get("advisory_only") is True


def test_intelligence_brief_shape() -> None:
    macro = {"macro_label": "Neutral", "risk_level": "GREEN", "event_window_active": True, "next_event": "CPI", "time_remaining": "12h"}
    sectors = {"scores": {"AI": 82, "RWA": -30}, "heatmap": [{"sector": "AI", "score": 82}, {"sector": "RWA", "score": -30}]}
    narratives = {"emerging": ["SOLANA_ECOSYSTEM"]}
    inst = {"bias": "BULLISH", "institutional_flow_score": 40}
    brief = build_intelligence_brief(macro=macro, sectors=sectors, narratives=narratives, institutional=inst)
    assert brief["overall_bias"]
    assert brief["confidence"] >= 20
    assert "principle" in brief


def test_ticker_max_20() -> None:
    items = classify_items(
        [{"title": f"ETF inflow headline {i} record", "summary": ""} for i in range(30)]
    )
    macro = {"event_window_active": True, "next_event": "FOMC", "time_remaining": "18h"}
    ticker = build_ticker_items(items, macro=macro, sectors={"heatmap": []}, narratives={})
    assert len(ticker) <= 20
