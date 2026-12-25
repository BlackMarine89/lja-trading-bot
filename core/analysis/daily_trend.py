"""Daily timeframe macro trend filter — close vs EMA200 on 1d candles."""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

import config

log = logging.getLogger(__name__)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def evaluate_daily_macro(df_daily: pd.DataFrame | None) -> dict[str, Any]:
    """
    Macro trend from daily candles.

    Uses up to DAILY_EMA_PERIOD when enough history exists; otherwise scales
    EMA period down (min DAILY_MIN_BARS) so the filter can work with ~120d data
    without blocking every pair as "insufficient".
    """
    target_period = int(getattr(config, "DAILY_EMA_PERIOD", 200) or 200)
    min_bars_floor = int(getattr(config, "DAILY_MIN_BARS", 60) or 60)
    neutral = {
        "ok": False,
        "bullish": True,
        "close_above_ema": True,
        "close": 0.0,
        "ema": 0.0,
        "gap_pct": 0.0,
        "score_adj": 0.0,
        "reason": "insufficient_daily_bars",
        "ema_period_used": 0,
    }
    if df_daily is None or not isinstance(df_daily, pd.DataFrame) or df_daily.empty:
        return neutral
    n = len(df_daily)
    if n < min_bars_floor:
        return neutral

    period = min(target_period, max(min_bars_floor, n - 5))
    min_rows = period + 5
    if n < min_rows:
        return neutral

    try:
        close_s = df_daily["close"].astype(float)
        close = _f(close_s.iloc[-1])
        ema = _f(close_s.ewm(span=period, adjust=False).mean().iloc[-1])
        if close <= 0 or ema <= 0:
            return neutral
        gap_pct = (close / ema - 1.0) * 100.0
        bullish = close > ema
        bonus = float(getattr(config, "DAILY_MACRO_SCORE_BONUS", 0.02) or 0.02)
        penalty = float(getattr(config, "DAILY_MACRO_SCORE_PENALTY", -0.02) or -0.02)
        score_adj = bonus if bullish else penalty
        return {
            "ok": True,
            "bullish": bullish,
            "close_above_ema": bullish,
            "close": close,
            "ema": ema,
            "gap_pct": round(gap_pct, 4),
            "score_adj": score_adj,
            "reason": "daily_bullish" if bullish else "daily_bearish",
            "ema_period_used": period,
        }
    except Exception as exc:
        log.debug("[DAILY_TREND] evaluation failed: %s", exc)
        return neutral


def daily_macro_allows_entry(df_daily: pd.DataFrame | None) -> tuple[bool, dict[str, Any]]:
    """Hard gate only when DAILY_MACRO_HARD_BLOCK and gap below DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT."""
    if not bool(getattr(config, "DAILY_TREND_FILTER_ENABLED", True)):
        return True, {"ok": False, "reason": "filter_disabled"}
    macro = evaluate_daily_macro(df_daily)
    if not macro.get("ok"):
        return True, macro
    if macro.get("bullish"):
        return True, macro
    hard = bool(getattr(config, "DAILY_MACRO_HARD_BLOCK", False))
    if not hard:
        return True, macro
    min_gap = float(getattr(config, "DAILY_MACRO_HARD_BLOCK_MIN_GAP_PCT", -2.0) or -2.0)
    gap = float(macro.get("gap_pct") or 0.0)
    if gap >= min_gap:
        return True, macro
    return False, macro
