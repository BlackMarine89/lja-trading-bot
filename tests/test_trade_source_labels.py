"""Trade source resolution for dashboard."""

from core.analytics.trade_source_labels import count_sources, resolve_trade_source


def test_resolve_explicit():
    assert resolve_trade_source({"source": "SHADOW"}) == "SHADOW"
    assert resolve_trade_source({"source": "LIVE"}) == "LIVE"


def test_resolve_live_or_shadow():
    assert resolve_trade_source({"live_or_shadow": "live"}) == "LIVE"
    assert resolve_trade_source({"position_type": "shadow"}) == "SHADOW"


def test_count_sources(monkeypatch):
    monkeypatch.setattr("config.TRADING_MODE", "paper")
    rows = [
        {"source": "LIVE"},
        {"live_or_shadow": "shadow"},
        {},
    ]
    c = count_sources(rows)
    assert c["LIVE"] == 1
    assert c["SHADOW"] == 1
    assert c["PAPER"] == 1
