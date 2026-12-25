#!/usr/bin/env python3
"""
TECHNICAL INDICATORS FOR LLM — MACD, EMA, ADX, Fibonacci.

Ambil data candle per pair, hitung indikator, format untuk LLM prompt.
"""
import json
import os
import time
import logging
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _get_candles(pair: str, timeframe: str = "1h", limit: int = 100):
    """Fetch OHLCV candles."""
    try:
        from data import fetch_ohlcv
        df = fetch_ohlcv(pair, timeframe=timeframe, limit=limit)
        return df
    except Exception:
        return None


def compute_macd_fast(df) -> dict:
    """Fast MACD calculation without external library."""
    try:
        import pandas as pd
        close = df["close"].astype(float)

        # EMA calculation
        def ema(series, period):
            return series.ewm(span=period, adjust=False).mean()

        ema12 = ema(close, 12)
        ema26 = ema(close, 26)
        macd_line = ema12 - ema26
        signal_line = ema(macd_line, 9)
        histogram = macd_line - signal_line

        macd_val = float(macd_line.iloc[-1])
        signal_val = float(signal_line.iloc[-1])
        hist_val = float(histogram.iloc[-1])

        # Trend direction
        if hist_val > 0 and macd_val > signal_val:
            trend = "BULLISH"
        elif hist_val < 0 and macd_val < signal_val:
            trend = "BEARISH"
        else:
            trend = "NEUTRAL"

        # Momentum change
        hist_prev = float(histogram.iloc[-2]) if len(histogram) > 1 else 0
        if hist_val > hist_prev and hist_val > 0:
            momentum = "STRENGTHENING"
        elif hist_val < hist_prev and hist_val < 0:
            momentum = "WEAKENING"
        elif hist_val > hist_prev:
            momentum = "REVERSING_UP"
        elif hist_val < hist_prev:
            momentum = "REVERSING_DOWN"
        else:
            momentum = "FLAT"

        return {
            "macd": round(macd_val, 6),
            "signal": round(signal_val, 6),
            "histogram": round(hist_val, 6),
            "trend": trend,
            "momentum": momentum,
        }
    except Exception as e:
        return {"trend": "UNKNOWN", "momentum": "UNKNOWN", "error": str(e)}


def compute_ema_hierarchy(df, df_4h=None) -> dict:
    """EMA trend hierarchy: EMA9 > EMA21 > EMA50 = strong uptrend."""
    try:
        import pandas as pd
        close = df["close"].astype(float)

        ema9 = float(close.ewm(span=9, adjust=False).mean().iloc[-1])
        ema21 = float(close.ewm(span=21, adjust=False).mean().iloc[-1])
        ema50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
        current = float(close.iloc[-1])

        # Hierarchy
        if ema9 > ema21 > ema50:
            hierarchy = "STRONG_UPTREND"
        elif ema9 < ema21 < ema50:
            hierarchy = "STRONG_DOWNTREND"
        elif ema9 > ema21 and ema21 < ema50:
            hierarchy = "WEAK_RECOVERY"
        elif ema9 < ema21 and ema21 > ema50:
            hierarchy = "WEAK_PULLBACK"
        else:
            hierarchy = "CONSOLIDATING"

        # Distance from EMAs
        dist_ema9 = (current - ema9) / ema9 * 100
        dist_ema21 = (current - ema21) / ema21 * 100

        # 4h trend if available
        trend_4h = ""
        if df_4h is not None:
            try:
                close_4h = df_4h["close"].astype(float)
                ema21_4h = float(close_4h.ewm(span=21, adjust=False).mean().iloc[-1])
                ema50_4h = float(close_4h.ewm(span=50, adjust=False).mean().iloc[-1])
                if ema21_4h > ema50_4h:
                    trend_4h = "4H:UP"
                else:
                    trend_4h = "4H:DOWN"
            except Exception:
                pass

        return {
            "hierarchy": hierarchy,
            "ema9": round(ema9, 6),
            "ema21": round(ema21, 6),
            "ema50": round(ema50, 6),
            "dist_ema9_pct": round(dist_ema9, 2),
            "dist_ema21_pct": round(dist_ema21, 2),
            "trend_4h": trend_4h,
        }
    except Exception as e:
        return {"hierarchy": "UNKNOWN", "error": str(e)}


def compute_adx_fast(df, period: int = 14) -> dict:
    """Fast ADX calculation."""
    try:
        import pandas as pd
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)

        # True Range
        tr1 = high - low
        tr2 = abs(high - close.shift(1))
        tr3 = abs(low - close.shift(1))
        tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

        # Directional Movement
        up_move = high - high.shift(1)
        down_move = low.shift(1) - low
        plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0)
        minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0)

        # Smoothed
        atr = tr.ewm(span=period, adjust=False).mean()
        plus_di = 100 * (plus_dm.ewm(span=period, adjust=False).mean() / atr)
        minus_di = 100 * (minus_dm.ewm(span=period, adjust=False).mean() / atr)

        # ADX
        dx = 100 * abs(plus_di - minus_di) / (plus_di + minus_di + 1e-10)
        adx = dx.ewm(span=period, adjust=False).mean()

        adx_val = float(adx.iloc[-1])
        plus_val = float(plus_di.iloc[-1])
        minus_val = float(minus_di.iloc[-1])

        # Trend strength
        if adx_val > 40:
            strength = "VERY_STRONG"
        elif adx_val > 25:
            strength = "STRONG"
        elif adx_val > 20:
            strength = "MODERATE"
        else:
            strength = "WEAK"

        # Direction
        if plus_val > minus_val:
            direction = "BULLISH"
        else:
            direction = "BEARISH"

        return {
            "adx": round(adx_val, 1),
            "plus_di": round(plus_val, 1),
            "minus_di": round(minus_val, 1),
            "strength": strength,
            "direction": direction,
        }
    except Exception as e:
        return {"adx": 0, "strength": "UNKNOWN", "error": str(e)}


def compute_fibonacci_tp(df, entry_price: float = 0) -> dict:
    """Fibonacci retracement levels for TP targets."""
    try:
        import pandas as pd
        close = df["close"].astype(float)
        high = df["high"].astype(float)
        low = df["low"].astype(float)

        # Recent swing high/low (last 50 candles)
        swing_high = float(high.tail(50).max())
        swing_low = float(low.tail(50).min())
        swing_range = swing_high - swing_low

        if swing_range <= 0:
            return {"levels": {}, "error": "no_range"}

        # Fibonacci levels (extension for TP)
        levels = {
            "fib_0": round(swing_low, 6),
            "fib_0.236": round(swing_low + swing_range * 0.236, 6),
            "fib_0.382": round(swing_low + swing_range * 0.382, 6),
            "fib_0.5": round(swing_low + swing_range * 0.5, 6),
            "fib_0.618": round(swing_low + swing_range * 0.618, 6),
            "fib_0.786": round(swing_low + swing_range * 0.786, 6),
            "fib_1.0": round(swing_high, 6),
            "fib_1.272": round(swing_high + swing_range * 0.272, 6),
            "fib_1.618": round(swing_high + swing_range * 0.618, 6),
        }

        # Current position in range
        current = float(close.iloc[-1])
        position_pct = (current - swing_low) / swing_range * 100

        # Nearest resistance (Fib level above current)
        nearest_resistance = None
        for name, val in sorted(levels.items(), key=lambda x: x[1]):
            if val > current:
                nearest_resistance = (name, val)
                break

        return {
            "swing_high": round(swing_high, 6),
            "swing_low": round(swing_low, 6),
            "position_pct": round(position_pct, 1),
            "nearest_resistance": f"{nearest_resistance[0]}={nearest_resistance[1]:.4f}" if nearest_resistance else "none",
            "levels": levels,
        }
    except Exception as e:
        return {"levels": {}, "error": str(e)}


def get_pair_technicals(pair: str) -> str:
    """Get all technical indicators for a pair, formatted for LLM."""
    df = _get_candles(pair, "1h", 100)
    if df is None or len(df) < 50:
        return ""

    df_4h = _get_candles(pair, "4h", 60)

    macd = compute_macd_fast(df)
    ema = compute_ema_hierarchy(df, df_4h)
    adx = compute_adx_fast(df)

    parts = []

    # EMA
    h = ema.get("hierarchy", "")
    if h:
        t4 = ema.get("trend_4h", "")
        parts.append(f"EMA:{h}" + (f" {t4}" if t4 else ""))

    # MACD
    mt = macd.get("trend", "")
    mm = macd.get("momentum", "")
    if mt:
        parts.append(f"MACD:{mt}/{mm}")

    # ADX
    a = adx.get("adx", 0)
    s = adx.get("strength", "")
    d = adx.get("direction", "")
    if a:
        parts.append(f"ADX:{a}({s},{d})")

    return " | ".join(parts) if parts else ""


def get_technicals_context(pairs: list[str]) -> str:
    """Get technical indicators for multiple pairs."""
    lines = []
    for pair in pairs[:10]:  # Limit to 10 pairs
        tech = get_pair_technicals(pair)
        if tech:
            lines.append(f"  {pair}: {tech}")
    return "\n".join(lines) if lines else ""