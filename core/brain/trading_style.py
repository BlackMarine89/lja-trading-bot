"""
Trading Style Module — Bot menyesuaikan gaya trading berdasarkan kondisi pasar.

4 gaya:
1. SCALPING   — detik-menit, SL 0.5-1%, TP 1-2%, TF 1m-5m
2. DAY_TRADE  — menit-jam, SL 1-3%, TP 3-6%, TF 15m-1h
3. SWING      — hari-minggu, SL 3-8%, TP 8-20%, TF 4h-1d
4. POSITION   — bulan+, SL 8-15%, TP 20-50%, TF 1d-1w

Seleksi otomatis berdasarkan:
- Volatilitas (ATR%)
- Kekuatan tren (ADX)
- Regime pasar
- RSI
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# ──────────────────────────────────────────────
# Dataclass per gaya
# ──────────────────────────────────────────────

@dataclass
class TradingStyle:
    name: str               # SCALPING, DAY_TRADE, SWING, POSITION
    label: str              # Nama manusia
    sl_pct: float           # Stop loss %
    tp_pct: float           # Take profit %
    rr_min: float           # Minimum R:R
    max_hold_minutes: int   # Maks hold time
    preferred_tf: str       # Timeframe utama
    indicators: list[str]   # Indikator utama
    description: str        # Penjelasan

# Definisi gaya
STYLES: dict[str, TradingStyle] = {
    "SCALPING": TradingStyle(
        name="SCALPING",
        label="Scalping (Hit & Run)",
        sl_pct=0.8,
        tp_pct=1.5,
        rr_min=1.5,
        max_hold_minutes=5,
        preferred_tf="1m",
        indicators=["RSI", "Order Book", "Price Action", "EMA"],
        description="Frekuensi tinggi, profit kecil berulang. Hold detik-menit.",
    ),
    "DAY_TRADE": TradingStyle(
        name="DAY_TRADE",
        label="Day Trading (Intraday)",
        sl_pct=2.0,
        tp_pct=5.0,
        rr_min=2.0,
        max_hold_minutes=480,  # 8 jam
        preferred_tf="15m",
        indicators=["Support/Resistance", "MACD", "Chart Patterns", "News"],
        description="Buka-tutup hari yang sama. Hold menit-jam.",
    ),
    "SWING": TradingStyle(
        name="SWING",
        label="Swing Trading",
        sl_pct=5.0,
        tp_pct=12.0,
        rr_min=2.0,
        max_hold_minutes=10080,  # 7 hari
        preferred_tf="4h",
        indicators=["Fibonacci", "EMA", "ADX", "Momentum", "Fundamental"],
        description="Tangkap ayunan tren. Hold hari-minggu.",
    ),
    "POSITION": TradingStyle(
        name="POSITION",
        label="Position Trading (HODL)",
        sl_pct=10.0,
        tp_pct=30.0,
        rr_min=2.5,
        max_hold_minutes=43200,  # 30 hari
        preferred_tf="1d",
        indicators=["Fundamental", "Tokenomics", "Macro", "Halving Cycle"],
        description="Tren besar, hold bulan+. Analisa fundamental dominan.",
    ),
}

# ──────────────────────────────────────────────
# Per-pair style defaults (LLM bisa override)
# ──────────────────────────────────────────────

PAIR_STYLE_DEFAULTS: dict[str, str] = {
    # Major coins → SWING (tren besar, hold hari-minggu)
    "BTC/USDT": "SWING", "ETH/USDT": "SWING", "BNB/USDT": "SWING",
    "SOL/USDT": "SWING", "XRP/USDT": "SWING",
    # Mid-cap likuid → DAY_TRADE (intraday)
    "ADA/USDT": "DAY_TRADE", "AVAX/USDT": "DAY_TRADE",
    "DOT/USDT": "DAY_TRADE", "LINK/USDT": "DAY_TRADE",
    "MATIC/USDT": "DAY_TRADE", "UNI/USDT": "DAY_TRADE",
    "NEAR/USDT": "DAY_TRADE", "SUI/USDT": "DAY_TRADE",
    "ARB/USDT": "DAY_TRADE", "OP/USDT": "DAY_TRADE",
    "APT/USDT": "DAY_TRADE", "INJ/USDT": "DAY_TRADE",
    "TIA/USDT": "DAY_TRADE", "SEI/USDT": "DAY_TRADE",
    # Meme/volatile → SCALPING (hit & run)
    "DOGE/USDT": "SCALPING", "SHIB/USDT": "SCALPING",
    "PEPE/USDT": "SCALPING", "WIF/USDT": "SCALPING",
    "FLOKI/USDT": "SCALPING", "BONK/USDT": "SCALPING",
    "TRUMP/USDT": "SCALPING",
}


def get_pair_style(pair: str, regime: str = "", adx: float = 0,
                   atr_pct: float = 0, rsi: float = 50,
                   vol_ratio: float = 1.0) -> tuple[str, TradingStyle]:
    """
    Tentukan gaya trading untuk pair tertentu.
    
    Prioritas:
    1. Pair default (BTC=SWING, meme=SCALPING)
    2. Override oleh kondisi pasar (regime+ADX+ATR)
    
    Returns: (style_name, TradingStyle)
    """
    # Default dari tabel pair
    default_name = PAIR_STYLE_DEFAULTS.get(pair, "")
    
    # Kondisi pasar bisa override
    if regime and adx > 0:
        market_name = select_style(atr_pct, adx, rsi, regime, vol_ratio)
        # Kalau default ada dan market sama, pakai default
        # Kalau market lebih agresif dari default, pakai market
        priority = {"SCALPING": 0, "DAY_TRADE": 1, "SWING": 2, "POSITION": 3}
        if default_name and priority.get(market_name, 1) <= priority.get(default_name, 1):
            # Market lebih konservatif → pakai market (lebih aman)
            name = market_name
        elif default_name:
            name = default_name
        else:
            name = market_name
    elif default_name:
        name = default_name
    else:
        name = "DAY_TRADE"
    
    return name, get_style(name)


def get_pair_style_context(pair: str) -> str:
    """Buat konteks style untuk prompt LLM per pair."""
    name = PAIR_STYLE_DEFAULTS.get(pair, "DAY_TRADE")
    style = get_style(name)
    return (
        f"{pair}: {style.label} | "
        f"SL {style.sl_pct}% TP {style.tp_pct}% R:R>{style.rr_min} | "
        f"Max hold {style.max_hold_minutes}m TF {style.preferred_tf}"
    )


# ──────────────────────────────────────────────
# Seleksi gaya berdasarkan kondisi pasar
# ──────────────────────────────────────────────

def select_style(
    atr_pct: float,
    adx: float,
    rsi: float,
    regime: str,
    vol_ratio: float = 1.0,
) -> str:
    """
    Pilih gaya trading berdasarkan kondisi pasar.
    
    Returns: nama gaya (SCALPING, DAY_TRADE, SWING, POSITION)
    """
    # Regime menentukan baseline
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        # Tren kuat → Swing/Position
        if adx > 30 and atr_pct > 3.0:
            return "SWING"
        elif adx > 25:
            return "SWING"
        else:
            return "DAY_TRADE"
    
    elif regime == "SIDEWAYS":
        # Range-bound → Scalping/Day Trade
        if atr_pct < 1.5:
            return "SCALPING"
        else:
            return "DAY_TRADE"
    
    elif regime in ("VOLATILE", "BREAKOUT"):
        # Volatilitas tinggi → Day Trade (hati-hati)
        if vol_ratio > 2.0:
            return "DAY_TRADE"
        else:
            return "SWING"
    
    elif regime == "LOW_VOLATILITY":
        # Tenang → Scalping
        return "SCALPING"
    
    # Default
    return "DAY_TRADE"


def get_style(name: str) -> TradingStyle:
    """Ambil definisi gaya."""
    return STYLES.get(name, STYLES["DAY_TRADE"])


def get_style_context(style: TradingStyle) -> str:
    """Buat konteks untuk prompt LLM."""
    return (
        f"GAYA TRADING: {style.label}\n"
        f"  SL: {style.sl_pct}% | TP: {style.tp_pct}% | R:R min: {style.rr_min}\n"
        f"  Max hold: {style.max_hold_minutes} menit | TF: {style.preferred_tf}\n"
        f"  Indikator: {', '.join(style.indicators)}\n"
        f"  {style.description}\n"
    )


# ──────────────────────────────────────────────
# State & cache
# ──────────────────────────────────────────────

_CACHE_FILE = Path(os.getenv(
    "TRADING_STYLE_CACHE",
    os.path.join(os.path.dirname(__file__), "..", "..", "data", "brain", "trading_style.json"),
))

_cache: dict[str, Any] = {"style": "DAY_TRADE", "ts": 0.0}
_CACHE_TTL_S = 300  # 5 menit


def _load_cache() -> None:
    global _cache
    try:
        if _CACHE_FILE.exists():
            _cache = json.loads(_CACHE_FILE.read_text())
    except Exception:
        pass


def _save_cache() -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(_cache, indent=2))
    except Exception:
        pass


def get_current_style() -> TradingStyle:
    """Ambil gaya trading saat ini (dari cache atau default)."""
    _load_cache()
    name = _cache.get("style", "DAY_TRADE")
    return get_style(name)


def update_style(
    atr_pct: float,
    adx: float,
    rsi: float,
    regime: str,
    vol_ratio: float = 1.0,
) -> TradingStyle:
    """
    Update gaya trading berdasarkan kondisi pasar terbaru.
    Dipanggil setiap siklus atau saat regime berubah.
    """
    global _cache
    
    now = time.time()
    if now - _cache.get("ts", 0) < _CACHE_TTL_S:
        return get_style(_cache.get("style", "DAY_TRADE"))
    
    new_name = select_style(atr_pct, adx, rsi, regime, vol_ratio)
    old_name = _cache.get("style", "DAY_TRADE")
    
    if new_name != old_name:
        log.info(
            "[TRADING_STYLE] Perubahan: %s → %s (ATR=%.1f%% ADX=%.0f RSI=%.0f regime=%s)",
            old_name, new_name, atr_pct, adx, rsi, regime,
        )
    
    _cache = {
        "style": new_name,
        "old_style": old_name,
        "ts": now,
        "atr_pct": atr_pct,
        "adx": adx,
        "rsi": rsi,
        "regime": regime,
        "vol_ratio": vol_ratio,
    }
    _save_cache()
    return get_style(new_name)


def get_style_for_prompt() -> str:
    """Format gaya trading untuk prompt LLM."""
    style = get_current_style()
    return get_style_context(style)