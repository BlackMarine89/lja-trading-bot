"""
data.py — Exchange data layer (OHLCV, tickers, balance).
Supports Binance (default for this clone) and Bybit.
"""

from core.ops.git_noise_guard import install_git_noise_guard

install_git_noise_guard()

import logging
import time as _time
import pandas as pd
import ccxt
from typing import Any, Optional

import config
from core.data import api_budget
from core.data import market_cache
from core.data.api_budget import PRIORITY_HIGH, PRIORITY_MEDIUM, PRIORITY_LOW
from core.data.rate_limit_log import log_rate_limited
from core.exchange import wilayah

log = logging.getLogger(__name__)

_RETRY_BACKOFF_SEC = (2.0, 5.0, 10.0)


def _is_rate_limit_error(err: Exception) -> bool:
    s = str(err).lower()
    return (
        "429" in s
        or "418" in s
        or "ip banned" in s
        or "too much request weight" in s
        or "too many request" in s
        or "rate limit" in s
    )


def _binance_retry_after_seconds(err: Exception) -> float | None:
    """Parse Binance -1003 retryAfter (ms) or Retry-After header hint from error text."""
    import json
    import re

    s = str(err)
    m = re.search(r'"retryAfter"\s*:\s*(\d+)', s)
    if m:
        until_ms = float(m.group(1))
        wait = until_ms / 1000.0 - _time.time()
        return max(5.0, min(wait, 600.0))
    m = re.search(r"banned until (\d+)", s, re.I)
    if m:
        until_ms = float(m.group(1))
        wait = until_ms / 1000.0 - _time.time()
        return max(5.0, min(wait, 600.0))
    try:
        blob = s[s.index("{") :]
        data = json.loads(blob)
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        until_ms = float(inner.get("retryAfter") or data.get("retryAfter") or 0)
        if until_ms > 0:
            wait = until_ms / 1000.0 - _time.time()
            return max(5.0, min(wait, 600.0))
    except Exception:
        pass
    return None


def _ticker_from_ccxt(t: dict) -> dict:
    return {
        "last": _safe_float(t.get("last")),
        "bid": _safe_float(t.get("bid")),
        "ask": _safe_float(t.get("ask")),
        "volume": _safe_float(t.get("quoteVolume") or t.get("baseVolume")),
        "high": _safe_float(t.get("high")),
        "low": _safe_float(t.get("low")),
        "percentage": _safe_float(t.get("percentage")),
        "change": _safe_float(t.get("change")),
    }


# ══════════════════════════════════════════════
# EXCHANGE SINGLETONS
# ══════════════════════════════════════════════
_exchange_bybit:   Optional[Any]          = None
_exchange_bybit_public: Optional[Any]     = None
_exchange_binance: Optional[Any]         = None
_exchange_binance_public: Optional[Any]   = None
_last_balance_free_flat: dict[str, float] = {}
_last_balance_snapshot: dict = {}


def _notify_rate_limit(err: Exception) -> None:
    if not _is_rate_limit_error(err):
        return
    retry_s = _binance_retry_after_seconds(err)
    if "418" in str(err) or "ip banned" in str(err).lower():
        api_budget.record_ip_ban(retry_s)
    else:
        api_budget.record_throttle(retry_s)


def _balance_has_material_crypto(free_balances: dict) -> bool:
    total_bal = (
        free_balances.get("total")
        if isinstance(free_balances.get("total"), dict)
        else free_balances
    )
    if not isinstance(total_bal, dict):
        return False
    stables = {"USDT", "USD", "USDC", "BUSD", "FDUSD", "DAI", "LDUSDT", "TOTAL"}
    for asset, qty in total_bal.items():
        a = str(asset).upper()
        if a in stables:
            continue
        if _active_exchange() == "binance":
            try:
                from core.exchange.binance_wallet import is_ignored_wallet_asset

                if is_ignored_wallet_asset(a):
                    continue
            except Exception:
                pass
        try:
            if float(qty or 0) > 1e-9:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _mtm_price_for_symbol(symbol: str) -> float:
    """Price for equity MTM — WS/cache first; REST only when not IP-banned."""
    sym = normalize_pair(symbol)
    try:
        from core.exchange.exchange_ws_facade import fetch_ticker_from_public_ws

        ws_t = fetch_ticker_from_public_ws(sym, realtime=False)
        if ws_t and float(ws_t.get("last") or 0) > 0:
            return float(ws_t["last"])
    except Exception:
        pass

    cached = market_cache.get_ticker(sym, exchange=_active_exchange()) or market_cache.get_ticker_stale(
        sym, max_age=900.0, exchange=_active_exchange()
    )
    if cached and float(cached.get("last") or 0) > 0:
        return float(cached["last"])

    bulk = market_cache.get_bulk_tickers(exchange=_active_exchange()) or market_cache.get_bulk_tickers_stale(
        max_age=900.0, exchange=_active_exchange()
    )
    if bulk and sym in bulk and float(bulk[sym].get("last") or 0) > 0:
        return float(bulk[sym]["last"])

    if api_budget.is_ip_banned() or api_budget.should_prefer_cache_only():
        return 0.0

    try:
        t = fetch_ticker(sym, priority=PRIORITY_HIGH)
        return float(t.get("last") or 0)
    except Exception:
        return 0.0


def _active_exchange() -> str:
    return str(getattr(config, "EXCHANGE", "binance") or "binance").strip().lower()


def _market_data_exchange() -> str:
    raw = str(getattr(config, "OHLCV_SOURCE", "") or "").strip().lower()
    if raw in ("", "auto"):
        return _active_exchange()
    return raw


def _ccxt_timeout_ms() -> int:
    return max(3_000, int(getattr(config, "API_TIMEOUT", 10)) * 1000)


def _apply_ccxt_timeout(ex: Optional[Any]) -> None:
    if ex is None:
        return
    try:
        ex.timeout = _ccxt_timeout_ms()
    except Exception:
        pass


def _get_public_exchange() -> Any:
    ex = _market_data_exchange()
    if ex == "binance":
        return get_public_exchange_binance()
    return get_public_exchange_bybit()


def _rest_exchange_for_priority(priority: int) -> Any:
    """Hybrid: screening REST → market-data exchange; execution REST → EXCHANGE."""
    try:
        from core.exchange.tradable_universe import hybrid_market_data_enabled

        if hybrid_market_data_enabled() and int(priority) <= int(PRIORITY_HIGH):
            exec_ex = _active_exchange()
            if exec_ex == "binance":
                return get_public_exchange_binance()
            return get_public_exchange_bybit()
    except Exception:
        pass
    return _get_public_exchange()


def get_live_exchange() -> Any:
    """Authenticated exchange singleton for active EXCHANGE."""
    if _active_exchange() == "binance":
        return get_live_exchange_binance()
    return get_live_exchange_bybit()


def validate_live_connection() -> float:
    if _active_exchange() == "binance":
        return validate_binance_connection()
    return validate_bybit_connection()


# ── Bybit authenticated ───────────────────────
def get_live_exchange_bybit() -> Any:
    """
    Returns authenticated Bybit exchange singleton (spot).
    Built once, reused for lifetime of process.
    """
    global _exchange_bybit
    if _exchange_bybit is None:
        log.info("Building Bybit authenticated exchange...")
        # Bybit Unified Trading Account (UTA) — defaultType must be "unified"
        # so fetch_balance() queries the UNIFIED account where deposits land.
        # "spot" returns 0 on UTA accounts even when funded.
        _exchange_bybit = ccxt.bybit(wilayah.opsi_ccxt({
            "apiKey":  config.BYBIT_API_KEY,
            "secret":  config.BYBIT_SECRET_KEY,
            "timeout": _ccxt_timeout_ms(),
            "enableRateLimit": True,
            "options": {"defaultType": "unified"},
        }))
        _pastikan_demo_atau_izin(_exchange_bybit)
        try:
            _exchange_bybit.load_markets()
            log.info("Bybit: %d markets loaded", len(_exchange_bybit.markets))
        except Exception as e:
            log.warning("Bybit load_markets failed (non-fatal): %s", e)
    _apply_ccxt_timeout(_exchange_bybit)
    return _exchange_bybit


def _pastikan_demo_atau_izin(ex) -> None:
    """19 Okt 2026: koneksi akun Bybit ke server DEMO bila BYBIT_DEMO=1; tanpa demo, mode live butuh LIVE_UANG_ASLI=1 (penjaga keras)."""
    if getattr(config, "BYBIT_DEMO", False):
        ex.enable_demo_trading(True)
        log.warning("[BYBIT] AKUN DEMO: semua order/saldo lewat api-demo.bybit.com (bukan uang asli)")
    elif str(getattr(config, "TRADING_MODE", "paper")).lower() == "live" and not getattr(config, "LIVE_UANG_ASLI", False):
        raise RuntimeError("TRADING_MODE=live tanpa BYBIT_DEMO=1 dan tanpa LIVE_UANG_ASLI=1 — ditolak (pengaman uang asli)")
    if str(getattr(config, "TRADING_MODE", "paper")).lower() != "live":
        _hanya_baca(ex)


def _hanya_baca(ex) -> None:
    """Mode simulasi: akun di bursa hanya boleh DIBACA. Pembersihan TP/SL saat start pernah ikut membatalkan order asli pengguna."""
    import ccxt
    asli = ex.request

    def request(path, api="public", method="GET", *a, **kw):
        if str(method).upper() != "GET":
            raise ccxt.PermissionDenied(f"mode simulasi: {method} {path} diblokir (akun hanya dibaca)")
        return asli(path, api, method, *a, **kw)

    ex.request = request


def get_public_exchange_bybit() -> Any:
    """Returns unauthenticated Bybit exchange for market data."""
    global _exchange_bybit_public
    if _exchange_bybit_public is None:
        _exchange_bybit_public = ccxt.bybit(wilayah.opsi_ccxt({
            "timeout": _ccxt_timeout_ms(),
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        }))
        try:
            _exchange_bybit_public.load_markets()
        except Exception as e:
            log.warning("Bybit public load_markets failed: %s", e)
    _apply_ccxt_timeout(_exchange_bybit_public)
    return _exchange_bybit_public


def validate_bybit_connection() -> float:
    """
    Validate Bybit API credentials and return USDT balance.
    Returns: USDT balance as float.
    Raises: RuntimeError on failure.
    """
    log.info("-" * 55)
    log.info("BYBIT MODE — validating account connection...")

    if not config.BYBIT_API_KEY or not config.BYBIT_SECRET_KEY:
        raise RuntimeError("BYBIT_API_KEY / BYBIT_SECRET_KEY missing from .env")

    ex = get_live_exchange_bybit()
    try:
        bal = ex.fetch_balance()
        usdt = float((bal.get("total") or {}).get("USDT") or 0)
        log.info("Bybit connection OK — USDT balance: %.2f", usdt)
        return usdt
    except Exception as e:
        raise RuntimeError(f"Bybit connection failed: {e}") from e


# ── Binance authenticated ─────────────────────
def get_live_exchange_binance() -> Any:
    global _exchange_binance
    if _exchange_binance is None:
        log.info("Building Binance authenticated exchange...")
        _exchange_binance = ccxt.binance({
            "apiKey": config.BINANCE_API_KEY,
            "secret": config.BINANCE_SECRET_KEY,
            "timeout": _ccxt_timeout_ms(),
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        })
        try:
            _exchange_binance.load_markets()
            log.info("Binance: %d markets loaded", len(_exchange_binance.markets))
        except Exception as e:
            log.warning("Binance load_markets failed (non-fatal): %s", e)
    _apply_ccxt_timeout(_exchange_binance)
    return _exchange_binance


def get_public_exchange_binance() -> Any:
    global _exchange_binance_public
    if _exchange_binance_public is None:
        _exchange_binance_public = ccxt.binance({
            "timeout": _ccxt_timeout_ms(),
            "enableRateLimit": True,
            "options": {"defaultType": "spot"},
        })
        try:
            _exchange_binance_public.load_markets()
        except Exception as e:
            log.warning("Binance public load_markets failed: %s", e)
    _apply_ccxt_timeout(_exchange_binance_public)
    return _exchange_binance_public


def validate_binance_connection() -> float:
    log.info("-" * 55)
    log.info("BINANCE MODE — validating account connection...")
    if not config.BINANCE_API_KEY or not config.BINANCE_SECRET_KEY:
        raise RuntimeError("BINANCE_API_KEY / BINANCE_SECRET_KEY missing from .env")
    ex = get_live_exchange_binance()
    try:
        bal = ex.fetch_balance()
        usdt = float((bal.get("total") or {}).get("USDT") or 0)
        log.info("Binance connection OK — USDT balance: %.2f", usdt)
        return usdt
    except Exception as e:
        raise RuntimeError(f"Binance connection failed: {e}") from e


# ══════════════════════════════════════════════
# PAIR FORMAT HELPERS
# ══════════════════════════════════════════════
def normalize_pair(pair: str) -> str:
    """
    Ensure CCXT unified format "BASE/QUOTE" (uppercase, slash).
    This is the ONLY format used throughout — for all CCXT calls.

    "btc_idr"  → "BTC/IDR"
    "BTC/IDR"  → "BTC/IDR"  (no-op)
    "ETH_IDR"  → "ETH/IDR"
    """
    if "/" in pair:
        return pair.upper()
    if "_" in pair:
        base, quote = pair.upper().split("_", 1)
        return f"{base}/{quote}"
    log.warning(f"normalize_pair: unrecognized format '{pair}' — returning as-is")
    return pair.upper()


def _safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


# ══════════════════════════════════════════════
# OHLCV  (Indodax native)
# ══════════════════════════════════════════════
def _fetch_ohlcv_bybit(pair: str, timeframe: str, limit: int) -> pd.DataFrame:
    """Fetch OHLCV from Bybit via direct REST (avoids CCXT coin-query-info issue)."""
    import requests as _req
    # Map timeframe to Bybit interval format
    tf_map = {"1m": "1", "3m": "3", "5m": "5", "15m": "15", "30m": "30",
              "1h": "60", "2h": "120", "4h": "240", "6h": "360", "1d": "D"}
    interval = tf_map.get(str(timeframe).lower(), "60")
    # Normalize pair: BNB/USDT → BNBUSDT
    symbol = str(pair).upper().replace("/", "").replace("_", "")
    try:
        url = wilayah.rest("/v5/market/kline")
        params = {"category": "spot", "symbol": symbol, "interval": interval, "limit": limit}
        r = _req.get(url, params=params, timeout=8)
        data = r.json()
        if data.get("retCode") != 0 or not data.get("result", {}).get("list"):
            log.warning("fetch_ohlcv_bybit [%s]: retCode=%s", symbol, data.get("retCode"))
            return pd.DataFrame()
        # Bybit returns: [startTime, openPrice, highPrice, lowPrice, closePrice, volume, turnover]
        # Sorted newest first — reverse to oldest first
        rows = list(reversed(data["result"]["list"]))
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume", "turnover"])
        df["timestamp"] = pd.to_datetime(df["timestamp"].astype(float), unit="ms")
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)
        df.set_index("timestamp", inplace=True)
        return df[["open", "high", "low", "close", "volume"]]
    except Exception as e:
        log.error("fetch_ohlcv_bybit [%s %s]: %s", symbol, timeframe, e)
        return pd.DataFrame()


def _fetch_ohlcv_binance(pair: str, timeframe: str, limit: int) -> pd.DataFrame:
    ex = get_public_exchange_binance()
    try:
        rows = ex.fetch_ohlcv(pair, timeframe=timeframe, limit=limit)
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
        df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)
        df.set_index("timestamp", inplace=True)
        return df[["open", "high", "low", "close", "volume"]]
    except Exception as e:
        log.error("fetch_ohlcv_binance [%s %s]: %s", pair, timeframe, e)
        return pd.DataFrame()


def _ohlcv_uses_bybit_source(pair: str) -> bool:
    if _market_data_exchange() == "bybit":
        return True
    try:
        from core.intelligence.bybit_only_winners import pair_uses_bybit_market_data

        return pair_uses_bybit_market_data(pair)
    except Exception:
        return False


def bootstrap_ohlcv_rest(pair: str, timeframe: str, limit: int) -> pd.DataFrame:
    """REST-only OHLCV bootstrap (used by kline WS warm-up)."""
    if _ohlcv_uses_bybit_source(pair):
        return _fetch_ohlcv_bybit(pair, timeframe=timeframe, limit=limit)
    return _fetch_ohlcv_binance(pair, timeframe=timeframe, limit=limit)


def fetch_ohlcv(
    pair: str,
    timeframe: str = "1h",
    limit: int = 100,
    *,
    priority: int = PRIORITY_MEDIUM,
) -> pd.DataFrame:
    """
    Fetch OHLCV — exchange-aware: Bybit or Indodax based on config.EXCHANGE.
    Cache-first + API budget.
    """
    symbol = normalize_pair(pair)
    tf = str(timeframe).lower()
    min_bars = min(int(limit or 50) // 2, 30)
    data_ex = _market_data_exchange()
    exec_ex = _active_exchange()

    cached = market_cache.get_ohlcv(symbol, tf)
    if cached is not None and len(cached) >= min_bars:
        patched = None
        if exec_ex == "bybit" and data_ex == exec_ex:
            try:
                from core.exchange.realtime_tier3_fallback import tier3_fallback_active

                if not tier3_fallback_active():
                    from core.exchange.bybit_public_ws_hybrid import patch_ohlcv_from_public_ws

                    patched = patch_ohlcv_from_public_ws(symbol, tf)
            except Exception:
                patched = None
        elif exec_ex == "binance" and data_ex == exec_ex:
            try:
                from core.exchange.binance_kline_ws_hybrid import patch_ohlcv_from_kline_ws

                patched = patch_ohlcv_from_kline_ws(symbol, tf)
            except Exception:
                patched = None
        if patched is not None and len(patched) >= min_bars:
            api_budget.record_request("ohlcv_ws", priority, cached=True)
            return patched
        api_budget.record_request("ohlcv", priority, cached=True)
        return cached

    if data_ex == "binance" and not _ohlcv_uses_bybit_source(symbol):
        try:
            from core.data.market_data_cache import MarketDataCache

            mdc = MarketDataCache.get_ohlcv(symbol, tf, limit=limit, min_bars=min_bars)
            if mdc is not None and len(mdc) >= min_bars:
                api_budget.record_request("ohlcv_ws", priority, cached=True)
                return mdc
        except Exception:
            pass

    if not api_budget.can_request(priority, "ohlcv"):
        patched = None
        if exec_ex == "bybit" and data_ex == exec_ex:
            try:
                from core.exchange.realtime_tier3_fallback import tier3_fallback_active

                if not tier3_fallback_active():
                    from core.exchange.bybit_public_ws_hybrid import patch_ohlcv_from_public_ws

                    patched = patch_ohlcv_from_public_ws(symbol, tf)
            except Exception:
                patched = None
        elif exec_ex == "binance" and data_ex == exec_ex:
            try:
                from core.exchange.binance_kline_ws_hybrid import patch_ohlcv_from_kline_ws

                patched = patch_ohlcv_from_kline_ws(symbol, tf)
            except Exception:
                patched = None
        if patched is not None and len(patched) >= min_bars:
            api_budget.record_request("ohlcv_ws", priority, cached=True)
            return patched
        stale = market_cache.get_ohlcv_stale(symbol, tf)
        if stale is not None:
            api_budget.record_request("ohlcv", priority, cached=True)
            return stale
        api_budget.record_denied("ohlcv")
        return pd.DataFrame()

    try:
        if _ohlcv_uses_bybit_source(symbol):
            df = _fetch_ohlcv_bybit(symbol, timeframe=timeframe, limit=limit)
        else:
            df = _fetch_ohlcv_binance(symbol, timeframe=timeframe, limit=limit)
        if df is not None and not df.empty:
            market_cache.set_ohlcv(symbol, tf, df)
            api_budget.record_request("ohlcv", priority)
            log.debug("OHLCV [%s %s]: %d candles", symbol, tf, len(df))
            return df
    except Exception as e:
        if _is_rate_limit_error(e):
            api_budget.record_throttle(_binance_retry_after_seconds(e))
        log.error("fetch_ohlcv [%s %s]: %s", symbol, tf, e)

    try:
        from core.screening.market_data_backup import try_backup_ohlcv

        backup_df = try_backup_ohlcv(symbol, tf, limit)
        if backup_df is not None and not backup_df.empty and len(backup_df) >= min_bars:
            market_cache.set_ohlcv(symbol, tf, backup_df)
            return backup_df
    except Exception:
        log.debug("[SCREENING_BACKUP] hook skipped", exc_info=True)

    stale = market_cache.get_ohlcv_stale(symbol, tf)
    return stale if stale is not None else pd.DataFrame()


# ══════════════════════════════════════════════
# TICKER  (Indodax public)
# ══════════════════════════════════════════════
def _fetch_all_tickers_bybit() -> dict[str, dict]:
    """Fetch all USDT spot tickers from Bybit via direct REST."""
    import requests as _req
    try:
        r = _req.get(
            wilayah.rest("/v5/market/tickers"),
            params={"category": "spot"},
            timeout=8,
        )
        data = r.json()
        if data.get("retCode") != 0:
            log.warning("fetch_all_tickers_bybit: retCode=%s", data.get("retCode"))
            return {}
        out: dict[str, dict] = {}
        for item in (data.get("result", {}).get("list") or []):
            sym = str(item.get("symbol") or "")
            if not sym.endswith("USDT"):
                continue
            base = sym[:-4]
            pair = base + "/USDT"
            last = float(item.get("lastPrice") or 0)
            bid  = float(item.get("bid1Price") or 0)
            ask  = float(item.get("ask1Price") or 0)
            vol  = float(item.get("turnover24h") or 0)  # USDT volume
            pct  = float(item.get("price24hPcnt") or 0) * 100.0
            if last <= 0:
                continue
            out[pair] = {
                "last": last, "bid": bid, "ask": ask,
                "volume": vol, "percentage": pct,
                "high": float(item.get("highPrice24h") or 0),
                "low":  float(item.get("lowPrice24h") or 0),
                "change": float(item.get("price24hPcnt") or 0) * last,
            }
        log.info("Bybit bulk tickers: %d USDT pairs", len(out))
        return out
    except Exception as e:
        log.error("fetch_all_tickers_bybit: %s", e)
        return {}


def _fetch_all_tickers_binance() -> dict[str, dict]:
    ex = get_public_exchange_binance()
    try:
        tickers = ex.fetch_tickers()
        out: dict[str, dict] = {}
        for sym, t in (tickers or {}).items():
            if not str(sym).endswith("/USDT"):
                continue
            last = float(t.get("last") or 0)
            if last <= 0:
                continue
            out[sym] = _ticker_from_ccxt(t)
        log.info("Binance bulk tickers: %d USDT pairs", len(out))
        return out
    except Exception as e:
        log.error("fetch_all_tickers_binance: %s", e)
        return {}


def fetch_all_tickers_quote(
    *,
    priority: int = PRIORITY_LOW,
    force_refresh: bool = False,
    exchange: str | None = None,
) -> dict[str, dict]:
    """
    One API call for all tickers. Exchange-aware bulk cache (scoped per exchange).
    Default exchange is OHLCV/market-data source; pass execution exchange for monitor hydration.
    """
    data_ex = str(exchange or _market_data_exchange()).strip().lower()
    if not force_refresh:
        bulk = market_cache.get_bulk_tickers(exchange=data_ex)
        if bulk is not None:
            api_budget.record_request("ticker_all", priority, cached=True)
            return bulk

    if api_budget.is_ip_banned():
        stale = market_cache.get_bulk_tickers_stale(max_age=900.0, exchange=data_ex)
        if stale:
            api_budget.record_request("ticker_all", priority, cached=True)
            return stale
        api_budget.record_denied("ticker_all")
        return {}

    if not api_budget.can_request(priority, "ticker_all"):
        stale = market_cache.get_bulk_tickers_stale(exchange=data_ex)
        if stale:
            api_budget.record_request("ticker_all", priority, cached=True)
            return stale
        api_budget.record_denied("ticker_all")
        return {}

    default: dict[str, dict] = {}
    if data_ex == "binance":
        out = _fetch_all_tickers_binance()
    else:
        out = _fetch_all_tickers_bybit()
    if out:
        market_cache.set_bulk_tickers(out, exchange=data_ex)
        api_budget.record_request("ticker_all", priority)
        return out
    stale = market_cache.get_bulk_tickers_stale(exchange=data_ex)
    return stale if stale else default


def fetch_ticker(pair: str, *, priority: int = PRIORITY_HIGH) -> dict:
    """Fetch latest Indodax ticker. Cache-first; HIGH priority by default (execution-safe)."""
    from core.analysis.pair_validation import is_valid_trading_pair

    symbol = normalize_pair(pair)
    default = dict(last=0.0, bid=0.0, ask=0.0, volume=0.0, high=0.0, low=0.0)
    exec_ex = _active_exchange()
    if not is_valid_trading_pair(symbol):
        log.debug("fetch_ticker: invalid pair rejected %s", symbol)
        return default

    ws_first = bool(
        getattr(config, "BINANCE_PUBLIC_WS_TICKER_FIRST", True)
        if _active_exchange() == "binance"
        else getattr(config, "BYBIT_PUBLIC_WS_TICKER_FIRST", True)
    )
    realtime = int(priority) <= int(PRIORITY_HIGH)
    bypass_cache = False
    try:
        from core.exchange.realtime_tier3_fallback import should_bypass_ticker_cache

        bypass_cache = should_bypass_ticker_cache(symbol, priority=priority)
    except Exception:
        bypass_cache = False

    if (ws_first or realtime) and not bypass_cache and _active_exchange() in ("bybit", "binance"):
        try:
            from core.exchange.exchange_ws_facade import fetch_ticker_from_public_ws

            ws_t = fetch_ticker_from_public_ws(symbol, realtime=realtime)
            if ws_t and float(ws_t.get("last") or 0) > 0:
                market_cache.set_ticker(symbol, ws_t, exchange=exec_ex)
                api_budget.record_request("ticker_ws", priority, cached=True)
                return ws_t
        except Exception:
            pass

    if not bypass_cache:
        cached = market_cache.get_ticker(symbol, exchange=exec_ex)
        if cached is not None:
            api_budget.record_request("ticker", priority, cached=True)
            return cached

    # Bulk cache slice — execution exchange only (never screening/data exchange).
    bulk = market_cache.get_bulk_tickers(exchange=exec_ex) or market_cache.get_bulk_tickers_stale(
        exchange=exec_ex
    )
    if bulk and symbol in bulk:
        api_budget.record_request("ticker", priority, cached=True)
        return dict(bulk[symbol])

    if api_budget.is_ip_banned():
        stale = market_cache.get_ticker_stale(symbol, max_age=900.0, exchange=exec_ex)
        if stale:
            api_budget.record_request("ticker", priority, cached=True)
            return stale
        api_budget.record_denied("ticker")
        return default

    if not api_budget.can_request(priority, "ticker"):
        stale = market_cache.get_ticker_stale(symbol, exchange=exec_ex)
        if stale:
            api_budget.record_request("ticker", priority, cached=True)
            return stale
        api_budget.record_denied("ticker")
        return default

    if api_budget.is_throttle_active() and priority > PRIORITY_HIGH:
        stale = market_cache.get_ticker_stale(symbol, exchange=exec_ex)
        if stale:
            return stale
        api_budget.record_denied("ticker")
        return default

    ex = _rest_exchange_for_priority(priority)
    _apply_ccxt_timeout(ex)
    last_err: Optional[Exception] = None
    max_attempts = int(getattr(config, "API_FETCH_MAX_RETRIES", 3) or 3)
    for attempt in range(max_attempts):
        try:
            t = ex.fetch_ticker(symbol)
            if not t:
                return default
            result = _ticker_from_ccxt(t)
            market_cache.set_ticker(symbol, result, exchange=exec_ex)
            api_budget.record_request("ticker", priority)
            return result
        except Exception as e:
            last_err = e
            if _is_rate_limit_error(e):
                _notify_rate_limit(e)
                break
            if attempt + 1 < max_attempts:
                delay = _RETRY_BACKOFF_SEC[min(attempt, len(_RETRY_BACKOFF_SEC) - 1)]
                _time.sleep(delay)
    stale = market_cache.get_ticker_stale(symbol, exchange=exec_ex)
    if stale:
        return stale
    if last_err is not None:
        log_rate_limited(
            f"fetch_ticker_err_{symbol}",
            f"fetch_ticker [{symbol}]: {last_err}",
            cooldown=120.0,
        )
    return default


# ══════════════════════════════════════════════
# ORDERBOOK  (Indodax public)
# ══════════════════════════════════════════════
def fetch_orderbook(pair: str, depth: int = 10, *, priority: int = PRIORITY_HIGH) -> dict:
    """Fetch Indodax order book. Cache-first; HIGH default for execution paths."""
    symbol = normalize_pair(pair)
    default = {"bids": [], "asks": []}
    cache_key = f"{symbol}:{depth}"

    cached = market_cache.get_orderbook(cache_key)
    if cached is not None:
        api_budget.record_request("orderbook", priority, cached=True)
        return cached

    if not api_budget.can_request(priority, "orderbook"):
        stale = market_cache.get_orderbook_stale(cache_key)
        if stale:
            api_budget.record_request("orderbook", priority, cached=True)
            return stale
        api_budget.record_denied("orderbook")
        return default

    if api_budget.is_throttle_active() and priority > PRIORITY_HIGH:
        stale = market_cache.get_orderbook_stale(cache_key)
        return stale if stale else default

    last_err: Optional[Exception] = None
    max_attempts = int(getattr(config, "API_FETCH_MAX_RETRIES", 3) or 3)
    for attempt in range(max_attempts):
        try:
            raw = _rest_exchange_for_priority(priority).fetch_order_book(symbol, limit=depth)
            result = {
                "bids": [[float(p), float(q)] for p, q in raw.get("bids", [])],
                "asks": [[float(p), float(q)] for p, q in raw.get("asks", [])],
            }
            market_cache.set_orderbook(cache_key, result)
            api_budget.record_request("orderbook", priority)
            return result
        except Exception as e:
            last_err = e
            if _is_rate_limit_error(e):
                api_budget.record_throttle(_binance_retry_after_seconds(e))
                log_rate_limited(
                    "fetch_orderbook_429",
                    f"fetch_orderbook [{symbol}] rate limited",
                )
                break
            if attempt + 1 < max_attempts:
                _time.sleep(_RETRY_BACKOFF_SEC[min(attempt, len(_RETRY_BACKOFF_SEC) - 1)])
    if last_err is not None:
        log_rate_limited(
            f"fetch_ob_err_{symbol}",
            f"fetch_orderbook [{symbol}]: {last_err}",
            cooldown=120.0,
        )
    stale = market_cache.get_orderbook_stale(cache_key)
    return stale if stale else default


def spread_from_ticker(ticker: dict) -> float:
    """Spread fraction from ticker bid/ask (no orderbook call)."""
    bid = _safe_float(ticker.get("bid"))
    ask = _safe_float(ticker.get("ask"))
    if bid > 0 and ask > 0 and ask >= bid:
        return (ask - bid) / bid
    last = _safe_float(ticker.get("last"))
    if last > 0 and bid > 0:
        return abs(last - bid) / bid
    return 999.0


def get_spread_pct(pair: str, *, priority: int = PRIORITY_MEDIUM) -> float:
    """Spread from ticker bid/ask when possible; orderbook only if needed."""
    symbol = normalize_pair(pair)
    t = fetch_ticker(symbol, priority=priority)
    s = spread_from_ticker(t)
    if s < 100:
        return s
    ob = fetch_orderbook(pair, depth=1, priority=priority)
    if not ob["bids"] or not ob["asks"]:
        return 999.0
    bid = ob["bids"][0][0]
    ask = ob["asks"][0][0]
    return (ask - bid) / bid if bid > 0 else 999.0


# ══════════════════════════════════════════════
# TRADES  (Indodax public)
# ══════════════════════════════════════════════
def fetch_trades(pair: str, limit: int = 100) -> list:
    symbol = normalize_pair(pair)
    try:
        raw = _get_public_exchange().fetch_trades(symbol, limit=limit)
        return [
            {
                "price":     float(t["price"]),
                "amount":    float(t["amount"]),
                "timestamp": int(t["timestamp"]),
                "side":      t.get("side", "unknown"),
            }
            for t in raw if t.get("price") and t.get("amount")
        ]
    except Exception as e:
        log.error(f"fetch_trades [{symbol}]: {e}")
    return []


# ══════════════════════════════════════════════
# BALANCE  (authenticated — LIVE only)
# ══════════════════════════════════════════════
def fetch_balance() -> dict:
    """
    Fetch balances from the active exchange.
    LIVE Bybit:   uses get_live_exchange_bybit() — returns USDT-keyed dict.
    LIVE Indodax: uses get_live_exchange() — returns IDR/crypto-keyed dict.
    PAPER:        returns {} — balance managed by PaperEngine.

    On repeated failure, returns the last successful snapshot (never crashes callers).
    """
    global _last_balance_free_flat, _last_balance_snapshot
    if config.TRADING_MODE == "paper":
        return {}
    if api_budget.is_ip_banned() and _last_balance_snapshot:
        log.warning(
            "fetch_balance: IP banned — using cached snapshot keys=%s",
            [k for k in _last_balance_snapshot.keys() if k != "total"],
        )
        return dict(_last_balance_snapshot)
    ex = get_live_exchange()
    _apply_ccxt_timeout(ex)
    last_err: Optional[Exception] = None
    for attempt in range(2):
        try:
            raw  = ex.fetch_balance()
            free = raw.get("free", {})
            result = {
                asset: float(amt)
                for asset, amt in free.items()
                if amt and float(amt) > 0
            }
            # Bybit equity uses total balances (free + used USDT). Top-level keys
            # stay free-only so sizing / entry guards keep spendable cash.
            totals = raw.get("total") or {}
            if isinstance(totals, dict):
                total_snap = {
                    str(asset): float(amt or 0)
                    for asset, amt in totals.items()
                    if amt and float(amt) > 0
                }
                if total_snap:
                    result["total"] = total_snap
            _last_balance_free_flat = {
                k: v for k, v in result.items() if k != "total"
            }
            _last_balance_snapshot = dict(result)
            log.debug(f"Balance: { {k: round(v,6) for k,v in result.items() if k != 'total'} }")
            return result
        except Exception as e:
            last_err = e
            if _is_rate_limit_error(e):
                _notify_rate_limit(e)
            log.warning(
                "fetch_balance attempt %s/2 failed: %s",
                attempt + 1,
                e,
            )
            if attempt + 1 < 2:
                _time.sleep(0.25 * (attempt + 1))
    if _last_balance_snapshot:
        log.warning(
            "fetch_balance: all attempts failed (%s) — using last known snapshot keys=%s",
            last_err,
            [k for k in _last_balance_snapshot.keys() if k != "total"],
        )
        return dict(_last_balance_snapshot)
    log.error("fetch_balance: %s (no cached snapshot yet)", last_err)
    return {}



def mark_to_market_crypto_usdt(free_balances: dict) -> tuple[float, dict[str, float]]:
    """
    Sum USDT value of every positive non-stablecoin holding using live tickers.

    Args:
        free_balances: balance dict from fetch_balance() — uses 'total' sub-dict if present

    Returns:
        (crypto_total_usdt, per_asset_usdt_value)
    """
    total = 0.0
    breakdown: dict[str, float] = {}
    if not isinstance(free_balances, dict) or not free_balances:
        return 0.0, breakdown

    total_bal = free_balances.get("total") or free_balances
    if not isinstance(total_bal, dict):
        return 0.0, breakdown

    for asset, qty in total_bal.items():
        a = str(asset).upper()
        if a in ("USDT", "USD", "USDC", "BUSD", "FDUSD", "DAI"):
            continue
        if _active_exchange() == "binance":
            try:
                from core.exchange.binance_wallet import is_ignored_wallet_asset

                if is_ignored_wallet_asset(a):
                    continue
            except Exception:
                pass
        try:
            q = float(qty or 0.0)
        except (TypeError, ValueError):
            continue
        if q <= 1e-9:
            continue
        sym = f"{a}/USDT"
        px = _mtm_price_for_symbol(sym)
        if px <= 0:
            continue
        v = q * px
        breakdown[a] = v
        total += v

    if breakdown:
        log.debug(
            "[EQUITY_MTM] crypto MTM (%s): %s → total=%.4f USDT",
            _active_exchange(),
            {k: f"{v:.4f}" for k, v in breakdown.items()},
            total,
        )
    return total, breakdown


_EKUITAS_PASAR: dict = {"ts": 0.0, "nilai": 0.0}


def _bybit_ekuitas_pasar() -> float:
    """22 Okt 2026: ekuitas akun = jumlah (saldo tiap koin x harga pasar terkini). Bybit demo hanya memperbarui usdValue/totalEquity
    saat saldo berubah (05:24-05:40 tetap 184.185,89 padahal nilai pasar 183.942). Stablecoin dinilai dengan kurs dompet
    (usdValue/walletBalance) seperti Bybit; koin lain harga last ticker. Cache 30 dtk; gagal -> 0 (pemanggil memakai angka Bybit).
    BYBIT_EKUITAS_PASAR=off mematikan."""
    import os
    if os.environ.get("BYBIT_EKUITAS_PASAR", "on").strip().lower() == "off":
        return 0.0
    now = _time.time()
    if now - _EKUITAS_PASAR["ts"] < 30 and _EKUITAS_PASAR["nilai"] > 0:
        return _EKUITAS_PASAR["nilai"]
    try:
        ex = get_live_exchange_bybit()
        koin = (ex.privateGetV5AccountWalletBalance({"accountType": "UNIFIED"})["result"]["list"][0].get("coin") or [])
        stabil = {"USDT", "USDC", "USDE", "FDUSD", "DAI", "TUSD", "USD1", "PYUSD"}
        lain = {str(c["coin"]): float(c.get("walletBalance") or 0) for c in koin
                if str(c.get("coin")) not in stabil and float(c.get("walletBalance") or 0) > 0}
        harga = {}
        if lain:
            tk = ex.fetch_tickers([f"{k}/USDT" for k in lain if f"{k}/USDT" in (ex.markets or {})])
            harga = {k.split("/")[0]: float(v.get("last") or 0) for k, v in (tk or {}).items()}
        total = 0.0
        for c in koin:
            k, wb, uv = str(c.get("coin")), float(c.get("walletBalance") or 0), float(c.get("usdValue") or 0)
            if wb <= 0:
                continue
            if k in stabil:
                total += uv if uv > 0 else wb
            elif harga.get(k, 0) > 0:
                total += wb * harga[k]
            else:
                total += uv                                            # tanpa harga pasar: pakai nilai Bybit
        if total > 0:
            _EKUITAS_PASAR.update(ts=now, nilai=total)
        return total
    except Exception:                                                  # noqa: BLE001
        log.debug("[EKUITAS_PASAR] gagal", exc_info=True)
        return 0.0


def total_equity_from_balances(free_balances: dict) -> tuple[float, float, float]:
    """
    Full portfolio equity: cash + mark-to-market positions.

    Bybit (USDT): returns (usdt_cash, crypto_mtm_usdt, total_usdt)
    Indodax (IDR): returns (quote_cash, crypto_mtm_quote, total_idr)

    Returns:
        (cash, crypto_mtm, total_equity)
    """
    if not isinstance(free_balances, dict):
        return 0.0, 0.0, 0.0
    if _active_exchange() == "binance":
        total_bal = (
            free_balances.get("total")
            if isinstance(free_balances.get("total"), dict)
            else free_balances
        )
        local_usdt = float(
            (total_bal.get("USDT") if isinstance(total_bal, dict) else None)
            or free_balances.get("USDT")
            or 0
        )
        local_crypto, _ = mark_to_market_crypto_usdt(free_balances)
        local_total = local_usdt + local_crypto
        has_crypto = _balance_has_material_crypto(free_balances)

        if local_usdt > 0 and local_crypto > 0:
            return local_usdt, local_crypto, local_total

        if has_crypto and local_crypto <= 0:
            try:
                from binance_executor import peek_binance_balance_cache

                snap = peek_binance_balance_cache(max_age_s=3600.0)
                if snap:
                    snap_crypto = float(snap.get("crypto_mtm") or 0)
                    snap_usdt = float(snap.get("USDT") or local_usdt)
                    snap_total = float(snap.get("equity") or 0)
                    if snap_crypto > 0:
                        total = snap_total if snap_total > 0 else snap_usdt + snap_crypto
                        return max(local_usdt, snap_usdt), snap_crypto, total
            except Exception:
                log.debug("[EQUITY_ALIGN] binance cache snap skipped", exc_info=True)

        # Prefer the cycle's fetch_balance snapshot when fully valued.
        if local_total > 0 and local_usdt > 0 and not has_crypto:
            return local_usdt, local_crypto, local_total
        try:
            from binance_executor import fetch_binance_balance

            bal_snap = fetch_binance_balance()
            usdt = float(bal_snap.get("USDT") or 0)
            crypto_mtm = float(bal_snap.get("crypto_mtm") or 0)
            total = float(bal_snap.get("equity") or 0)
            if total <= 0:
                crypto_mtm = local_crypto if local_crypto > 0 else crypto_mtm
                if crypto_mtm <= 0:
                    crypto_mtm, _ = mark_to_market_crypto_usdt(free_balances)
                usdt = max(usdt, local_usdt)
                total = usdt + crypto_mtm
            elif crypto_mtm <= 0:
                crypto_mtm = max(local_crypto, max(0.0, total - usdt))
            usdt = max(usdt, local_usdt)
            total = max(total, usdt + crypto_mtm)
            return usdt, crypto_mtm, total
        except Exception:
            log.debug("[EQUITY_ALIGN] binance path skipped", exc_info=True)
        if local_total > 0:
            return local_usdt, local_crypto, local_total
    # Bybit: align with Bybit UI — usdValue cash + totalEquity when enabled.
    if _active_exchange() == "bybit":
        try:
            from bybit_executor import (
                bybit_equity_use_reported_total,
                fetch_bybit_balance,
                fetch_bybit_reported_equity,
            )

            bal_snap = fetch_bybit_balance()
            usdt = float(bal_snap.get("USDT") or 0)
            if usdt <= 0:
                total_bal = free_balances.get("total") or free_balances
                usdt = float(total_bal.get("USDT", 0) or 0)
            reported = float(bal_snap.get("equity") or 0)
            if reported <= 0:
                reported = fetch_bybit_reported_equity()
            _pasar = _bybit_ekuitas_pasar()                            # 22 Okt 2026: demo Bybit membekukan usdValue/totalEquity
            if _pasar > 0 and reported > 0 and abs(_pasar - reported) / reported < 0.05:
                reported = _pasar                                      # sanity: beda > 5% = data harga janggal -> tetap angka Bybit
            if bybit_equity_use_reported_total() and reported > 0:
                crypto_mtm = max(0.0, reported - usdt)
                if crypto_mtm == 0 and usdt < reported:
                    crypto_mtm, _ = mark_to_market_crypto_usdt(free_balances)
                    crypto_mtm = max(0.0, min(crypto_mtm, reported - usdt))
                log.debug(
                    "[EQUITY_ALIGN] bybit totalEquity=%.4f usdt_cash=%.4f crypto_mtm=%.4f",
                    reported,
                    usdt,
                    crypto_mtm,
                )
                return usdt, crypto_mtm, reported
        except Exception:
            log.debug("[EQUITY_ALIGN] reported equity path skipped", exc_info=True)

        total_bal = free_balances.get("total") or free_balances
        usdt = float(total_bal.get("USDT", 0) or 0)
        if usdt <= 0:
            usdt = float(free_balances.get("USDT", 0) or 0)
        if "total" not in free_balances:
            try:
                from bybit_executor import fetch_bybit_balance

                usdt_total = float(fetch_bybit_balance().get("USDT") or 0)
                if usdt_total > usdt:
                    usdt = usdt_total
            except Exception:
                pass
        crypto_mtm, _ = mark_to_market_crypto_usdt(free_balances)
        total = usdt + crypto_mtm
        return usdt, crypto_mtm, total
    return 0.0, 0.0, 0.0


def fetch_order(pair: str, order_id: str) -> Optional[dict]:
    try:
        ex = get_live_exchange()
        return ex.fetch_order(order_id, normalize_pair(pair))
    except Exception as e:
        log.error("fetch_order [%s]: %s", pair, e)
        return None


def cancel_order(pair: str, order_id: str, side: str = "buy") -> bool:
    try:
        ex = get_live_exchange()
        ex.cancel_order(order_id, normalize_pair(pair))
        return True
    except Exception as e:
        log.error("cancel_order [%s]: %s", pair, e)
        return False


# ══════════════════════════════════════════════
# LIQUIDITY GUARDS
# ══════════════════════════════════════════════
def is_liquid(pair: str) -> bool:
    return fetch_ticker(pair).get("volume", 0) >= config.MIN_VOLUME_QUOTE


def is_low_spread(pair: str) -> bool:
    return get_spread_pct(pair) <= config.MAX_SPREAD_PCT


# ══════════════════════════════════════════════
# DYNAMIC PAIR SELECTION
# ══════════════════════════════════════════════

# Pairs that always appear first in the ranked list regardless of volume.
# Ensures BTC and ETH are always evaluated even in thin markets.
_PRIORITY_PAIRS = ["BTC/USDT", "ETH/USDT"]


def get_tradeable_pairs() -> list[str]:
    """Return ranked USDT pairs from bulk tickers (Bybit)."""
    import config as _cfg
    bulk = fetch_all_tickers_quote(priority=PRIORITY_LOW)
    if not bulk:
        return list(_cfg.FALLBACK_PAIRS)
    passed: list[tuple[str, float]] = []
    for pair, ticker in bulk.items():
        if not str(pair).endswith("/USDT"):
            continue
        last = float(ticker.get("last") or 0)
        volume = float(ticker.get("volume") or 0)
        if last <= 0 or volume < _cfg.DYNAMIC_MIN_VOLUME_QUOTE:
            continue
        if spread_from_ticker(ticker) > _cfg.DYNAMIC_MAX_SPREAD_PCT:
            continue
        passed.append((pair, volume))
    if not passed:
        return list(_cfg.FALLBACK_PAIRS)
    passed.sort(key=lambda x: x[1], reverse=True)
    ranked = [p for p, _ in passed]
    result: list[str] = []
    for p in _PRIORITY_PAIRS:
        if p in ranked:
            result.append(p)
            ranked.remove(p)
    result.extend(ranked)
    return result[:15]



# V8 multi asset cache support


# ==========================================================
# ML FEATURE CACHE V2
# ==========================================================
ML_FEATURE_CACHE_V2 = True

def normalize_ml_feature(value, min_val=0, max_val=100):
    try:

        value = float(value)

        if max_val == min_val:
            return 0.0

        norm = (value - min_val) / (max_val - min_val)

        return round(max(0.0, min(norm, 1.0)), 6)

    except Exception:
        return 0.0
