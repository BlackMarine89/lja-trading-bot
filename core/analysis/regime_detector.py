"""
regime_detector.py — Market Regime Classifier  (PATCHED: Adaptive Swing)
─────────────────────────────────────────────────────────────────────────
detect_regime(df)        → "TRENDING" | "SIDEWAYS" | "TRENDING_VOLATILE" | ...
detect_regime_detail(df) → RegimeDetail dataclass (strength, confidence, etc.)

Key additions vs previous version:
  • regime_strength  0-100 score (ADX + EMA alignment + slope stability)
  • trend_persistence  multi-candle EMA slope consistency check
  • continuation_quality  score for pullback entry quality
  • Reduced overreaction to temporary retracements (multi-bar smoothing)
  • LOW_PARTICIPATION detection (dead volume, flat ATR, flat ADX)
"""

from __future__ import annotations
import logging
from dataclasses import dataclass
import pandas as pd
import numpy as np


TRENDING          = "TRENDING"
SIDEWAYS          = "SIDEWAYS"
TRENDING_VOLATILE = "TRENDING_VOLATILE"
HIGH_VOLATILITY   = "HIGH_VOLATILITY"   # alias kept for legacy imports
UNKNOWN           = "UNKNOWN"
LOW_PARTICIPATION = "LOW_PARTICIPATION"

log = logging.getLogger(__name__)


# ── Config access helper ────────────────────────────────────────────────
def _cfg(name: str, default):
    try:
        import config
        return getattr(config, name, default)
    except ImportError:
        return default


# ── Indicator helpers ────────────────────────────────────────────────────
def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr   = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"]  - prev).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _adx_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    hi  = df["high"]
    lo  = df["low"]
    plus_dm  = hi.diff().clip(lower=0)
    minus_dm = (-lo.diff()).clip(lower=0)
    both_pos = (plus_dm > 0) & (minus_dm > 0)
    keep_plus  = plus_dm >= minus_dm
    plus_dm  = plus_dm.where(~both_pos | keep_plus,  0.0)
    minus_dm = minus_dm.where(~both_pos | ~keep_plus, 0.0)
    atr_s     = _atr_series(df, period)
    plus_di   = 100 * _ema(plus_dm,  period) / atr_s.replace(0, np.nan)
    minus_di  = 100 * _ema(minus_dm, period) / atr_s.replace(0, np.nan)
    dx        = (100 * (plus_di - minus_di).abs() /
                 (plus_di + minus_di).replace(0, np.nan))
    return _ema(dx, period)


# ── RegimeDetail — richer output ─────────────────────────────────────────
@dataclass
class RegimeDetail:
    """Full regime analysis result."""
    regime:              str   = UNKNOWN
    regime_strength:     int   = 0        # 0-100 composite score
    trend_direction:     str   = "flat"   # "up" | "down" | "flat"
    trend_persistence:   bool  = False    # multi-candle EMA slope consistent
    continuation_quality: float = 0.0    # 0.0-1.0 pullback entry quality
    adx:                 float = 0.0
    atr_pct:             float = 0.0
    ema_sep:             float = 0.0
    ema_slope:           float = 0.0     # % change of EMA50 over last 5 bars
    confidence:          float = 0.0     # 0.0-1.0 regime confidence
    vol_ratio:           float = 1.0


# ─────────────────────────────────────────────────────────────────────────
# PUBLIC API
# ─────────────────────────────────────────────────────────────────────────

def detect_regime(df: pd.DataFrame) -> str:
    """Classify market regime. Returns regime string. Never raises."""
    return detect_regime_detail(df).regime


def detect_regime_detail(df: pd.DataFrame) -> RegimeDetail:
    """
    Full regime analysis. Returns RegimeDetail with all scoring fields.
    Never raises — returns TRENDING_VOLATILE detail on any error.
    """
    min_bars = _cfg("REGIME_MIN_BARS", 100)
    detail   = RegimeDetail(regime=TRENDING_VOLATILE)
    try:
        if df is None or len(df) < min_bars:
            bars = 0 if df is None else len(df)
            log.debug(f"[REGIME] insufficient bars {bars}/{min_bars} → TRENDING_VOLATILE")
            return detail
        return _classify_detail(df)
    except Exception as e:
        log.error(f"[REGIME] detection error: {e}", exc_info=True)
        return detail


def regime_allows_long(regime: str) -> bool:
    """PATCH M3 (20 Sep 2026): SIDEWAYS diblokir kalau REGIME_BLOCK_SIDEWAYS.

    Fail-safe: gagal baca konstanta -> perilaku lama (SIDEWAYS diizinkan).
    """
    try:
        # PATCH M3b: pakai _cfg() (helper modul ini) — BUKAN getattr(config,...)
        # karena 'config' hanya diimpor di dalam _cfg(), bukan di level modul.
        blok = bool(_cfg("REGIME_BLOCK_SIDEWAYS", True))
    except Exception:
        blok = False
    if blok and regime == SIDEWAYS:
        return False
    return regime in (TRENDING, SIDEWAYS, TRENDING_VOLATILE)


# ─────────────────────────────────────────────────────────────────────────
# INTERNAL CLASSIFICATION
# ─────────────────────────────────────────────────────────────────────────

def _classify_detail(df: pd.DataFrame) -> RegimeDetail:
    adx_threshold  = _cfg("REGIME_ADX_TRENDING",  18.0)
    atr_high_pct   = _cfg("REGIME_ATR_HIGH_PCT",  0.025)
    atr_low_pct    = _cfg("REGIME_ATR_LOW_PCT",   0.0018)
    ema_sep_min    = _cfg("REGIME_EMA_SEP_MIN",   0.003)

    df = df.copy()
    df["_ema50"]  = _ema(df["close"], 50)
    df["_ema200"] = _ema(df["close"], 200)
    df["_atr14"]  = _atr_series(df, 14)
    df["_adx14"]  = _adx_series(df, 14)

    last     = df.iloc[-1]
    close    = float(last["close"])
    ema50    = float(last["_ema50"])
    ema200   = float(last["_ema200"])
    atr_val  = float(last["_atr14"])
    adx_val  = float(last["_adx14"])

    if close <= 0 or pd.isna(adx_val) or pd.isna(atr_val):
        return RegimeDetail(regime=TRENDING_VOLATILE)

    atr_pct = atr_val / close
    ema_sep = abs(ema50 - ema200) / close

    # ATR expanding vs 20-bar average
    atr_avg       = df["_atr14"].iloc[-21:-1].mean()
    atr_expanding = (atr_avg > 0 and atr_val > atr_avg * 1.35)

    # ── Volume ratio ───────────────────────────────────────────────────
    vol_ratio = 1.0
    if "volume" in df.columns:
        vol_now = float(df["volume"].iloc[-1])
        vol_avg = float(df["volume"].iloc[-21:-1].mean()) if len(df) > 21 else vol_now
        vol_ratio = vol_now / max(vol_avg, 1)

    # ── EMA slope: % change of EMA50 over last 5 bars ─────────────────
    ema50_5ago = float(df["_ema50"].iloc[-6]) if len(df) >= 6 else ema50
    ema_slope  = (ema50 - ema50_5ago) / max(ema50_5ago, 1) * 100  # percent

    # ── Trend persistence: last 3 EMA50 values consistently rising ────
    if len(df) >= 4:
        e1 = float(df["_ema50"].iloc[-4])
        e2 = float(df["_ema50"].iloc[-3])
        e3 = float(df["_ema50"].iloc[-2])
        e4 = ema50
        trend_persistence = (e1 < e2 < e3 < e4) or (e1 > e2 > e3 > e4)
    else:
        trend_persistence = False

    # ── Trend direction ────────────────────────────────────────────────
    trend_direction = "up" if ema50 > ema200 else ("down" if ema50 < ema200 else "flat")

    # ── Regime strength (0-100) ────────────────────────────────────────
    strength = _compute_regime_strength(
        adx_val, ema_sep, atr_pct, vol_ratio,
        trend_persistence, ema_slope, trend_direction
    )

    # ── Continuation quality (0-1) ────────────────────────────────────
    cont_quality = _compute_continuation_quality(
        df, adx_val, ema50, atr_val, close, trend_direction
    )

    # ── Regime confidence ─────────────────────────────────────────────
    confidence = _compute_confidence(adx_val, ema_sep, strength, vol_ratio)

    # ═══════════════════════════════════════════════════════════════════
    # LOW PARTICIPATION — dead market, no entries
    # ═══════════════════════════════════════════════════════════════════
    if "volume" in df.columns:
        lp_adx_thresh = _cfg("REGIME_ADX_LOW_PART", 15.0)
        lp_vol_thresh = _cfg("REGIME_VOL_LOW_PART", 0.40)
        if (vol_ratio < lp_vol_thresh and adx_val < lp_adx_thresh
                and atr_pct < atr_low_pct * 2):
            log.warning(
                f"[REGIME] LOW_PARTICIPATION | "
                f"vol_ratio={vol_ratio:.2f} ADX={adx_val:.1f} ATR={atr_pct*100:.3f}%"
            )
            return RegimeDetail(
                regime=LOW_PARTICIPATION, regime_strength=strength,
                trend_direction=trend_direction, adx=adx_val,
                atr_pct=atr_pct, ema_sep=ema_sep, ema_slope=ema_slope,
                confidence=0.1, vol_ratio=vol_ratio,
                trend_persistence=trend_persistence,
                continuation_quality=cont_quality,
            )

    # ═══════════════════════════════════════════════════════════════════
    # TRENDING_VOLATILE — high ATR or rapidly expanding volatility
    # ═══════════════════════════════════════════════════════════════════
    if atr_pct >= atr_high_pct or atr_expanding:
        log.info(
            f"[REGIME] TRENDING_VOLATILE | "
            f"ATR={atr_pct*100:.2f}% thresh={atr_high_pct*100:.1f}% "
            f"expanding={atr_expanding} | strength={strength}"
        )
        return RegimeDetail(
            regime=TRENDING_VOLATILE, regime_strength=strength,
            trend_direction=trend_direction, trend_persistence=trend_persistence,
            continuation_quality=cont_quality,
            adx=adx_val, atr_pct=atr_pct, ema_sep=ema_sep, ema_slope=ema_slope,
            confidence=confidence, vol_ratio=vol_ratio,
        )

    # ═══════════════════════════════════════════════════════════════════
    # LOW VOLATILITY → SIDEWAYS
    # ═══════════════════════════════════════════════════════════════════
    if atr_pct < atr_low_pct:
        log.info(
            f"[REGIME] SIDEWAYS (low vol) | "
            f"ATR={atr_pct*100:.3f}% < {atr_low_pct*100:.2f}%"
        )
        return RegimeDetail(
            regime=SIDEWAYS, regime_strength=max(10, strength // 2),
            trend_direction=trend_direction, trend_persistence=trend_persistence,
            continuation_quality=cont_quality,
            adx=adx_val, atr_pct=atr_pct, ema_sep=ema_sep, ema_slope=ema_slope,
            confidence=max(0.2, confidence * 0.6), vol_ratio=vol_ratio,
        )

    # ═══════════════════════════════════════════════════════════════════
    # TRENDING — strong ADX + EMA separation
    # Strong ADX override: ADX >= 32 with any EMA divergence = undeniable trend
    # ═══════════════════════════════════════════════════════════════════
    strong_adx_override = adx_val >= 32.0 and ema50 != ema200
    if (adx_val >= adx_threshold and ema_sep >= ema_sep_min) or strong_adx_override:
        override_tag = " [ADX-OVERRIDE]" if strong_adx_override and ema_sep < ema_sep_min else ""
        log.info(
            f"[REGIME] TRENDING ({trend_direction.upper()}){override_tag} | "
            f"ADX={adx_val:.1f} EMA_sep={ema_sep*100:.2f}% "
            f"strength={strength} persist={trend_persistence} conf={confidence:.2f}"
        )
        return RegimeDetail(
            regime=TRENDING, regime_strength=strength,
            trend_direction=trend_direction, trend_persistence=trend_persistence,
            continuation_quality=cont_quality,
            adx=adx_val, atr_pct=atr_pct, ema_sep=ema_sep, ema_slope=ema_slope,
            confidence=confidence, vol_ratio=vol_ratio,
        )

    # ═══════════════════════════════════════════════════════════════════
    # SIDEWAYS
    # ═══════════════════════════════════════════════════════════════════
    reasons = []
    if adx_val < adx_threshold:
        reasons.append(f"ADX={adx_val:.1f}<{adx_threshold}")
    if ema_sep < ema_sep_min:
        reasons.append(f"EMA_sep={ema_sep*100:.2f}%<{ema_sep_min*100:.2f}%")
    log.info(
        f"[REGIME] SIDEWAYS | ADX={adx_val:.1f} EMA_sep={ema_sep*100:.2f}% | "
        f"reason: {' + '.join(reasons)} | strength={strength}"
    )
    return RegimeDetail(
        regime=SIDEWAYS, regime_strength=strength,
        trend_direction=trend_direction, trend_persistence=trend_persistence,
        continuation_quality=cont_quality,
        adx=adx_val, atr_pct=atr_pct, ema_sep=ema_sep, ema_slope=ema_slope,
        confidence=confidence, vol_ratio=vol_ratio,
    )


# ─────────────────────────────────────────────────────────────────────────
# SCORING HELPERS
# ─────────────────────────────────────────────────────────────────────────

def _compute_regime_strength(
    adx: float, ema_sep: float, atr_pct: float, vol_ratio: float,
    trend_persistence: bool, ema_slope: float, direction: str
) -> int:
    """
    0-100 composite regime strength score.

    Components:
      ADX strength         — 0-40 pts
      EMA separation       — 0-20 pts
      Volume participation — 0-15 pts
      Trend persistence    — 0-15 pts
      EMA slope momentum   — 0-10 pts
    """
    score = 0.0

    # ADX component (0-40)
    adx_scale = _cfg("REGIME_STRENGTH_ADX_SCALE", 40.0)
    score += min(40.0, (adx / adx_scale) * 40.0)

    # EMA separation (0-20) — 1% sep = full score
    score += min(20.0, (ema_sep / 0.010) * 20.0)

    # Volume participation (0-15)
    if vol_ratio >= 1.5:
        score += 15.0
    elif vol_ratio >= 1.0:
        score += 10.0
    elif vol_ratio >= 0.7:
        score += 5.0
    # < 0.7 contributes 0

    # Trend persistence (0-15)
    if trend_persistence:
        score += 15.0

    # EMA slope (0-10) — abs slope >= 0.5% per 5 bars = full
    score += min(10.0, (abs(ema_slope) / 0.5) * 10.0)

    return int(min(100, max(0, score)))


def _compute_continuation_quality(
    df: pd.DataFrame, adx: float, ema50: float, atr_val: float,
    close: float, direction: str
) -> float:
    """
    0.0-1.0 score for pullback-continuation entry quality.

    High quality = price pulled back toward EMA50 in a bullish trend,
    without excessive depth, with resuming momentum.
    """
    score = 0.0

    try:
        last = df.iloc[-1]
        prev = df.iloc[-2] if len(df) >= 2 else last

        # 1. Price near EMA50 (within 0-2% below in uptrend)
        gap_pct = (close - ema50) / max(ema50, 1)
        if direction == "up":
            if -0.02 <= gap_pct <= 0.015:    # ideal pullback zone
                score += 0.30
            elif -0.04 <= gap_pct < -0.02:   # deeper but still valid
                score += 0.15

        # 2. ADX confirms strength
        if adx >= 30:
            score += 0.25
        elif adx >= 22:
            score += 0.15
        elif adx >= 15:
            score += 0.05

        # 3. Current candle bullish (recovery signal)
        if float(last["close"]) > float(last["open"]):
            score += 0.20

        # 4. Previous candle didn't gap down massively
        if len(df) >= 2:
            candle_drop = (float(prev["close"]) - float(last["close"])) / max(float(prev["close"]), 1)
            if candle_drop < 0.015:          # small drop = healthy pullback
                score += 0.15
            elif candle_drop > 0.04:         # large drop = panic sell
                score -= 0.10

        # 5. ATR not collapsing (momentum still alive)
        if len(df) >= 10:
            atr_prev = float(df["_atr14"].iloc[-10]) if "_atr14" in df.columns else atr_val
            if atr_val >= atr_prev * 0.80:
                score += 0.10

        # Long-only bot: downtrend continuation quality is structurally poor
        if direction == "down":
            score *= 0.20
        elif direction == "flat":
            score *= 0.65

    except Exception:
        pass

    return round(max(0.0, min(1.0, score)), 3)


def _compute_confidence(adx: float, ema_sep: float,
                        strength: int, vol_ratio: float) -> float:
    """0.0-1.0 regime detection confidence."""
    conf = 0.40
    if adx >= 30:
        conf += 0.25
    elif adx >= 20:
        conf += 0.12
    if ema_sep >= 0.010:
        conf += 0.15
    elif ema_sep >= 0.005:
        conf += 0.08
    if strength >= 60:
        conf += 0.10
    if vol_ratio >= 1.2:
        conf += 0.10
    return round(max(0.0, min(0.95, conf)), 4)


# ─────────────────────────────────────────────────────────────────────────
# CONVENIENCE EXPORTS
# ─────────────────────────────────────────────────────────────────────────

def estimate_regime_confidence(adx: float = 0, ema_sep: float = 0) -> float:
    """Simple standalone confidence estimate (no df needed)."""
    conf = 0.50
    if adx >= 30:
        conf += 0.20
    if ema_sep >= 2:
        conf += 0.15
    return round(max(0.0, min(0.95, conf)), 4)


def export_regime_label(regime_name: str = "UNKNOWN") -> dict:
    return {"market_regime": str(regime_name)}


def detect_swing_regime(
    ema_trend: float = 0.0,
    adx:       float = 20.0,
    volume_ratio: float = 1.0,
) -> str:
    if ema_trend > 0 and adx >= 22 and volume_ratio >= 1.0:
        return "BULLISH_SWING"
    if adx < 15:
        return "RANGE"
    return "DEFENSIVE"


def continuation_bias(adx: float, atr: float) -> str:
    if adx >= 22 and atr >= 1.5:
        return "CONTINUATION_OK"
    return "WAIT"


# Legacy compat
resolve_swing_adx_threshold = lambda: 15
ML_REGIME_EXPORT_V1       = True
ML_REGIME_CONFIDENCE_V2   = True
VOLATILE_CONTINUATION_ALLOWED = True
