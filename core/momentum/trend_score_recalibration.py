"""
Trend score recalibration — reward ADX, EMA separation, persistence.
"""

from __future__ import annotations

import math
from typing import Any, Optional

import pandas as pd

import config


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _adx_from_df(df: Optional[pd.DataFrame], period: int = 14) -> float:
    if df is None or len(df) < period + 5:
        return 0.0
    try:
        high = df["high"].astype(float)
        low = df["low"].astype(float)
        close = df["close"].astype(float)
        tr = pd.concat(
            [
                high - low,
                (high - close.shift()).abs(),
                (low - close.shift()).abs(),
            ],
            axis=1,
        ).max(axis=1)
        up = high.diff()
        down = -low.diff()
        plus_dm = up.where((up > down) & (up > 0), 0.0)
        minus_dm = down.where((down > up) & (down > 0), 0.0)
        atr = tr.ewm(span=period, adjust=False).mean()
        plus_di = 100 * (plus_dm.ewm(span=period, adjust=False).mean() / atr.replace(0, 1e-12))
        minus_di = 100 * (minus_dm.ewm(span=period, adjust=False).mean() / atr.replace(0, 1e-12))
        dx = (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-12) * 100
        return _f(dx.ewm(span=period, adjust=False).mean().iloc[-1])
    except Exception:
        return 0.0


def _ema_sep_score(df: Optional[pd.DataFrame], fast: int = 20, slow: int = 50) -> float:
    if df is None or len(df) < slow + 3:
        return 0.0
    close = df["close"].astype(float)
    ef = close.ewm(span=fast, adjust=False).mean()
    es = close.ewm(span=slow, adjust=False).mean()
    px = _f(close.iloc[-1])
    sep = (_f(ef.iloc[-1]) - _f(es.iloc[-1])) / max(px, 1e-12)
    widening = _f(ef.iloc[-1] - es.iloc[-1]) > _f(ef.iloc[-4] - es.iloc[-4])
    if sep <= 0:
        return 0.2
    score = 0.45 + min(0.45, sep * 80)
    if widening:
        score += 0.12
    return _clamp(score)


def recalibrate_trend_score(
    base_score: float,
    *,
    df_1h: Optional[pd.DataFrame] = None,
    df_4h: Optional[pd.DataFrame] = None,
    adx: float | None = None,
) -> tuple[float, dict[str, float]]:
    """Blend structural EMA score with ADX / separation / HTF alignment."""
    base = _clamp(_f(base_score))
    adx_1h = _f(adx) if adx is not None and adx > 0 else _adx_from_df(df_1h)
    adx_4h = _adx_from_df(df_4h) if df_4h is not None else 0.0
    adx_eff = max(adx_1h, adx_4h * 0.92)

    adx_component = _clamp(adx_eff / float(getattr(config, "TREND_ADX_STRONG", 45) or 45))
    sep = _ema_sep_score(df_1h)
    htf_boost = 0.08 if adx_4h >= 22 and sep >= 0.5 else 0.0

    # Strong trends: 0.50–0.80 realistic band
    calibrated = (
        0.32 * base
        + 0.38 * adx_component
        + 0.22 * sep
        + htf_boost
    )
    if adx_eff >= 28 and sep >= 0.55:
        calibrated = max(calibrated, 0.52)
    if adx_eff >= 40:
        calibrated = max(calibrated, 0.58 + 0.22 * _clamp((adx_eff - 40) / 20))

    calibrated = _clamp(calibrated)
    meta = {
        "base": round(base, 4),
        "adx_1h": round(adx_1h, 2),
        "adx_4h": round(adx_4h, 2),
        "adx_component": round(adx_component, 4),
        "ema_sep": round(sep, 4),
        "calibrated": round(calibrated, 4),
    }
    return calibrated, meta
