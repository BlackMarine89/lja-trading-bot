"""Tests for Fed macro fetcher (parse only — no network)."""

from __future__ import annotations

from core.ops.fed_macro_fetcher import (
    parse_fomc_statement_text,
    parse_news_headline_bias,
    _crypto_bias_from_action,
)


def test_parse_hold_maintain():
    text = (
        "The Committee decided to maintain the target range for the federal funds rate "
        "at 3-1/2 to 3-3/4 percent. Inflation remains elevated."
    )
    p = parse_fomc_statement_text(text)
    assert p["action"] == "hold"
    assert p["rate_range"] == "3.50-3.75"
    assert p["guidance"] == "hawkish"
    assert p["crypto_bias"] == "bearish"


def test_parse_cut():
    text = "The Committee decided to lower the target range for the federal funds rate by 25 basis points."
    p = parse_fomc_statement_text(text)
    assert p["action"] == "cut"
    assert p["crypto_bias"] == "bullish"


def test_parse_hike():
    text = "The Committee decided to increase the target range for the federal funds rate by 25 basis points."
    p = parse_fomc_statement_text(text)
    assert p["action"] == "hike"
    assert p["crypto_bias"] == "bearish"


def test_news_headlines_hold():
    news = parse_news_headline_bias(
        [{"title": "Federal Reserve holds rates steady at 3.75%"}]
    )
    assert news["action"] == "hold"


def test_news_headlines_cache(monkeypatch):
    from core.ops import fed_macro_fetcher as fmf

    fmf._NEWS_HEADLINES_CACHE.clear()
    calls = {"n": 0}

    def _fake_get(url, *, timeout=20.0):
        calls["n"] += 1
        return 200, """<?xml version="1.0"?><rss><channel><item>
        <title>Fed holds rates steady</title><link>https://example.com</link>
        </item></channel></rss>"""

    monkeypatch.setattr(fmf, "_http_get", _fake_get)
    first = fmf.fetch_news_headlines(limit=3)
    second = fmf.fetch_news_headlines(limit=3)
    assert len(first) == 1
    assert second == first
    assert calls["n"] == 1


def test_crypto_bias_mapping():
    assert _crypto_bias_from_action("cut", "neutral") == "bullish"
    assert _crypto_bias_from_action("hike", "neutral") == "bearish"
    assert _crypto_bias_from_action("hold", "hawkish") == "bearish"
