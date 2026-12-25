"""
market_scanner.py — Bybit USDT market scanning and ranking.
"""

import os
import threading
import time
from typing import Any, Optional

import pandas as pd

import config
import data as market_data
from core.data import api_budget
from core.data.api_budget import PRIORITY_HIGH, PRIORITY_LOW, PRIORITY_MEDIUM, get_budget_stats
from core.data import scanner_state
from core.logging.logger import get_logger
from core.analysis.regime_detector import detect_regime_detail
from core.analysis.orderbook_analyzer import get_orderbook_metrics
from core.analysis.pair_execution_intelligence import pair_score_adjustments
from core.prediction.predictive_market_behavior import assess_predictive_market_behavior
from core.prediction.continuation_exhaustion import assess_continuation_exhaustion
from core.risk.adaptive_compression import compressed_operational_target, position_size_compression_multiplier
from core.prediction.predictive_market_behavior import _clamp01  # local util
from core.analysis.universe_quality import pair_allowed_in_universe, resolve_universe_mode
from core.exchange import wilayah

log = get_logger("scanner")

_PRIORITY_PAIRS = ["BTC/USDT", "ETH/USDT"]


def get_scanner_health() -> dict[str, Any]:
    import data as market_data

    ex = market_data._market_data_exchange()
    hybrid = ex != str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    return {"pairs_source": ex, "hybrid": hybrid, "ok": True}


# ══════════════════════════════════════════════
# EXCHANGE SINGLETON (public market data)
# ══════════════════════════════════════════════
_exchange_public: Optional[Any] = None


def _get_public_exchange() -> Any:
    global _exchange_public
    if _exchange_public is None:
        import data as market_data

        _exchange_public = market_data._get_public_exchange()
    return _exchange_public


# ══════════════════════════════════════════════
# PAIR FORMAT HELPERS
# ══════════════════════════════════════════════
def normalize_pair(pair: str) -> str:
    """Ensure CCXT unified format 'BTC/IDR'."""
    if "/" in pair:
        return pair.upper()
    if "_" in pair:
        base, quote = pair.upper().split("_", 1)
        return f"{base}/{quote}"
    return pair.upper()


def _safe_float(val, default: float = 0.0) -> float:
    try:
        return float(val) if val is not None else default
    except (TypeError, ValueError):
        return default


# ══════════════════════════════════════════════
# OHLCV
# ══════════════════════════════════════════════
def fetch_ohlcv(
    pair: str,
    timeframe: str = "1h",
    limit: int = 120,
) -> pd.DataFrame:
    """Indodax-native OHLCV (delegates to data layer)."""
    return market_data.fetch_ohlcv(pair, timeframe=timeframe, limit=limit)


# ══════════════════════════════════════════════
# TICKER & ORDERBOOK  (Indodax public)
# ══════════════════════════════════════════════
def fetch_ticker(pair: str, *, priority: int = PRIORITY_HIGH) -> dict:
    return market_data.fetch_ticker(pair, priority=priority)


def fetch_orderbook(pair: str, depth: int = 5, *, priority: int = PRIORITY_MEDIUM) -> dict:
    return market_data.fetch_orderbook(pair, depth=depth, priority=priority)


def get_spread_pct(pair: str, *, priority: int = PRIORITY_MEDIUM) -> float:
    return market_data.get_spread_pct(pair, priority=priority)


# ══════════════════════════════════════════════
# PAIRS LIST — exchange-aware fallback
# ══════════════════════════════════════════════
_bybit_ticker_cache: dict = {}
_bybit_ticker_cache_ts: float = 0.0
_BYBIT_TICKER_TTL: float = 90.0  # seconds

def _merge_bybit_tickers(bybit_tickers: dict):
    """Merge Bybit tickers into cache for volume sorting."""
    global _bybit_ticker_cache
    _bybit_ticker_cache = bybit_tickers


def _fetch_all_quote_pairs() -> tuple[list[str], str]:
    """USDT pair universe from Binance + Bybit tickers (merged, deduplicated)."""
    global _bybit_ticker_cache_ts
    import time as _time
    all_pairs = set()
    src_parts = []

    # Primary: Binance (data exchange)
    bulk = market_data.fetch_all_tickers_quote(priority=PRIORITY_LOW)
    if bulk:
        binance_pairs = [p for p in bulk if str(p).endswith("/USDT")]
        all_pairs.update(binance_pairs)
        src_parts.append(f"binance:{len(binance_pairs)}")

    # Secondary: Bybit (execution exchange) — catch pairs not on Binance
    # Cache 90s to avoid hammering Bybit API every cycle (~10s)
    bybit_tickers = {}
    _now = _time.time()
    _bybit_age = _now - _bybit_ticker_cache_ts
    if _bybit_age < _BYBIT_TICKER_TTL and _bybit_ticker_cache:
        bybit_tickers = _bybit_ticker_cache
        _bybit_pairs_from_cache = [s for s in bybit_tickers if s.endswith("/USDT")]
        all_pairs.update(_bybit_pairs_from_cache)
        src_parts.append(f"bybit:{len(_bybit_pairs_from_cache)}(cached)")
    else:
        try:
            import ccxt
            ex = ccxt.bybit(wilayah.opsi_ccxt())
            markets = ex.load_markets()
            bybit_pairs = [s for s in markets if s.endswith("/USDT") and markets[s].get("active")]
            all_pairs.update(bybit_pairs)
            src_parts.append(f"bybit:{len(bybit_pairs)}")
            # Fetch Bybit tickers for volume data
            bybit_tickers = ex.fetch_tickers(bybit_pairs[:200])
            _bybit_ticker_cache_ts = _now
        except Exception:
            pass

    if all_pairs:
        pairs = sorted(all_pairs)
        # Merge Bybit tickers into market_data cache for volume sorting
        try:
            if bybit_tickers:
                _merge_bybit_tickers(bybit_tickers)
        except Exception:
            pass
        return pairs, "+".join(src_parts)

    fallback = list(
        getattr(
            config,
            "FALLBACK_PAIRS",
            ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"],
        )
    )
    return fallback, "bybit_fallback"


# ══════════════════════════════════════════════
# VOLUME SPIKE DETECTION
# ══════════════════════════════════════════════
def has_volume_spike(df: pd.DataFrame) -> bool:
    """
    Returns True if the most recent closed candle shows a volume spike.
    Current candle volume ≥ VOLUME_SPIKE_MULTIPLIER × rolling average.
    We use iloc[-2] (last CLOSED candle) to avoid the still-forming candle.
    """
    if len(df) < config.VOLUME_LOOKBACK_BARS + 2:
        return False
    avg_vol     = df["volume"].iloc[-(config.VOLUME_LOOKBACK_BARS + 2):-2].mean()
    last_vol    = df["volume"].iloc[-2]
    if avg_vol <= 0:
        return False
    spike_ratio = last_vol / avg_vol
    return spike_ratio >= config.VOLUME_SPIKE_MULTIPLIER


# ══════════════════════════════════════════════
# DYNAMIC PAIR SELECTION
# ══════════════════════════════════════════════
def _urut_volume(pairs: list, bulk: dict) -> list:
    """Urutkan pair menurut volume quote 24 jam MENURUN.

    Diperbaiki 20 Sep 2026 (PATCH U3): sebelumnya kandidat diurut ABJAD
    (sorted() di _fetch_all_quote_pairs) lalu DIPOTONG 80 sebelum urut volume.
    Akibat terukur: BTC (peringkat volume 1), ETH (2), BNB (5), SOL (6),
    UNI (26), LINK (29), XRP (31) TIDAK pernah masuk universe scan, sementara
    57/80 pair yang masuk berperingkat >200. Volume 24 jam 80-abjad 3,82 B
    vs 80-volume 81.285 B = rasio 21.276x.

    Beban API TIDAK bertambah: tetap 80 pair diperiksa, ticker bulk sudah ada.
    FAIL-SAFE: bulk kosong / tidak bisa dibaca -> kembalikan urutan asli.
    """
    if not bulk or not pairs:
        return list(pairs)
    bobot = {}
    for _p in pairs:
        try:
            _t = bulk.get(_p) or {}
            _v = float(_t.get("volume") or 0)
            _last = float(_t.get("last") or 0)
            _qv = float(_t.get("quoteVolume") or 0)
            # volume quote = base x harga, atau langsung quoteVolume
            vol_quote = max((_v * _last) if (_last > 0 and _v > 0) else 0, _qv)
            bobot[_p] = vol_quote
        except Exception:
            bobot[_p] = 0.0
    return sorted(pairs, key=lambda x: -bobot.get(x, 0.0))


# 5 Okt 2026: get_tradeable_pairs() dipanggil >=2x per siklus (main.py, pair_management,
# sektor) dan tiap panggilan membuat ccxt.bybit() baru + load_markets() + fetch_tickers(392)
# + bulk Binance (~3 dtk). Terukur: siklus 0,1 dtk -> 8-12 dtk saat slot tidak penuh.
# Universe berubah lambat, jadi hasil SUKSES dipakai ulang TTL detik. Hasil fallback
# (API gagal / tidak ada yang lolos filter) TIDAK di-cache. TRADEABLE_PAIRS_TTL_S=0 = nonaktif.
_GTP_LOCK = threading.Lock()
_GTP_CACHE: dict = {"ts": 0.0, "val": None}
_GTP_TLS = threading.local()


def get_tradeable_pairs() -> list[str]:
    try:
        ttl = float(os.environ.get("TRADEABLE_PAIRS_TTL_S", "90") or 0)
    except ValueError:
        ttl = 90.0
    if ttl <= 0:
        return _get_tradeable_pairs_impl()
    with _GTP_LOCK:
        val = _GTP_CACHE["val"]
        if val is not None and (time.time() - _GTP_CACHE["ts"]) < ttl:
            return list(val)
        _GTP_TLS.ok = False
        result = _get_tradeable_pairs_impl()
        if getattr(_GTP_TLS, "ok", False) and result:
            _GTP_CACHE["val"], _GTP_CACHE["ts"] = list(result), time.time()
        return result


def _get_tradeable_pairs_impl() -> list[str]:
    """
    Scan Indodax and return the top pairs that pass all filters.

    Pipeline:
      1. Fetch all IDR pairs from Indodax
      2. Filter: 24h IDR volume ≥ MIN_VOLUME_QUOTE
      4. Filter: spread ≤ MAX_SPREAD_PCT
      5. Filter: valid ticker (non-zero price)
      6. Rank by 24h volume descending
      7. Float priority pairs (BTC, ETH) to top
      8. Return top MAX_SCAN_PAIRS

    Falls back to config.FALLBACK_PAIRS on failure.
    """
    all_pairs, _src = _fetch_all_quote_pairs()
    if all_pairs:
        try:
            from core.exchange.tradable_universe import pair_tradable_on_execution

            filtered = [p for p in all_pairs if pair_tradable_on_execution(p)]
            if filtered:
                all_pairs = filtered
        except Exception:
            pass
    if not all_pairs:
        log.warning("get_tradeable_pairs: API failed — using fallback")
        return list(getattr(config, "FALLBACK_PAIRS", ["BTC/USDT", "ETH/USDT"]))

    bulk = market_data.fetch_all_tickers_quote(priority=PRIORITY_LOW) or {}

    # Fetch Bybit tickers directly for volume data
    try:
        import ccxt as _ccxt
        _ex = _ccxt.bybit(wilayah.opsi_ccxt())
        _ex.load_markets()
        _valid_bybit = set(s for s in _ex.markets if s.endswith("/USDT") and _ex.markets[s].get("active"))
        _to_fetch = sorted(_valid_bybit)
        _bybit_tickers = _ex.fetch_tickers(_to_fetch) if _to_fetch else {}
        _merged = 0
        for _bp, _bt in _bybit_tickers.items():
            if _bp not in bulk:
                bulk[_bp] = _bt
                _merged += 1
            else:
                # Use Bybit data if it has higher volume
                _bq = float(bulk[_bp].get("quoteVolume") or 0)
                _bv = float(bulk[_bp].get("volume") or 0)
                _bl = float(bulk[_bp].get("last") or 0)
                _binance_vol = max(_bq, _bv * _bl if _bl > 0 else 0)
                _bybit_vol = float(_bt.get("quoteVolume") or 0)
                if _bybit_vol > _binance_vol:
                    bulk[_bp] = _bt
                    _merged += 1
        log.info("[BYBIT_MERGE] fetched=%d merged=%d bulk_total=%d", len(_bybit_tickers), _merged, len(bulk))
    except Exception as _bybit_e:
        log.warning("[BYBIT_MERGE] error: %s", _bybit_e)

    # PATCH U3: urut VOLUME menurun SEBELUM memotong 80 (dulu abjad -> salah pair)
    candidates = _urut_volume(list(all_pairs), bulk)

    passed: list[tuple[str, float]] = []
    scan_set = set(candidates[:200])
    for pair in scan_set:
        try:
            ticker = bulk.get(pair) if bulk else fetch_ticker(pair, priority=PRIORITY_LOW)
            last = ticker.get("last", 0.0)
            volume = ticker.get("quoteVolume") or (ticker.get("volume", 0.0) * last if last > 0 else 0) or 0
            if last <= 0 or volume < config.MIN_VOLUME_QUOTE:
                continue
            spread = market_data.spread_from_ticker(ticker)
            if spread > config.MAX_SPREAD_PCT:
                continue
            passed.append((pair, volume))
        except Exception as e:
            log.warning(f"get_tradeable_pairs: error on {pair}: {e}")

    if not passed:
        _fb = list(getattr(config, "FALLBACK_PAIRS", ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT"]))
        log.warning("No pairs passed filters — using fallback: %s", _fb[:3])
        return _fb

    passed.sort(key=lambda x: x[1], reverse=True)
    ranked = [pair for pair, _ in passed]

    # Float priority pairs
    result: list[str] = []
    for p in _PRIORITY_PAIRS:
        if p in ranked:
            result.append(p)
            ranked.remove(p)
    result.extend(ranked)
    result = result[:config.MAX_SCAN_PAIRS]

    log.info(
        f"Dynamic pairs selected ({len(result)}): {result} | "
        f"scanned={len(candidates[:40])} passed={len(passed)}"
    )
    # PATCH U3: jejak urutan — 12 teratas seharusnya pair volume tertinggi
    try:
        log.info(
            "[SCAN_ORDER] urut=VOLUME menurun | 12 teratas=%s",
            [str(x) for x in candidates[:12]],
        )
    except Exception:
        pass
    _GTP_TLS.ok = True   # hanya jalur sukses (bukan fallback) yang boleh di-cache
    return result


# ══════════════════════════════════════════════
# MARKET SCANNER v2 — ranked candidates + rejection
# ══════════════════════════════════════════════
def _safe_df(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    return df


def _compute_atr_pct(df: pd.DataFrame, period: int = 14) -> float:
    """ATR% proxy from OHLCV (decimal fraction, not percent)."""
    try:
        if df is None or df.empty or len(df) < period + 2:
            return 0.0
        prev = df["close"].shift(1)
        tr = pd.concat(
            [
                df["high"] - df["low"],
                (df["high"] - prev).abs(),
                (df["low"] - prev).abs(),
            ],
            axis=1,
        ).max(axis=1)
        atr = tr.ewm(span=period, adjust=False).mean().iloc[-1]
        c = float(df["close"].iloc[-1])
        return float(atr) / max(c, 1e-9)
    except Exception:
        return 0.0


def _volume_spike_quality(df: pd.DataFrame) -> float:
    """0..1 map volume spike ratio onto a bounded quality score."""
    try:
        if df is None or df.empty or "volume" not in df.columns:
            return 0.0
        if len(df) < config.MIN_CANDLE_BARS:
            return 0.0
        # Use closed candles; compare last vs rolling mean (exclude last bar).
        tail = df["volume"].astype(float)
        last = float(tail.iloc[-2])
        avg = float(tail.iloc[-(config.MIN_CANDLE_BARS + 1) : -2].mean())
        if avg <= 0:
            return 0.0
        ratio = last / avg
        # Map [1.0 .. 2.0] → [0 .. 1]
        return _clamp01((ratio - 1.0) / 1.0)
    except Exception:
        return 0.0


def _volume_spike_ratio(df: pd.DataFrame) -> float:
    """Raw volume spike ratio: last_closed / rolling_mean."""
    try:
        if df is None or df.empty or "volume" not in df.columns:
            return 0.0
        if len(df) < config.MIN_CANDLE_BARS:
            return 0.0
        tail = df["volume"].astype(float)
        last = float(tail.iloc[-2])
        avg = float(tail.iloc[-(config.MIN_CANDLE_BARS + 1) : -2].mean())
        if avg <= 0:
            return 0.0
        return max(0.0, last / avg)
    except Exception:
        return 0.0


def _candle_wick_ratio(df: pd.DataFrame) -> float:
    """High wick dominance proxy: 0..1 (larger means wick aggression)."""
    try:
        if df is None or df.empty or len(df) < 2:
            return 0.0
        last = df.iloc[-1]
        o = float(last["open"])
        h = float(last["high"])
        l = float(last["low"])
        c = float(last["close"])
        rng = max(h - l, 1e-12)
        upper_w = (h - max(o, c)) / rng
        lower_w = (min(o, c) - l) / rng
        return _clamp01(max(upper_w, lower_w))
    except Exception:
        return 0.0


def compute_market_score(
    *,
    predictive: dict,
    volume_quality: float,
    spread_quality: float = 0.5,
    soft_penalty: float = 0.0,
    personality_adj: float = 0.0,
) -> dict:
    """
    market_score =
      momentum + volume_quality + liquidity + trend_strength + predictive_confidence
      + spread_quality - trap_risk - spread_penalty - volatility_penalty - soft_penalty
      + personality_adj
    """
    cont = float(predictive.get("continuation_probability", 0.0) or 0.0)
    exec_q = float(predictive.get("execution_quality_prediction", 0.0) or 0.0)
    trend_strength = float(predictive.get("regime_continuation_probability", 0.0) or 0.0)
    predictive_conf = float(predictive.get("predictive_confidence", 0.0) or 0.0)
    trap_risk = float(predictive.get("trap_probability", 0.0) or 0.0)
    spread_penalty = float(predictive.get("spread_expansion_risk", 0.0) or 0.0)
    atr_pct = float(predictive.get("atr_pct", 0.0) or 0.0)
    vol_penalty = _clamp01(max(0.0, atr_pct - 0.02) * 8.0)

    momentum_score = _clamp01(cont)
    liquidity_score = _clamp01(exec_q)
    sq = _clamp01(spread_quality)

    raw = (
        momentum_score
        + float(volume_quality)
        + liquidity_score
        + trend_strength
        + predictive_conf
        + sq
        - trap_risk
        - spread_penalty
        - vol_penalty
        - float(soft_penalty)
        + float(personality_adj)
    )
    return {
        "market_score": round(float(raw), 5),
        "momentum_score": round(float(momentum_score), 5),
        "liquidity_score": round(float(liquidity_score), 5),
        "trend_strength": round(float(trend_strength), 5),
        "predictive_confidence": round(float(predictive_conf), 5),
        "trap_risk": round(float(trap_risk), 5),
        "spread_penalty": round(float(spread_penalty), 5),
        "spread_quality": round(float(sq), 5),
        "volatility_penalty": round(float(vol_penalty), 5),
        "soft_penalty": round(float(soft_penalty), 5),
    }


def _spread_quality_from_frac(spread_frac: float) -> float:
    """Tighter spread → higher quality (0..1)."""
    s = max(0.0, float(spread_frac or 0.0))
    soft = float(getattr(config, "SCANNER_SOFT_SPREAD_PCT", 0.012) or 0.012)
    if s <= soft:
        return 1.0
    if s >= float(getattr(config, "SCANNER_HARD_SPREAD_PCT", 0.05) or 0.05):
        return 0.0
    return _clamp01(1.0 - (s - soft) / max(soft, 1e-9))


def _ticker_broken(ticker: dict) -> bool:
    last = float(ticker.get("last", 0) or 0)
    bid = float(ticker.get("bid", 0) or 0)
    ask = float(ticker.get("ask", 0) or 0)
    if last <= 0:
        return True
    if bid > 0 and ask > 0 and ask < bid:
        return True
    return False


def _hard_reject(
    *,
    pair: str,
    ticker: dict,
    volume: float,
    spread_frac: float,
) -> Optional[str]:
    if _ticker_broken(ticker):
        return "broken_ticker"
    last = float(ticker.get("last", 0) or 0)
    if last <= 0:
        return "zero_last_price"
    if volume < float(getattr(config, "SCANNER_DEAD_VOLUME_QUOTE", 3_000) or 3_000):
        return "dead_liquidity"
    if spread_frac > float(getattr(config, "SCANNER_HARD_SPREAD_PCT", 0.05) or 0.05):
        return "spread_hard"
    disabled = getattr(config, "DISABLED_PAIRS", set()) or set()
    if pair in disabled:
        return "disabled_pair"
    try:
        from core.analysis.asset_classifier import is_stablecoin_twin_pair

        if is_stablecoin_twin_pair(pair):
            return "stablecoin_twin_pair"
    except Exception:
        pass
    return None


def _soft_penalties(
    *,
    spread_frac: float,
    volume: float,
    vol_ratio: float,
    predictive: Optional[dict],
    extra_codes: list[str],
) -> float:
    pen = 0.0
    soft_spread = float(getattr(config, "SCANNER_SOFT_SPREAD_PCT", 0.012) or 0.012)
    dyn_vol = float(getattr(config, "DYNAMIC_MIN_VOLUME_QUOTE", 100_000) or 100_000)
    soft_vol = float(getattr(config, "SCANNER_SOFT_VOLUME_QUOTE", 500_000) or 500_000)

    if spread_frac > soft_spread:
        pen += min(0.25, (spread_frac - soft_spread) * 12.0)
    if volume < dyn_vol:
        pen += 0.12
    elif volume < soft_vol:
        pen += 0.06

    min_spike = float(getattr(config, "SCANNER_MIN_VOLUME_SPIKE_RATIO", 1.05) or 1.05)
    soft_spike = float(getattr(config, "SCANNER_SOFT_MIN_VOLUME_SPIKE", 0.95) or 0.95)
    if vol_ratio < min_spike:
        if vol_ratio < soft_spike:
            pen += 0.18
        else:
            pen += 0.08 * (min_spike - vol_ratio) / max(min_spike - soft_spike, 1e-9)

    if isinstance(predictive, dict):
        if float(predictive.get("trap_probability", 0) or 0) >= 0.20:
            pen += 0.10
        if float(predictive.get("predictive_confidence", 1) or 1) < 0.35:
            pen += 0.08

    code_pen = {
        "spread_too_wide": 0.10,
        "atr_explosive": 0.08,
        "excessive_wick_ratio": 0.06,
        "execution_quality_poor": 0.08,
        "slippage_risk": 0.06,
        "sell_wall_proximity": 0.05,
    }
    for c in extra_codes:
        pen += code_pen.get(c, 0.04)
    return round(min(0.55, pen), 5)


def _smart_reject_codes(
    *,
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    atr_pct: float,
    spread_frac: float,
    orderbook_metrics: Optional[object],
    predictive: Optional[dict] = None,
) -> list[str]:
    """
    Aggressive FOMO rejection codes based on deterministic observable proxies.

    Note: predictive is optional; trap/liquidity-fake are best computed using
    predictive layer output (pre_signal).
    """
    reasons: list[str] = []

    # Spread too large (execution economics)
    spread_frac_thr = float(getattr(config, "DYNAMIC_MAX_SPREAD_PCT", 0.01) or 0.01)
    if float(spread_frac or 0.0) > spread_frac_thr:
        reasons.append("spread_too_wide")

    # ATR explosion
    atr_exp_thr = float(getattr(config, "REGIME_ATR_HIGH_PCT", 0.025) or 0.025)
    if float(atr_pct or 0.0) >= atr_exp_thr:
        reasons.append("atr_explosive")

    # Wick aggression
    wick = _candle_wick_ratio(df_primary)
    if wick >= 0.6:
        reasons.append("excessive_wick_ratio")

    # Continuation exhaustion (ATR/VWAP/impulse) — MCE may waive for display / soft scoring only
    ce = assess_continuation_exhaustion(df_primary)
    if ce.get("blocked"):
        try:
            from core.momentum import apply_mce_exhaustion_governance, evaluate_momentum_continuation

            mce = evaluate_momentum_continuation(
                df_primary,
                df_1h=df_primary,
                df_4h=df_trend,
                ob_met=orderbook_metrics,
                predictive_pre=predictive,
                spread_frac=float(spread_frac or 0),
                pair=pair,
            )
            ce = apply_mce_exhaustion_governance(
                ce,
                mce,
                spread_frac=float(spread_frac or 0),
                predictive_pre=predictive if isinstance(predictive, dict) else {},
            )
            if not ce.get("blocked"):
                pass
            else:
                reasons.append("continuation_exhaustion")
        except Exception:
            reasons.append("continuation_exhaustion")

    # Predictive-aware filters (trap, exec quality, sell walls)
    if isinstance(predictive, dict):
        if float(predictive.get("trap_probability", 0.0) or 0.0) >= 0.25:
            reasons.append("liquidity_fake_or_trap")
        if float(predictive.get("execution_quality_prediction", 1.0) or 0.0) <= 0.25:
            reasons.append("execution_quality_poor")
        if float(predictive.get("slippage_probability", 0.0) or 0.0) >= 0.60:
            reasons.append("slippage_risk")

    # Sell wall proximity (from orderbook_metrics if available)
    if orderbook_metrics is not None:
        try:
            if getattr(orderbook_metrics, "sell_wall_present", False):
                dist = float(getattr(orderbook_metrics, "sell_wall_distance", 99.0) or 99.0)
                if dist <= 0.5:
                    reasons.append("sell_wall_proximity")
        except Exception:
            pass

    return reasons


def scan_market_for_watchlist(
    *,
    risk: Any | None = None,
    btc_bias: str = "neutral",
    protected_pairs: Optional[list[str]] = None,
    equity_quote: float = 0.0,
) -> dict[str, Any]:
    """
    Rate-limit-aware two-stage scanner.

    Stage 1 (cheap): bulk ticker_all — volume/spread filter, no orderbook/OHLCV.
    Stage 2 (deep): orderbook + OHLCV + predictive for top-N + protected pairs only.
    """
    t0 = time.time()
    t_stage1 = time.time()
    rejected: list[dict[str, Any]] = []
    universe_mode = resolve_universe_mode(equity_quote=float(equity_quote or 0))
    protected = {normalize_pair(p) for p in (protected_pairs or []) if p}
    for p in _PRIORITY_PAIRS:
        protected.add(p)
    # ── 2026-07-19: majors selalu dievaluasi tiap cycle ──────────────────
    # Kuota 4 slot majors jarang terpakai karena scanner
    # momentum jarang menominasikan majors. Protected = ikut deep-scan stage 2
    # + masuk watchlist; TIDAK memaksa entry — semua gate kualitas tetap berlaku.
    if bool(getattr(config, "SCANNER_INCLUDE_MAJORS", False)):
        _quote = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT")
        for _b in (getattr(config, "MAJOR_CRYPTO_BASES", ()) or ()):
            protected.add(normalize_pair(f"{_b}/{_quote}"))
    try:
        from core.intelligence.bybit_radar_pairs import list_radar_pairs

        for p in list_radar_pairs():
            protected.add(normalize_pair(p))
    except Exception:
        log.debug("[BYBIT_RADAR] protected merge skipped", exc_info=True)

    streak = float(getattr(getattr(risk, "state", None), "consecutive_losses", 0) or 0)
    dd_mult = float(position_size_compression_multiplier(risk)) if risk is not None else 1.0
    min_pred_conf = float(getattr(config, "SCANNER_MIN_PREDICTIVE_CONF", 0.38) or 0.38)
    min_pred_conf = min_pred_conf + (1.0 - dd_mult) * 0.10 + (0.03 if streak >= 2 else 0.0)
    min_pred_conf = float(min(0.65, max(0.22, min_pred_conf)))

    from core.analysis.discovery_profile import (
        effective_watchlist_size,
        log_discovery_profile,
        pair_passes_safe_discovery,
        scanner_float,
        scanner_int,
    )

    max_scan = scanner_int("MAX_SCAN_PAIRS", 200)
    stage1_top = min(scanner_int("SCANNER_STAGE1_TOP_N", 80), max_scan)
    stage2_max = scanner_int("SCANNER_STAGE2_MAX_DEEP", 20)
    batch_size = min(scanner_int("SCANNER_BATCH_SIZE", 200), max_scan)
    try:
        from core.ops.boot_api_grace import (
            effective_stage1_top,
            effective_stage2_cap,
            is_boot_api_grace_active,
        )

        if is_boot_api_grace_active():
            stage1_top = effective_stage1_top(stage1_top)
            stage2_max = effective_stage2_cap(stage2_max)
            log.warning(
                "[BOOT_API_GRACE] scanner capped stage1_top=%s stage2_max=%s",
                stage1_top,
                stage2_max,
            )
    except Exception:
        pass
    degraded = api_budget.is_throttle_active() or get_budget_stats().get("degraded_mode")

    if degraded:
        stage2_max = max(3, stage2_max // 2)
        log.warning("[SCANNER] degraded mode — deep analysis capped at %s", stage2_max)

    health = get_scanner_health()
    trending_snapshot: dict[str, Any] = {"enabled": False, "rows": [], "count": 0}
    try:
        from core.intelligence.trending_coin_engine import decay_registry

        decay_registry()
    except Exception:
        pass
    pairs_source = "bulk_ticker"
    scanned_pairs = 0
    skipped_budget = 0
    cached_pairs = 0

    # ── STAGE 1: single bulk ticker request ─────────────────────────────
    all_tickers: dict[str, dict] = {}
    if bool(getattr(config, "SCANNER_USE_BULK_TICKER", True)):
        all_tickers = market_data.fetch_all_tickers_quote(priority=PRIORITY_LOW)
        if all_tickers:
            cached_pairs = 1
    if not all_tickers:
        pairs_source = "pair_list_fallback"
        all_pairs, pairs_source = _fetch_all_quote_pairs()
        offset = scanner_state.get_batch_offset()
        batch, new_off = scanner_state.rotating_slice(all_pairs, batch_size, offset)
        scanner_state.set_batch_offset(new_off)
        if not api_budget.is_throttle_active():
            for pair in batch[: int(getattr(config, "MAX_SCAN_PAIRS", 30) or 30)]:
                norm = normalize_pair(pair)
                if not api_budget.can_request(PRIORITY_LOW, "ticker"):
                    break
                t = fetch_ticker(norm, priority=PRIORITY_LOW)
                if t.get("last", 0) > 0:
                    all_tickers[norm] = t
        else:
            log.warning("[SCANNER] bulk ticker failed — throttle active, skip per-pair fallback")
        scanned_pairs = len(batch)
    else:
        scanned_pairs = len(all_tickers)

    from core.analysis.pair_validation import is_valid_trading_pair

    candidates_fast: list[tuple[str, dict]] = []
    for norm, ticker in all_tickers.items():
        if not is_valid_trading_pair(norm):
            continue
        try:
            from core.exchange.tradable_universe import pair_tradable_on_execution

            if not pair_tradable_on_execution(norm):
                continue
        except Exception:
            pass
        if not pair_allowed_in_universe(
            norm, universe_mode, protected=(norm in protected)
        ):
            if len(rejected) < 200:
                rejected.append(
                    {"pair": norm, "reason": "universe_quality", "code": universe_mode}
                )
            continue
        # ── PATCH-25: saring pakai tier kualitas (FAIL-OPEN) ────────────
        if not (norm in protected):
            try:
                from core.analysis.universe_tiers import pair_in_tiers
                if not pair_in_tiers(norm):
                    rejected.append({"pair": norm, "reason": "universe_tier",
                                     "tier": None})
                    continue
            except Exception:
                pass

        volume = float(ticker.get("volume", 0.0) or 0.0)
        spread_frac = market_data.spread_from_ticker(ticker)
        hard = _hard_reject(
            pair=norm, ticker=ticker, volume=volume, spread_frac=spread_frac
        )
        if hard:
            if len(rejected) < 200:
                rejected.append({"pair": norm, "reason": hard, "code": hard})
            continue
        ok_safe, safe_reason = pair_passes_safe_discovery(
            norm, volume_quote=volume, spread_frac=spread_frac
        )
        if not ok_safe:
            if len(rejected) < 200:
                rejected.append({"pair": norm, "reason": safe_reason, "code": safe_reason})
            continue
        pct = float(ticker.get("percentage", 0) or 0)
        candidates_fast.append(
            (
                norm,
                {
                    "ticker": ticker,
                    "spread": spread_frac,
                    "volume": volume,
                    "pct_change": pct,
                },
            )
        )

    candidates_fast.sort(
        key=lambda x: (float(x[1].get("volume", 0) or 0), abs(float(x[1].get("pct_change", 0) or 0))),
        reverse=True,
    )

    top_gainers_board: list[dict[str, Any]] = []
    top_gainer_keys: set[str] = set()
    try:
        from core.intelligence.bybit_top_gainers import (
            build_top_gainers_board,
            gainer_pair_keys,
            ingest_gainers_to_trending,
        )

        top_gainers_board = build_top_gainers_board(candidates_fast)
        top_gainer_keys = gainer_pair_keys(top_gainers_board)
        if top_gainers_board:
            ingest_gainers_to_trending(top_gainers_board)
            log.info(
                "[TOP_GAINERS] board=%s min_pct=%.2f top=%s",
                len(top_gainers_board),
                float(getattr(config, "SCANNER_TOP_GAINERS_MIN_PCT", 0.8) or 0.8),
                ",".join(str(r.get("pair") or "") for r in top_gainers_board[:5]),
            )
    except Exception:
        log.debug("[TOP_GAINERS] board build skipped", exc_info=True)

    universe_layer1: list[dict[str, Any]] = []
    if bool(getattr(config, "SHADOW_UNIVERSE_V6_ENABLED", True)):
        try:
            from core.ml.shadow_universe_diversity import layer1_composite

            cap_l1 = int(getattr(config, "SHADOW_UNIVERSE_LAYER1_MAX", 500) or 500)
            for pair, m in candidates_fast[:cap_l1]:
                spread = float(m.get("spread", 0) or 0)
                universe_layer1.append(
                    {
                        "pair": pair,
                        "volume": float(m.get("volume", 0) or 0),
                        "spread": spread,
                        "liquidity_score": round(
                            min(1.0, float(m.get("volume", 0) or 0) / max(1.0, float(getattr(config, "SHADOW_UNIVERSE_VOL_NORM", 5e6) or 5e6))),
                            4,
                        ),
                        "trend_score": round(min(1.0, abs(float(m.get("pct_change", 0) or 0)) / 8.0), 4),
                        "volatility_score": round(min(1.0, abs(float(m.get("pct_change", 0) or 0)) / 15.0), 4),
                        "composite_score": layer1_composite(m),
                        "layer": "full_market_scan",
                    }
                )
        except Exception:
            log.debug("[UNIVERSE_V6] layer1 build skipped", exc_info=True)

    # Rotating deep-analysis pool from liquid universe
    liquid_pairs = [p for p, _ in candidates_fast]
    offset = scanner_state.get_batch_offset()
    rotate_batch, new_off = scanner_state.rotating_slice(liquid_pairs, batch_size, offset)
    scanner_state.set_batch_offset(new_off)

    # ── HYBRID SHORTLIST: volume-top + momentum carveout ─────────────────
    # Pure volume sort always favors the same major coins.
    # Reserve a slice for top momentum movers so high-% gainers get
    # deep analysis even when their absolute volume is smaller.
    momentum_carveout = scanner_int("SCANNER_MOMENTUM_CARVEOUT_N", 15)
    volume_slots = max(stage1_top - momentum_carveout, stage1_top // 2)

    # Top by volume (primary quality signal)
    volume_shortlist = [p for p, _ in candidates_fast[:volume_slots]]

    # Top by abs % change among remaining liquid pairs (momentum signal)
    momentum_candidates = sorted(
        candidates_fast,
        key=lambda x: abs(float(x[1].get("pct_change", 0) or 0)),
        reverse=True,
    )
    momentum_shortlist = [
        p for p, _ in momentum_candidates[:momentum_carveout * 2]
        if p not in set(volume_shortlist)
    ][:momentum_carveout]

    # Merge: volume-first ordering preserved, momentum additions appended
    stage1_shortlist_set = dict.fromkeys(volume_shortlist + momentum_shortlist)
    stage1_shortlist = list(stage1_shortlist_set.keys())[:stage1_top]
    deep_pairs: list[str] = []
    try:
        from core.intelligence.bybit_top_gainers import merge_into_shortlists

        stage1_shortlist, deep_pairs = merge_into_shortlists(
            top_gainers_board,
            stage1_shortlist=stage1_shortlist,
            deep_pairs=deep_pairs,
            stage1_cap=stage1_top + int(getattr(config, "SCANNER_TOP_GAINERS_DEEP_FORCE", 6) or 6),
        )
    except Exception:
        pass
    log.info(
        "[SCANNER_HYBRID_SHORTLIST] volume_slots=%s momentum_carveout=%s "
        "volume_pairs=%s momentum_added=%s total=%s gainers=%s",
        volume_slots, momentum_carveout,
        len(volume_shortlist), len(momentum_shortlist), len(stage1_shortlist),
        len(top_gainers_board),
    )
    try:
        from core.intelligence.trending_coin_engine import ingest_trending_list

        ingest_trending_list(stage1_shortlist[:12], source="bybit_trending", base_score=0.62)
    except Exception:
        pass
    log.info(
        "[SCAN_STAGE_TIMING] stage=stage1_bulk_filter duration_ms=%.0f pairs=%s candidates=%s",
        (time.time() - t_stage1) * 1000.0,
        scanned_pairs,
        len(candidates_fast),
    )
    t_stage2 = time.time()
    for p in protected:
        if p not in deep_pairs:
            deep_pairs.append(p)
    for p in stage1_shortlist:
        if p not in deep_pairs:
            deep_pairs.append(p)
    for p in rotate_batch[: max(0, stage2_max)]:
        if p not in deep_pairs:
            deep_pairs.append(p)
    deep_pairs = deep_pairs[: stage2_max + len(protected)]

    # ── STAGE 2: deep analysis (budgeted) ───────────────────────────────
    # Hard deadline: never let stage2 run beyond SCANNER_STAGE2_DEADLINE_S
    # from the start of the scan cycle. Prevents cycle hangs on API timeout storms.
    stage2_deadline = t0 + scanner_float("SCANNER_STAGE2_DEADLINE_S", 30.0)
    df_btc_primary = None
    try:
        if bool(getattr(config, "STRESS_CELAH_ENABLED", True)):
            df_btc_primary = fetch_ohlcv(
                config.BTC_PAIR,
                timeframe=config.TIMEFRAME_PRIMARY,
                limit=int(config.CANDLES_LIMIT or 120),
            )
            if df_btc_primary is not None and df_btc_primary.empty:
                df_btc_primary = None
    except Exception:
        df_btc_primary = None
    ohlcv_ready: list[dict[str, Any]] = []

    # ── PERBAIKAN-Y (19 Sep 2026): fetch OHLCV PARALEL ──────────────
    # AKAR keterlambatan siklus (terukur, bukan dugaan):
    #   loop di bawah memanggil fetch_ohlcv 2x per pair SECARA SERIAL
    #   = 82 panggilan jaringan untuk 41 pair.
    #   Ukur: serial 41 pair = 10,78 s (produksi terukur 13,8-15,0 s)
    #         paralel-4 41  =  4,04 s -> 2,67x lebih cepat
    #   3 pengulangan konsisten. workers=6 dan 8 LEBIH LAMBAT (GIL).
    #
    # Hanya FETCH yang paralel. Seluruh logika penilaian tetap di jalur
    # utama secara urut -> perilaku keputusan TIDAK berubah.
    _t_fetch = time.time()
    _stage2_workers = int(
        getattr(config, "SCANNER_STAGE2_FETCH_WORKERS", 4) or 4
    )
    _fetch_targets: list[tuple[str, float]] = []
    for pair in deep_pairs:
        if time.time() > stage2_deadline:
            log.warning(
                "[SCANNER_STAGE2_DEADLINE] pair=%s skipped — stage2 deadline exceeded (%.1fs)",
                pair,
                float(getattr(config, "SCANNER_STAGE2_DEADLINE_S", 30) or 30),
            )
            skipped_budget += 1
            continue
        if not api_budget.can_request(PRIORITY_MEDIUM, "ohlcv"):
            skipped_budget += 1
            continue
        spread_frac = float(
            next((m[1]["spread"] for m in candidates_fast if m[0] == pair), 0.01)
        )
        _fetch_targets.append((pair, spread_frac))

    def _fetch_pair_ohlcv(_item: tuple[str, float]) -> tuple[str, float, Any, Any]:
        _pair, _spread = _item
        _dfp = fetch_ohlcv(
            _pair,
            timeframe=config.TIMEFRAME_PRIMARY,
            limit=int(config.CANDLES_LIMIT or 120),
        )
        _dft = fetch_ohlcv(
            _pair,
            timeframe=config.TIMEFRAME_TREND,
            limit=int(config.CANDLES_LIMIT or 180),
        )
        return (_pair, _spread, _dfp, _dft)

    _fetched: list[tuple[str, float, Any, Any]] = []
    if _fetch_targets:
        try:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=max(1, _stage2_workers)) as _ex:
                _fetched = list(_ex.map(_fetch_pair_ohlcv, _fetch_targets))
        except Exception:
            log.warning("[SCANNER_STAGE2_FETCH] paralel gagal — jatuh ke serial", exc_info=True)
            _fetched = [_fetch_pair_ohlcv(_t) for _t in _fetch_targets]

    for pair, spread_frac, df_primary, df_trend in _fetched:
        if time.time() > stage2_deadline:
            skipped_budget += 1
            continue
        if df_primary is None or df_primary.empty:
            rejected.append({"pair": pair, "reason": "ohlcv_unavailable", "code": "no_ohlcv"})
            continue
        if df_trend is None or df_trend.empty:
            continue

        atr_pct = _compute_atr_pct(
            df_primary, period=int(getattr(config, "ATR_PERIOD", 14) or 14)
        )
        vol_ratio = _volume_spike_ratio(df_primary)
        vol_q = _volume_spike_quality(df_primary) if vol_ratio > 0 else 0.0

        ce = assess_continuation_exhaustion(df_primary)
        if ce.get("blocked"):
            rejected.append({"pair": pair, "reason": "continuation_exhaustion", "code": "ce_block"})
            continue

        ohlcv_ready.append(
            {
                "pair": pair,
                "df_primary": df_primary,
                "df_trend": df_trend,
                "atr_pct": atr_pct,
                "volume_quality": vol_q,
                "vol_ratio": vol_ratio,
                "spread_frac": spread_frac,
            }
        )

    _fetch_ms = (time.time() - _t_fetch) * 1000.0
    _t_anal = time.time()
    _t_a1 = time.time()
    sector_rotation_block: dict[str, Any] = {}
    sector_strength_map: dict[str, float] = {}
    try:
        from core.sector_rotation import compute_scan_cycle_strength

        sector_rotation_block = compute_scan_cycle_strength(ohlcv_ready)
        sector_strength_map = dict(sector_rotation_block.get("strength_by_sector") or {})
    except Exception:
        log.debug("[SECTOR_ROTATION] scan strength skipped", exc_info=True)
    _a1_ms = (time.time() - _t_a1) * 1000.0

    _t_a2 = time.time()
    capital_flow_coin_rows: list[dict[str, Any]] = []
    try:
        from core.capital_flow.sector_flow import build_coin_rows_from_ohlcv

        capital_flow_coin_rows = build_coin_rows_from_ohlcv(ohlcv_ready)
    except Exception:
        log.debug("[CAPITAL_FLOW] coin rows skipped", exc_info=True)
    _a2_ms = (time.time() - _t_a2) * 1000.0

    ranked: list[dict[str, Any]] = []
    deep_candidates: list[dict[str, Any]] = []

    def _attach_mce_fields(row: dict[str, Any], payload: dict[str, Any], pre: dict[str, Any], ob_met) -> None:
        try:
            from core.momentum.momentum_continuation_engine import evaluate_momentum_continuation

            mce = evaluate_momentum_continuation(
                payload["df_primary"],
                df_1h=payload["df_primary"],
                df_4h=payload["df_trend"],
                ob_met=ob_met,
                predictive_pre=pre,
                spread_frac=float(payload.get("spread_frac", 0) or 0),
                pair=str(row.get("pair", "")),
            )
            row["continuation_score"] = mce.get("continuation_score")
            row["momentum_state"] = mce.get("momentum_state")
            row["rv_score"] = mce.get("rv_score")
            row["pullback_quality"] = mce.get("pullback_quality")
            row["expansion_quality"] = mce.get("expansion_quality")
            row["euphoria_risk"] = mce.get("euphoria_risk")
            row["continuation_allow"] = mce.get("continuation_allow")
        except Exception:
            pass

    def _scanner_candidate_row(
        *,
        pair: str,
        payload: dict[str, Any],
        pre: dict[str, Any],
        market_components: dict[str, Any],
        pers: dict[str, Any],
        status: str,
        ob_met: Any,
        rd: Any = None,
    ) -> dict[str, Any]:
        # Propagate detected regime so enqueue pipeline has a real value.
        # Fallback is UNKNOWN — never TRENDING — to avoid false regime collisions.
        _regime_val = str(getattr(rd, "regime", None) or "UNKNOWN").upper() if rd is not None else "UNKNOWN"
        row = {
            "pair": pair,
            "status": status,
            "regime": _regime_val,
            "protected": pair in protected,
            "market_score": market_components["market_score"],
            "momentum_score": market_components["momentum_score"],
            "volume_quality": float(payload["volume_quality"]),
            "liquidity_score": market_components["liquidity_score"],
            "trend_strength": market_components["trend_strength"],
            "predictive_confidence": market_components["predictive_confidence"],
            "trap_risk": market_components["trap_risk"],
            "spread_penalty": market_components["spread_penalty"],
            "spread_quality": market_components["spread_quality"],
            "volatility_penalty": market_components["volatility_penalty"],
            "soft_penalty": market_components["soft_penalty"],
            "continuation_probability": pre.get("continuation_probability"),
            "execution_quality_prediction": pre.get("execution_quality_prediction"),
            "personality_tag": pers.get("tag", ""),
            "trending_attention_score": market_components.get("trending_attention_score", 0.0),
            "trending_boost_multiplier": market_components.get("trending_boost_multiplier", 1.0),
            "market_score_raw": market_components.get("market_score_raw", market_components["market_score"]),
            "trending_reject_reason": market_components.get("trending_reject_reason", ""),
        }
        _attach_mce_fields(row, payload, pre, ob_met)
        if bool(getattr(config, "OPPORTUNITY_SCANNER_ENABLED", True)):
            try:
                from core.scanner.opportunity_scanner import score_opportunity

                opp = score_opportunity(
                    pair,
                    payload.get("df_primary"),
                    payload.get("df_trend"),
                    ob_met=ob_met,
                    rank_hint=0,
                )
                row["opportunity_score"] = opp.get("opportunity_score")
                row["early_expansion"] = opp.get("early_expansion")
                row["opportunity_acceleration"] = opp.get("acceleration")
                row["sustainability_score"] = opp.get("sustainability_score")
            except Exception:
                pass
        if bool(getattr(config, "STRESS_CELAH_ENABLED", True)) and df_btc_primary is not None:
            try:
                from core.intelligence.opportunity_under_stress import score_celah_opportunity

                celah = score_celah_opportunity(
                    pair,
                    payload.get("df_primary"),
                    df_btc_primary,
                    coin_vol_ratio=float(payload.get("vol_ratio") or 0),
                )
                row["celah_score"] = celah.get("celah_score")
                row["celah_tier"] = celah.get("celah_tier")
                row["is_celah"] = celah.get("is_celah")
                row["rs_vs_btc"] = celah.get("rs_vs_btc")
                row["volume_decouple"] = celah.get("volume_decouple")
            except Exception:
                log.debug("[CELAH] score failed pair=%s", pair, exc_info=True)
        try:
            from core.sector_map import resolve_sector

            sec = resolve_sector(pair)
            row["sector"] = sec
            raw = float(sector_strength_map.get(sec) or 0.0)
            row["sector_strength"] = round(raw * 100.0 if raw <= 1.0 else raw, 1)
        except Exception:
            pass
        return row

    # ── PERBAIKAN-AB (19 Sep 2026): pra-fetch ticker + orderbook PARALEL ──
    # AKAR loop_rank_ms = 4.809 ms (99,2% dari analisis_ms):
    #   loop di bawah memanggil fetch_ticker + get_orderbook_metrics
    #   SECARA SERIAL per pair (2 panggilan jaringan x 41 pair).
    # Terukur (proses bersih, 41 pair):
    #   fetch_ticker serial          =  8,40 s (205 ms/pair)
    #   get_orderbook_metrics serial = 18,45 s (450 ms/pair)
    #   fetch_ticker paralel-6       =  0,76 s (11,08x lebih cepat)
    # Hanya FETCH yang paralel; keputusan tetap urut di loop utama.
    _lr_prio: list[tuple[str, int]] = []
    for _pl in ohlcv_ready:
        _pr = _pl["pair"]
        _lr_prio.append((_pr, PRIORITY_HIGH if _pr in protected else PRIORITY_MEDIUM))

    def _fetch_ticker_and_ob(_item: tuple[str, int]):
        _pair, _prio = _item
        _tk = None
        try:
            _tk = fetch_ticker(_pair, priority=_prio)
        except Exception:
            _tk = None
        _ob = None
        if api_budget.can_request(_prio, "orderbook"):
            try:
                _ob = get_orderbook_metrics(_pair, depth=10)
            except Exception:
                _ob = None
        return (_pair, _tk, _ob)

    _lr_fetched: dict[str, tuple[Any, Any]] = {}
    if _lr_prio:
        _lr_workers = int(getattr(config, "SCANNER_LOOPRANK_FETCH_WORKERS", 6) or 6)
        try:
            from concurrent.futures import ThreadPoolExecutor as _TPE

            with _TPE(max_workers=max(1, _lr_workers)) as _ex2:
                for _p2, _tk2, _ob2 in _ex2.map(_fetch_ticker_and_ob, _lr_prio):
                    _lr_fetched[_p2] = (_tk2, _ob2)
        except Exception:
            log.warning("[SCANNER_LR_FETCH] paralel gagal — jatuh ke serial", exc_info=True)
            for _t in _lr_prio:
                _p2, _tk2, _ob2 = _fetch_ticker_and_ob(_t)
                _lr_fetched[_p2] = (_tk2, _ob2)

    for payload in ohlcv_ready:
        pair = payload["pair"]
        prio = PRIORITY_HIGH if pair in protected else PRIORITY_MEDIUM
        ticker, ob_met = _lr_fetched.get(pair, (None, None))
        if ticker is None:
            try:
                ticker = fetch_ticker(pair, priority=prio)
            except Exception:
                ticker = None
        if ob_met is None and not api_budget.can_request(prio, "orderbook"):
            skipped_budget += 1

        rd = None
        try:
            rd = detect_regime_detail(payload["df_trend"])
        except Exception:
            rd = None

        pre = assess_predictive_market_behavior(
            pair,
            payload["df_primary"],
            payload["df_trend"],
            rd,
            ob_met,
            ticker,
            btc_bias,
            signal=None,
            phase="pre_signal",
        )
        pre["atr_pct"] = float(payload["atr_pct"])

        vetoed = not pre.get("allow_entry", True) and pair not in protected

        extra_codes = _smart_reject_codes(
            pair=pair,
            df_primary=payload["df_primary"],
            df_trend=payload["df_trend"],
            atr_pct=float(payload["atr_pct"]),
            spread_frac=float(payload["spread_frac"]),
            orderbook_metrics=ob_met,
            predictive=pre,
        )
        soft = _soft_penalties(
            spread_frac=float(payload["spread_frac"]),
            volume=float(ticker.get("volume", 0) or 0),
            vol_ratio=float(payload["vol_ratio"]),
            predictive=pre,
            extra_codes=extra_codes if pair not in protected else [],
        )
        if float(pre.get("predictive_confidence") or 0.0) < min_pred_conf:
            soft += 0.06

        pers = pair_score_adjustments(pair)
        soft = max(0.0, soft - float(pers.get("score_bonus", 0) or 0))
        sq = _spread_quality_from_frac(float(payload["spread_frac"]))
        market_components = compute_market_score(
            predictive=pre,
            volume_quality=float(payload["volume_quality"]),
            spread_quality=sq,
            soft_penalty=soft,
            personality_adj=float(pers.get("score_adj", 0) or 0),
        )
        try:
            from core.intelligence.trending_coin_engine import evaluate_trending_boost

            tboost = evaluate_trending_boost(
                pair=pair,
                liquidity_acceleration=float(pre.get("execution_quality_prediction") or 0.0),
                spread_frac=float(payload.get("spread_frac") or 0.0),
                atr_pct=float(payload.get("atr_pct") or 0.0),
            )
        except Exception:
            tboost = {"boost_applied": False, "boost_multiplier": 1.0, "attention_score": 0.0}
        raw_ms = float(market_components.get("market_score") or 0.0)
        if bool(tboost.get("boost_applied")):
            boosted = raw_ms * float(tboost.get("boost_multiplier") or 1.0)
            market_components["market_score_raw"] = round(raw_ms, 5)
            market_components["market_score"] = round(boosted, 5)
            market_components["trending_attention_score"] = float(tboost.get("attention_score") or 0.0)
            market_components["trending_boost_multiplier"] = float(tboost.get("boost_multiplier") or 1.0)
        else:
            market_components["market_score_raw"] = round(raw_ms, 5)
            market_components["trending_attention_score"] = float(tboost.get("attention_score") or 0.0)
            market_components["trending_boost_multiplier"] = 1.0
            market_components["trending_reject_reason"] = str(tboost.get("reject_reason") or "")

        try:
            from core.intelligence.bybit_top_gainers import apply_live_score_boost

            market_components = apply_live_score_boost(
                market_components,
                pair=pair,
                gainer_keys=top_gainer_keys,
            )
        except Exception:
            pass

        if bool(getattr(config, "STRESS_CELAH_ENABLED", True)) and df_btc_primary is not None:
            try:
                from core.intelligence.opportunity_under_stress import (
                    apply_celah_market_boost,
                    score_celah_opportunity,
                )

                _celah = score_celah_opportunity(
                    pair,
                    payload.get("df_primary"),
                    df_btc_primary,
                    coin_vol_ratio=float(payload.get("vol_ratio") or 0),
                )
                market_components = apply_celah_market_boost(market_components, _celah)
            except Exception:
                pass

        if vetoed:
            veto = str(pre.get("hard_veto_reason") or "predictive_veto")
            rejected.append({"pair": pair, "reason": veto, "code": veto})
            row = _scanner_candidate_row(
                pair=pair,
                payload=payload,
                pre=pre,
                market_components=market_components,
                pers=pers,
                status="deep",
                ob_met=ob_met,
                rd=rd,
            )
            deep_candidates.append(row)
            continue

        ranked.append(
            _scanner_candidate_row(
                pair=pair,
                payload=payload,
                pre=pre,
                market_components=market_components,
                pers=pers,
                status="ranked",
                ob_met=ob_met,
                rd=rd,
            )
        )

    _a3_ms = (time.time() - _t_a2) * 1000.0 - _a2_ms
    ranked.sort(key=lambda r: float(r.get("market_score") or 0.0), reverse=True)
    deep_candidates.sort(
        key=lambda r: float(r.get("market_score") or 0.0), reverse=True
    )

    ranked_pairs_set = {str(r.get("pair") or "") for r in ranked}
    deep_only = [
        r for r in deep_candidates if str(r.get("pair") or "") not in ranked_pairs_set
    ]
    display_candidates = list(ranked) + deep_only
    display_candidates = display_candidates[:5]

    tgt = (
        compressed_operational_target(risk)
        if risk is not None
        else int(getattr(config, "TARGET_OPEN_POSITIONS", 4) or 4)
    )
    watch_n = effective_watchlist_size(target_open_positions=tgt)
    log_discovery_profile(target_open_positions=tgt)
    try:
        from core.intelligence.bybit_top_gainers import prioritize_watchlist

        watchlist = prioritize_watchlist(ranked, top_gainers_board, watch_n=watch_n)
    except Exception:
        watchlist = [r["pair"] for r in ranked[:watch_n]]
    fallback_active = False
    fallback_reason = ""

    if not watchlist:
        from core.ops.scanner_fallback import build_smart_fallback_watchlist

        fb = build_smart_fallback_watchlist(
            protected_pairs=list(protected),
            max_size=watch_n,
            reason="ranked_zero",
        )
        watchlist = list(fb.get("watchlist") or [])
        fallback_active = True
        fallback_reason = "ranked_zero"
        log.warning(
            "Scanner ranked=0 — smart fallback n=%d reason=%s",
            len(watchlist),
            fallback_reason,
        )

    for p in protected:
        if p not in watchlist and len(watchlist) < watch_n:
            watchlist.insert(0, p)

    try:
        from core.intelligence.bybit_radar_pairs import pin_radar_on_watchlist

        watchlist = pin_radar_on_watchlist(watchlist, watch_n)
    except Exception:
        log.debug("[BYBIT_RADAR] watchlist pin skipped", exc_info=True)

    try:
        from core.analysis.discovery_profile import expand_watchlist_for_screening

        watchlist, _pad_meta = expand_watchlist_for_screening(
            watchlist,
            ranked_rows=ranked,
            deep_rows=deep_candidates,
            stage1_shortlist=stage1_shortlist,
            protected=protected,
            watch_n=watch_n,
        )
    except Exception:
        log.debug("[DISCOVERY_PAD] watchlist expand skipped", exc_info=True)

    scanner_state.update_scanner_persistence(
        watchlist=watchlist,
        ranked_candidates=ranked,
        batch_offset=scanner_state.get_batch_offset(),
    )

    _anal_ms = (time.time() - _t_anal) * 1000.0
    log.info(
        "[ANAL_BREAKDOWN] sector_ms=%.0f flow_ms=%.0f loop_rank_ms=%.0f "
        "watchlist_ms=%.0f total_anal_ms=%.0f",
        _a1_ms,
        _a2_ms,
        _a3_ms,
        max(0.0, _anal_ms - _a1_ms - _a2_ms - _a3_ms),
        _anal_ms,
    )
    log.info(
        "[STAGE2_BREAKDOWN] fetch_ms=%.0f analisis_ms=%.0f total_ms=%.0f pairs=%d deep=%d",  # noqa: E501
        _fetch_ms,
        _anal_ms,
        _fetch_ms + _anal_ms,
        len(deep_pairs),
        len(ohlcv_ready),
    )
    log.info(
        "[SCAN_STAGE_TIMING] stage=stage2_deep_analysis duration_ms=%.0f pairs=%s deep_ready=%s skipped_budget=%s",
        (time.time() - t_stage2) * 1000.0,
        len(deep_pairs),
        len(ohlcv_ready),
        skipped_budget,
    )
    elapsed = time.time() - t0
    if elapsed > scanner_float("SCANNER_STAGE_MAX_S", 60.0):
        log.warning(
            "[SCANNER_TIMEOUT_ABORT] elapsed=%.1fs budget=%.1fs stage1=%d deep=%d",
            elapsed,
            scanner_float("SCANNER_STAGE_MAX_S", 60.0),
            len(candidates_fast),
            len(ohlcv_ready),
        )
    budget = get_budget_stats()
    top_gainers = top_gainers_board or ranked[: int(getattr(config, "SCANNER_TOP_GAINERS_N", 15) or 15)]
    rejected_ui = rejected[: int(getattr(config, "SCANNER_MAX_REJECTED_FOR_UI", 40) or 40)]

    avg_spread = 0.0
    if candidates_fast:
        spreads = [float(m[1].get("spread", 0) or 0) for m in candidates_fast[:20]]
        avg_spread = sum(spreads) / max(len(spreads), 1)

    mode = "degraded" if degraded else "normal"
    if budget.get("throttle_count", 0):
        mode = "throttle_active"
    if fallback_active:
        mode = "fallback"

    log.info(
        "[SCANNER] stage1=%d deep=%d ranked=%d watch=%d elapsed=%.1fs api_used=%s/%s skipped=%s",
        len(candidates_fast),
        len(ohlcv_ready),
        len(ranked),
        len(watchlist),
        elapsed,
        budget.get("used_last_minute"),
        budget.get("limit_per_minute"),
        skipped_budget,
    )
    try:
        from core.intelligence.trending_coin_engine import snapshot as trending_snapshot_fn

        trending_snapshot = trending_snapshot_fn(limit=12)
    except Exception:
        trending_snapshot = {"enabled": False, "rows": [], "count": 0}

    celah_pasar: dict[str, Any] = {"enabled": False, "gaps": []}
    try:
        from core.intelligence.opportunity_under_stress import (
            rank_celah_candidates,
            refresh_celah_cache_from_scanner,
        )

        refresh_celah_cache_from_scanner(
            {
                "ranked_candidates": ranked,
                "deep_candidates": deep_only,
                "display_candidates": display_candidates,
            }
        )
        _gaps = rank_celah_candidates(ranked + deep_only)
        celah_pasar = {
            "enabled": bool(getattr(config, "STRESS_CELAH_ENABLED", True)),
            "gaps": _gaps,
            "gap_count": len(_gaps),
        }
    except Exception:
        log.debug("[CELAH] scanner snapshot failed", exc_info=True)

    try:
        from core.intelligence.bybit_radar_pairs import radar_snapshot as _radar_snapshot

        _radar_meta = _radar_snapshot()
    except Exception:
        _radar_meta = {"enabled": False, "pairs": [], "count": 0}

    return {
        "watchlist": watchlist,
        "universe_layer1": universe_layer1,
        "ranked_candidates": ranked[: max(10, len(ranked))],
        "deep_candidates": deep_only[: max(10, len(deep_only))],
        "display_candidates": display_candidates,
        "top_gainers": top_gainers,
        "rejected_pairs": rejected_ui,
        "scan_meta": {
            "universe_mode": universe_mode,
            "fallback_active": fallback_active,
            "fallback_reason": fallback_reason,
            "last_scan_ok_ts": time.time(),
            "scanned_pairs": scanned_pairs,
            "pairs_source": pairs_source,
            "stage1_candidates": len(candidates_fast),
            "stage1_shortlist": len(stage1_shortlist),
            "deep_analysis_pairs": len(deep_pairs),
            "ohlcv_ready": len(ohlcv_ready),
            "ranked_pass": len(ranked),
            "deep_scored": len(deep_only),
            "display_showing": len(display_candidates),
            "skipped_budget": skipped_budget,
            "watchlist_size": len(watchlist),
            "scan_elapsed_sec": round(elapsed, 2),
            "scanner_mode": mode,
            "bybit_radar": _radar_meta,
            "batch_offset": scanner_state.get_batch_offset(),
            "engine": "rate_aware_v1",
        },
        "market_health": {
            "spread_quality": round(1.0 - min(1.0, avg_spread / 0.02), 3),
            "scanner_health": mode,
            "liquidity_condition": (
                "healthy" if avg_spread < 0.008 else "moderate" if avg_spread < 0.015 else "stressed"
            ),
            "active_candidates": len(ranked),
            "timeout_count": int(health.get("timeout_count", 0) or 0),
        },
        "budget_snapshot": budget,
        "trending_intelligence": trending_snapshot,
        "celah_pasar": celah_pasar,
        "sector_rotation": sector_rotation_block,
        "capital_flow_coin_rows": capital_flow_coin_rows,
    }


# ==========================================================
# JARVIS PATCH NOTES
# ==========================================================
# Scanner priorities:
# 1. Liquidity quality
# 2. Spread stability
# 3. Volume acceleration
# 4. Momentum emergence
#
# Avoid:
# - dead markets
# - fake low-volume breakouts
# - wide spread traps


# ============================================================
# JARVIS SCANNER PATCH
# ============================================================
# Reduce excessive full rescans.
# Intended future behavior:
# - full scan 60s
# - shortlist execution 15s
