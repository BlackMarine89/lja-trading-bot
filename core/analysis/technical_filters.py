"""
Unified technical filters — Jarvis entry/exit enhancement layer.

1. ATR / Volatility Filter
2. EMA Trend Hierarchy (20 > 50 > 200)
3. Volume Expansion Detection
4. MACD Momentum Confirmation
5. Fibonacci Dynamic TP
6. RSI Filter (+ divergence)
7. Chart Pattern Detection
"""

from __future__ import annotations

import logging
from typing import Any

import numpy as np
import pandas as pd

import config
from strategies.indicators import (
    detect_market_structure,
    detect_rsi_divergence,
    is_bullish_engulfing,
    is_bullish_rejection,
    prepare as prepare_indicators,
    rsi as rsi_series,
)

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if np.isnan(v) or np.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _enabled(flag: str, default: bool = True) -> bool:
    if not bool(getattr(config, "TECHNICAL_FILTERS_ENABLED", True)):
        return False
    return bool(getattr(config, flag, default))


# ── MACD ─────────────────────────────────────────────────────────────────────

def compute_macd(
    close: pd.Series,
    *,
    fast: int | None = None,
    slow: int | None = None,
    signal: int | None = None,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    fast_p = int(fast or getattr(config, "MACD_FAST", 12) or 12)
    slow_p = int(slow or getattr(config, "MACD_SLOW", 26) or 26)
    sig_p = int(signal or getattr(config, "MACD_SIGNAL", 9) or 9)
    ema_fast = close.ewm(span=fast_p, adjust=False).mean()
    ema_slow = close.ewm(span=slow_p, adjust=False).mean()
    macd_line = ema_fast - ema_slow
    signal_line = macd_line.ewm(span=sig_p, adjust=False).mean()
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def macd_momentum_confirm(df: pd.DataFrame) -> dict[str, Any]:
    """Bullish MACD: line above signal, histogram rising or positive."""
    out: dict[str, Any] = {
        "ok": True,
        "score": 0.5,
        "macd": 0.0,
        "signal": 0.0,
        "histogram": 0.0,
        "bullish_cross": False,
        "hist_rising": False,
        "reason": "neutral",
    }
    if df is None or len(df) < 35:
        out["ok"] = False
        out["reason"] = "insufficient_bars"
        return out

    try:
        macd_l, sig_l, hist = compute_macd(df["close"])
        m0 = _f(macd_l.iloc[-1])
        s0 = _f(sig_l.iloc[-1])
        h0 = _f(hist.iloc[-1])
        h1 = _f(hist.iloc[-2])
        m1 = _f(macd_l.iloc[-2])
        s1 = _f(sig_l.iloc[-2])

        bullish = m0 > s0
        cross_up = m1 <= s1 and m0 > s0
        hist_rising = h0 > h1

        score = 0.35
        if bullish:
            score += 0.25
        if cross_up:
            score += 0.20
            out["bullish_cross"] = True
        if h0 > 0:
            score += 0.10
        if hist_rising:
            score += 0.10
            out["hist_rising"] = True

        out.update(
            macd=round(m0, 6),
            signal=round(s0, 6),
            histogram=round(h0, 6),
            score=round(_clamp(score), 4),
            ok=bullish or cross_up,
            reason="bullish" if bullish else "bearish",
        )
    except Exception as exc:
        out["ok"] = False
        out["reason"] = f"error:{exc}"
    return out


# ── EMA hierarchy ────────────────────────────────────────────────────────────

def ema_trend_hierarchy(df_primary: pd.DataFrame, df_trend: pd.DataFrame | None = None) -> dict[str, Any]:
    """
    Bullish stack: price > EMA20 > EMA50 > EMA200.
    Uses trend TF when available, else primary.
    """
    out: dict[str, Any] = {
        "ok": False,
        "score": 0.0,
        "stack": "unknown",
        "price_above_ema20": False,
        "ema20_above_ema50": False,
        "ema50_above_ema200": False,
        "full_bullish_stack": False,
    }
    src = df_trend if df_trend is not None and len(df_trend) >= 210 else df_primary
    if src is None or len(src) < 55:
        out["reason"] = "insufficient_bars"
        return out

    try:
        close = src["close"]
        e20 = close.ewm(span=int(getattr(config, "EMA_FAST", 20) or 20), adjust=False).mean()
        e50 = close.ewm(span=int(getattr(config, "EMA_MED", 50) or 50), adjust=False).mean()
        e200 = close.ewm(span=int(getattr(config, "EMA_LONG", 200) or 200), adjust=False).mean()

        px = _f(close.iloc[-1])
        v20, v50, v200 = _f(e20.iloc[-1]), _f(e50.iloc[-1]), _f(e200.iloc[-1])

        p20 = px > v20
        s20_50 = v20 > v50
        s50_200 = v50 > v200
        full = p20 and s20_50 and s50_200

        score = 0.0
        if p20:
            score += 0.30
        if s20_50:
            score += 0.35
        if s50_200:
            score += 0.35

        stack = "bullish_full" if full else (
            "bullish_partial" if (p20 and s20_50) else (
                "neutral" if p20 else "bearish"
            )
        )

        out.update(
            ok=score >= float(getattr(config, "TECH_EMA_MIN_SCORE", 0.45) or 0.45),
            score=round(_clamp(score), 4),
            stack=stack,
            price_above_ema20=p20,
            ema20_above_ema50=s20_50,
            ema50_above_ema200=s50_200,
            full_bullish_stack=full,
        )
    except Exception as exc:
        out["reason"] = f"error:{exc}"
    return out


# ── ATR / volatility ───────────────────────────────────────────────────────

def atr_volatility_filter(*, atr_pct: float, regime: str = "") -> dict[str, Any]:
    min_atr = float(getattr(config, "ENTRY_MIN_ATR_PCT", 0.0018) or 0.0018)
    max_atr = float(getattr(config, "ENTRY_MAX_ATR_PCT", 0.060) or 0.060)
    friction = float(getattr(config, "ROUND_TRIP_FEE_PCT", 0.006) or 0.006) + float(
        getattr(config, "MAX_SPREAD_PCT", 0.003) or 0.003
    )
    min_vs_cost = friction * float(getattr(config, "MIN_ATR_VS_COST_MULT", 1.1) or 1.1)
    if str(regime).upper() in ("TRENDING", "TRENDING_VOLATILE"):
        min_vs_cost *= 0.5

    in_band = min_atr <= atr_pct <= max_atr
    cost_ok = atr_pct >= min_vs_cost

    score = 0.5
    if in_band:
        score += 0.25
    if cost_ok:
        score += 0.25
    if atr_pct > max_atr:
        score -= 0.35
    if atr_pct < min_atr:
        score -= 0.35

    return {
        "ok": in_band and cost_ok,
        "score": round(_clamp(score), 4),
        "atr_pct": round(atr_pct, 6),
        "in_band": in_band,
        "cost_ok": cost_ok,
        "min_atr": min_atr,
        "max_atr": max_atr,
    }


# ── Volume expansion ─────────────────────────────────────────────────────────

def volume_expansion_detect(df: pd.DataFrame, *, lookback: int = 20, candle_selesai: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "score": 0.0,
        "vol_ratio": 1.0,
        "expanding": False,
        "sustained": False,
    }
    if df is None or "volume" not in df.columns or len(df) < lookback + 3:
        return out

    try:
        vol = df["volume"]
        if candle_selesai and len(vol) > lookback + 3:
            # feed live: candle terakhir BELUM selesai (volume parsial -> rasio ~0,02x, semua pair tampak sepi) -> pakai candle selesai terakhir (14 Okt 2026)
            vol = vol.iloc[:-1]
        last_vol = _f(vol.iloc[-1])
        avg_vol = _f(vol.iloc[-(lookback + 1):-1].mean())
        ratio = last_vol / max(avg_vol, 1.0)

        mult = float(getattr(config, "VOLUME_EXPANSION_MULT", 1.5) or 1.5)
        strong_mult = float(getattr(config, "VOLUME_SPIKE_MULTIPLIER", 2.5) or 2.5)

        recent = vol.iloc[-4:-1]
        sustained = len(recent) >= 3 and float(recent.mean()) > avg_vol * 1.15

        score = 0.2
        if ratio >= mult:
            score += 0.35
            out["expanding"] = True
        if ratio >= strong_mult:
            score += 0.25
        if sustained:
            score += 0.20
            out["sustained"] = True

        out.update(
            vol_ratio=round(ratio, 3),
            score=round(_clamp(score), 4),
            ok=ratio >= mult * 0.85,
        )
    except Exception as exc:
        out["reason"] = f"error:{exc}"
    return out


# ── RSI filter ───────────────────────────────────────────────────────────────

def rsi_filter(df: pd.DataFrame) -> dict[str, Any]:
    period = int(getattr(config, "RSI_PERIOD", 14) or 14)
    rsi_min = float(getattr(config, "RSI_LONG_MIN", 32) or 32)
    rsi_max = float(getattr(config, "RSI_LONG_MAX", 78) or 78)
    out: dict[str, Any] = {
        "ok": True,
        "score": 0.5,
        "rsi": 50.0,
        "divergence": "none",
        "in_zone": True,
    }
    if df is None or len(df) < period + 5:
        out["ok"] = False
        return out

    try:
        df_i = prepare_indicators(df.copy())
        rv = _f(df_i["rsi"].iloc[-1], 50.0)
        div = detect_rsi_divergence(df_i)

        in_zone = rsi_min <= rv <= rsi_max
        score = 0.4
        if in_zone:
            score += 0.25
        if 45 <= rv <= 65:
            score += 0.20
        if div == "bullish":
            score += 0.15
        elif div == "bearish":
            score -= 0.20
        if rv > rsi_max:
            score -= 0.30
        if rv < rsi_min:
            score -= 0.15

        out.update(
            rsi=round(rv, 2),
            divergence=div,
            in_zone=in_zone,
            score=round(_clamp(score), 4),
            ok=in_zone or div == "bullish",
        )
    except Exception as exc:
        out["ok"] = False
        out["reason"] = f"error:{exc}"
    return out


# ── Chart patterns ───────────────────────────────────────────────────────────

def chart_pattern_detect(df: pd.DataFrame) -> dict[str, Any]:
    out: dict[str, Any] = {
        "ok": False,
        "score": 0.0,
        "patterns": [],
        "structure": "sideways",
    }
    if df is None or len(df) < 12:
        return out

    try:
        patterns: list[str] = []
        score = 0.0

        if is_bullish_engulfing(df):
            patterns.append("bullish_engulfing")
            score += 0.35
        if is_bullish_rejection(df):
            patterns.append("bullish_rejection")
            score += 0.30

        structure = detect_market_structure(df)
        if structure == "uptrend":
            score += 0.25
        elif structure == "downtrend":
            score -= 0.20

        out.update(
            patterns=patterns,
            structure=structure,
            score=round(_clamp(score), 4),
            ok=score >= float(getattr(config, "TECH_PATTERN_MIN_SCORE", 0.20) or 0.20)
            or structure == "uptrend",
        )
    except Exception as exc:
        out["reason"] = f"error:{exc}"
    return out


# ── Fibonacci dynamic TP ─────────────────────────────────────────────────────

def _swing_range(df: pd.DataFrame, lookback: int) -> tuple[float, float]:
    window = df.iloc[-(lookback + 1):]
    swing_low = float(window["low"].min())
    swing_high = float(window["high"].max())
    return swing_low, swing_high


def fibonacci_dynamic_tp(
    *,
    entry: float,
    df: pd.DataFrame,
    direction: str = "long",
) -> dict[str, Any]:
    """
    Compute TP from recent swing range Fibonacci extensions.
    Long TP targets: 0.618 / 1.0 / 1.618 extension above swing low.
    """
    lookback = int(getattr(config, "FIB_LOOKBACK", 50) or 50)
    min_swing = float(getattr(config, "FIB_MIN_SWING_PCT", 0.008) or 0.008)
    default_level = float(getattr(config, "FIB_TP_DEFAULT", 0.618) or 0.618)

    out: dict[str, Any] = {
        "ok": False,
        "tp_price": 0.0,
        "level": default_level,
        "swing_low": 0.0,
        "swing_high": 0.0,
        "range_pct": 0.0,
    }
    if entry <= 0 or df is None or len(df) < lookback + 5:
        return out

    try:
        swing_low, swing_high = _swing_range(df, lookback)
        rng = swing_high - swing_low
        if rng <= 0:
            return out

        range_pct = rng / max(entry, 1e-12)
        if range_pct < min_swing:
            return out

        levels = getattr(config, "FIB_TP_LEVELS", (0.618, 1.0, 1.618))
        if not isinstance(levels, (list, tuple)):
            levels = (0.618, 1.0, 1.618)

        candidates: list[tuple[float, float]] = []
        for lv in levels:
            lv_f = _f(lv, default_level)
            if str(direction).lower() == "long":
                tp_px = swing_low + rng * lv_f
            else:
                tp_px = swing_high - rng * lv_f
            if tp_px > entry * 1.002:
                candidates.append((lv_f, tp_px))

        if not candidates:
            return out

        # Pick level closest to default that clears min RR headroom
        candidates.sort(key=lambda x: abs(x[0] - default_level))
        level, tp_price = candidates[0]

        out.update(
            ok=True,
            tp_price=round(tp_price, 8),
            level=level,
            swing_low=round(swing_low, 8),
            swing_high=round(swing_high, 8),
            range_pct=round(range_pct, 6),
        )
    except Exception as exc:
        out["reason"] = f"error:{exc}"
    return out


def refine_take_profit_with_fib(
    *,
    entry: float,
    stop_loss: float,
    take_profit: float,
    fib: dict[str, Any],
) -> float:
    """Blend structure/ATR TP with Fibonacci target (conservative = lower of valid TPs)."""
    fib_tp = _f(fib.get("tp_price"))
    if fib_tp <= entry:
        return take_profit

    min_rr = float(getattr(config, "MIN_RISK_REWARD", 2.0) or 2.0)
    risk = max(entry - stop_loss, entry * 1e-6)
    reward_fib = fib_tp - entry
    if reward_fib / risk < min_rr:
        return take_profit

    # Use Fib when it offers a realistic target between current TP and extension cap
    max_ext = float(getattr(config, "FIB_TP_MAX_EXTENSION_MULT", 1.35) or 1.35)
    if fib_tp <= take_profit * max_ext:
        return max(take_profit, min(fib_tp, take_profit * max_ext))
    return take_profit


# ── Composite evaluator ──────────────────────────────────────────────────────

_WEIGHTS = {
    "atr": 0.18,
    "ema": 0.22,
    "volume": 0.18,
    "macd": 0.16,
    "rsi": 0.10,
    "chart": 0.16,
}


def evaluate_technical_filters(
    *,
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame | None,
    atr_pct: float,
    regime: str,
    vol_ratio: float = 1.0,
) -> dict[str, Any]:
    """Run all enabled technical filters; return composite score and components."""
    components: dict[str, Any] = {}
    blocks: list[str] = []
    bonus = 0.0

    if _enabled("TECH_ATR_FILTER_ENABLED"):
        components["atr"] = atr_volatility_filter(atr_pct=atr_pct, regime=regime)
        if not components["atr"]["ok"]:
            blocks.append("atr_volatility")
    else:
        components["atr"] = {"ok": True, "score": 0.5}

    if _enabled("TECH_EMA_HIERARCHY_ENABLED"):
        components["ema"] = ema_trend_hierarchy(df_primary, df_trend)
        if not components["ema"]["ok"]:
            blocks.append("ema_hierarchy")
    else:
        components["ema"] = {"ok": True, "score": 0.5}

    if _enabled("TECH_VOLUME_EXPANSION_ENABLED"):
        components["volume"] = volume_expansion_detect(df_primary, candle_selesai=True)
        if vol_ratio > 1.0:
            components["volume"]["vol_ratio"] = max(
                _f(components["volume"].get("vol_ratio")), vol_ratio
            )
    else:
        components["volume"] = {"ok": True, "score": 0.5, "vol_ratio": vol_ratio}

    if _enabled("TECH_MACD_ENABLED"):
        components["macd"] = macd_momentum_confirm(df_primary)
        if not components["macd"]["ok"]:
            blocks.append("macd_weak")
    else:
        components["macd"] = {"ok": True, "score": 0.5}

    if _enabled("TECH_RSI_FILTER_ENABLED"):
        components["rsi"] = rsi_filter(df_primary)
        if not components["rsi"]["ok"]:
            blocks.append("rsi_out_of_zone")
    else:
        components["rsi"] = {"ok": True, "score": 0.5}

    if _enabled("TECH_CHART_PATTERN_ENABLED"):
        components["chart"] = chart_pattern_detect(df_primary)
    else:
        components["chart"] = {"ok": True, "score": 0.0, "patterns": []}

    fib: dict[str, Any] = {"ok": False, "tp_price": 0.0}
    if _enabled("TECH_FIB_TP_ENABLED"):
        entry_px = _f(df_primary["close"].iloc[-1]) if len(df_primary) else 0.0
        fib = fibonacci_dynamic_tp(entry=entry_px, df=df_primary, direction="long")
        components["fib"] = fib

    composite = sum(
        w * _f((components.get(key) or {}).get("score"), 0.5)
        for key, w in _WEIGHTS.items()
    )

    min_composite = float(getattr(config, "TECH_FILTER_MIN_COMPOSITE", 0.42) or 0.42)
    hard_gate = bool(getattr(config, "TECH_FILTER_HARD_GATE", False))

    # Score bonus: map composite 0.5± → ±0.08 adjustment on final edge
    bonus = (composite - 0.5) * float(getattr(config, "TECH_FILTER_SCORE_MULT", 0.16) or 0.16)

    hard_blocks = set(getattr(config, "TECH_FILTER_HARD_BLOCKS", ("atr_volatility", "rsi_out_of_zone")) or ())
    critical_block = any(b in hard_blocks for b in blocks)

    passed = composite >= min_composite and not (hard_gate and critical_block)

    result = {
        "pair": pair,
        "ok": passed,
        "composite_score": round(composite, 4),
        "score_bonus": round(bonus, 4),
        "blocks": blocks,
        "components": components,
        "fib_tp_price": _f(fib.get("tp_price")),
        "fib": fib,
    }

    log.info(
        "[TECH_FILTERS] pair=%s composite=%.3f bonus=%+.3f pass=%s blocks=%s "
        "ema=%s macd=%s vol=%.2fx rsi=%.1f patterns=%s fib_tp=%.6f",
        pair,
        composite,
        bonus,
        passed,
        blocks or "-",
        (components.get("ema") or {}).get("stack", "?"),
        (components.get("macd") or {}).get("reason", "?"),
        _f((components.get("volume") or {}).get("vol_ratio"), 1.0),
        _f((components.get("rsi") or {}).get("rsi"), 50.0),
        (components.get("chart") or {}).get("patterns") or [],
        _f(fib.get("tp_price")),
    )
    return result
