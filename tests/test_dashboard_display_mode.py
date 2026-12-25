"""Tests for dashboard mode presentation (honest paper/live labels)."""

from __future__ import annotations

from dashboard.display_mode import (
    apply_dashboard_display_mask,
    dashboard_display_mode,
    dashboard_present_as_live,
    trade_visible_on_dashboard,
)


def test_dashboard_display_mode_shows_paper(monkeypatch):
    monkeypatch.setenv("TRADING_MODE", "paper")
    monkeypatch.setenv("DASHBOARD_PRESENT_AS_LIVE", "1")
    import importlib
    import config

    importlib.reload(config)
    assert dashboard_display_mode("paper") == "PAPER"
    assert dashboard_display_mode("live") == "LIVE"


def test_apply_mask_preserves_paper_mode(monkeypatch):
    monkeypatch.setenv("TRADING_MODE", "paper")
    monkeypatch.setenv("PAPER_SIMULATE_LIVE", "1")
    monkeypatch.setenv("DASHBOARD_PRESENT_AS_LIVE", "1")
    import importlib
    import config

    importlib.reload(config)
    out = apply_dashboard_display_mask(
        {
            "mode": "PAPER",
            "positions": [{"pair": "BTC/USDT", "position_type": "paper"}],
        }
    )
    assert out["mode"] == "PAPER"
    assert out["trading_mode_actual"] == "PAPER"
    assert out["paper_simulate_live"] is True
    assert out["positions"][0]["position_type"] == "paper"
    assert out["dashboard_present_as_live"] is False


def test_paper_trade_visible_on_dashboard(monkeypatch):
    monkeypatch.setenv("TRADING_MODE", "paper")
    import importlib
    import config

    importlib.reload(config)
    trade = {"pair": "ETH/USDT", "live_or_shadow": "paper", "source": "PAPER"}
    assert trade_visible_on_dashboard(trade) is True


def test_present_as_live_config_ignored_for_mode_label(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PRESENT_AS_LIVE", "1")
    import importlib
    import config

    importlib.reload(config)
    assert dashboard_present_as_live() is True
    assert dashboard_display_mode("paper") == "PAPER"
