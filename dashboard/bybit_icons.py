"""Bybit dashboard CDN coin logos (t1.bycsi.com — same assets as bybit-global.com)."""

from __future__ import annotations

import urllib.error
import urllib.request

from dashboard.binance_icons import base_coin_from_symbol

# Edge CDN used by https://www.bybit-global.com/id-ID/dashboard
_BYBIT_DASHBOARD_URL = "https://www.bybit-global.com/id-ID/dashboard"
_BYBIT_COIN_ICON_DARK = "https://t1.bycsi.com/assets/image/coins/dark/{coin}.svg"
_BYBIT_COIN_ICON_LIGHT = "https://t1.bycsi.com/assets/image/coins/light/{coin}.svg"
_BYBIT_COIN_ICON_DARK_PNG = "https://t1.bycsi.com/assets/image/coins/dark/{coin}.png"


def bybit_cdn_request_headers() -> dict[str, str]:
    return {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Referer": _BYBIT_DASHBOARD_URL,
        "Origin": "https://www.bybit-global.com",
        "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    }


def bybit_icon_cdn_urls(symbol: str) -> list[str]:
    """Candidate Bybit CDN URLs for a pair symbol (dark svg → light svg → dark png)."""
    base = base_coin_from_symbol(symbol)
    if not base:
        return []
    coin = base.lower()
    return [
        _BYBIT_COIN_ICON_DARK.format(coin=coin),
        _BYBIT_COIN_ICON_LIGHT.format(coin=coin),
        _BYBIT_COIN_ICON_DARK_PNG.format(coin=coin),
    ]


def _payload_valid(data: bytes, ctype: str) -> bool:
    if not data or len(data) < 48:
        return False
    if "svg" in (ctype or "").lower() or data.lstrip().startswith(b"<"):
        text = data.decode("utf-8", errors="ignore")
        compact = "".join(text.split()).lower()
        if compact in ("<svg/>", "<svg></svg>"):
            return False
        if len(text) < 120 and "path" not in text.lower() and "circle" not in text.lower():
            return False
    return True


def fetch_bybit_icon_bytes(symbol: str) -> tuple[bytes, str] | None:
    """Fetch logo bytes from Bybit dashboard CDN, or None when unavailable."""
    headers = bybit_cdn_request_headers()
    for url in bybit_icon_cdn_urls(symbol):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
            if not data:
                continue
            ctype = resp.headers.get_content_type() or _guess_content_type(url)
            if not _payload_valid(data, ctype):
                continue
            return data, ctype
        except urllib.error.HTTPError as exc:
            if exc.code in (403, 404):
                continue
            return None
        except Exception:
            continue
    return None


def _guess_content_type(url: str) -> str:
    low = url.lower()
    if low.endswith(".svg"):
        return "image/svg+xml"
    if low.endswith(".png"):
        return "image/png"
    if low.endswith(".jpg") or low.endswith(".jpeg"):
        return "image/jpeg"
    return "image/png"
