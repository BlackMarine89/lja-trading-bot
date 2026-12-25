"""
indicators.py — Technical Indicator Library
Pure functions operating on pandas DataFrames.
No side effects, fully testable.
"""

import numpy as np
import pandas as pd
import config


# ─────────────────────────────────────────────
# MOVING AVERAGES
# ─────────────────────────────────────────────
def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def add_emas(df: pd.DataFrame) -> pd.DataFrame:
    """Add EMA20, EMA50, EMA200 columns to df (requires 'close' column)."""
    df = df.copy()
    df["ema20"]  = ema(df["close"], config.EMA_FAST)
    df["ema50"]  = ema(df["close"], config.EMA_MED)
    df["ema200"] = ema(df["close"], config.EMA_SLOW)
    return df


# ─────────────────────────────────────────────
# ATR (Average True Range)
# ─────────────────────────────────────────────
def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Compute ATR. Requires high, low, close columns."""
    h = df["high"]
    l = df["low"]
    c = df["close"].shift(1)
    tr = pd.concat([
        h - l,
        (h - c).abs(),
        (l - c).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def add_atr(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["atr"] = atr(df, config.ATR_PERIOD)
    return df


# ─────────────────────────────────────────────
# RSI
# ─────────────────────────────────────────────
def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain  = delta.clip(lower=0).ewm(span=period, adjust=False).mean()
    loss  = (-delta.clip(upper=0)).ewm(span=period, adjust=False).mean()
    rs    = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def add_rsi(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["rsi"] = rsi(df["close"], config.RSI_PERIOD)
    return df


# ─────────────────────────────────────────────
# VOLUME AVERAGE
# ─────────────────────────────────────────────
def add_volume_avg(df: pd.DataFrame, period: int = 20) -> pd.DataFrame:
    df = df.copy()
    df["vol_avg"] = df["volume"].rolling(period).mean()
    return df


# ─────────────────────────────────────────────
# MARKET STRUCTURE: Swing Highs & Lows
# ─────────────────────────────────────────────
def find_swing_highs(df: pd.DataFrame, window: int = 5) -> pd.Series:
    """Return True where close is a local swing high."""
    return df["high"] == df["high"].rolling(window * 2 + 1, center=True).max()


def find_swing_lows(df: pd.DataFrame, window: int = 5) -> pd.Series:
    """Return True where close is a local swing low."""
    return df["low"] == df["low"].rolling(window * 2 + 1, center=True).min()


def detect_market_structure(df: pd.DataFrame) -> str:
    """
    Classify last N bars as:
    'uptrend'   — Higher Highs + Higher Lows
    'downtrend' — Lower Highs + Lower Lows
    'sideways'  — Mixed / no clear sequence
    """
    highs = df["high"].iloc[-10:].values
    lows  = df["low"].iloc[-10:].values

    hh = all(highs[i] >= highs[i-1] for i in range(1, len(highs)))
    hl = all(lows[i]  >= lows[i-1]  for i in range(1, len(lows)))
    lh = all(highs[i] <= highs[i-1] for i in range(1, len(highs)))
    ll = all(lows[i]  <= lows[i-1]  for i in range(1, len(lows)))

    if hh and hl:
        return "uptrend"
    if lh and ll:
        return "downtrend"
    return "sideways"


# ─────────────────────────────────────────────
# CANDLESTICK PATTERNS
# ─────────────────────────────────────────────
def is_bullish_engulfing(df: pd.DataFrame) -> bool:
    """Check if last two candles form a bullish engulfing pattern."""
    if len(df) < 2:
        return False
    prev = df.iloc[-2]
    curr = df.iloc[-1]
    return (
        prev["close"] < prev["open"]   # prev bearish
        and curr["close"] > curr["open"]  # curr bullish
        and curr["open"]  < prev["close"]
        and curr["close"] > prev["open"]
    )


def is_bearish_engulfing(df: pd.DataFrame) -> bool:
    if len(df) < 2:
        return False
    prev = df.iloc[-2]
    curr = df.iloc[-1]
    return (
        prev["close"] > prev["open"]
        and curr["close"] < curr["open"]
        and curr["open"]  > prev["close"]
        and curr["close"] < prev["open"]
    )


def is_bullish_rejection(df: pd.DataFrame) -> bool:
    """Pin bar / hammer — long lower wick, close near high."""
    candle = df.iloc[-1]
    body   = abs(candle["close"] - candle["open"])
    rng    = candle["high"] - candle["low"]
    if rng == 0:
        return False
    lower_wick = min(candle["open"], candle["close"]) - candle["low"]
    return lower_wick >= body * 2 and candle["close"] >= candle["open"]


def is_bearish_rejection(df: pd.DataFrame) -> bool:
    """Shooting star — long upper wick, close near low."""
    candle = df.iloc[-1]
    body   = abs(candle["close"] - candle["open"])
    rng    = candle["high"] - candle["low"]
    if rng == 0:
        return False
    upper_wick = candle["high"] - max(candle["open"], candle["close"])
    return upper_wick >= body * 2 and candle["close"] <= candle["open"]


# ─────────────────────────────────────────────
# RSI DIVERGENCE (basic)
# ─────────────────────────────────────────────
def detect_rsi_divergence(df: pd.DataFrame, lookback: int = 14) -> str:
    """
    Returns 'bullish', 'bearish', or 'none'.
    Bullish: price makes lower low, RSI makes higher low.
    Bearish: price makes higher high, RSI makes lower high.
    """
    if "rsi" not in df.columns or len(df) < lookback:
        return "none"

    prices = df["close"].iloc[-lookback:]
    rsiv   = df["rsi"].iloc[-lookback:]

    price_ll = prices.iloc[-1] < prices.min()
    rsi_hl   = rsiv.iloc[-1]   > rsiv.min()
    if price_ll and rsi_hl:
        return "bullish"

    price_hh = prices.iloc[-1] > prices.max()
    rsi_lh   = rsiv.iloc[-1]   < rsiv.max()
    if price_hh and rsi_lh:
        return "bearish"

    return "none"


# ─────────────────────────────────────────────
# PREPARE FULL INDICATOR SET
# ─────────────────────────────────────────────
def prepare(df: pd.DataFrame) -> pd.DataFrame:
    """Apply all indicators to a raw OHLCV dataframe."""
    df = add_emas(df)
    df = add_atr(df)
    df = add_rsi(df)
    df = add_volume_avg(df)
    return df


# ============================================================
# JARVIS EMA SAFETY
# ============================================================

def ema_safe(v):
    try:
        v = float(v)
        if v == 0:
            return 1e-9
        return v
    except:
        return 1e-9


# ============================================================
# JARVIS INDICATOR STABILITY PATCH
# ============================================================

def sanitize_indicator_dataframe(df):
    try:
        return df.replace([float("inf"), float("-inf")], 0).fillna(method='bfill').fillna(method='ffill')
    except Exception:
        return df


# ─────────────────────────────────────────────
# REGIME CLASSIFICATION  (from indicators, no regime_detector dependency)
# ─────────────────────────────────────────────

def classify_regime_from_indicators(df: pd.DataFrame) -> dict:
    """
    Lightweight regime classification from indicator values.
    Does not import regime_detector — safe to call from any module.

    Returns dict with:
      regime:      "TRENDING" | "SIDEWAYS" | "HIGH_VOLATILITY" | "UNKNOWN"
      confidence:  0.0 – 1.0
      adx:         float
      atr_pct:     float
      ema_sep_pct: float
      vol_ratio:   float
    """
    result = {
        "regime": "UNKNOWN", "confidence": 0.0,
        "adx": 0.0, "atr_pct": 0.0, "ema_sep_pct": 0.0, "vol_ratio": 1.0,
    }
    try:
        if df is None or len(df) < 30:
            return result

        df = df.copy()
        # ATR
        df["_atr"] = atr(df, 14)
        close = float(df["close"].iloc[-1])
        atr_val = float(df["_atr"].iloc[-1])
        atr_pct = atr_val / close if close > 0 else 0.0

        # EMA separation
        ema20_v  = float(ema(df["close"], 20).iloc[-1])
        ema50_v  = float(ema(df["close"], 50).iloc[-1])
        ema_sep  = abs(ema20_v - ema50_v) / max(ema50_v, 1)

        # ADX (lightweight inline)
        hi = df["high"]; lo = df["low"]
        up = hi.diff(); dn = -lo.diff()
        pdm = up.where((up > dn) & (up > 0), 0.0)
        ndm = dn.where((dn > up) & (dn > 0), 0.0)
        atr_s = df["_atr"]
        pdi = 100 * pdm.ewm(span=14, adjust=False).mean() / atr_s.replace(0, 1)
        ndi = 100 * ndm.ewm(span=14, adjust=False).mean() / atr_s.replace(0, 1)
        dx  = ((pdi - ndi).abs() / (pdi + ndi).replace(0, 1)) * 100
        adx_val = float(dx.ewm(span=14, adjust=False).mean().iloc[-1])

        # Volume ratio
        vol_ratio = 1.0
        if "volume" in df.columns:
            vol_now = float(df["volume"].iloc[-1])
            vol_avg = float(df["volume"].iloc[-21:-1].mean()) if len(df) > 21 else vol_now
            vol_ratio = vol_now / max(vol_avg, 1)

        # Classify
        if atr_pct > 0.025:
            regime = "HIGH_VOLATILITY"
            conf   = 0.75
        elif adx_val >= 20 and ema_sep >= 0.005:
            regime = "TRENDING"
            conf   = min(0.9, 0.5 + adx_val / 100)
        elif adx_val < 15 or ema_sep < 0.002:
            regime = "SIDEWAYS"
            conf   = 0.70
        else:
            regime = "SIDEWAYS"
            conf   = 0.50

        result = {
            "regime":      regime,
            "confidence":  round(conf, 3),
            "adx":         round(adx_val, 2),
            "atr_pct":     round(atr_pct, 5),
            "ema_sep_pct": round(ema_sep * 100, 3),
            "vol_ratio":   round(vol_ratio, 3),
        }
    except Exception:
        pass
    return result


# ─────────────────────────────────────────────
# MOMENTUM SLOPE  (short-term price direction)
# ─────────────────────────────────────────────

def momentum_slope(df: pd.DataFrame, lookback: int = 4) -> float:
    """
    Returns the % slope of close price over the last `lookback` bars.
    Positive = rising, Negative = falling.
    Used by score decay engine.
    """
    try:
        if len(df) < lookback + 1:
            return 0.0
        c_now  = float(df["close"].iloc[-1])
        c_ago  = float(df["close"].iloc[-lookback - 1])
        return (c_now - c_ago) / max(c_ago, 1)
    except Exception:
        return 0.0
