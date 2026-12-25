"""
btc_filter.py — BTC/IDR global market filter.

Logic:
  • Use EMA50 vs EMA200 on the BTC 4H chart (via Binance proxy)
  • If BTC is bearish → block ALL new entries
  • If BTC is neutral or bullish → allow entries

We also detect price structure (higher highs / lower lows) as a secondary
confirmation, but the primary signal is the EMA cross.
"""

import pandas as pd
from typing import Optional

import config
from core.logging.logger import get_logger
import core.analysis.market_scanner as scanner

log = get_logger("btc_filter")


# ══════════════════════════════════════════════
# INDICATORS
# ══════════════════════════════════════════════
def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _prepare_btc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema_fast"] = _ema(df["close"], config.BTC_EMA_FAST)
    df["ema_slow"] = _ema(df["close"], config.BTC_EMA_SLOW)
    return df


# ══════════════════════════════════════════════
# PRICE STRUCTURE (secondary filter)
# ══════════════════════════════════════════════
def _detect_price_structure(df: pd.DataFrame, lookback: int = 5) -> str:
    """
    Detect higher-high/lower-low structure over last `lookback` swing points.

    Returns: "bullish" | "bearish" | "neutral"
    """
    if len(df) < lookback * 2:
        return "neutral"

    highs  = df["high"].iloc[-lookback:]
    lows   = df["low"].iloc[-lookback:]

    hh = highs.iloc[-1] > highs.iloc[0]   # most recent high > oldest high
    lh = highs.iloc[-1] < highs.iloc[0]   # lower high
    hl = lows.iloc[-1]  > lows.iloc[0]    # higher low
    ll = lows.iloc[-1]  < lows.iloc[0]    # lower low

    if hh and hl:
        return "bullish"   # higher highs AND higher lows
    if lh and ll:
        return "bearish"   # lower highs AND lower lows
    return "neutral"


# ══════════════════════════════════════════════
# MAIN BTC BIAS FUNCTION
# ══════════════════════════════════════════════
def get_btc_bias() -> str:
    """
    Determine the current BTC trend.

    Returns: "bullish" | "bearish" | "neutral"

    Method:
      1. Fetch BTC 4H candles via Binance proxy
      2. Compute EMA50 and EMA200
      3. EMA50 > EMA200 → bullish
         EMA50 < EMA200 → bearish
      4. Confirm with price structure (higher-high / lower-low)
      5. Disagreement between methods → "neutral"

    Fail-open: returns "neutral" if data is unavailable so the bot
    can still trade (the bot blocks entries only on confirmed bearish).
    """
    df = scanner.fetch_ohlcv(
        config.BTC_PAIR,
        timeframe=config.BTC_TREND_TIMEFRAME,
        limit=config.BTC_EMA_SLOW + 20,
    )

    if df is None or len(df) < config.BTC_EMA_SLOW + 5:
        log.warning("BTC candle data unavailable — defaulting to neutral")
        return "neutral"

    df = _prepare_btc(df)
    last = df.iloc[-1]

    ema_fast = last["ema_fast"]
    ema_slow = last["ema_slow"]

    # EMA-based signal
    if ema_fast > ema_slow:
        ema_bias = "bullish"
    elif ema_fast < ema_slow:
        ema_bias = "bearish"
    else:
        ema_bias = "neutral"

    # Price structure confirmation
    structure = _detect_price_structure(df, lookback=6)

    # Both agree → strong signal
    if ema_bias == "bullish" and structure in ("bullish", "neutral"):
        bias = "bullish"
    elif ema_bias == "bearish" and structure in ("bearish", "neutral"):
        bias = "bearish"
    elif ema_bias == "bullish" and structure == "bearish":
        bias = "neutral"   # contradiction → treat as uncertain
    elif ema_bias == "bearish" and structure == "bullish":
        bias = "neutral"
    else:
        bias = ema_bias    # neutral EMA → use structure or neutral

    log.info(
        f"BTC bias: {bias.upper()} | "
        f"EMA{config.BTC_EMA_FAST}={ema_fast:.2f}  "
        f"EMA{config.BTC_EMA_SLOW}={ema_slow:.2f}  "
        f"ema_bias={ema_bias}  structure={structure}"
    )
    return bias


def allows_entry(btc_bias: str) -> bool:
    """
    Returns True if global market conditions allow new long entries.
    Bearish BTC → block all new entries.
    Neutral or bullish BTC → allow.
    """
    allowed = btc_bias != "bearish"
    if not allowed:
        log.info("BTC filter: BEARISH — blocking all new entries")
    return allowed


# ============================================================
# JARVIS PATCH OVERRIDE
# ============================================================

def jarvis_allow_strong_alt_override(adx_value: float) -> bool:
    return adx_value >= 30


# ============================================================
# JARVIS OVERRIDE PATCH
# ============================================================

def allow_strong_alt_trade(adx_value, ema_trending=True):
    '''
    Allow strong alt trends even during BTC neutral.
    '''
    return adx_value >= 30 and ema_trending


# ============================================================
# JARVIS FORCE OVERRIDE
# ============================================================

def jarvis_force_alt_override(pair: str, adx: float) -> bool:
    strong_pairs = ["XRP", "ADA", "BNB", "DOGE", "SOL", "SUI"]

    if any(x in pair for x in strong_pairs):
        return adx >= 30

    return False


# ============================================================
# JARVIS BTC OVERRIDE
# ============================================================

def jarvis_btc_override(pair, adx, regime):
    if pair == "BTC/IDR":
        return False

    return (
        regime in ("TRENDING", "TRENDING_VOLATILE")
        and adx >= 30
    )
