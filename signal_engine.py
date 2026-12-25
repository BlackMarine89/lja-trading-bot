from strategies.filters import trend_score_pass

"""
signal_engine.py — Early momentum and breakout signal detection.

Two signal types:
  1. BREAKOUT  — price breaks above recent resistance with volume confirmation
                 and RSI in the 52–72 momentum zone (broader early participation). Target: catch the move EARLY,
                 before the coin appears on a "top gainers" list.
  2. PULLBACK  — coin already had a significant pump; wait for a 10–20% retracement,
                 confirm consolidation, re-enter if volume still shows interest.

All indicators use native Indodax IDR OHLCV (scale-relative logic).
The signal dict returned includes stop_pct and tp_pct as percentages so
execution can rescale to IDR entry price cleanly.
"""

from dataclasses import dataclass, field
from typing import Optional

import pandas as pd
import numpy as np

import config
from core.logging.logger import get_logger
import core.analysis.market_scanner as scanner

log = get_logger("signal_engine")


# ══════════════════════════════════════════════
# SIGNAL DATACLASS
# ══════════════════════════════════════════════
@dataclass
class Signal:
    pair:        str
    signal_type: str      # "breakout" | "pullback"
    direction:   str      # "long" (only LONG for now — no shorting on Indodax)
    entry:       float    # proxy price at signal time (USDT scale)
    stop_pct:    float    # % distance from entry to stop loss
    tp_pct:      float    # % distance from entry to take profit
    rsi:         float
    volume_ratio: float   # current volume / average volume
    reason:      str      # human-readable explanation


# ══════════════════════════════════════════════
# INDICATORS
# ══════════════════════════════════════════════
def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta  = series.diff()
    gain   = delta.clip(lower=0).ewm(span=period, adjust=False).mean()
    loss   = (-delta.clip(upper=0)).ewm(span=period, adjust=False).mean()
    rs     = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"]  - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema20"]  = _ema(df["close"], 20)
    df["ema50"]  = _ema(df["close"], 50)
    df["rsi"]    = _rsi(df["close"], config.RSI_PERIOD)
    df["atr"]    = _atr(df, 14)
    df["vol_avg"] = df["volume"].rolling(config.VOLUME_LOOKBACK_BARS).mean()
    return df


# ══════════════════════════════════════════════
# RESISTANCE LEVEL
# ══════════════════════════════════════════════
def _resistance_level(df: pd.DataFrame) -> float:
    """
    Recent resistance = highest high over the last BREAKOUT_LOOKBACK bars,
    excluding the last 2 bars (to avoid counting the breakout candle itself).
    """
    lookback = config.BREAKOUT_LOOKBACK
    if len(df) < lookback + 2:
        return float("inf")
    return df["high"].iloc[-(lookback + 2):-2].max()


# ══════════════════════════════════════════════
# PUMP DETECTION
# ══════════════════════════════════════════════
def _already_pumped(df: pd.DataFrame) -> bool:
    """
    True if price has already risen > MAX_RECENT_PUMP_PCT in the lookback window.
    We don't want to chase coins that have already made their move.
    """
    if len(df) < config.PUMP_LOOKBACK_BARS + 2:
        return False
    low_n  = df["low"].iloc[-(config.PUMP_LOOKBACK_BARS + 2):-2].min()
    close  = df["close"].iloc[-2]
    if low_n <= 0:
        return False
    gain = (close - low_n) / low_n
    return gain > config.MAX_RECENT_PUMP_PCT


# ══════════════════════════════════════════════
# PULLBACK DETECTION
# ══════════════════════════════════════════════
def _detect_pullback(df: pd.DataFrame) -> Optional[dict]:
    """
    Detect a valid pullback entry opportunity after a pump.

    Conditions:
      1. Price had a significant pump (>15%) in recent history
      2. Price has since pulled back 10–20% from the pump high
      3. Last N bars are in consolidation (low range)
      4. Volume is still above average (interest remains)

    Returns dict with pullback metadata, or None if conditions not met.
    """
    if len(df) < config.PUMP_LOOKBACK_BARS + config.CONSOLIDATION_BARS + 5:
        return None

    window = df.iloc[-(config.PUMP_LOOKBACK_BARS + 2):-2]
    pump_high = window["high"].max()
    pump_low  = window["low"].min()

    if pump_low <= 0:
        return None

    pump_gain = (pump_high - pump_low) / pump_low

    # Must have had a notable pump first
    if pump_gain < config.MAX_RECENT_PUMP_PCT:
        return None

    current_close = df["close"].iloc[-2]
    pullback_pct  = (pump_high - current_close) / pump_high

    # Pullback must be in target range (not too shallow, not a crash)
    if not (config.PULLBACK_MIN_PCT <= pullback_pct <= config.PULLBACK_MAX_PCT):
        return None

    # Consolidation check — last N bars should be low-range (base forming)
    consol_bars = df.iloc[-(config.CONSOLIDATION_BARS + 2):-2]
    avg_atr     = df["atr"].iloc[-2]
    bar_ranges  = (consol_bars["high"] - consol_bars["low"]).mean()
    is_consolidating = bar_ranges < avg_atr * 0.7

    if not is_consolidating:
        return None

    # Volume must remain above average (smart money still present)
    current_vol = df["volume"].iloc[-2]
    avg_vol     = df["vol_avg"].iloc[-2]
    if avg_vol <= 0 or current_vol < avg_vol * config.ENTRY_VOLUME_MULTIPLIER:
        return None

    return {
        "pump_high":    pump_high,
        "pump_gain":    pump_gain,
        "pullback_pct": pullback_pct,
    }


# ══════════════════════════════════════════════
# BREAKOUT SIGNAL
# ══════════════════════════════════════════════
def _check_breakout(pair: str, df: pd.DataFrame) -> Optional[Signal]:
    """
    Evaluate a pair for a fresh breakout signal.

    All checks use the last CLOSED candle (iloc[-2]) to avoid acting
    on a still-forming candle.

    Conditions:
      A. Close breaks above recent resistance
      B. Volume spike on breakout candle (≥ 1.5× avg)
      C. RSI in momentum zone: 55 ≤ RSI ≤ 70
      D. Price has NOT already pumped excessively (no chasing)
      E. EMA20 > EMA50 (primary uptrend intact)
      F. Candle close > candle open (bullish candle)
    """
    if len(df) < config.MIN_CANDLE_BARS:
        return None

    last = df.iloc[-2]  # last CLOSED candle

    # ── A. Resistance break ──
    resistance = _resistance_level(df)
    if last["close"] <= resistance:
        log.debug(f"[{pair}] No breakout: close={last['close']:.4f} ≤ resist={resistance:.4f}")
        return None

    breakout_pct = (last["close"] - resistance) / resistance
    # Reject if break is too large (already chasing)
    if breakout_pct > 0.05:
        log.info(f"[{pair}] SKIP — breakout too extended: {breakout_pct*100:.1f}% above resistance")
        return None

    # ── B. Volume spike ──
    avg_vol = last["vol_avg"]
    if avg_vol <= 0 or last["volume"] < avg_vol * config.ENTRY_VOLUME_MULTIPLIER:
        log.debug(
            f"[{pair}] No volume spike: "
            f"vol={last['volume']:.0f} avg={avg_vol:.0f} "
            f"ratio={last['volume']/avg_vol if avg_vol>0 else 0:.2f}x"
        )
        return None
    vol_ratio = last["volume"] / avg_vol

    # ── C. RSI momentum zone ──
    rsi = last["rsi"]
    if not (config.RSI_MIN <= rsi <= config.RSI_MAX):
        log.info(
            f"[{pair}] SKIP — RSI {rsi:.1f} outside "
            f"[{config.RSI_MIN},{config.RSI_MAX}]"
        )
        return None

    # ── D. Not already pumped ──
    if _already_pumped(df):
        log.info(
            f"[{pair}] SKIP — already pumped >"
            f"{config.MAX_RECENT_PUMP_PCT*100:.0f}% recently"
        )
        return None

    # ── E. Trend filter: EMA20 > EMA50 ──
    if last["ema20"] <= last["ema50"]:
        log.debug(f"[{pair}] SKIP — EMA20 not above EMA50 (no uptrend)")
        return None

    # ── F. Bullish candle ──
    if last["close"] <= last["open"]:
        log.debug(f"[{pair}] SKIP — candle is not bullish")
        return None

    entry = last["close"]
    reason = (
        f"BREAKOUT | close={entry:.4f} > resist={resistance:.4f} "
        f"({breakout_pct*100:.2f}%) | "
        f"vol={vol_ratio:.1f}x avg | RSI={rsi:.1f} | "
        f"EMA20={last['ema20']:.4f} EMA50={last['ema50']:.4f}"
    )

    log.info(f"[{pair}] ✅ BREAKOUT SIGNAL | {reason}")

    return Signal(
        pair        = pair,
        signal_type = "breakout",
        direction   = "long",
        entry       = entry,
        stop_pct    = config.SL_PCT,
        tp_pct      = config.TP_PCT,
        rsi         = rsi,
        volume_ratio = vol_ratio,
        reason      = reason,
    )


# ══════════════════════════════════════════════
# PULLBACK SIGNAL
# ══════════════════════════════════════════════
def _check_pullback(pair: str, df: pd.DataFrame) -> Optional[Signal]:
    """
    Evaluate a pair for a pullback re-entry opportunity.

    The coin must have:
      1. Had a significant pump
      2. Pulled back 10–20% from its high (healthy correction)
      3. Formed a consolidation base (low-range candles)
      4. Maintained volume (smart money still involved)
      5. RSI has cooled into 40–60 range (oversold-to-neutral on pullback)
    """
    if len(df) < config.MIN_CANDLE_BARS:
        return None

    pb = _detect_pullback(df)
    if pb is None:
        return None

    last = df.iloc[-2]
    rsi  = last["rsi"]

    # RSI should have cooled (not still overbought on pullback)
    if not (40 <= rsi <= 65):
        log.debug(f"[{pair}] PULLBACK skipped — RSI {rsi:.1f} not in cooldown range [40,65]")
        return None

    # Price should be above EMA50 (structural support)
    if last["close"] < last["ema50"] * 0.98:
        log.debug(f"[{pair}] PULLBACK skipped — price below EMA50")
        return None

    entry = last["close"]
    reason = (
        f"PULLBACK | pump_gain={pb['pump_gain']*100:.1f}% "
        f"pullback={pb['pullback_pct']*100:.1f}% from high={pb['pump_high']:.4f} | "
        f"RSI={rsi:.1f} consolidated"
    )
    log.info(f"[{pair}] ✅ PULLBACK SIGNAL | {reason}")

    return Signal(
        pair         = pair,
        signal_type  = "pullback",
        direction    = "long",
        entry        = entry,
        stop_pct     = config.SL_PCT + 0.01,   # slightly wider SL for pullback
        tp_pct       = config.TP_PCT,
        rsi          = rsi,
        volume_ratio = last["volume"] / last["vol_avg"] if last["vol_avg"] > 0 else 0,
        reason       = reason,
    )


# ══════════════════════════════════════════════
# PUBLIC ENTRY POINT
# ══════════════════════════════════════════════
def generate_signal(pair: str, btc_bias: str = "neutral") -> Optional[Signal]:
    """
    Evaluate a pair for any valid entry signal.

    Order of evaluation:
      1. Fetch OHLCV (Binance proxy)
      2. Check data sufficiency
      3. Try BREAKOUT signal first (higher priority)
      4. Fall back to PULLBACK signal if no breakout
      5. Apply volume spike check (pre-requisite for both)

    Returns a Signal or None.
    """
    df = scanner.fetch_ohlcv(pair, timeframe=config.SCAN_TIMEFRAME, limit=config.CANDLES_LIMIT)

    if df is None or len(df) < config.MIN_CANDLE_BARS:
        bars = len(df) if df is not None else 0
        log.debug(f"[{pair}] SKIP — only {bars} bars")
        return None

    df = _prepare(df)

    # Pre-check: must have some volume spike activity before deeper analysis
    if not scanner.has_volume_spike(df):
        log.debug(f"[{pair}] SKIP — no volume spike detected")
        return None

    # Try breakout first
    signal = _check_breakout(pair, df)
    if signal:
        return signal

    # Try pullback if no fresh breakout
    signal = _check_pullback(pair, df)
    return signal


# ==========================================================
# JARVIS PATCH NOTES
# ==========================================================
# Main signal philosophy:
# - Earlier breakout participation
# - Less indicator stacking
# - Strong volume expansion priority
# - Reject weak/no-momentum continuation


# ============================================================
# JARVIS SIGNAL PATCH
# ============================================================

ALLOW_STRONG_ALT_OVERRIDE = True

def jarvis_should_allow_alt(adx, regime):
    return regime in ("TRENDING", "TRENDING_VOLATILE") and adx >= 30


# ============================================================
# JARVIS SIGNAL PATCH
# ============================================================
# Prevent score=1 threshold=1 paradox.


# ===== PHASE7_SIGNAL_AUTHORITY =====
PRIMARY_SIGNAL_ENGINE = "signal_engine.py"
