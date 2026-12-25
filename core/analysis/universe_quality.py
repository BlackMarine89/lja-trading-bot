"""
Universe quality modes — filter scanner candidates by account size and risk profile.
"""

from __future__ import annotations

import config
from core.analysis.asset_classifier import (
    ILLIQUID_MICROCAP,
    MAJOR_CRYPTO,
    MEME_COIN,
    classify_pair,
)


# ── PATCH-21: saringan synthetic/stable + likuiditas + volatilitas ──────
# Alasan: audit universe menemukan 8 pair synthetic lolos (stablecoin dengan
# ATR 0,03-0,07% -> harga nyaris tidak bergerak, mustahil profit dari
# strategi momentum/stochastic), plus wrapped token (STETH/WBTC/XAUT).
# Data: Bybit 395 pair USDT, hanya 81 likuid (>= $1jt), 73 layak di-scan.

# Base symbol yang BUKAN aset trading (stablecoin / token terwakili).
_SYNTHETIC_BASES = frozenset((
    # stablecoin
    "USDC", "USD1", "USDE", "PYUSD", "RLUSD", "DAI", "FDUSD", "TUSD",
    "USDD", "USDP", "BUSD", "EURT", "EURS", "USDT", "USDF", "USDY",
    # wrapped / staked / token komoditas
    "STETH", "WSTETH", "RETH", "CBETH", "WBTC", "WETH", "WBNB", "BTCB",
    "XAUT", "PAXG",
))

# Ambang minimum (bisa diubah lewat ENV tanpa edit kode).
try:
    MIN_TURNOVER_QUOTE = float(
        os.getenv("UNIVERSE_MIN_TURNOVER_QUOTE",
                  str(getattr(config, "UNIVERSE_MIN_TURNOVER_QUOTE", 1_000_000) or 1_000_000))
    )
except Exception:
    MIN_TURNOVER_QUOTE = 1_000_000.0

try:
    MIN_ATR_PCT = float(
        os.getenv("UNIVERSE_MIN_ATR_PCT",
                  str(getattr(config, "UNIVERSE_MIN_ATR_PCT", 1.5) or 1.5))
    )
except Exception:
    MIN_ATR_PCT = 1.5

import os  # noqa: E402  (dipakai di atas sebelum import lain selesai)


def is_synthetic_or_stable(pair: str) -> bool:
    """True kalau base-nya stablecoin / wrapped / token komoditas."""
    try:
        base = str(pair or "").upper().split("/")[0].split("USDT")[0].strip()
        return base in _SYNTHETIC_BASES
    except Exception:
        return False


def _ticker_stats(pair: str) -> dict:
    """Ambil statistik ticker dari cache pasar kalau tersedia (fail-open)."""
    try:
        from core.data.market_data_cache import get_market_data_cache

        cache = get_market_data_cache()
        for attr in ("get_ticker", "get", "ticker"):
            fn = getattr(cache, attr, None)
            if callable(fn):
                try:
                    v = fn(pair)
                    if isinstance(v, dict):
                        return v
                except Exception:
                    continue
    except Exception:
        pass
    return {}


def passes_liquidity_and_volatility(pair: str) -> tuple[bool, str]:
    """Cek turnover & ATR dari cache. FAIL-OPEN kalau data tidak tersedia."""
    st = _ticker_stats(pair)
    if not st:
        return True, "no-data"
    try:
        to = float(st.get("turnover24h") or st.get("turnover") or 0)
        if to > 0 and to < MIN_TURNOVER_QUOTE:
            return False, f"turnover={to:,.0f}<{MIN_TURNOVER_QUOTE:,.0f}"
    except Exception:
        pass
    try:
        atr = float(st.get("atr_pct") or st.get("atr") or 0)
        if atr > 0 and atr < MIN_ATR_PCT:
            return False, f"atr={atr:.2f}%<{MIN_ATR_PCT:.2f}%"
    except Exception:
        pass
    return True, "ok"


def resolve_universe_mode(*, equity_quote: float = 0.0) -> str:
    """Return safe | balanced | aggressive (auto picks from equity)."""
    mode = str(getattr(config, "UNIVERSE_QUALITY_MODE", "auto") or "auto").strip().lower()
    if mode not in ("auto", "safe", "balanced", "aggressive"):
        mode = "auto"
    if mode != "auto":
        return mode
    eq = max(0.0, float(equity_quote or 0))
    if eq <= 0:
        eq = float(getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 10_000_000) or 10_000_000)
    if eq < float(getattr(config, "UNIVERSE_AUTO_SAFE_BELOW_QUOTE", 5_000_000) or 5_000_000):
        return "safe"
    if eq < float(getattr(config, "UNIVERSE_AUTO_BALANCED_BELOW_QUOTE", 20_000_000) or 20_000_000):
        return "balanced"
    return "balanced"


def pair_allowed_in_universe(
    pair: str,
    mode: str,
    *,
    protected: bool = False,
) -> bool:
    if protected:
        return True
    # ── PATCH-21: tolak stablecoin / wrapped / token komoditas ──
    # Temuan: USDC (ATR 0,03%), USD1, USDE, PYUSD, RLUSD, STETH, WBTC, XAUT
    # lolos ke universe dan menyia-nyiakan slot scan + slot posisi.
    try:
        if is_synthetic_or_stable(pair):
            return False
    except Exception:
        pass
    # ── PATCH-21: cek likuiditas & volatilitas (FAIL-OPEN kalau tanpa data) ──
    try:
        _ok, _why = passes_liquidity_and_volatility(pair)
        if not _ok:
            return False
    except Exception:
        pass
    aci = classify_pair(pair)
    m = str(mode or "balanced").lower()
    if m == "aggressive":
        return aci.asset_class != ILLIQUID_MICROCAP
    if m == "safe":
        from core.analysis.pair_personality_baselines import get_personality_baseline

        trap_floor = float(get_personality_baseline(pair).get("minimum_trap_floor", 0) or 0)
        if trap_floor >= 0.50 or aci.asset_class == MEME_COIN:
            return False
        majors = set(getattr(config, "MAJOR_CRYPTO_BASES", ()) or ())
        return aci.base in majors or aci.asset_class == MAJOR_CRYPTO
    # balanced — no meme / microcap churn names
    return aci.asset_class not in (MEME_COIN, ILLIQUID_MICROCAP)
