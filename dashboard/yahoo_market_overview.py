"""Yahoo Finance (yfinance) crypto market overview for the HTML dashboard."""

from __future__ import annotations

import logging
import time
from typing import Any

log = logging.getLogger(__name__)

YAHOO_FINANCE_URL = "https://finance.yahoo.com"

# Base asset → Yahoo Finance crypto ticker (some need CoinGecko-style suffixes).
_YAHOO_SYMBOL_BY_BASE: dict[str, str] = {
    "BTC": "BTC-USD",
    "ETH": "ETH-USD",
    "BNB": "BNB-USD",
    "SOL": "SOL-USD",
    "XRP": "XRP-USD",
    "ADA": "ADA-USD",
    "DOGE": "DOGE-USD",
    "AVAX": "AVAX-USD",
    "DOT": "DOT-USD",
    "LINK": "LINK-USD",
    "TRX": "TRX-USD",
    "MATIC": "MATIC-USD",
    "LTC": "LTC-USD",
    "BCH": "BCH-USD",
    "UNI": "UNI7083-USD",
    "ATOM": "ATOM-USD",
    "ETC": "ETC-USD",
    "XLM": "XLM-USD",
    "NEAR": "NEAR-USD",
    "APT": "APT21794-USD",
    "ARB": "ARB11841-USD",
    "OP": "OP-USD",
    "FIL": "FIL-USD",
    "INJ": "INJ-USD",
    "SUI": "SUI20947-USD",
    "SEI": "SEI-USD",
    "TIA": "TIA-USD",
    "PEPE": "PEPE24478-USD",
    "WIF": "WIF-USD",
    "BONK": "BONK-USD",
    "SHIB": "SHIB-USD",
    "FET": "FET-USD",
    "RENDER": "RENDER-USD",
    "AAVE": "AAVE-USD",
    "CRV": "CRV-USD",
    "MKR": "MKR-USD",
    "SNX": "SNX-USD",
    "PENDLE": "PENDLE-USD",
    "STX": "STX4847-USD",
    "IMX": "IMX10603-USD",
    "GRT": "GRT6719-USD",
    "SAND": "SAND-USD",
    "MANA": "MANA-USD",
    "ENA": "ENA-USD",
    "JUP": "JUP29210-USD",
    "TAO": "TAO22974-USD",
    "TON": "TON11419-USD",
    "HBAR": "HBAR-USD",
    "ALGO": "ALGO-USD",
}


def yahoo_symbol_to_spot(symbol: str) -> str:
    """BTC-USD → BTCUSDT (dashboard pair label)."""
    yahoo_sym = str(symbol or "").upper().strip()
    for base, mapped in _YAHOO_SYMBOL_BY_BASE.items():
        if mapped.upper() == yahoo_sym:
            return f"{base}USDT"
    base = yahoo_sym.replace("-USD", "").strip()
    if not base:
        return ""
    return f"{base}USDT"


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def fetch_yahoo_crypto_movers(*, limit: int = 10) -> tuple[list[dict[str, Any]], str]:
    """
    Return top ``limit`` 24h gainers from Yahoo Finance via yfinance.

    Returns:
        (items, error_message)
    """
    try:
        import yfinance as yf
    except ImportError:
        return [], "yfinance_not_installed"

    symbols = list(dict.fromkeys(_YAHOO_SYMBOL_BY_BASE.values()))
    if not symbols:
        return [], "no_symbols"

    try:
        tickers = yf.Tickers(" ".join(symbols))
    except Exception as exc:
        log.debug("yahoo market overview tickers init failed: %s", exc)
        return [], str(exc)[:200]

    candidates: list[dict[str, Any]] = []
    for yahoo_sym in symbols:
        try:
            ticker = tickers.tickers.get(yahoo_sym)
            if ticker is None:
                continue
            info = ticker.info or {}
            if not isinstance(info, dict) or not info:
                continue
            price = _safe_float(info.get("regularMarketPrice") or info.get("previousClose"))
            if price <= 0:
                continue
            day_change = _safe_float(info.get("regularMarketChangePercent"))
            change_abs = _safe_float(info.get("regularMarketChange"))
            volume = _safe_float(
                info.get("regularMarketVolume") or info.get("volume") or info.get("averageVolume")
            )
            spot = yahoo_symbol_to_spot(yahoo_sym)
            if not spot:
                continue
            # Skip wrong-token junk quotes (0% move + tiny price on non-meme coins).
            memecoins = {"PEPEUSDT", "BONKUSDT", "SHIBUSDT"}
            if (
                day_change == 0.0
                and change_abs == 0.0
                and price < 1.0
                and spot not in memecoins
            ):
                continue
            if price < 1e-4 and spot not in memecoins:
                continue
            candidates.append(
                {
                    "symbol": spot,
                    "base_asset": spot.replace("USDT", ""),
                    "yahoo_symbol": yahoo_sym,
                    "price": price,
                    "day_change_pct": day_change,
                    "volume": volume,
                    "rank": None,
                }
            )
        except Exception:
            continue

    if not candidates:
        return [], "yahoo_no_quotes"

    candidates.sort(key=lambda row: float(row.get("day_change_pct") or 0.0), reverse=True)
    items: list[dict[str, Any]] = []
    for i, row in enumerate(candidates[: max(1, int(limit))], start=1):
        row = dict(row)
        row["rank"] = i
        items.append(row)
    return items, ""


_CACHE: dict[str, Any] = {"ts": 0.0, "payload": {}}
_CACHE_TTL_S = 120.0


def build_yahoo_market_overview_payload(*, limit: int = 10) -> dict[str, Any]:
    now = time.time()
    if now - float(_CACHE.get("ts") or 0) < _CACHE_TTL_S:
        cached = _CACHE.get("payload")
        if isinstance(cached, dict) and cached.get("items"):
            return cached

    payload: dict[str, Any] = {
        "ts": now,
        "source_url": YAHOO_FINANCE_URL,
        "source": "yfinance",
        "items": [],
        "error": "",
    }
    items, err = fetch_yahoo_crypto_movers(limit=limit)
    payload["items"] = items
    payload["error"] = err
    if items or err:
        _CACHE["ts"] = now
        _CACHE["payload"] = payload
    return payload
