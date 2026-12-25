"""
strategy.py — Adaptive Multi-Strategy Engine  (PATCHED: Swing AI Weighted Scoring)
────────────────────────────────────────────────────────────────────────────────────
Key changes from previous version:
  • BTC bias is now a SCORE COMPONENT, not a hard gate.
    Neutral BTC = 0 score contribution. Does NOT block trades.
  • generate_signal() replaced binary filtering with a weighted
    final_trade_score architecture across 7 components.
  • EMA continuation filter relaxed — healthy pullbacks allowed.
  • Strong trend override: ADX > threshold + TRENDING → BTC bias ignored.
  • ML confidence directly influences final score and trade approval.
  • Structured [AI SCORE] logging via ml_engine.
  • No binary paralysis — every filter is now a score component.

All strategy functions (A/B/C) and Signal dataclass are unchanged.
generate_signal() signature unchanged — main.py needs no changes.
"""

from __future__ import annotations
from dataclasses import dataclass, asdict
from typing import Any, Optional
import uuid
import pandas as pd
import numpy as np
import logging

import config
import data as d
from core.analysis.regime_detector import (
    detect_regime, detect_regime_detail,
    TRENDING, SIDEWAYS, TRENDING_VOLATILE, HIGH_VOLATILITY, UNKNOWN, LOW_PARTICIPATION,
)
from core.risk.trend_strategy_gate import is_trend_strategy_blocked, log_trend_strategy_skip
from core.prediction.continuation_exhaustion import (
    assess_continuation_exhaustion,
    log_and_format_exhaustion,
)
from ml.ml_engine import (
    estimate_trade_probability,
    compute_final_trade_score,
    adaptive_min_score,
    adaptive_min_ml_probability,
    save_feature_snapshot,
    record_signal_generated,
    FeatureSnapshot,
)
from ml.ml_engine import phase7_calibrated_probability   # legacy compat

log = logging.getLogger(__name__)

_LAST_ENTRY_ANALYSIS: dict[str, Any] = {}
_LAST_BTC_CONTEXT: dict[str, Any] = {}


def get_last_entry_analysis() -> dict[str, Any]:
    return dict(_LAST_ENTRY_ANALYSIS)


def get_last_btc_context() -> dict[str, Any]:
    return dict(_LAST_BTC_CONTEXT)


# ══════════════════════════════════════════════
# ADAPTIVE TP  (regime-aware, choppy-market safe)
# ══════════════════════════════════════════════

def _regime_tp_pct(
    regime:    str,
    atr_pct:   float,   # decimal, e.g. 0.008 = 0.8%
    btc_bias:  str   = "neutral",
    adx:       float = 0.0,
    vol_ratio: float = 1.0,
    score:     float = 0.0,
    asset_class: str = "major_crypto",
) -> float:
    """
    Return TP as fraction of entry price, tuned for choppy IDR market.

    SIDEWAYS / CHOPPY:   0.007 – 0.015  (0.7 – 1.5%)
    TRENDING:            0.025 – 0.055  (2.5 – 5.5%)
    HIGH_VOLATILITY:     0.015 – 0.035  (1.5 – 3.5%)

    ATR floors the TP so we don't set targets narrower than normal candle range.
    BTC bias and volume ratio further tune it.
    """
    if asset_class == "stablecoin_fx":
        return min(
            float(getattr(config, "STABLECOIN_MAX_TP_PCT", 0.010) or 0.010),
            max(0.003, atr_pct * 0.5),
        )
    if asset_class == "tokenized_equity":
        return min(0.025, max(0.008, atr_pct * 1.0))
    if asset_class == "meme_coin":
        return min(0.035, max(0.010, atr_pct * 1.2))

    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        if adx >= 30:
            base = 0.180
        elif adx >= 22:
            base = 0.160
        else:
            base = 0.140
        ceiling = 0.240
    elif regime == "HIGH_VOLATILITY":
        base    = 0.080
        ceiling = 0.200
    elif regime == "SIDEWAYS":
        base    = 0.030        # LANGKAH 1B: 0,009 -> 0,030
        ceiling = 0.060        # LANGKAH 1B: 0,015 -> 0,060
    else:
        base    = 0.050        # LANGKAH 1B: 0,012 -> 0,050
        ceiling = 0.120        # LANGKAH 1B: 0,030 -> 0,120

    # ATR floor: TP must be at least 1.2× ATR so there is room to profit
    atr_floor = atr_pct * 1.2
    tp = max(base, atr_floor)
    tp = min(tp, ceiling)

    # BTC modifier
    if btc_bias == "bullish":
        tp = min(tp * 1.10, ceiling)
    elif btc_bias == "bearish":
        tp *= 0.85

    # Volume penalty: weak volume → market can't sustain → tighten TP
    if vol_ratio < 0.70:
        tp *= 0.85
    elif vol_ratio < 0.85:
        tp *= 0.95

    # High-conviction score boost
    if score >= 0.70:
        tp = min(tp * 1.05, ceiling)

    # Hard floor: must clear minimum net TP after Indodax taker fees
    tp = max(tp, float(getattr(config, "MIN_NET_TP_PCT", 0.008) or 0.008))

    return round(tp, 4)


# ══════════════════════════════════════════════
# SKIP STATISTICS
# ══════════════════════════════════════════════
skip_stats: dict[str, int] = {
    "insufficient_bars":    0,
    "atr_not_ready":        0,
    "low_atr":              0,
    "low_atr_vs_fees":      0,
    "sideways_range":       0,
    "ema_flat":             0,
    "neutral_trend":        0,
    "bearish_trend":        0,
    "high_spread":          0,
    "btc_conflict_soft":    0,
    "no_pullback":          0,
    "falling_knife":        0,
    "close_below_ema":      0,
    "entry_price_zero":     0,
    "extended_entry":       0,
    "weak_candle":          0,
    "no_confirmation":      0,
    "regime_no_trade":      0,
    "low_rr":               0,
    "low_score":            0,   # NEW: weighted score below threshold
    "continuation_exhaustion": 0,
    "tech_filter":          0,
    "daily_macro_bearish":  0,
    "signals_generated":    0,
    "sig_trend":            0,
    "sig_mean_reversion":   0,
    "sig_breakout":         0,
    "consensus_fallback":   0,
}


def get_skip_stats() -> dict:
    total_blocked = sum(
        v for k, v in skip_stats.items()
        if k not in ("signals_generated", "btc_conflict_soft",
                     "no_confirmation", "sig_trend",
                     "sig_mean_reversion", "sig_breakout")
    )
    return {
        **skip_stats,
        "_total_blocked": total_blocked,
        "_pass_rate": (
            f"{skip_stats['signals_generated'] / (total_blocked + skip_stats['signals_generated']) * 100:.1f}%"
            if (total_blocked + skip_stats["signals_generated"]) > 0 else "n/a"
        ),
    }


def reset_skip_stats() -> None:
    for k in skip_stats:
        skip_stats[k] = 0


# ══════════════════════════════════════════════
# SIGNAL DATACLASS  (unchanged)
# ══════════════════════════════════════════════
@dataclass
class Signal:
    pair:          str
    direction:     str
    entry:         float
    stop_loss:     float
    take_profit:   float
    atr:           float
    reason:        str
    strategy_name: str = ""
    entry_tf:      str = ""   # PATCH M1: TF gate (1d/1h)
    signal_score:  int = 0
    regime:        str = ""
    final_score:   float = 0.0   # weighted composite score stored on signal
    # Learning / adaptive execution (set in generate_signal → copied to Position at open)
    feature_snapshot_id: str = ""
    feature_payload: Optional[dict] = None
    ml_confidence: float = 0.0
    risk_compression_mult: float = 1.0
    asset_class: str = ""
    strategy_type: str = ""
    risk_profile: str = ""
    trap_at_entry: float = 0.0
    exec_quality_at_entry: float = 0.0
    spread_at_entry: float = 0.0
    direction_bias: str = ""
    continuation_exhausted: bool = False
    rsi_at_entry: float = 0.0
    adx_at_entry: float = 0.0

    # ── AUDIT SNAPSHOT (decision-time scores) ──────────────────────────
    # The bot computes these but historically never persisted them, so it was
    # impossible to prove whether a high score actually predicts a good trade.
    # They are copied Signal -> Position -> TradeRecord so the trade history
    # can be segmented by decision quality, not just by outcome.
    final_edge_score: float = 0.0       # decision_pipeline layer-5 fusion output
    calibrated_confidence: float = 0.0  # confidence_calibrator output
    trap_probability: float = 0.0       # predictive trap estimate at entry
    structure_score: float = 0.0        # layer-2 structure quality
    continuation_quality: float = 0.0   # regime continuation estimate
    regime_strength: int = 0            # regime detector strength 0-100
    vol_ratio: float = 1.0              # volume vs average at entry
    memory_adjustment: float = 0.0
    # ── PATCH 44: gate mana yang MENGIZINKAN entry ini.
    # Nilai: "stoch" | "oversold_reversal" | "both" |
    #        "stoch+breakout_bypass" | "gate_disabled" | "".
    # Tanpa ini, 2 gate berdampingan (PATCH 37) tidak bisa dibandingkan
    # profitabilitasnya — permintaan pemilik: "lihat gate mana paling profit".
    entry_gate: str = ""      # layer-4 memory adj (capped +-0.06)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop_loss)

    @property
    def reward(self) -> float:
        return abs(self.take_profit - self.entry)

    @property
    def risk_reward(self) -> float:
        return self.reward / self.risk if self.risk > 0 else 0.0


# ══════════════════════════════════════════════
# INDICATORS
# ══════════════════════════════════════════════
def _ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def _atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev = df["close"].shift(1)
    tr   = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"]  - prev).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _rsi(series: pd.Series, period: int = 14) -> pd.Series:
    delta = series.diff()
    gain  = delta.clip(lower=0).ewm(span=period, adjust=False).mean()
    loss  = (-delta.clip(upper=0)).ewm(span=period, adjust=False).mean()
    rs    = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def _bollinger(df: pd.DataFrame, period: int = 20, n_std: float = 2.0):
    mid   = df["close"].rolling(period).mean()
    sigma = df["close"].rolling(period).std(ddof=0)
    return mid + n_std * sigma, mid, mid - n_std * sigma


def valid_df(df, min_rows: int = 5) -> bool:
    if df is None:
        return False
    try:
        if hasattr(df, "empty"):
            return not df.empty and len(df) >= min_rows
        return len(df) >= min_rows
    except Exception:
        return False


def _prepare(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["ema_fast"] = _ema(df["close"], config.EMA_FAST)
    df["ema_slow"] = _ema(df["close"], config.EMA_SLOW)
    df["atr"]      = _atr(df, config.ATR_PERIOD)
    return df


def _is_bullish_candle(df: pd.DataFrame) -> bool:
    return df.iloc[-1]["close"] > df.iloc[-1]["open"]


# ══════════════════════════════════════════════
# ADAPTIVE SL/TP  (unchanged)
# ══════════════════════════════════════════════
_SL_ATR_MULT = 1.5
_TP_ATR_MULT = 2.5
_MIN_RR = getattr(config, "MIN_RISK_REWARD", 1.0)
_STRUCTURE_BUFFER = 0.0018


def _swing_low(df: pd.DataFrame, lookback: int = 20) -> float:
    window = df.iloc[-(lookback + 3):].copy()
    lows   = window["low"].values
    pivot_lows = []
    for i in range(1, len(lows) - 1):
        if lows[i] < lows[i - 1] and lows[i] < lows[i + 1]:
            pivot_lows.append(lows[i])
    if pivot_lows:
        return min(pivot_lows)
    return float(window["low"].min())


def _swing_high(df: pd.DataFrame, lookback: int = 20) -> float:
    window = df.iloc[-(lookback + 3):].copy()
    highs  = window["high"].values
    pivot_highs = []
    for i in range(1, len(highs) - 1):
        if highs[i] > highs[i - 1] and highs[i] > highs[i + 1]:
            pivot_highs.append(highs[i])
    if pivot_highs:
        return max(pivot_highs)
    return float(window["high"].max())


def _simple_sltp(pair, entry, atr_val, regime="", df=None, trend_direction: str = ""):
    if not entry or entry <= 0:
        try:
            fallback = float(df["close"].iloc[-1]) if valid_df(df, 1) else 0.0
            if fallback > 0:
                entry = fallback
            else:
                return 0.0, 0.0
        except Exception:
            return 0.0, 0.0

    if not atr_val or atr_val <= 0:
        return 0.0, 0.0

    if valid_df(df, min_rows=2):
        close_usdt = float(df["close"].iloc[-1])
        atr_pct    = atr_val / close_usdt if close_usdt > 0 else atr_val / max(entry, 1)
    else:
        atr_pct = atr_val / max(entry, 1)
    atr_val = entry * atr_pct

    _is_trending = regime in (
        "TRENDING", "TRENDING (UP)", "TRENDING (DOWN)",
        "TRENDING_STRONG", "TRENDING_MODERATE", "TRENDING_VOLATILE",
    )
    if _is_trending:
        atr_blend = max(0.0, min(1.0, (atr_pct - 0.0018) / 0.012))
        # LANGKAH 1/4: tp_mult 1,5-1,0 -> 3,0-2,0 (RR 3,0-2,0 dari ATR)
        tp_mult   = 3.0 - atr_blend * 1.0
        sl_atr_mult = 1.0
        if str(trend_direction or "").lower() == "down":
            tp_mult *= 0.82
            sl_atr_mult = 1.15
        elif str(trend_direction or "").lower() == "up":
            tp_mult = min(tp_mult * 1.05, 2.2)
    elif regime in ("SIDEWAYS", "CHOPPY", "LOW_PARTICIPATION"):
        # Adaptive TP for sideways: 0.7-1.5% realistic for choppy IDR market
        # Use _regime_tp_pct to get the actual target, then back-calculate mult
        sideways_tp_pct = _regime_tp_pct("SIDEWAYS", atr_pct)
        tp_mult     = max(0.5, sideways_tp_pct / max(atr_pct, 1e-6))
        tp_mult     = min(tp_mult, 2.4)   # LANGKAH 1/4: 1,2 -> 2,4
        sl_atr_mult = 0.8
    elif regime in ("HIGH_VOLATILITY", "TRENDING_VOLATILE"):
        tp_mult = 2.4; sl_atr_mult = 0.7   # LANGKAH 1/4
    elif regime in ("BREAKOUT",):
        tp_mult = 3.0; sl_atr_mult = 0.8   # LANGKAH 1/4
    else:
        tp_mult = 2.5; sl_atr_mult = 1.0   # LANGKAH 1/4

    sl_atr = entry - atr_val * sl_atr_mult
    tp_atr = entry + atr_val * tp_mult

    tp_structural = None
    if valid_df(df, min_rows=15):
        swing_highs = []
        window = min(30, len(df))
        for i in range(2, window):
            h      = float(df["high"].iloc[-i])
            prev_h = float(df["high"].iloc[-(i+1)]) if i+1 <= len(df) else h
            next_h = float(df["high"].iloc[-(i-1)]) if i > 1 else h
            if h > prev_h and h > next_h and h > entry * 1.001:
                swing_highs.append(h)
        if swing_highs:
            nearest = min(swing_highs)
            tp_candidate = nearest * 0.997
            struct_pct = (tp_candidate / entry - 1)
            if tp_candidate > entry * 1.002 and 0 < struct_pct <= atr_pct * 1.5:
                tp_structural = tp_candidate

    tp = tp_structural if tp_structural else tp_atr
    sl = sl_atr
    # ── SL/TP ADAPTIF dari RENTANG HARIAN PAIR ───────────────────────
    # Pemilik: "candle hype dalam 1 hari lebar sekali. kita harus
    # sesuaikan ini. sedangkan target kita besar."
    # Pengukuran candle 1D nyata: HYPE rentang 5-7%, WIF 7,9%, BTC 2,5%.
    # SL FIX 8% SALAH: BTC 3,22x rentang (terlalu lebar),
    #                   UNI 1,12x rentang (terlalu tipis -> kena noise).
    # Sekarang: SL = 1,5x rentang harian, TP = 3,0x (RR 2,0).
    _sl_fix = float(getattr(config, "LANGKAH_SL_FIX_PCT", 0.08) or 0.08)
    _tp_v = None
    try:
        if bool(getattr(config, "ADAPTIVE_SLTP_ENABLED", True)):
            from core.analysis.adaptive_sltp_by_range import get_sltp as _gs
            _sl_a, _tp_a, _src_a = _gs(pair)
            if _sl_a and _tp_a:
                _sl_fix = float(_sl_a)
                _tp_v = float(_tp_a)
    except Exception:
        pass   # fail-open: pakai SL fix config
    sl = entry * (1.0 - _sl_fix)
    if _tp_v is not None:
        tp = entry * (1.0 + _tp_v)
    else:
        tp = min(tp, entry * 1.240)
    risk_val = abs(entry - sl) / max(entry, 1e-12)
    reward   = (tp - entry) / max(entry, 1e-12)
    rr       = reward / max(risk_val, 1e-12)
    min_rr   = getattr(config, "MIN_RISK_REWARD", 1.0) if bool(
        getattr(config, "LIVE_RR_GUARD_ENABLED", False)
    ) else 0.25

    # A4: toleransi 1e-6 -- modul adaptif menjamin RR = 2,0 PERSIS,
    # tapi float membuatnya 1,9999998 -> tanpa toleransi SELALU ditolak.
    if rr + 1e-6 < min_rr:
        return 0.0, 0.0

    if not _validate_sltp(pair, entry, sl, tp):
        return 0.0, 0.0

    return sl, tp


def _validate_sltp(pair, entry, sl, tp) -> bool:
    if entry <= 0 or sl <= 0 or tp <= 0:
        return False
    if sl >= entry:
        return False
    if tp <= entry:
        return False
    return True


def _adaptive_sltp(pair, entry, atr_val, df, lookback_sl=20, lookback_tp=20,
                   sl_atr_mult=_SL_ATR_MULT, tp_atr_mult=_TP_ATR_MULT, regime=""):
    if entry <= 0 or atr_val <= 0:
        return _simple_sltp(pair, entry if entry > 0 else 1.0, atr_val, regime, df)

    # ── LANGKAH 2D: SL FIX + TP RR-guard di AWAL ──────────────────────
    # Blok LANGKAH 2C sebelumnya ditempatkan SESUDAH gerbang RR, sehingga
    # TIDAK PERNAH dieksekusi: fungsi keluar lebih dulu di
    #   `if rr < min_rr: ... return _simple_sltp(...)`
    # karena RR dihitung dgn SL lama (min(structure,atr) -> bisa 17%)
    # dan TP lama (kecil). Bukti: ARB min(17,02%,4,49%)=17,02% -> RR 1,00.
    # Sekarang SL & TP dihitung PALING AWAL supaya RR memakai nilai final.
    # ── SL/TP ADAPTIF dari RENTANG HARIAN (lihat _simple_sltp) ───────
    _sl_fix = float(getattr(config, "LANGKAH_SL_FIX_PCT", 0.08) or 0.08)
    _need_rr = float(getattr(config, "MIN_RISK_REWARD", 2.0) or 2.0)
    _tp_ceil = float(getattr(config, "TP_CEILING_PCT", 0.240) or 0.240)
    _tp_adapt = None
    try:
        if bool(getattr(config, "ADAPTIVE_SLTP_ENABLED", True)):
            from core.analysis.adaptive_sltp_by_range import get_sltp as _gs2
            _sl_b, _tp_b, _src_b = _gs2(pair)
            if _sl_b and _tp_b:
                _sl_fix = float(_sl_b)
                _tp_adapt = float(_tp_b)
    except Exception:
        pass
    _sl_fixed = entry * (1.0 - _sl_fix)
    _tp_fixed = entry * (1.0 + (_tp_adapt if _tp_adapt else _sl_fix * _need_rr))
    if _tp_fixed > entry * (1.0 + _tp_ceil):
        _tp_fixed = entry * (1.0 + _tp_ceil)

    _rr_by_regime = {
        "TRENDING":          1.0,
        "SIDEWAYS":          1.2,
        "HIGH_VOLATILITY":   1.1,
        "TRENDING_VOLATILE": 1.0,
        "BREAKOUT":          1.1,
    }
    # Regime RR hints only when hard RR guard is on; else accept any positive reward.
    if bool(getattr(config, "LIVE_RR_GUARD_ENABLED", False)):
        min_rr = max(_rr_by_regime.get(regime, _MIN_RR), _MIN_RR)
    else:
        min_rr = 0.25

    raw_swing_low  = _swing_low(df,  lookback_sl)
    raw_swing_high = _swing_high(df, lookback_tp)

    structure_sl = raw_swing_low  * (1.0 - _STRUCTURE_BUFFER)
    structure_tp = raw_swing_high * (1.0 - _STRUCTURE_BUFFER)

    atr_sl = entry - atr_val * sl_atr_mult
    atr_tp = entry + atr_val * tp_atr_mult

    sl = min(structure_sl, atr_sl)
    tp = min(structure_tp, atr_tp)

    if sl >= entry:
        return _simple_sltp(pair, entry, atr_val, regime, df)
    if tp <= entry:
        if atr_tp > entry:
            tp = atr_tp
        else:
            return _simple_sltp(pair, entry, atr_val, regime, df)

    # LANGKAH 2D: gerbang RR lama DIHAPUS -- RR sudah dijamin oleh _sl_fixed
    # dan _tp_fixed dihitung di awal (RR = MIN_RISK_REWARD persis).
    _rr_final = (_tp_fixed - entry) / max(entry - _sl_fixed, 1e-9)
    # A4: toleransi float (lihat _simple_sltp)
    if _rr_final + 1e-6 < min_rr * 0.999:
        return _simple_sltp(pair, entry, atr_val, regime, df)

    return _sl_fixed, _tp_fixed


# ══════════════════════════════════════════════
# BTC BIAS
# ══════════════════════════════════════════════
def get_trend(df_trend: pd.DataFrame) -> str:
    if not valid_df(df_trend, min_rows=config.EMA_SLOW + 5):
        return "neutral"
    df   = _prepare(df_trend)
    last = df.iloc[-1]
    ema_f = float(last["ema_fast"])
    ema_s = float(last["ema_slow"])
    if ema_f > ema_s:
        return "bullish"
    if ema_f < ema_s:
        return "bearish"
    return "neutral"


def get_btc_bias(df_btc: pd.DataFrame, df_btc_1h=None) -> str:
    """
    BTC bias engine — multi-factor with intraday momentum weighting.

    PATCHED:
      - Added intraday momentum (last 3-4 candles) as tiebreaker
      - Recovery acceleration: if price recovering from dip, bias upgrades faster
      - Short-timeframe momentum boost: 1H RSI used more aggressively
      - No longer locked to 4H EMA alone
    """
    if not valid_df(df_btc, min_rows=config.EMA_SLOW + 5):
        return "neutral"

    df4   = _prepare(df_btc)
    last4 = df4.iloc[-1]
    ema_fast_4h = float(last4["ema_fast"])
    ema_slow_4h = float(last4["ema_slow"])

    # 4H RSI (using last 15 closes)
    closes_4h = df4["close"].values[-15:]
    gains  = [max(closes_4h[i] - closes_4h[i-1], 0) for i in range(1, len(closes_4h))]
    losses = [max(closes_4h[i-1] - closes_4h[i], 0) for i in range(1, len(closes_4h))]
    avg_g  = sum(gains)  / max(len(gains), 1)
    avg_l  = sum(losses) / max(len(losses), 1)
    rsi_4h = (100 - 100 / (1 + avg_g / max(avg_l, 1e-9)))

    # 1H context
    ema_align_1h = "neutral"
    rsi_1h       = 50.0
    intraday_momentum = "flat"

    if valid_df(df_btc_1h, min_rows=config.EMA_SLOW + 5):
        df1   = _prepare(df_btc_1h)
        last1 = df1.iloc[-1]
        ef1   = float(last1["ema_fast"])
        es1   = float(last1["ema_slow"])
        ema_align_1h = "bullish" if ef1 > es1 else ("bearish" if ef1 < es1 else "neutral")

        # 1H RSI for quick momentum read
        c1h = df1["close"].values[-10:]
        if len(c1h) >= 4:
            g1h = [max(c1h[i] - c1h[i-1], 0) for i in range(1, len(c1h))]
            l1h = [max(c1h[i-1] - c1h[i], 0) for i in range(1, len(c1h))]
            ag  = sum(g1h) / max(len(g1h), 1)
            al  = sum(l1h) / max(len(l1h), 1)
            rsi_1h = 100 - 100 / (1 + ag / max(al, 1e-9))

        # Intraday momentum: last 3 closes direction
        if len(df1) >= 4:
            c_now  = float(df1["close"].iloc[-1])
            c_3ago = float(df1["close"].iloc[-4])
            slope  = (c_now - c_3ago) / max(c_3ago, 1)
            if slope > 0.005:
                intraday_momentum = "rising"
            elif slope < -0.005:
                intraday_momentum = "falling"
            else:
                intraday_momentum = "flat"

    # ── Decision with intraday weighting ─────────────────────────────
    ema_4h_bullish = ema_fast_4h > ema_slow_4h
    ema_4h_bearish = ema_fast_4h < ema_slow_4h
    context_mode = "standard"

    # Strong signals: 4H EMA + RSI aligned
    if ema_4h_bullish and rsi_4h > 55:
        bias = "bullish"
    elif ema_4h_bearish and rsi_4h < 45:
        bias = "bearish"
    # 4H aligned, 1H confirms
    elif ema_4h_bullish and ema_align_1h == "bullish":
        bias = "bullish"
    elif ema_4h_bearish and ema_align_1h == "bearish":
        bias = "bearish"
    # Smart context: 4H bull structure + 1H oversold + not collapsing → rebound (neutral), not bearish suppression
    elif ema_4h_bullish and rsi_1h <= float(getattr(config, "BTC_OVERSOLD_RSI1H_MAX", 32) or 32):
        if intraday_momentum != "falling":
            bias = "neutral"
            context_mode = "oversold_rebound"
        else:
            bias = "bearish" if rsi_1h < 38 else "neutral"
            context_mode = "weak_structure_bear_confirm"
    # Intraday momentum tiebreaker (PATCHED — faster bias transition)
    elif ema_4h_bullish and intraday_momentum == "rising":
        bias = "bullish"     # recovering — upgrade neutral → bullish
    elif ema_4h_bearish and intraday_momentum == "falling":
        bias = "bearish"
    # Recovery acceleration: 1H RSI recovering from bearish zone → upgrade
    elif rsi_1h > 55 and ema_align_1h == "bullish":
        bias = "bullish"
    elif rsi_1h < 45 and ema_align_1h == "bearish":
        bias = "bearish"
    else:
        bias = "neutral"

    global _LAST_BTC_CONTEXT
    _LAST_BTC_CONTEXT = {
        "bias": bias,
        "context_mode": context_mode,
        "rsi_1h": round(rsi_1h, 1),
        "rsi_4h": round(rsi_4h, 1),
        "ema4h_bullish": ema_4h_bullish,
        "ema1h_align": ema_align_1h,
        "intraday": intraday_momentum,
    }

    log.info(
        f"[BTC BIAS] {bias.upper()} | "
        f"ema4h={'↑' if ema_4h_bullish else '↓'}  "
        f"rsi4h={rsi_4h:.0f}  "
        f"ema1h={ema_align_1h}  "
        f"rsi1h={rsi_1h:.0f}  "
        f"intraday={intraday_momentum}  "
        f"context={context_mode}"
    )
    return bias


# ══════════════════════════════════════════════
# SIGNAL QUALITY SCORER
# ══════════════════════════════════════════════
def _score_signal(pair, strategy_name, atr_pct, rr, **conditions) -> int:
    score = 0
    breakdown = []

    if atr_pct >= 0.005:
        score += 2; breakdown.append("atr+2")
    elif atr_pct >= 0.0025:
        score += 1; breakdown.append("atr+1")

    if rr >= 2.0:
        score += 3; breakdown.append("rr+3")
    elif rr >= 1.5:
        score += 2; breakdown.append("rr+2")
    elif rr >= 1.0:
        score += 1; breakdown.append("rr+1")

    for name, value in conditions.items():
        if value:
            score += 1; breakdown.append(f"{name}+1")

    try:
        from core.recovery.trade_memory import score_weight as _sw
        weight = _sw(strategy_name)
    except ImportError:
        weight = 1.0

    weighted_score = round(score * weight)
    label  = "★★★ HIGH" if weighted_score >= 7 else ("★★ MED" if weighted_score >= 4 else "★ LOW")
    detail = "  ".join(breakdown) if breakdown else "none"

    log.info(
        f"[DECISION] {pair} [{strategy_name}] "
        f"score={score}×{weight:.1f}={weighted_score}  {label} | "
        f"components: {detail}"
    )
    return weighted_score


# ══════════════════════════════════════════════
# SHARED COST FILTERS
# ══════════════════════════════════════════════
_MAX_SPREAD_PCT  = 0.0025
_MIN_ATR_VS_COST = 1.1


def _round_trip_fee_frac() -> float:
    return float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.002)


def _spread_ok(pair: str) -> bool:
    try:
        ob = d.fetch_orderbook(pair, depth=1)
        if ob.get("bids") and ob.get("asks"):
            bid = ob["bids"][0][0]
            ask = ob["asks"][0][0]
            mid = (bid + ask) / 2
            spread_pct = (ask - bid) / mid if mid > 0 else 0
            max_spread = getattr(config, "MAX_ACCEPTABLE_SPREAD_PCT", 0.60) / 100
            if spread_pct > max_spread:
                log.info(f"[{pair}] SKIP high_spread | {spread_pct*100:.3f}%")
                skip_stats["high_spread"] += 1
                return False
    except Exception:
        pass
    return True


def _volatility_gate(pair: str, atr_pct: float) -> bool:
    min_atr = getattr(config, "ENTRY_MIN_ATR_PCT", 0.0018)
    max_atr = getattr(config, "ENTRY_MAX_ATR_PCT", 0.060)
    if atr_pct < min_atr:
        config.rate_limited_warning(
            log, f"vol_gate_low:{pair}",
            f"[VOL GATE] {pair} BLOCKED | ATR={atr_pct*100:.3f}% < {min_atr*100:.2f}%"
        )
        return False
    if atr_pct > max_atr:
        if bool(getattr(config, "CONSENSUS_ATR_PENALTY_ENABLED", True)) and bool(
            getattr(config, "CONSENSUS_MODE_ENABLED", True)
        ):
            config.rate_limited_warning(
                log,
                f"vol_gate_high_penalty:{pair}",
                f"[VOL GATE] {pair} HIGH ATR={atr_pct*100:.2f}% → consensus penalty "
                f"(not hard veto)",
            )
            return True
        config.rate_limited_warning(
            log, f"vol_gate_high:{pair}",
            f"[VOL GATE] {pair} BLOCKED | ATR={atr_pct*100:.2f}% > {max_atr*100:.1f}%"
        )
        return False
    return True


def _cost_ok(pair: str, atr_pct: float, regime: str = "") -> bool:
    friction = _round_trip_fee_frac() + _MAX_SPREAD_PCT
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        threshold = friction * (_MIN_ATR_VS_COST * 0.5)
    else:
        threshold = friction * _MIN_ATR_VS_COST
    if atr_pct < threshold:
        skip_stats["low_atr_vs_fees"] += 1
        return False
    return True


# ══════════════════════════════════════════════════════════════════════
# EARLY MOMENTUM DETECTION — volume-first, before lagging indicators
# ══════════════════════════════════════════════════════════════════════

def _detect_early_momentum(
    df: pd.DataFrame,
    *,
    vol_spike_mult: float = 2.5,
    lookback: int = 20,
    rsi_max: float = 83.0,
    rsi_min: float = 42.0,
) -> dict:
    """
    Detect the START of a momentum move before RSI/EMA confirm.

    Returns dict with:
        detected  : bool
        reason    : str
        vol_ratio : float  (last candle vs avg)
        breakout  : bool   (price broke above recent resistance)
        rsi       : float
        strength  : float  0..1
    """
    result = {"detected": False, "reason": "", "vol_ratio": 1.0,
              "breakout": False, "rsi": 50.0, "strength": 0.0}

    if df is None or len(df) < lookback + 3:
        result["reason"] = "insufficient_bars"
        return result

    try:
        close  = df["close"]
        volume = df["volume"]
        high   = df["high"]
        low    = df["low"]

        # Volume spike: last closed candle (iloc[-2]) vs avg of prior lookback candles
        last_vol = float(volume.iloc[-2])
        avg_vol  = float(volume.iloc[-(lookback + 2):-2].mean())
        vol_ratio = last_vol / max(avg_vol, 1.0)
        result["vol_ratio"] = round(vol_ratio, 2)

        # RSI on this timeframe
        rsi_s = _rsi(close, 14)
        rsi_val = float(rsi_s.iloc[-1]) if not pd.isna(rsi_s.iloc[-1]) else 50.0
        result["rsi"] = round(rsi_val, 1)

        # Price breakout: current price > highest high of last `lookback` candles
        # (excluding the last 2 candles to avoid counting the spike itself)
        resistance = float(high.iloc[-(lookback + 2):-2].max())
        current    = float(close.iloc[-1])
        prev_close = float(close.iloc[-2])
        broke_out  = current > resistance or prev_close > resistance
        result["breakout"] = broke_out

        # Bullish candle: last closed candle close > open, body meaningful
        last_open  = float(df["open"].iloc[-2])
        last_close = float(close.iloc[-2])
        last_low   = float(low.iloc[-2])
        candle_bullish = last_close > last_open

        # Momentum confirmation: price is above recent midpoint
        recent_mid = (float(high.iloc[-lookback:].max()) + float(low.iloc[-lookback:].min())) / 2
        above_mid  = current > recent_mid

        # Early exit if clearly overbought
        if rsi_val > rsi_max:
            result["reason"] = f"rsi_overbought={rsi_val:.1f}"
            return result

        if rsi_val < rsi_min:
            result["reason"] = f"rsi_too_low={rsi_val:.1f}"
            return result

        # Score the opportunity
        strength = 0.0
        reasons  = []

        if vol_ratio >= vol_spike_mult:
            strength += 0.40
            reasons.append(f"vol_spike={vol_ratio:.1f}x")
        elif vol_ratio >= vol_spike_mult * 0.70:
            strength += 0.20
            reasons.append(f"vol_elevated={vol_ratio:.1f}x")

        if broke_out:
            strength += 0.30
            reasons.append("resistance_break")

        if candle_bullish:
            strength += 0.15
            reasons.append("bullish_candle")

        if above_mid:
            strength += 0.15
            reasons.append("above_midpoint")

        result["strength"] = round(min(strength, 1.0), 3)
        result["reason"]   = " | ".join(reasons) if reasons else "no_signal"

        # Require minimum strength — vol spike is mandatory
        min_strength = float(getattr(config, "EARLY_MOMENTUM_MIN_STRENGTH", 0.55) or 0.55)
        if strength >= min_strength and vol_ratio >= vol_spike_mult * 0.70:
            result["detected"] = True

    except Exception as e:
        result["reason"] = f"error:{e}"

    return result


# ══════════════════════════════════════════════════════════════════════
# STRATEGY A — TREND FOLLOWING
# ══════════════════════════════════════════════════════════════════════
def _strategy_trend(pair, df, current_price_quote=0.0):
    df   = _prepare(df)
    last = df.iloc[-1]
    prev = df.iloc[-2]

    entry_usdt = float(last["close"])
    if current_price_quote > 100:
        entry = current_price_quote
    elif entry_usdt > 0:
        entry = entry_usdt
    else:
        log.warning(f"[{pair}][trend] SKIP — entry_price=0 (invalid candle data)")
        skip_stats["entry_price_zero"] += 1
        return None

    ema_val = float(last["ema_fast"])
    ema_slw = float(last["ema_slow"])
    atr_val = float(last["atr"])

    if not valid_df(df, min_rows=config.MIN_CANDLE_BARS):
        return None

    # EMA50/EMA200 macro trend — soft guard (score-adjusted, not hard block)
    try:
        ema50_series  = df["close"].ewm(span=50,  adjust=False).mean()
        ema200_series = df["close"].ewm(span=200, adjust=False).mean()
        ema50_last    = float(ema50_series.iloc[-1])
        ema200_last   = float(ema200_series.iloc[-1])
        macro_bearish = ema50_last < ema200_last
    except Exception:
        macro_bearish = False

    close_usdt = float(last["close"]) if float(last["close"]) > 0 else 1.0
    atr_pct    = atr_val / close_usdt
    ema_sep    = abs(ema_val - ema_slw) / close_usdt

    if not _volatility_gate(pair, atr_pct):
        skip_stats["low_atr"] += 1
        return None

    knife_adx_min = float(getattr(config, "TREND_FALLING_KNIFE_ADX_MIN", 16) or 16)
    moderate_adx = float(getattr(config, "TREND_MODERATE_ADX_MIN", 18) or 18)
    swing_adx = float(getattr(config, "TREND_SWING_ADX_MIN", 26) or 26)
    deep_pb_mult = float(getattr(config, "TREND_DEEP_PULLBACK_ATR_MULT", 2.5) or 2.5)
    close_below_max = float(getattr(config, "TREND_CLOSE_BELOW_EMA_MAX_GAP", -2.0) or -2.0)
    local_score_min = int(getattr(config, "TREND_LOCAL_SCORE_MIN", 0) or 0)

    # EMA direction — RELAXED: allow healthy pullbacks
    ema_gap_pct     = (ema_val - ema_slw) / max(ema_slw, 1)
    pullback_tol    = getattr(config, "EMA_PULLBACK_TOLERANCE", 0.025)
    weak_threshold  = getattr(config, "EMA_WEAK_GAP_THRESHOLD", -0.003)

    if ema_gap_pct < weak_threshold:
        # Only hard-block when genuinely bearish structure (not just dip)
        if macro_bearish and ema_gap_pct < -0.010:
            log.info(f"[{pair}][trend] SKIP EMA truly bearish (gap={ema_gap_pct*100:.2f}%)")
            skip_stats["bearish_trend"] += 1
            return None

    # Compute ADX inline
    adx_1h = 0.0
    try:
        _atr_s = _atr(df, 14)
        _high  = df["high"]; _low = df["low"]
        _up    = _high.diff(); _dn = -_low.diff()
        _pdm   = _up.where((_up > _dn) & (_up > 0), 0.0)
        _ndm   = _dn.where((_dn > _up) & (_dn > 0), 0.0)
        _tr14  = _atr_s.ewm(span=14, adjust=False).mean()
        _pdi   = 100 * _pdm.ewm(span=14, adjust=False).mean() / _tr14.replace(0, 1)
        _ndi   = 100 * _ndm.ewm(span=14, adjust=False).mean() / _tr14.replace(0, 1)
        _dx    = ((_pdi - _ndi).abs() / (_pdi + _ndi).replace(0, 1)) * 100
        adx_1h = float(_dx.ewm(span=14, adjust=False).mean().iloc[-1])
    except Exception:
        adx_1h = 0.0

    # Falling knife — ADX-aware
    prev2 = df.iloc[-3] if len(df) >= 3 else prev
    consecutive_down = (entry < float(prev["close"])) and \
                       (float(prev["close"]) < float(prev2["close"]))

    if consecutive_down:
        if adx_1h >= swing_adx:
            pullback_depth = float(prev2["high"]) - entry
            atr_limit      = atr_val * deep_pb_mult
            if pullback_depth > atr_limit:
                log.info(f"[{pair}][trend] SKIP deep_pullback depth>{atr_limit:,.0f}")
                skip_stats["falling_knife"] += 1
                return None
        elif adx_1h >= moderate_adx:
            pass   # moderate trend — allow pullback entries
        else:
            log.info(f"[{pair}][trend] SKIP falling_knife ADX={adx_1h:.1f}<{knife_adx_min:.0f}")
            skip_stats["falling_knife"] += 1
            return None

    # Close vs EMA — swing-aware
    ema_gap_below = (entry / ema_val - 1) * 100
    if adx_1h >= swing_adx:
        max_gap = -pullback_tol * 100
    elif adx_1h >= moderate_adx:
        max_gap = close_below_max
    else:
        max_gap = -1.2

    if ema_gap_below < max_gap:
        log.info(f"[{pair}][trend] SKIP close_below_ema {ema_gap_below:.2f}% < {max_gap}%")
        skip_stats["close_below_ema"] += 1
        return None

    if not _spread_ok(pair):
        return None

    recent_high = df["high"].rolling(20).max().iloc[-1]
    recent_low  = df["low"].rolling(20).min().iloc[-1]
    body        = abs(last["close"] - last["open"])
    is_bullish  = _is_bullish_candle(df)

    recent_touch = any(
        df["low"].iloc[i] <= df["ema_fast"].iloc[i] * 1.020   # slightly wider window
        for i in range(-6, 0)
    )

    # Local quality score (existing logic, kept for SL/TP gating)
    score = 0
    if ema_sep >= 0.005:
        score += 2
    elif ema_sep >= 0.001:
        score += 1
    elif ema_sep < 0.0005:
        score -= 1

    if recent_touch:
        score += 2
    if _cost_ok(pair, atr_pct, regime="TRENDING"):
        score += 1
    elif atr_pct < 0.0015:
        score -= 1

    range_pct = (recent_high - recent_low) / max(entry, 1)
    if range_pct >= 0.02:
        score += 1
    elif range_pct < 0.008:
        score -= 1

    if is_bullish and body >= atr_val * 0.3:
        score += 1
    elif body < atr_val * 0.05:
        score -= 1

    if (entry - ema_val) / max(ema_val, 1) > 0.035:
        score -= 1
        skip_stats["extended_entry"] += 1

    if macro_bearish:
        score -= 1   # soft penalty (not hard block)

    log.debug(
        f"[DECISION] {pair} [TREND] local_score={score} | "
        f"ema_sep={ema_sep*100:.3f}% pullback={recent_touch} "
        f"atr={atr_pct*100:.3f}% adx={adx_1h:.1f}"
    )

    # Relax threshold — score=0 allows marginal setups in volatile pullbacks
    if score < local_score_min:
        log.info(f"[{pair}][trend] SKIP local_score={score} < {local_score_min}")
        skip_stats["regime_no_trade"] += 1
        return None

    sl, tp = _adaptive_sltp(pair, entry, atr_val, df,
                            lookback_sl=20, lookback_tp=20, regime="TRENDING")
    if sl == 0.0 and tp == 0.0:
        fb_sl_mult = float(getattr(config, "TREND_FALLBACK_SL_ATR_MULT", 1.6) or 1.6)
        fb_tp_mult = float(getattr(config, "TREND_FALLBACK_TP_ATR_MULT", 1.4) or 1.4)
        fb_min_rr = float(getattr(config, "TREND_FALLBACK_MIN_RR", 0.90) or 0.90)
        sl = entry - atr_val * fb_sl_mult
        tp = entry + atr_val * fb_tp_mult
        if sl < entry and tp > entry:
            rr_fb = (tp - entry) / max(entry - sl, 1e-9)
            if rr_fb < fb_min_rr:
                tp = entry + (entry - sl) * fb_min_rr
        if not _validate_sltp(pair, entry, sl, tp):
            log.info(f"[{pair}][trend] SKIP low_rr (adaptive SL/TP invalid)")
            skip_stats["low_rr"] += 1
            return None
        log.info(
            f"[{pair}][trend] ATR fallback SL/TP rr=%.2f",
            (tp - entry) / max(entry - sl, 1e-9),
        )

    # Apply adaptive TP override — replace fixed-formula TP with regime-aware value
    adaptive_tp_fraction = _regime_tp_pct(
        regime   = "TRENDING",
        atr_pct  = atr_pct,
        btc_bias = "neutral",   # btc_bias not passed here; handled at generate_signal level
        adx      = adx_1h,
        vol_ratio = 1.0,        # use neutral; vol_ratio passed at generate_signal level
    )
    tp_adaptive = entry * (1.0 + adaptive_tp_fraction)
    # Use the more conservative of structure-based and adaptive TP
    # In trending regime, allow the larger of the two (more room)
    tp = max(tp, tp_adaptive)
    # Hard cap: TP max 5.5% from entry in trend
    tp = min(tp, entry * 1.240)
    if bool(getattr(config, "LIVE_RR_GUARD_ENABLED", False)):
        min_rr = float(getattr(config, "MIN_RISK_REWARD", 2.0) or 2.0)
        rr = (tp - entry) / max(entry - sl, 1e-9)
        if rr + 1e-9 < min_rr:
            tp = entry + (entry - sl) * min_rr
            tp = min(tp, entry * 1.240)
    if not _validate_sltp(pair, entry, sl, tp):
        return None

    rr     = (tp - entry) / max(entry - sl, 1e-9)
    rr_pct = (tp - entry) / entry * 100
    sl_pct = (entry - sl) / entry * 100

    score = _score_signal(
        pair, "TREND", atr_pct, rr,
        ema_aligned    = ema_sep >= 0.0018,
        pullback       = recent_touch,
        bullish_candle = is_bullish,
        strong_body    = body >= atr_val * 0.3,
        wide_range     = range_pct >= 0.02,
    )

    reason = (
        f"Regime=TRENDING | EMA_pullback | sep={ema_sep*100:.2f}% | "
        f"ATR={atr_pct*100:.2f}% | ADX={adx_1h:.1f} | "
        f"SL={sl_pct:.2f}% TP={rr_pct:.2f}%"
    )
    log.info(f"[{pair}] ✅ [TrendFollowing] LONG | {reason}")
    skip_stats["sig_trend"] += 1
    sig = Signal(pair=pair, direction="long", entry=entry,
                 stop_loss=sl, take_profit=tp, atr=atr_val, reason=reason)
    sig.strategy_name = "TREND"
    sig.signal_score  = score
    sig.regime        = "TRENDING"
    return sig


# ══════════════════════════════════════════════════════════════════════
# STRATEGY B — MEAN REVERSION  (unchanged logic, same sig)
# ══════════════════════════════════════════════════════════════════════
def _strategy_mean_reversion(pair, df, current_price_quote=0.0):
    df = _prepare(df)
    df["rsi"] = _rsi(df["close"], 14)
    bb_u, bb_m, bb_l = _bollinger(df, 20, 2.0)
    df["bb_lower"] = bb_l
    df["bb_mid"]   = bb_m

    last       = df.iloc[-1]
    entry_usdt = float(last["close"])
    entry      = current_price_quote if current_price_quote > 100 else entry_usdt
    rsi_val    = float(last["rsi"])
    atr_val    = float(last["atr"])
    bb_low     = float(last["bb_lower"])
    bb_mid     = float(last["bb_mid"])

    if entry <= 0 or pd.isna(rsi_val) or pd.isna(bb_low):
        return None

    close_usdt = float(last["close"])
    atr_pct    = atr_val / close_usdt if close_usdt > 0 else (atr_val / entry if entry > 0 else 0)

    if rsi_val > 48:   # slightly relaxed from 45
        log.info(f"[{pair}][mean_rev] SKIP RSI={rsi_val:.1f} not oversold")
        return None
    if bb_low <= 0 or entry > bb_low * 1.010:
        log.info(f"[{pair}][mean_rev] SKIP not near BB lower")
        return None

    support = df["low"].iloc[-6:-1].min()
    if entry < support * 0.993:
        log.info(f"[{pair}][mean_rev] SKIP breakdown below support")
        return None

    if not _spread_ok(pair) or not _cost_ok(pair, atr_pct):
        return None

    sl, tp = _adaptive_sltp(pair, entry, atr_val, df,
                            lookback_sl=10, lookback_tp=20, regime="SIDEWAYS")
    if sl == 0.0 and tp == 0.0:
        return None

    # Adaptive TP for sideways: target BB mid but cap at 1.5% max
    # This is the key fix for choppy IDR market — don't aim for 3%+ in sideways
    sideways_tp_fraction = _regime_tp_pct(
        regime   = "SIDEWAYS",
        atr_pct  = atr_pct,
    )
    tp_adaptive = entry * (1.0 + sideways_tp_fraction)

    # In sideways: use BB mid as primary TP (most reliable mean-reversion target)
    # but ensure it respects the sideways ceiling
    if bb_mid > entry:
        tp = min(bb_mid, tp_adaptive)   # use lower of BB mid and adaptive ceiling
    else:
        tp = tp_adaptive

    # Ensure TP still above entry after all adjustments
    if tp <= entry:
        tp = entry * (1.0 + sideways_tp_fraction)

    rr = (tp - entry) / max(entry - sl, 1e-9)
    if rr < _MIN_RR:
        return None

    rr     = (tp - entry) / max(entry - sl, 1e-9)
    rr_pct = (tp - entry) / entry * 100
    sl_pct = (entry - sl) / entry * 100

    score = _score_signal(
        pair, "MEAN_REV", atr_pct, rr,
        deep_oversold = rsi_val < 38,
        at_bb_lower   = entry <= bb_low * 1.003,
        has_support   = entry >= support * 0.998,
        tp_is_bb_mid  = abs(tp - bb_mid) / entry < 0.005,
    )

    reason = (
        f"Regime=SIDEWAYS | MeanReversion | RSI={rsi_val:.1f} | "
        f"near BB_lower={bb_low:.4f} | ATR={atr_pct*100:.2f}% | "
        f"SL={sl_pct:.2f}% TP={rr_pct:.2f}%"
    )
    log.info(f"[{pair}] ✅ [MeanReversion] LONG | {reason}")
    skip_stats["sig_mean_reversion"] += 1
    sig = Signal(pair=pair, direction="long", entry=entry,
                 stop_loss=sl, take_profit=tp, atr=atr_val, reason=reason)
    sig.strategy_name = "MEAN_REV"
    sig.signal_score  = score
    sig.regime        = "SIDEWAYS"
    return sig


# ══════════════════════════════════════════════════════════════════════
# STRATEGY C — BREAKOUT  (unchanged)
# ══════════════════════════════════════════════════════════════════════
def _strategy_breakout(pair, df, current_price_quote=0.0):
    df = _prepare(df)
    df["rsi"] = _rsi(df["close"], 14)

    if len(df) < 23:
        return None

    last       = df.iloc[-1]
    entry_usdt = float(last["close"])
    entry      = current_price_quote if current_price_quote > 100 else entry_usdt
    rsi_val    = float(last["rsi"])
    atr_val    = float(last["atr"])

    if entry <= 0 or pd.isna(atr_val) or atr_val <= 0:
        return None

    atr_pct    = atr_val / entry
    resistance = df["high"].iloc[-22:-2].max()

    if entry <= resistance:
        return None
    if (entry - resistance) / resistance > 0.05:
        return None

    atr_avg = df["atr"].iloc[-22:-2].mean()
    if atr_avg <= 0 or atr_val < atr_avg * 1.3:
        return None

    if pd.isna(rsi_val) or not (45 <= rsi_val <= 75):
        return None

    body = abs(last["close"] - last["open"])
    if body < atr_val * 0.35:
        return None

    if not _spread_ok(pair) or not _cost_ok(pair, atr_pct):
        return None

    sl, tp = _adaptive_sltp(pair, entry, atr_val, df, lookback_sl=22, lookback_tp=22,
                            sl_atr_mult=1.5, tp_atr_mult=3.0, regime="HIGH_VOLATILITY")
    if sl == 0.0 and tp == 0.0:
        return None

    resistance_support = resistance - atr_val * 0.5
    if sl > resistance_support:
        sl = resistance_support
    if sl >= entry:
        return None

    rr = (tp - entry) / max(entry - sl, 1e-9)
    if rr < _MIN_RR:
        tp = entry + (entry - sl) * _MIN_RR

    rr     = (tp - entry) / max(entry - sl, 1e-9)
    rr_pct = (tp - entry) / entry * 100
    sl_pct = (entry - sl) / entry * 100

    score = _score_signal(
        pair, "BREAKOUT", atr_pct, rr,
        clean_break  = (entry - resistance) / resistance <= 0.02,
        atr_expanding = atr_val >= atr_avg * 1.5,
        rsi_momentum  = 50 <= rsi_val <= 70,
        strong_body   = body >= atr_val * 0.5,
    )

    reason = (
        f"Regime=HIGH_VOL | Breakout | resistance={resistance:.4f} | "
        f"RSI={rsi_val:.1f} | ATR_expand={atr_val/atr_avg:.1f}x | "
        f"SL={sl_pct:.2f}% TP={rr_pct:.2f}%"
    )
    log.info(f"[{pair}] ✅ [Breakout] LONG | {reason}")
    skip_stats["sig_breakout"] += 1
    sig = Signal(pair=pair, direction="long", entry=entry,
                 stop_loss=sl, take_profit=tp, atr=atr_val, reason=reason)
    sig.strategy_name = "BREAKOUT"
    sig.signal_score  = score
    sig.regime        = "HIGH_VOLATILITY"
    return sig


# ══════════════════════════════════════════════════════════════════════
# PUBLIC ENTRY POINT — signature unchanged
# ══════════════════════════════════════════════════════════════════════
def generate_signal(
    pair:              str,
    df_primary:        pd.DataFrame,
    df_trend:          pd.DataFrame,
    btc_bias:          str   = "neutral",
    current_price_quote: float = 0.0,
    *,
    df_daily:          pd.DataFrame | None = None,
    loss_streak_for_floor: float | None = None,
    predictive_pre: Optional[dict[str, Any]] = None,
    ob_metrics: Any = None,
    decision_context: Optional[dict[str, Any]] = None,
) -> Optional[Signal]:
    """
    Weighted scoring gate → regime routing → strategy signal.

    BTC bias is now a SCORE COMPONENT only.
    Neutral BTC contributes 0 to score; bearish contributes negative weight.

    Optional ``loss_streak_for_floor`` threads RiskManager streak into ML / composite floors.
    """
    # PATCH AQ2: nilai awal supaya _apply_entry_fields() tidak NameError
    # saat dipanggil dari jalur awal (EARLY_MOMENTUM). Nilai asli tetap
    # dihitung/ditimpa di blok semula - tidak mengubah keputusan.
    ml_confidence = 0.0
    snap = None
    final_score = 0.0

    def _apply_entry_fields(_s):
        """Isi field entry-time di Signal. Dipakai SEMUA jalur return.

        Ditambahkan karena jalur `return Signal(...)` (EARLY_MOMENTUM dkk)
        melewati blok penulisan field di akhir fungsi, sehingga
        vol_ratio/rsi_at_entry/adx_at_entry/ml_confidence/feature_payload
        tetap default (vol_ratio=1.0) dan _cluster_key membentuk cluster
        dari angka palsu.
        """
        if _s is None:
            return _s
        try:
            _s.rsi_at_entry = float(rsi_val)
        except NameError as _aq2b_ne:
            # PATCH AQ2b: jangan telan NameError -> itu bug urutan kode
            log.warning("[ENTRY_FIELDS] %s: NameError %%s (field %%s tidak diisi)",
                        pair, _aq2b_ne, "rsi_at_entry")
        except Exception as _aq2b_e:
            log.debug("[ENTRY_FIELDS] %s: rsi_at_entry gagal: %s", pair, _aq2b_e)
        try:
            _s.adx_at_entry = float(rd.adx)
        except NameError as _aq2b_ne:
            # PATCH AQ2b: jangan telan NameError -> itu bug urutan kode
            log.warning("[ENTRY_FIELDS] %s: NameError %%s (field %%s tidak diisi)",
                        pair, _aq2b_ne, "adx_at_entry")
        except Exception as _aq2b_e:
            log.debug("[ENTRY_FIELDS] %s: adx_at_entry gagal: %s", pair, _aq2b_e)
        try:
            _s.final_score = final_score
        except NameError as _aq2b_ne:
            # PATCH AQ2b: jangan telan NameError -> itu bug urutan kode
            log.warning("[ENTRY_FIELDS] %s: NameError %%s (field %%s tidak diisi)",
                        pair, _aq2b_ne, "final_score")
        except Exception as _aq2b_e:
            log.debug("[ENTRY_FIELDS] %s: final_score gagal: %s", pair, _aq2b_e)
        try:
            _s.ml_confidence = float(ml_confidence)
        except NameError as _aq2b_ne:
            # PATCH AQ2b: jangan telan NameError -> itu bug urutan kode
            log.warning("[ENTRY_FIELDS] %s: NameError %%s (field %%s tidak diisi)",
                        pair, _aq2b_ne, "ml_confidence")
        except Exception as _aq2b_e:
            log.debug("[ENTRY_FIELDS] %s: ml_confidence gagal: %s", pair, _aq2b_e)
        try:
            _s.regime_strength = int(getattr(rd, "regime_strength", 0) or 0)
        except NameError as _aq2b_ne:
            # PATCH AQ2b: jangan telan NameError -> itu bug urutan kode
            log.warning("[ENTRY_FIELDS] %s: NameError %%s (field %%s tidak diisi)",
                        pair, _aq2b_ne, "regime_strength")
        except Exception as _aq2b_e:
            log.debug("[ENTRY_FIELDS] %s: regime_strength gagal: %s", pair, _aq2b_e)
        try:
            _s.continuation_quality = float(
                getattr(rd, "continuation_quality", 0.0) or 0.0)
        except Exception:
            pass
        try:
            _vp = dict(asdict(snap)).get("vol_ratio")
            if _vp is not None:
                _s.vol_ratio = float(_vp)
        except Exception:
            pass
        try:
            _s.feature_snapshot_id = snap_id
            _s.feature_payload = dict(asdict(snap))
        except Exception:
            pass
        # ── PATCH M1 (20 Sep 2026): CATAT GAYA TRADING ──────────────────────
        # Marcus #1: tanpa mencatat gaya, bot tidak bisa memisahkan kelemahan
        # dari kekuatan. strategy_name kosong di trade baru
        # karena _apply_entry_fields (dipakai SEMUA jalur return) tidak mengisinya.
        # FAIL-SAFE: jangan timpa kalau sudah terisi; jangan karang label.
        try:
            _sname = str(getattr(_s, "strategy_name", "") or "").strip()
            if not _sname:
                _src = ""
                try:
                    _dc = decision_context if isinstance(decision_context, dict) else {}
                    _src = str(_dc.get("strategy_name") or _dc.get("strategy") or "").strip()
                except Exception:
                    _src = ""
                if not _src:
                    _rg = str(getattr(rd, "regime", "") or "").strip().upper()
                    _src = {
                        "TRENDING": "TREND",
                        "BULL_TREND": "TREND",
                        "BEAR_TREND": "TREND",
                        "TREND_UP": "TREND",
                        "TREND_DOWN": "TREND",
                        "RANGING": "MEAN_REV",
                        "SIDEWAYS": "MEAN_REV",
                        "CHOP": "MEAN_REV",
                        "CHOPPY": "MEAN_REV",
                        "VOLATILE": "BREAKOUT",
                        "BREAKOUT": "BREAKOUT",
                    }.get(_rg, "")
                if _src:
                    _s.strategy_name = _src
        except Exception:
            pass
        # timeframe gate (1d/1h) — memisahkan gaya per-TF (temuan P4)
        try:
            if not str(getattr(_s, "entry_tf", "") or "").strip():
                _s.entry_tf = str(getattr(config, "STOCH_GATE_TIMEFRAME", "") or "")
        except Exception:
            pass
        return _s

    from core.analysis.asset_classifier import (
        STABLECOIN_FX,
        TOKENIZED_EQUITY,
        apply_asset_safety_to_signal,
        classify_pair,
    )
    from core.analysis.pair_validation import sanitize_pair_symbol

    pair = sanitize_pair_symbol(pair) or pair
    aci = classify_pair(pair)

    if aci.asset_class == STABLECOIN_FX:
        if not valid_df(df_primary, min_rows=30) or not valid_df(
            df_trend, min_rows=config.EMA_SLOW + 5
        ):
            skip_stats["insufficient_bars"] += 1
            return None
        from core.strategy.stablecoin_fx import generate_stablecoin_fx_signal

        log.info("[%s] asset_class=stablecoin_fx → dedicated FX strategy (no trend)", pair)
        return generate_stablecoin_fx_signal(
            pair,
            df_primary,
            df_trend,
            current_price_quote,
            aci=aci,
        )

    if not valid_df(df_primary, min_rows=config.MIN_CANDLE_BARS):
        skip_stats["insufficient_bars"] += 1
        return None
    if not valid_df(df_trend, min_rows=config.EMA_SLOW + 5):
        skip_stats["insufficient_bars"] += 1
        return None

    # ── Regime analysis ───────────────────────────────────────────────
    rd = detect_regime_detail(df_trend)
    regime = rd.regime

    # ── PATCH AQ2 (23 Sep 2026): rsi_val/atr_pct WAJIB ada sebelum routing ──
    # BUG: jalur EARLY_MOMENTUM (baris ~1622) memanggil _apply_entry_fields()
    # yang membaca variabel lokal rsi_val/ml_confidence/snap. Ketiganya baru
    # didefinisikan SETELAH titik itu -> NameError -> ditelan
    # `except Exception: pass` -> field tetap 0.0 tanpa log error.
    # Akibatnya rsi_at_entry=0 & ml_confidence=0
    # sementara vol_ratio & regime_strength TERISI (rd/snap sudah ada).
    # Nilai di bawah dihitung ULANG di blok semula (idempoten, tidak diubah).
    rsi_val = 50.0
    atr_pct = 0.001
    try:
        _df_aq2 = _prepare(df_primary)
        _last_aq2 = _df_aq2.iloc[-1]
        _rsi_aq2 = _rsi(_df_aq2["close"], 14)
        if _rsi_aq2 is not None and len(_rsi_aq2) > 0:
            _rv = float(_rsi_aq2.iloc[-1])
            if _rv == _rv:  # bukan NaN
                rsi_val = _rv
        _cl = float(_last_aq2["close"])
        _at = float(_last_aq2["atr"])
        if _cl > 0 and _at > 0:
            atr_pct = _at / _cl
    except Exception as _aq2_err:
        log.debug("[%s] AQ2 pre-routing indicators skipped: %s", pair, _aq2_err)

    if regime == LOW_PARTICIPATION:
        log.info(f"[{pair}] LOW_PARTICIPATION → skip")
        return None

    log.info(
        f"[{pair}] Regime={regime} strength={rd.regime_strength} "
        f"adx={rd.adx:.1f} persist={rd.trend_persistence} | btc_bias={btc_bias}"
    )

    if btc_bias == "bearish":
        skip_stats["btc_conflict_soft"] += 1   # track, don't block

    # ── Daily macro trend (1d close vs EMA200) ───────────────────────
    _daily_macro_adj = 0.0
    if bool(getattr(config, "DAILY_TREND_FILTER_ENABLED", True)):
        try:
            from core.analysis.daily_trend import daily_macro_allows_entry, evaluate_daily_macro

            allow_daily, daily_info = daily_macro_allows_entry(df_daily)
            if not allow_daily:
                log.info(
                    f"[{pair}] DAILY_MACRO bearish — skip "
                    f"(close={daily_info.get('close')} ema={daily_info.get('ema')} "
                    f"gap={daily_info.get('gap_pct')}%)"
                )
                skip_stats["daily_macro_bearish"] += 1
                return None
            macro = evaluate_daily_macro(df_daily)
            if macro.get("ok"):
                _daily_macro_adj = float(macro.get("score_adj") or 0.0)
        except Exception as _daily_err:
            log.debug("[%s] daily macro filter skipped: %s", pair, _daily_err)

    # ── EARLY MOMENTUM CHECK — volume-first before lagging indicators ──
    # Detect volume spike + resistance breakout BEFORE RSI/EMA confirm.
    # If detected, we can enter at the START of the move instead of after.
    _early = _detect_early_momentum(df_primary)
    _affinity_allow_early = True
    try:
        from pair_affinity_engine import get_affinity_engine

        _ar = get_affinity_engine().route_strategy(
            pair, regime, df_primary, df_trend, ob_metrics
        )
        if _ar.affinity_active:
            _affinity_allow_early, _, _ = get_affinity_engine().is_strategy_allowed(
                pair, "EARLY_MOMENTUM", _ar.pair_type, phase=_ar.phase
            )
    except Exception as _aff_em_err:
        log.warning("[AFFINITY] early momentum gate failed — pass-through: %s", _aff_em_err)

    if (
        _early.get("detected")
        and regime not in ("SIDEWAYS", "CHOPPY", "LOW_PARTICIPATION")
        and _affinity_allow_early
    ):
        try:
            df_em    = _prepare(df_primary)
            entry_em = float(current_price_quote) if current_price_quote > 0 else float(df_em["close"].iloc[-1])
            atr_em   = float(df_em["atr"].iloc[-1])
            if entry_em > 0 and atr_em > 0:
                swing_low = float(df_primary["low"].iloc[-6:-1].min())
                from core.risk.early_momentum_sltp import build_early_momentum_sltp

                sltp = build_early_momentum_sltp(
                    pair=pair,
                    entry=entry_em,
                    atr=atr_em,
                    swing_low=swing_low,
                )
                if sltp is not None:
                    sl_em, tp_em, rr_em = sltp
                    log.info(
                        "[%s] ⚡ EARLY_MOMENTUM signal | vol=%.1fx regime=%s "
                        "strength=%.2f rsi=%.1f breakout=%s | "
                        "entry=%.6f sl=%.6f tp=%.6f rr=%.2f min_rr=%.2f",
                        pair, _early["vol_ratio"], regime,
                        _early["strength"], _early["rsi"], _early["breakout"],
                        entry_em, sl_em, tp_em, rr_em,
                        float(getattr(config, "MIN_RISK_REWARD", 2.0) or 2.0),
                    )
                    try:
                        from core.risk.early_momentum_live_gate import (
                            is_early_momentum_live_blocked,
                        )

                        em_blocked, em_reason = is_early_momentum_live_blocked(
                            "EARLY_MOMENTUM", regime
                        )
                        if em_blocked:
                            log.info(
                                "[%s] EARLY_MOMENTUM live blocked (shadow OK) | "
                                "regime=%s reason=%s",
                                pair,
                                regime,
                                em_reason,
                            )
                    except Exception:
                        pass
                    skip_stats["signals_generated"] += 1
                    _sig_ret = Signal(
                        pair          = pair,
                        direction     = "long",
                        entry         = entry_em,
                        stop_loss     = sl_em,
                        take_profit   = tp_em,
                        atr           = atr_em,
                        reason        = f"EARLY_MOMENTUM vol={_early['vol_ratio']:.1f}x {_early['reason']}",
                        strategy_name = "EARLY_MOMENTUM",
                        signal_score  = int(_early["strength"] * 10),
                        regime        = regime,
                        final_score   = float(_early["strength"]),
                        direction_bias = "long",
                    )
                    return _apply_entry_fields(_sig_ret)
        except Exception as _em_err:
            log.debug("[%s] early momentum signal build failed: %s", pair, _em_err)

    # ── Compute signal indicators for scoring ─────────────────────────
    try:
        df_p    = _prepare(df_primary)
        last_p  = df_p.iloc[-1]
        close_u = float(last_p["close"])
        atr_val = float(last_p["atr"])
        ema_f   = float(last_p["ema_fast"])
        ema_s   = float(last_p["ema_slow"])
        atr_pct = atr_val / close_u if close_u > 0 else 0.001
        ema_gap = (ema_f - ema_s) / max(ema_s, 1)   # positive = bullish
        ema_sep_pct = abs(ema_f - ema_s) / max(ema_s, 1) * 100

        # RSI
        rsi_series = _rsi(df_p["close"], 14)
        rsi_val    = float(rsi_series.iloc[-1]) if not pd.isna(rsi_series.iloc[-1]) else 50.0

        # Volume ratio (last CLOSED bar vs 20-bar avg)
        # PATCH AQ (20 Sep 2026): BAR TERTUTUP, bukan bar berjalan.
        # BUG: sebelumnya iloc[-1] = bar yang SEDANG BERJALAN. Volume bar
        # baru mulai selalu kecil (terukur: median 0,057, maks 0,214 dari
        # 20 pair), sedangkan gate ASYM_GUARD_TREND_MIN_VOL_RATIO = 1,30
        # sehingga gate MUSTAHIL lolos (0/20 terukur).
        # Dampak: semua sinyal ditolak TREND_VOLUME_CONFIRM_FAIL.
        # Dengan bar tertutup: median 0,866, maks 2,352 -> 3/20 lolos.
        # Menyelaraskan dengan strategy.py:864 yang sudah pakai iloc[-2].
        vol_ratio = 1.0
        if "volume" in df_primary.columns:
            vol_now = float(df_primary["volume"].iloc[-2])
            vol_avg = float(df_primary["volume"].iloc[-22:-2].mean()) if len(df_primary) > 22 else vol_now
            vol_ratio = vol_now / max(vol_avg, 1)

        # Spread
        # ── PERBAIKAN-Q (19 Sep 2026): pakai ob_metrics yang sudah diteruskan ──
        # main.py:3018 sudah memanggil get_orderbook_metrics(pair, depth=10) dan
        # meneruskannya sebagai ob_metrics. Sebelumnya di sini fetch_orderbook
        # dipanggil LAGI -> panggilan jaringan + init exchange berulang, dan
        # [PAIR_STAGE_PROFILE] menunjukkan signal_generation 37-47 DETIK (95%).
        # Nilai yang dipakai identik (orderbook sama), jadi keputusan tidak berubah.
        spread_pct = 0.0
        try:
            ob = None
            _obm = ob_metrics if "ob_metrics" in dir() else None
            if _obm is not None:
                _sp = getattr(_obm, "spread_pct", None)
                if _sp is None and isinstance(_obm, dict):
                    _sp = _obm.get("spread_pct")
                if _sp is not None:
                    try:
                        _spf = float(_sp)
                        # spread_pct dari analyzer: cek satuan (fraksi vs persen)
                        spread_pct = _spf * 100.0 if _spf <= 1.0 else _spf
                    except Exception:
                        spread_pct = 0.0
            if spread_pct <= 0.0:
                ob = d.fetch_orderbook(pair, depth=1)
                if ob.get("bids") and ob.get("asks"):
                    bid = ob["bids"][0][0]; ask = ob["asks"][0][0]
                    mid = (bid + ask) / 2
                    spread_pct = (ask - bid) / mid * 100 if mid > 0 else 0
        except Exception:
            pass

    except Exception as e:
        log.warning(f"[{pair}] indicator extraction failed: {e} — using defaults")
        atr_pct = 0.005; ema_gap = 0.0; ema_sep_pct = 0.0
        rsi_val = 50.0; vol_ratio = 1.0; spread_pct = 0.2

    # ── Technical filters (ATR, EMA hierarchy, volume, MACD, RSI, patterns) ──
    tech_ctx: dict[str, Any] = {}
    tech_bonus = 0.0
    if bool(getattr(config, "TECHNICAL_FILTERS_ENABLED", True)):
        try:
            from core.analysis.technical_filters import evaluate_technical_filters

            tech_ctx = evaluate_technical_filters(
                pair=pair,
                df_primary=df_primary,
                df_trend=df_trend,
                atr_pct=atr_pct,
                regime=regime,
                vol_ratio=vol_ratio,
            )
            tech_bonus = float(tech_ctx.get("score_bonus") or 0.0)
            if not tech_ctx.get("ok") and bool(getattr(config, "TECH_FILTER_HARD_GATE", False)):
                log.info(
                    "[%s] SKIP tech_filter composite=%.3f blocks=%s",
                    pair,
                    float(tech_ctx.get("composite_score") or 0),
                    tech_ctx.get("blocks") or [],
                )
                skip_stats["tech_filter"] += 1
                return None
        except Exception as exc:
            log.debug("[%s] technical_filters skipped: %s", pair, exc)

    # ── ML confidence ─────────────────────────────────────────────────
    recent_touch = False
    try:
        df_p2 = _prepare(df_primary)
        recent_touch = any(
            df_p2["low"].iloc[i] <= df_p2["ema_fast"].iloc[i] * 1.020
            for i in range(-6, 0)
        )
    except Exception:
        pass

    ml_confidence = estimate_trade_probability(
        regime             = regime,
        adx                = rd.adx,
        atr_pct            = atr_pct * 100,
        spread_pct         = spread_pct,
        btc_bias           = btc_bias,
        ema_sep            = ema_sep_pct,
        pullback           = recent_touch,
        bullish_candle     = (_is_bullish_candle(df_primary) if valid_df(df_primary, 2) else False),
        regime_strength    = rd.regime_strength,
        vol_ratio          = vol_ratio,
        continuation_score = rd.continuation_quality,
        trend_persistence  = rd.trend_persistence,
        rsi                = rsi_val,
    )

    # Adaptive ML probability floor — tightens after loss streaks / predictive vetoes spike.
    streak_arg = float(loss_streak_for_floor or 0.0)
    floor_ml = adaptive_min_ml_probability(streak_losses=streak_arg)
    if bool(getattr(config, "ENABLE_ML_PROBABILITY_FILTER", True)):
        if float(ml_confidence) + 1e-9 < float(floor_ml):
            log.info(
                f"[{pair}] SKIP code=SQ_ML_LOW ml={ml_confidence:.3f} < floor={floor_ml:.3f} "
                f"streak={streak_arg}"
            )
            skip_stats["low_score"] += 1
            return None

    # ── Conviction pipeline: adaptive exhaustion + soft-penalty cap + directional damp ─────
    global _LAST_ENTRY_ANALYSIS

    from core.analysis.directional_validation import assess_directional_long_risk
    from core.analysis.entry_conviction import (
        apply_soft_penalty_cap,
        build_exhaustion_adaptive_context,
        classify_healthy_continuation,
        compute_conviction_score,
        conviction_threshold_relax,
        dampen_directional_mult,
        hard_risk_blocks_conviction_override,
        trade_memory_style_adjustment,
    )

    predictive_pre_input = predictive_pre if isinstance(predictive_pre, dict) else {}
    decision_ctx = decision_context if isinstance(decision_context, dict) else {}
    pipeline_mode = bool(decision_ctx.get("proceed_to_signal")) and bool(
        getattr(config, "DECISION_PIPELINE_ENABLED", True)
    )

    if pipeline_mode:
        snap = decision_ctx.get("structure_snapshot") or {}
        cex = dict(snap.get("cex") or {})
        mce = dict(snap.get("mce") or {})
    else:
        exh_ctx = build_exhaustion_adaptive_context(
            predictive_pre=predictive_pre_input,
            ob_met=ob_metrics,
            rd=rd,
            spread_pct=spread_pct,
        )
        cex = assess_continuation_exhaustion(df_primary, adaptive_context=exh_ctx)
        try:
            from core.momentum import apply_mce_exhaustion_governance, evaluate_momentum_continuation

            mce = evaluate_momentum_continuation(
                df_primary,
                df_1h=df_primary,
                df_4h=df_trend,
                ob_met=ob_metrics,
                predictive_pre=predictive_pre_input,
                spread_frac=float(spread_pct or 0) / 100.0,
                pair=pair,
            )
            cex = apply_mce_exhaustion_governance(
                cex,
                mce,
                spread_frac=float(spread_pct or 0) / 100.0,
                predictive_pre=predictive_pre_input,
            )
        except Exception:
            mce = {}
        if cex.get("blocked"):
            log_and_format_exhaustion(pair, cex)
            skip_stats["continuation_exhaustion"] += 1
            _LAST_ENTRY_ANALYSIS = {
                "pair": pair,
                "decision": "SKIP",
                "reason": "continuation_exhaustion_blocked",
                "cex": dict(cex),
                "mce": dict(mce) if isinstance(mce, dict) else {},
            }
            return None

    healthy_cont, healthy_tags = classify_healthy_continuation(
        rd=rd,
        ob_met=ob_metrics,
        predictive_pre=predictive_pre_input,
        expansion_ratio=float(cex.get("expansion_ratio") or 1.0),
        vertical_candle=bool(cex.get("vertical_candle")),
    )

    hard_risk = hard_risk_blocks_conviction_override(pair, predictive_pre_input)

    conviction, conv_br = compute_conviction_score(
        pair=pair,
        rd=rd,
        ml_confidence=float(ml_confidence),
        predictive_pre=predictive_pre_input,
        ob_met=ob_metrics,
        spread_pct=spread_pct,
        vol_ratio=vol_ratio,
        pullback=recent_touch,
        healthy_continuation=healthy_cont,
    )

    memory_adj = trade_memory_style_adjustment(
        regime=regime,
        adx=float(rd.adx),
        continuation_quality=float(rd.continuation_quality),
        btc_bias=btc_bias,
    )

    ml_base, score_breakdown = compute_final_trade_score(
        regime             = regime,
        adx                = rd.adx,
        ema_sep            = ema_sep_pct,
        ema_gap_pct        = ema_gap,
        btc_bias           = btc_bias,
        atr_pct            = atr_pct * 100,
        vol_ratio          = vol_ratio,
        spread_pct         = spread_pct,
        continuation_score = rd.continuation_quality,
        regime_strength    = rd.regime_strength,
        ml_confidence      = ml_confidence,
        trend_persistence  = rd.trend_persistence,
        pair               = pair,
    )

    healthy_bonus = (
        float(getattr(config, "HEALTHY_CONT_SCORE_BONUS", 0.022) or 0.022) if healthy_cont else 0.0
    )
    conv_boost = float(getattr(config, "CONVICTION_SCORE_BOOST_COEF", 0.065) or 0.065) * max(
        0.0, conviction - 0.58
    )
    a_plus = (
        conviction >= float(getattr(config, "CONVICTION_A_PLUS_THRESHOLD", 0.82) or 0.82)
        and not hard_risk
    )
    override_active = False
    if a_plus:
        conv_boost += float(getattr(config, "CONVICTION_A_PLUS_EXTRA_BONUS", 0.018) or 0.018)
        override_active = True

    stacked_ml = ml_base + memory_adj + healthy_bonus + conv_boost
    stacked_ml = min(1.0, max(0.0, stacked_ml))

    pen_pre = float(cex.get("penalty_pre_adaptive", 0) or 0)
    pen_fin = float(cex.get("penalty") or 0.0)
    if pen_fin > 0:
        log_and_format_exhaustion(pair, cex)

    _, soft_capped = apply_soft_penalty_cap([pen_fin], hard_risk=hard_risk)
    score_after_exh = max(0.0, stacked_ml - soft_capped)

    dir_risk = assess_directional_long_risk(rd, btc_bias=btc_bias)
    if dir_risk.get("hard_block_long") and not bool(
        getattr(config, "ADAPTIVE_EXECUTION_ENABLED", True)
    ):
        log.info("[%s] SKIP directional hard_block_long %s", pair, dir_risk.get("warnings"))
        skip_stats["regime_no_trade"] += 1
        _LAST_ENTRY_ANALYSIS = {
            "pair": pair,
            "decision": "SKIP",
            "reason": "directional_hard_block",
            "conviction": conviction,
            "healthy_continuation": healthy_cont,
            "cex_penalty_pre": pen_pre,
            "cex_penalty_final": pen_fin,
            "soft_penalty_capped": soft_capped,
        }
        return None

    mult = float(dir_risk.get("long_confidence_mult", 1.0) or 1.0)
    mult_orig = mult
    if not hard_risk:
        mult = dampen_directional_mult(mult, conviction)

    if pipeline_mode:
        if decision_ctx.get("full_ml_unrestricted_salvage") and decision_ctx.get("full_ml_lane"):
            final_score = float(decision_ctx.get("full_ml_probability") or 0)
            min_score = float(decision_ctx.get("full_ml_threshold") or 0.52) - 1e-6
            relax = 0.0
            cal_conf = float(decision_ctx.get("calibrated_confidence") or ml_confidence)
            if cal_conf > 0:
                ml_confidence = cal_conf
        else:
            final_score = max(0.0, min(1.0, float(decision_ctx.get("final_edge_score") or 0)))
            min_score = float(decision_ctx.get("required_edge") or 0.58) - 1e-6
            relax = 0.0
            cal_conf = float(decision_ctx.get("calibrated_confidence") or ml_confidence)
            if cal_conf > 0:
                ml_confidence = cal_conf
    else:
        final_score = max(0.0, min(1.0, float(score_after_exh) * mult))
        relax = conviction_threshold_relax(conviction)
        base_min_score = adaptive_min_score(streak_losses=streak_arg)
        min_score = max(
            float(getattr(config, "ABSOLUTE_MIN_SIGNAL_SCORE_FLOOR", 0.468) or 0.468),
            base_min_score - relax,
        )

    if _daily_macro_adj:
        # Pipeline already passed strict gates — apply daily bonus only, not penalty.
        adj = _daily_macro_adj if not pipeline_mode else max(0.0, _daily_macro_adj)
        if adj:
            final_score = max(0.0, min(1.0, final_score + adj))

    btc_ctx = dict(get_last_btc_context())

    badges: list[str] = []
    if healthy_cont:
        badges.append("HEALTHY CONTINUATION")
    if conviction >= float(getattr(config, "HIGH_CONVICTION_BADGE_THRESHOLD", 0.76) or 0.76):
        badges.append("HIGH CONVICTION")
    if override_active:
        badges.append("OVERRIDE ACTIVE")
    if pen_fin > 1e-6:
        badges.append("SOFT EXHAUSTION")
    if bool(cex.get("penalty_adaptive_applied")):
        badges.append("ADAPTIVE CE")
    if btc_ctx.get("context_mode") == "oversold_rebound":
        badges.append("BTC OVERSOLD REBOUND")

    dir_shrink = max(0.0, score_after_exh * (1.0 - mult_orig))
    dom_pen = "exhaustion" if soft_capped >= dir_shrink else "directional_mult"

    _LAST_ENTRY_ANALYSIS = {
        "pair": pair,
        "conviction_score": conviction,
        "conviction_breakdown": conv_br,
        "healthy_continuation": healthy_cont,
        "healthy_tags": healthy_tags,
        "continuation_exhaustion_pre": pen_pre,
        "continuation_exhaustion_final": pen_fin,
        "soft_penalty_stack_capped": soft_capped,
        "memory_style_adj": memory_adj,
        "ml_base_score": ml_base,
        "stacked_pre_exhaustion": stacked_ml,
        "directional_mult": mult,
        "directional_mult_orig": mult_orig,
        "final_score": final_score,
        "threshold": min_score,
        "threshold_relax_conviction": relax,
        "btc_context": btc_ctx,
        "badges": badges,
        "override_active": override_active,
        "hard_risk_gate": hard_risk,
        "dominant_penalty_hint": dom_pen,
        "tech_filters": dict(tech_ctx) if tech_ctx else {},
        "tech_score_bonus": tech_bonus,
        "daily_macro_adj": _daily_macro_adj,
    }

    snap_id = uuid.uuid4().hex[:16]

    log.info(
        "[ENTRY_ANALYSIS] pair=%s conviction=%.3f ml_base=%.3f stacked=%.3f exh_pre=%.3f exh_fin=%.3f "
        "exh_stack_capped=%.3f mult=%.3f→%.3f final=%.3f thresh=%.3f relax=%.3f healthy=%s A+=%s | %s",
        pair,
        conviction,
        ml_base,
        stacked_ml,
        pen_pre,
        pen_fin,
        soft_capped,
        mult_orig,
        mult,
        final_score,
        min_score,
        relax,
        healthy_cont,
        override_active,
        " ".join(badges) or "—",
    )

    # ── Save feature snapshot (always, for learning) ───────────────────
    snap = FeatureSnapshot(
        pair              = pair,
        snapshot_id       = snap_id,
        regime            = regime,
        regime_strength   = rd.regime_strength,
        adx               = rd.adx,
        ema_sep_pct       = ema_sep_pct,
        ema_slope         = rd.ema_slope,
        rsi               = rsi_val,
        atr_pct           = atr_pct * 100,
        btc_bias          = btc_bias,
        vol_ratio         = vol_ratio,
        spread_pct        = spread_pct,
        continuation_score = rd.continuation_quality,
        trend_persistence = rd.trend_persistence,
        ml_confidence     = ml_confidence,
        regime_score      = score_breakdown.get("regime_score", 0),
        adx_score         = score_breakdown.get("adx_score", 0),
        ema_cont_score    = score_breakdown.get("ema_cont_score", 0),
        btc_score         = score_breakdown.get("btc_score", 0),
        vol_score         = score_breakdown.get("vol_score", 0),
        final_score       = final_score,
        decision          = "ALLOW" if final_score >= min_score else "SKIP",
    )
    save_feature_snapshot(snap)

    if tech_bonus:
        final_score = max(0.0, min(1.0, float(final_score) + tech_bonus))
        _LAST_ENTRY_ANALYSIS["final_score"] = final_score

    # ── Gate check ────────────────────────────────────────────────────
    if final_score < min_score:
        log.info(
            f"[{pair}] SKIP weighted_score={final_score:.3f} < threshold={min_score:.3f} | "
            f"regime={regime} adx={rd.adx:.1f} btc={btc_bias} ml={ml_confidence:.3f} "
            f"conviction={conviction:.3f} exh_pre={pen_pre:.3f} exh_fin={pen_fin:.3f} "
            f"soft_pen_stack={soft_capped:.3f} mult={mult_orig:.3f}→{mult:.3f} "
            f"btc_ctx={btc_ctx.get('context_mode')} dom_pen={dom_pen} | "
            f"{' '.join(badges) or '—'}"
        )
        _LAST_ENTRY_ANALYSIS["decision"] = "SKIP"
        _LAST_ENTRY_ANALYSIS["reason"] = "below_threshold"
        skip_stats["low_score"] += 1
        return None

    _LAST_ENTRY_ANALYSIS["decision"] = "ALLOW"
    # ── Regime routing (affinity gate when experiment phase A/B active) ──
    sig: Optional[Signal] = None
    _affinity_route = None
    try:
        from pair_affinity_engine import get_affinity_engine

        _affinity_route = get_affinity_engine().route_strategy(
            pair, regime, df_primary, df_trend, ob_metrics
        )
    except Exception as _aff_route_err:
        log.warning("[AFFINITY] route_strategy failed — legacy routing: %s", _aff_route_err)

    if _affinity_route and _affinity_route.affinity_active:
        sel = str(_affinity_route.selected_strategy or "TREND").upper()
        log.info(
            "[%s] → AffinityRoute %s | pair_type=%s phase=%s score=%.3f",
            pair,
            sel,
            _affinity_route.pair_type,
            _affinity_route.phase,
            final_score,
        )
        if sel == "TREND":
            if is_trend_strategy_blocked(regime):
                log_trend_strategy_skip(pair, regime, route="affinity")
                skip_stats["trend_strategy_regime_skip"] = (
                    skip_stats.get("trend_strategy_regime_skip", 0) + 1
                )
                sig = None
            else:
                sig = _strategy_trend(pair, df_primary, current_price_quote)
        elif sel == "MEAN_REV":
            if getattr(config, "ENABLE_SIDEWAYS_TRADING", True):
                sig = _strategy_mean_reversion(pair, df_primary, current_price_quote)
        elif sel == "BREAKOUT":
            if not aci.disable_breakout:
                sig = _strategy_breakout(pair, df_primary, current_price_quote)
        elif sel == "CONSENSUS_CONT":
            sig = None
        elif sel == "EARLY_MOMENTUM":
            sig = None
    elif regime in (TRENDING, TRENDING_VOLATILE):
        if is_trend_strategy_blocked(regime):
            log_trend_strategy_skip(pair, regime, route="legacy")
            skip_stats["trend_strategy_regime_skip"] = (
                skip_stats.get("trend_strategy_regime_skip", 0) + 1
            )
            sig = None
        else:
            log.info(f"[{pair}] → TrendFollowing | score={final_score:.3f}")
            sig = _strategy_trend(pair, df_primary, current_price_quote)

    elif regime == SIDEWAYS:
        if getattr(config, "ENABLE_SIDEWAYS_TRADING", True):
            log.info(f"[{pair}] → MeanReversion | score={final_score:.3f}")
            sig = _strategy_mean_reversion(pair, df_primary, current_price_quote)
        else:
            log.info(f"[{pair}] SIDEWAYS — trading disabled in config")
            if not (pipeline_mode and decision_ctx.get("consensus_pass")):
                return None

    elif regime == HIGH_VOLATILITY:
        if aci.disable_breakout:
            log.info(
                f"[{pair}] HIGH_VOLATILITY breakout blocked for asset_class={aci.asset_class}"
            )
            if not (pipeline_mode and decision_ctx.get("consensus_pass")):
                return None
        else:
            log.info(f"[{pair}] → Breakout | score={final_score:.3f}")
            sig = _strategy_breakout(pair, df_primary, current_price_quote)

    else:
        log.info(f"[{pair}] Regime={regime} → no handler, skip")
        if not (pipeline_mode and decision_ctx.get("consensus_pass")):
            return None

    if sig is None and pipeline_mode and (
        decision_ctx.get("consensus_pass") or decision_ctx.get("proceed_to_signal")
    ):
        try:
            from core.intelligence.consensus_signal_fallback import try_consensus_continuation_fallback

            sig = try_consensus_continuation_fallback(
                pair=pair,
                df_primary=df_primary,
                current_price_quote=current_price_quote,
                decision_ctx=decision_ctx,
                regime=regime,
                atr_pct=atr_pct,
                btc_bias=btc_bias,
                ob_metrics=ob_metrics,
            )
            if sig is not None:
                skip_stats["consensus_fallback"] = skip_stats.get("consensus_fallback", 0) + 1
                _LAST_ENTRY_ANALYSIS["consensus_fallback"] = True
                _LAST_ENTRY_ANALYSIS["decision"] = "ALLOW"
                _LAST_ENTRY_ANALYSIS["reason"] = "consensus_continuation_fallback"
        except Exception as exc:
            log.debug("[%s] consensus_fallback failed: %s", pair, exc)

    if sig is not None:
        # PATCH-1: field diisi helper agar semua jalur dapat nilai
        sig = _apply_entry_fields(sig)
        if tech_ctx.get("fib", {}).get("ok"):
            try:
                from core.analysis.technical_filters import refine_take_profit_with_fib

                sig.take_profit = refine_take_profit_with_fib(
                    entry=float(sig.entry),
                    stop_loss=float(sig.stop_loss),
                    take_profit=float(sig.take_profit),
                    fib=dict(tech_ctx.get("fib") or {}),
                )
            except Exception:
                pass
        apply_asset_safety_to_signal(sig, aci)
        if aci.asset_class == TOKENIZED_EQUITY:
            sig.strategy_name = (sig.strategy_name or "TREND") + "_EQUITY"
        skip_stats["signals_generated"] += 1
        record_signal_generated()   # resets drought timer
        if pipeline_mode:
            log.info(
                f"[{pair}] edge_candidate | strategy={sig.strategy_name} "
                f"final_edge={final_score:.3f} grade={decision_ctx.get('trade_grade')} "
                f"structure={decision_ctx.get('structure_score')} "
                f"ml={ml_confidence:.3f} regime={regime} btc={btc_bias}"
            )
        else:
            log.info(
                f"[{pair}] structure_valid candidate | "
                f"strategy={sig.strategy_name} final_score={final_score:.3f} "
                f"ml={ml_confidence:.3f} regime={regime} btc={btc_bias}"
            )
        sig.trade_grade = str(decision_ctx.get("trade_grade") or "")
        sig.edge_size_multiplier = float(decision_ctx.get("edge_size_multiplier") or 1.0)

    return sig


# ══════════════════════════════════════════════
# CONTINUATION HELPERS (legacy exports)
# ══════════════════════════════════════════════
def continuation_confidence(adx, ema_sep, pullback, btc_bullish):
    score = 0
    if adx >= 22:   score += 1
    if ema_sep >= 0.20: score += 1
    if pullback:    score += 1
    if btc_bullish: score += 1
    return score


def continuation_soft_pass(adx, atr, pullback, bullish):
    if adx >= 20 and pullback and bullish:
        return True
    if atr >= 0.25 and bullish:
        return True
    return False


# ══════════════════════════════════════════════
# ML FEATURE EXPORT (legacy compat)
# ══════════════════════════════════════════════
ML_FEATURE_EXPORT_V1 = True
ML_PROBABILITY_ENGINE_V2 = True
ADAPTIVE_RR_PHASE4_PATCH = True


def build_ml_feature_vector(symbol="UNKNOWN", regime="UNKNOWN", score=0,
                             atr=0, rr=0, spread=0, imbalance=0,
                             btc_bias=0, adx=0, ema_distance=0):
    return {
        "symbol": symbol, "regime": regime, "score": float(score),
        "atr": float(atr), "rr": float(rr), "spread": float(spread),
        "imbalance": float(imbalance), "btc_bias": float(btc_bias),
        "adx": float(adx), "ema_distance": float(ema_distance),
    }


# NOTE: estimate_trade_probability is imported directly from ml_engine at the top
# of this file and used in generate_signal(). The function below is the LEGACY
# SHIM for any external caller that used to import it from strategy.py with the
# old positional argument names (atr=, spread=, bullish=). It is intentionally
# named differently here to avoid shadowing the ml_engine import above.
def _legacy_estimate_trade_probability(regime="UNKNOWN", adx=0, atr=0, spread=0,
                                       btc_bias="neutral", ema_sep=0,
                                       pullback=False, bullish=False):
    """
    Legacy shim — delegates to ml_engine.estimate_trade_probability.
    Maps old positional arg names (atr, spread, bullish) to new kwarg names.
    Used only if external code still calls this from strategy module.
    """
    return estimate_trade_probability(
        regime=regime, adx=adx, atr_pct=atr, spread_pct=spread,
        btc_bias=btc_bias, ema_sep=ema_sep, pullback=pullback, bullish_candle=bullish,
    )


def calculate_dynamic_rr_threshold(regime="UNKNOWN", btc_bias="neutral",
                                   adx=0, ml_probability=0.50):
    from ml.ml_engine import dynamic_rr_threshold
    return dynamic_rr_threshold(ml_probability, regime, adx)


def phase7_runtime_ml(pair, regime, adx, spread_pct, volume_ratio,
                      bullish=False, weak_market=False):
    probability = phase7_calibrated_probability(
        regime=regime, adx=adx, spread_pct=spread_pct,
        volume_ratio=volume_ratio, bullish=bullish, weak_market=weak_market,
    )
    log.info(f"[ML CALIBRATED] {pair} probability={probability:.2f}")
    return probability


def generate_swing_signal(trend_ok=True, breakout_ok=True, volume_ok=True, ml_probability=0.50):
    if not trend_ok:
        return False, "trend_not_ready"
    if not breakout_ok:
        return False, "breakout_not_confirmed"
    if not volume_ok:
        return False, "volume_not_confirmed"
    min_p = getattr(config, "ML_SWING_MIN_PROBABILITY", 0.52)
    if ml_probability < min_p:
        return False, "ml_probability_too_low"
    return True, "swing_entry_valid"