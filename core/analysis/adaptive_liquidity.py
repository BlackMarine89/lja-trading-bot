"""Dynamic minimum bid-IDIR liquidity thresholds (additive, capped)."""

from __future__ import annotations

from typing import Any

import config
from core.analysis.asset_classifier import MEME_COIN, classify_pair
from core.analysis.orderbook_analyzer import OrderbookMetrics


def compute_adaptive_min_bid_liquidity_quote(
    pair: str,
    m: OrderbookMetrics,
    *,
    predictive_pre: dict[str, Any] | None = None,
    equity_quote: float = 0.0,
    personality_tag: str = "",
) -> tuple[float, dict[str, Any]]:
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    base = float(getattr(config, "OB_MIN_BID_VOL_QUOTE", 300_000) or 300_000)
    spr = float(m.spread_pct) if getattr(m, "valid", False) else float(base / 600.0 + 1.0)

    # Microstructure stress proxy (wider spread / thinner book → stricter)
    vol_factor = 1.0 + min(0.35, max(0.0, (spr / 2.0) * 0.06))

    spread_ref = float(getattr(config, "ADAPTIVE_LIQ_SPREAD_REF_PCT", 0.35) or 0.35)
    spread_factor = 1.25 - min(0.55, spread_ref / max(0.02, spr + 0.01))
    spread_factor = max(0.75, min(1.55, spread_factor))

    meme_mult = 1.0
    try:
        if classify_pair(pair).asset_class == MEME_COIN:
            meme_mult = float(getattr(config, "ADAPTIVE_LIQ_MEME_STRICT_MULT", 1.22) or 1.22)
    except Exception:
        meme_mult = 1.0

    major_relax = 1.0
    bs = ""
    try:
        bs = str(pair.split("/")[0]).strip().upper()
    except Exception:
        bs = ""
    if bs and hasattr(config, "MAJOR_CRYPTO_BASES") and bs in config.MAJOR_CRYPTO_BASES:
        major_relax = float(getattr(config, "ADAPTIVE_LIQ_MAJOR_RELAX_MULT", 0.88) or 0.88)

    trap = float(pre.get("trap_probability") or 0)
    trap_factor = 1.0 + min(0.35, trap) * float(getattr(config, "ADAPTIVE_LIQ_TRAP_MULT", 0.85) or 0.85)

    exec_q = float(pre.get("execution_quality_prediction") or 0)
    cont_prob = float(pre.get("continuation_probability") or pre.get("predictive_confidence") or 0)
    rotational_relax = 1.0
    try:
        ac = classify_pair(pair).asset_class
        from core.analysis.asset_classifier import MEME_COIN

        is_rotational = ac == MEME_COIN or bs in ("POL", "TRX", "DOGE", "XRP", "SHIB", "PEPE")
    except Exception:
        is_rotational = False
    if is_rotational and exec_q >= 0.62 and cont_prob >= 0.55:
        rotational_relax = float(
            getattr(config, "ADAPTIVE_LIQ_ROTATIONAL_RELAX_MULT", 0.72) or 0.72
        )
    if exec_q >= 0.75 and float(getattr(m, "imbalance_ratio", 1) or 1) >= 1.05:
        rotational_relax = min(
            rotational_relax,
            float(getattr(config, "ADAPTIVE_LIQ_STRONG_CONT_RELAX_MULT", 0.68) or 0.68),
        )

    pers = str(personality_tag or "").upper()
    pf = 1.0
    if "THIN" in pers:
        pf *= 1.12
    if "SAFE_MAJOR" in pers or pers == "SAFE_MAJOR":
        pf *= float(getattr(config, "ADAPTIVE_LIQ_PERSONALITY_MAJOR_MULT", 0.92) or 0.92)
    if "MEME" in pers:
        pf *= float(getattr(config, "ADAPTIVE_LIQ_PERSONALITY_MEME_MULT", 1.18) or 1.18)

    eq_ref = float(getattr(config, "ADAPTIVE_LIQ_EQUITY_REF_QUOTE", 2_500_000) or 2_500_000)
    eq = max(eq_ref * 0.25, float(equity_quote or eq_ref))
    equity_scale = 0.88 + min(0.22, eq / max(eq_ref * 10, 1.0))

    required = (
        base
        * vol_factor
        * spread_factor
        * meme_mult
        * major_relax
        * trap_factor
        * pf
        * equity_scale
    )

    lo = float(getattr(config, "ADAPTIVE_LIQ_FLOOR_QUOTE", 120_000) or 120_000)
    hi = float(getattr(config, "ADAPTIVE_LIQ_CEILING_QUOTE", 820_000) or 820_000)
    required = round(max(lo, min(hi, required)), 2)

    fac = {
        "base_idr": base,
        "vol_factor": round(vol_factor, 4),
        "spread_factor": round(spread_factor, 4),
        "trap_factor": round(trap_factor, 4),
        "meme_mult": round(meme_mult, 4),
        "major_relax": round(major_relax, 4),
        "personality_mult": round(pf, 4),
        "equity_scale": round(equity_scale, 4),
        "rotational_relax": round(rotational_relax, 4),
    }
    return required, fac
