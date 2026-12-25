#!/usr/bin/env python3
"""
Breakout Gate — jalur masuk mandiri berbasis breakout support/resistance.

Inspirasi: Ultimate Breakout System (MQL5) — pending order di atas resistance
dengan konfirmasi volume dan filter tren. Diadaptasi untuk spot crypto (tanpa
pending order, eksekusi langsung saat breakout terdeteksi).

H6 (21 Sep 2026): modul baru, terpisah dari pintu darurat breakout di
stoch_entry_gate.py (yang hanya aktif saat gate stoch menolak).
Gate ini aktif TERUS-MENERUS sebagai jalur masuk alternatif.

Data pendukung:
"""

import logging
import os
import time as _time
from typing import Any, Dict, Optional, Tuple

import pandas as pd

log = logging.getLogger(__name__)

# ── Cache ──────────────────────────────────────────────────────────────
_CACHE: Dict[str, dict] = {}
_CACHE_TTL = 300  # 5 menit

_TF_ORDER = {"1m": 0, "3m": 1, "5m": 2, "15m": 3, "30m": 4,
             "1h": 5, "2h": 6, "4h": 7, "1d": 8, "1w": 9}


def _cfg(name: str, default: Any = None) -> Any:
    try:
        import config  # noqa: F811
        v = getattr(config, name, None)
        return v if v is not None else default
    except Exception:
        return default


def _enabled() -> bool:
    return bool(_cfg("BREAKOUT_GATE_ENABLED", False))


def _lookback() -> int:
    return int(_cfg("BREAKOUT_LOOKBACK", 20))


def _vol_mult() -> float:
    return float(_cfg("BREAKOUT_VOL_MULT", 1.5))


def _require_ema() -> bool:
    return bool(_cfg("BREAKOUT_REQUIRE_EMA", True))


def _block_bear() -> bool:
    return bool(_cfg("BREAKOUT_BLOCK_BEAR", True))


def _max_tf() -> str:
    return str(_cfg("BREAKOUT_MAX_TF", "1d")).strip().lower()


def _tf_allowed(tf: str) -> bool:
    """Cek apakah timeframe di bawah batas."""
    tf = str(tf).strip().lower()
    max_tf = _max_tf()
    return _TF_ORDER.get(tf, 99) <= _TF_ORDER.get(max_tf, 99)


def _read_regime(df: pd.DataFrame) -> str:
    """Baca regime dari MA50 vs MA100."""
    try:
        close = df["close"]
        if len(close) < 100:
            return "UNKNOWN"
        ma50 = close.rolling(50).mean().iloc[-1]
        ma100 = close.rolling(100).mean().iloc[-1]
        if ma50 > ma100 * 1.01:
            return "TRENDING"
        elif ma50 < ma100 * 0.99:
            return "BEAR"
        return "SIDEWAYS"
    except Exception:
        return "UNKNOWN"


def _read_ema_sep(df: pd.DataFrame) -> float:
    """EMA9 vs EMA200 separation (positif = uptrend)."""
    try:
        close = df["close"]
        if len(close) < 200:
            return 0.0
        ema9 = close.ewm(span=9).mean().iloc[-1]
        ema200 = close.ewm(span=200).mean().iloc[-1]
        return (ema9 - ema200) / ema200 if ema200 > 0 else 0.0
    except Exception:
        return 0.0


def check_breakout(
    pair: str,
    df: pd.DataFrame,
    tf: str = "1d",
) -> Tuple[bool, dict]:
    """
    Cek apakah pair sedang breakout resistance.

    Returns:
        (allow, detail) — allow=True kalau breakout terkonfirmasi.
        detail berisi: gate, reason, resistance, close, vol_ratio,
        ema_sep, regime, lookback, vol_mult.
    """
    detail = {
        "gate": "none",
        "reason": "",
        "resistance": 0.0,
        "close": 0.0,
        "vol_ratio": 0.0,
        "ema_sep": 0.0,
        "regime": "UNKNOWN",
        "lookback": _lookback(),
        "vol_mult": _vol_mult(),
    }

    if not _enabled():
        detail["reason"] = "disabled"
        return False, detail

    if not _tf_allowed(tf):
        detail["reason"] = f"tf {tf} > max {_max_tf()}"
        return False, detail

    try:
        if df is None or len(df) < _lookback() + 5:
            detail["reason"] = "data kurang"
            return False, detail

        lb = _lookback()
        close_now = float(df["close"].iloc[-1])
        high_series = df["high"].iloc[-(lb + 1):-1]  # exclude current bar
        resistance = float(high_series.max())

        detail["resistance"] = resistance
        detail["close"] = close_now

        # 1. Breakout: close > resistance
        if close_now <= resistance:
            detail["reason"] = f"close {close_now:.4f} <= resistance {resistance:.4f}"
            return False, detail

        # 2. Volume confirmation
        vol_now = float(df["volume"].iloc[-1])
        vol_avg = float(df["volume"].iloc[-(lb + 1):-1].mean())
        vol_ratio = vol_now / vol_avg if vol_avg > 0 else 0.0
        detail["vol_ratio"] = round(vol_ratio, 4)

        if vol_ratio < _vol_mult():
            detail["reason"] = f"vol_ratio {vol_ratio:.2f} < {_vol_mult()}"
            return False, detail

        # 3. EMA trend filter
        if _require_ema():
            ema_sep = _read_ema_sep(df)
            detail["ema_sep"] = round(ema_sep, 6)
            if ema_sep <= 0:
                detail["reason"] = f"ema_sep {ema_sep:.4f} <= 0 (downtrend)"
                return False, detail

        # 4. Regime filter (block BEAR)
        if _block_bear():
            regime = _read_regime(df)
            detail["regime"] = regime
            if regime == "BEAR":
                detail["reason"] = "regime BEAR ditolak"
                return False, detail

        # BREAKOUT TERKONFIRMASI
        detail["gate"] = "breakout"
        detail["reason"] = (
            f"breakout {lb}d: close {close_now:.4f} > resistance {resistance:.4f}, "
            f"vol {vol_ratio:.2f}x, ema_sep {detail['ema_sep']:.4f}"
        )
        log.info(
            "[BREAKOUT_GATE] ALLOW pair=%s close=%.4f > res=%.4f vol=%.2fx ema=%.4f",
            pair, close_now, resistance, vol_ratio, detail["ema_sep"],
        )
        return True, detail

    except Exception as e:
        detail["reason"] = f"error: {e}"
        log.debug("[BREAKOUT_GATE] pair=%s error=%s", pair, e, exc_info=True)
        return False, detail
