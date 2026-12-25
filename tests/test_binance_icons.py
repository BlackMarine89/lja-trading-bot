"""Binance CDN icon URL resolver."""

from dashboard.binance_icons import (
    base_coin_from_symbol,
    binance_icon_cdn_url,
    token_icon_api_path,
)


def test_binance_icon_cdn_url():
    assert binance_icon_cdn_url("BTC/USDT") == (
        "https://bin.bnbstatic.com/static/assets/logos/BTC.png"
    )
    assert binance_icon_cdn_url("ethusdt").endswith("/ETH.png")


def test_token_icon_api_path():
    assert token_icon_api_path("BTC/USDT") == "/api/icon/BTCUSDT"
    assert token_icon_api_path("SOLUSDT") == "/api/icon/SOLUSDT"


def test_invalid_symbol_returns_empty():
    assert token_icon_api_path("") == ""
    assert base_coin_from_symbol("") == ""
