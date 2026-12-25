"""CoinGecko image URLs for newer coins missing from exchange CDNs."""

from __future__ import annotations

from dashboard.binance_icons import base_coin_from_symbol

# Verified fetchable URLs only (CoinGecko CDN may 403 unknown slugs).
_COINGECKO_ICON_BY_BASE: dict[str, str] = {
    "AERO": "https://cdn.jsdelivr.net/gh/simplr-sh/coin-logos/images/aerodrome-finance/standard.png",
    "CC": "https://coin-images.coingecko.com/coins/images/70468/large/Canton-Ticker_%281%29.png?1762826299",
    "EDGE": "https://coin-images.coingecko.com/coins/images/102172616/large/edgex.png?1774332310",
    "H": "https://coin-images.coingecko.com/coins/images/66811/large/H_tokenLogo_original.png?1750581252",
    "HYPE": "https://coin-images.coingecko.com/coins/images/50882/large/hyperliquid.jpg",
    "MAGIC": "https://cdn.jsdelivr.net/gh/simplr-sh/coin-logos/images/magic/standard.png",
    "SQD": "https://cdn.jsdelivr.net/gh/simplr-sh/coin-logos/images/subsquid/standard.png",
    "MON": "https://coin-images.coingecko.com/coins/images/38927/thumb/mon.png",
    "CAP": "https://coin-images.coingecko.com/coins/images/102174107/thumb/cap.jpg",
    "VVV": "https://coin-images.coingecko.com/coins/images/54023/large/VVV_Token_Transparent.png?1741856877",
}


def coingecko_icon_url(symbol: str) -> str:
    base = base_coin_from_symbol(symbol)
    if not base:
        return ""
    return _COINGECKO_ICON_BY_BASE.get(base, "")
