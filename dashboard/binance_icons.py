"""Binance CDN coin logos for dashboard pair labels."""

from __future__ import annotations

import urllib.parse

# Same CDN as Binance wallet / spot UI (bin.bnbstatic.com).
_BINANCE_LOGO_BASE = "https://bin.bnbstatic.com/static/assets/logos"


def base_coin_from_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return ""
    if "/" in sym:
        return sym.split("/", 1)[0].strip()
    if sym.endswith("USDT"):
        return sym[:-4]
    return sym


def binance_icon_cdn_url(symbol: str) -> str:
    """Direct Binance CDN URL (used by dashboard icon proxy)."""
    base = base_coin_from_symbol(symbol)
    if not base:
        return ""
    return f"{_BINANCE_LOGO_BASE}/{base}.png"


def token_icon_api_path(symbol: str) -> str:
    """Same-origin proxy path for browser <img> tags."""
    base = base_coin_from_symbol(symbol)
    if not base:
        return ""
    sym = f"{base}USDT"
    return f"/api/icon/{urllib.parse.quote(sym, safe='')}"
