"""
Asset class awareness — routes strategy, risk, and TP/SL by instrument type.

Deterministic classification for Indodax */IDR pairs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import config

# Asset class constants
MAJOR_CRYPTO = "major_crypto"
MEME_COIN = "meme_coin"
STABLECOIN_FX = "stablecoin_fx"
TOKENIZED_EQUITY = "tokenized_equity"
ILLIQUID_MICROCAP = "illiquid_microcap"
UNKNOWN_ASSET = "unknown"


@dataclass(frozen=True)
class AssetClassInfo:
    pair: str
    base: str
    quote: str
    asset_class: str
    strategy_profile: str
    risk_profile: str
    disable_trend_following: bool = False
    disable_breakout: bool = False
    max_tp_pct: float = 0.20   # PERBAIKAN-U: default lama 0,055
    max_sl_pct: float = 0.03
    sizing_multiplier: float = 1.0


def _bases(env_name: str, default: tuple[str, ...]) -> frozenset[str]:
    raw = getattr(config, env_name, default)
    if isinstance(raw, (list, tuple, set)):
        return frozenset(str(x).strip().upper() for x in raw if str(x).strip())
    return frozenset(default)


STABLECOIN_BASES = _bases(
    "STABLECOIN_FX_BASES",
    ("USDT", "USDC", "FDUSD", "DAI", "BUSD", "TUSD", "USDP", "USD1"),
)
TOKENIZED_EQUITY_BASES = _bases(
    "TOKENIZED_EQUITY_BASES",
    (
        "SPCXB", "TSLAB", "NVDAB", "CRCLB", "SNDKB",
        "AAPL", "AAPLX", "TSLA", "TSLAX", "GOOGL", "GOOGLX", "GOOG",
        "META", "METAX", "AMZN", "AMZNX", "NVDA", "NVDAX", "MSFT", "NFLX", "AMD",
    ),
)
MAJOR_CRYPTO_BASES = _bases(
    "MAJOR_CRYPTO_BASES",
    ("BTC", "ETH", "SOL", "BNB", "XRP", "ADA", "AVAX", "LINK", "DOT", "LTC", "TRX", "ATOM", "NEAR"),
)
MEME_COIN_BASES = _bases(
    "MEME_COIN_BASES",
    ("DOGE", "PEPE", "WIF", "SHIB", "FLOKI", "BONK", "MEME", "TROLL", "PIPPIN", "ZEREBRO"),
)


def is_stablecoin_twin_pair(pair: str) -> bool:
    """
    True for pegged-stable vs stable quotes (USDE/USDT, USDC/USDT, …).

    USDT/IDR and similar fiat-leg FX pairs are not twins — those stay on the
    stablecoin FX path when enabled.
    """
    if not bool(getattr(config, "BLOCK_STABLECOIN_TWIN_PAIRS", True)):
        return False
    base, quote = split_pair(config.normalize_pair(pair))
    if not base or not quote:
        return False
    twin_quotes = _bases(
        "STABLECOIN_TWIN_QUOTES",
        ("USDT", "USDC"),
    )
    if quote not in twin_quotes:
        return False
    return base in STABLECOIN_BASES


def split_pair(pair: str) -> tuple[str, str]:
    p = str(pair or "").strip().upper()
    if "/" in p:
        base, quote = p.split("/", 1)
        return base.strip(), quote.strip()
    for q in ("IDR", "USDT", "USDC"):
        if p.endswith(q) and len(p) > len(q):
            return p[: -len(q)], q
    return p, ""


def classify_pair(pair: str, *, volume_quote: float = 0.0) -> AssetClassInfo:
    """Classify a normalized */IDR pair."""
    base, quote = split_pair(config.normalize_pair(pair))
    if not base or not quote:
        return AssetClassInfo(
            pair=str(pair),
            base=base,
            quote=quote,
            asset_class=UNKNOWN_ASSET,
            strategy_profile="none",
            risk_profile="blocked",
            disable_trend_following=True,
            disable_breakout=True,
            max_tp_pct=0.0,
            sizing_multiplier=0.0,
        )

    if base == quote:
        return AssetClassInfo(
            pair=f"{base}/{quote}",
            base=base,
            quote=quote,
            asset_class=UNKNOWN_ASSET,
            strategy_profile="none",
            risk_profile="blocked",
            disable_trend_following=True,
            disable_breakout=True,
            max_tp_pct=0.0,
            sizing_multiplier=0.0,
        )

    norm = f"{base}/{quote}"

    # Stablecoin FX proxy (IDR leg)
    if base in STABLECOIN_BASES or (base in ("USD", "EUR") and quote == "IDR"):
        max_tp = min(
            0.010,
            float(getattr(config, "STABLECOIN_MAX_TP_PCT", 0.010) or 0.010),
        )
        return AssetClassInfo(
            pair=norm,
            base=base,
            quote=quote,
            asset_class=STABLECOIN_FX,
            strategy_profile="stablecoin_mean_reversion",
            risk_profile="conservative_fx",
            disable_trend_following=True,
            disable_breakout=True,
            max_tp_pct=max_tp,
            max_sl_pct=float(getattr(config, "STABLECOIN_MAX_SL_PCT", 0.006) or 0.006),
            sizing_multiplier=float(getattr(config, "STABLECOIN_SIZE_MULT", 0.55) or 0.55),
        )

    if base in TOKENIZED_EQUITY_BASES:
        return AssetClassInfo(
            pair=norm,
            base=base,
            quote=quote,
            asset_class=TOKENIZED_EQUITY,
            strategy_profile="equity_conservative",
            risk_profile="conservative_equity",
            disable_trend_following=False,
            disable_breakout=True,
            max_tp_pct=float(getattr(config, "EQUITY_MAX_TP_PCT", 0.025) or 0.025),
            max_sl_pct=float(getattr(config, "EQUITY_MAX_SL_PCT", 0.015) or 0.015),
            sizing_multiplier=float(getattr(config, "EQUITY_SIZE_MULT", 0.65) or 0.65),
        )

    meme_union = set(MEME_COIN_BASES) | set(
        getattr(config, "VOLATILE_MEME_BASE_SYMBOLS", ()) or ()
    )
    if base in meme_union:
        return AssetClassInfo(
            pair=norm,
            base=base,
            quote=quote,
            asset_class=MEME_COIN,
            strategy_profile="meme_trap_aware",
            risk_profile="aggressive_limited",
            disable_trend_following=False,
            disable_breakout=False,
            max_tp_pct=float(getattr(config, "MEME_MAX_TP_PCT", 0.035) or 0.035),
            max_sl_pct=float(getattr(config, "MEME_MAX_SL_PCT", 0.02) or 0.02),
            sizing_multiplier=float(getattr(config, "MEME_SIZE_MULT", 0.70) or 0.70),
        )

    min_vol = float(getattr(config, "ILLIQUID_MAX_VOLUME_QUOTE", 800_000_000) or 800_000_000)
    if volume_quote > 0 and volume_quote < min_vol and base not in MAJOR_CRYPTO_BASES:
        return AssetClassInfo(
            pair=norm,
            base=base,
            quote=quote,
            asset_class=ILLIQUID_MICROCAP,
            strategy_profile="cautious_momentum",
            risk_profile="illiquid",
            max_tp_pct=0.02,
            sizing_multiplier=0.50,
        )

    return AssetClassInfo(
        pair=norm,
        base=base,
        quote=quote,
        asset_class=MAJOR_CRYPTO,
        strategy_profile="trend_momentum",
        risk_profile="standard",
        max_tp_pct=float(getattr(config, "MAJOR_MAX_TP_PCT", 0.055) or 0.055),
        # Cap major-crypto stop loss (was the 0.03 dataclass default). Env-overridable.
        max_sl_pct=float(getattr(config, "MAJOR_MAX_SL_PCT", 0.015) or 0.015),
        sizing_multiplier=1.0,
    )


def apply_asset_safety_to_signal(sig, aci: AssetClassInfo) -> None:
    """Clamp TP/SL and attach metadata after any strategy produced a Signal."""
    if sig is None:
        return
    entry = float(getattr(sig, "entry", 0) or 0)
    if entry <= 0:
        return
    sig.asset_class = aci.asset_class
    sig.strategy_type = aci.strategy_profile
    sig.risk_profile = aci.risk_profile
    if aci.sizing_multiplier < 1.0:
        sig.risk_compression_mult = min(
            float(getattr(sig, "risk_compression_mult", 1.0) or 1.0),
            aci.sizing_multiplier,
        )

    tp_cap = entry * (1.0 + aci.max_tp_pct)
    if float(sig.take_profit) > tp_cap:
        sig.take_profit = tp_cap
    sl_floor = entry * (1.0 - aci.max_sl_pct)
    if float(sig.stop_loss) < sl_floor:
        sig.stop_loss = sl_floor
    min_sl_pct = float(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0) or 0)
    if min_sl_pct > 0:
        widest_sl = entry * (1.0 - min_sl_pct)
        if float(sig.stop_loss) > widest_sl:
            sig.stop_loss = widest_sl
    # P0-A: cap stop width at SL_MAX_ATR_MULT × ATR (prevents catastrophic-wide
    # stops). Floored by SL_CAP_MIN_PCT so calm pairs aren't over-tightened.
    # Only narrows an over-wide stop; TP scales with risk → entries still pass.
    atr_abs = float(getattr(sig, "atr", 0.0) or 0.0)
    cap_mult = float(getattr(config, "SL_MAX_ATR_MULT", 0.0) or 0.0)
    if atr_abs > 0 and cap_mult > 0:
        abs_floor = float(getattr(config, "SL_CAP_MIN_PCT", 0.015) or 0.015)
        widest_dist = max(cap_mult * atr_abs, entry * abs_floor)
        cap_sl = entry - widest_dist
        if float(sig.stop_loss) < cap_sl:
            sig.stop_loss = cap_sl
    if bool(getattr(config, "LIVE_RR_GUARD_ENABLED", False)):
        min_rr = float(getattr(config, "MIN_RISK_REWARD", 2.0) or 2.0)
        risk = entry - float(sig.stop_loss)
        if risk > 0 and min_rr > 0:
            need_tp = entry + risk * min_rr
            if float(sig.take_profit) < need_tp:
                sig.take_profit = min(need_tp, tp_cap)
