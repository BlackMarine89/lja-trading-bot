"""
Stablecoin FX strategy — mean reversion / spread containment (NOT trend following).
"""

from __future__ import annotations

import logging
from typing import Optional

import pandas as pd

import config
import data as d
from core.analysis.asset_classifier import AssetClassInfo, STABLECOIN_FX, apply_asset_safety_to_signal
from core.analysis.pair_validation import sanitize_pair_symbol

log = logging.getLogger(__name__)


def generate_stablecoin_fx_signal(
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    current_price_quote: float = 0.0,
    *,
    aci: Optional[AssetClassInfo] = None,
) -> Optional[Signal]:
    """
    FX-style mean reversion for USDT/IDR, USDC/IDR, etc.
    No EMA continuation, no breakout momentum, no wide ATR TP.
    """
    sym = sanitize_pair_symbol(pair)
    if not sym:
        return None

    if aci is None or aci.asset_class != STABLECOIN_FX:
        return None

    from strategy import Signal, _prepare, _bollinger, _rsi, valid_df, skip_stats

    if not valid_df(df_primary, min_rows=30):
        return None

    df = _prepare(df_primary)
    df["rsi"] = _rsi(df["close"], 14)
    _, bb_mid, bb_l = _bollinger(df, 20, 2.0)

    last = df.iloc[-1]
    entry = float(current_price_quote) if current_price_quote > 100 else float(last["close"])
    if entry <= 0:
        return None

    mid = float(bb_mid.iloc[-1]) if not pd.isna(bb_mid.iloc[-1]) else entry

    # Session VWAP deviation (FX anchor)
    vwap = entry
    if "volume" in df.columns and float(df["volume"].sum()) > 0:
        typ = (df["high"] + df["low"] + df["close"]) / 3.0
        vwap = float((typ * df["volume"]).sum() / max(df["volume"].sum(), 1e-12))
    vwap_dev = (entry - vwap) / max(vwap, 1.0)

    rsi_val = float(df["rsi"].iloc[-1]) if not pd.isna(df["rsi"].iloc[-1]) else 50.0
    atr_val = float(last["atr"]) if float(last.get("atr", 0) or 0) > 0 else entry * 0.002
    atr_pct = atr_val / max(entry, 1.0)

    max_atr = float(getattr(config, "STABLECOIN_MAX_ATR_PCT", 0.008) or 0.008)
    if atr_pct > max_atr:
        log.info("[%s] STABLECOIN_FX skip — atr_pct=%.4f > max=%.4f", sym, atr_pct, max_atr)
        return None

    spread_frac = 0.0
    try:
        t = d.fetch_ticker(sym)
        spread_frac = d.spread_from_ticker(t)
    except Exception:
        pass
    max_spread = float(getattr(config, "STABLECOIN_MAX_SPREAD_PCT", 0.004) or 0.004)
    if spread_frac > max_spread:
        log.info("[%s] STABLECOIN_FX skip — spread=%.4f", sym, spread_frac)
        return None

    dev_from_mid = (entry - mid) / max(mid, 1.0)
    min_dev = float(getattr(config, "STABLECOIN_MIN_DEV_PCT", 0.0015) or 0.0015)
    max_vwap_dev = float(getattr(config, "STABLECOIN_MAX_VWAP_DEV_PCT", 0.012) or 0.012)
    if abs(dev_from_mid) < min_dev and abs(vwap_dev) < min_dev:
        log.debug("[%s] STABLECOIN_FX skip — insufficient deviation from mid/vwap", sym)
        return None

    # Long-only: buy when cheap vs mid AND not extended above VWAP
    if dev_from_mid >= 0 or vwap_dev > max_vwap_dev:
        log.info(
            "[%s] STABLECOIN_FX skip — not cheap vs mid/vwap dev_mid=%.4f vwap_dev=%.4f",
            sym,
            dev_from_mid,
            vwap_dev,
        )
        return None
    if rsi_val > 48:
        log.info("[%s] STABLECOIN_FX skip — rsi=%.1f not oversold enough", sym, rsi_val)
        return None

    tp_pct = float(getattr(config, "STABLECOIN_TARGET_TP_PCT", 0.006) or 0.006)
    sl_pct = float(getattr(config, "STABLECOIN_MAX_SL_PCT", 0.006) or 0.006)
    hard_tp_cap = min(0.010, float(getattr(config, "STABLECOIN_HARD_TP_CAP_PCT", 0.010) or 0.010))
    tp_pct = min(tp_pct, aci.max_tp_pct, hard_tp_cap)
    sl_pct = min(sl_pct, aci.max_sl_pct)

    if dev_from_mid < 0:
        sl = entry * (1.0 - sl_pct)
        tp = entry * (1.0 + tp_pct)
    else:
        sl = entry * (1.0 + sl_pct)
        tp = entry * (1.0 - tp_pct)

    reason = (
        f"STABLECOIN_FX mean_revert | dev_mid={dev_from_mid*100:.3f}% "
        f"rsi={rsi_val:.1f} spread={spread_frac*100:.3f}% "
        f"TP={tp_pct*100:.2f}% SL={sl_pct*100:.2f}%"
    )
    sig = Signal(
        pair=sym,
        direction="long",
        entry=entry,
        stop_loss=sl,
        take_profit=tp,
        atr=atr_val,
        reason=reason,
    )
    sig.strategy_name = "STABLECOIN_FX"
    sig.regime = "STABLECOIN_FX"
    sig.signal_score = 1
    sig.final_score = 0.55
    sig.ml_confidence = 0.5
    sig.risk_compression_mult = aci.sizing_multiplier
    apply_asset_safety_to_signal(sig, aci)
    skip_stats["signals_generated"] = skip_stats.get("signals_generated", 0) + 1
    log.info("[%s] ✅ STABLECOIN_FX signal | %s", sym, reason)
    return sig
