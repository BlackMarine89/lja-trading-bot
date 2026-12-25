"""
Portfolio Intelligence — correlation stress, concentration, exposure balancing.
"""

from __future__ import annotations

import logging
from typing import Any, Sequence

import config

log = logging.getLogger(__name__)


def _base_symbol(pair: str) -> str:
    p = str(pair or "").upper().replace("/", "")
    for suf in ("IDR", "USDT", "USDC"):
        if p.endswith(suf) and len(p) > len(suf):
            return p[: -len(suf)]
    return p


def _corr_group(base: str) -> str:
    high = set(getattr(config, "CORR_GROUP_HIGH", ()) or ())
    medium = set(getattr(config, "CORR_GROUP_MEDIUM", ()) or ())
    b = base.upper()
    if b in high:
        return "high"
    if b in medium:
        return "medium"
    return "low"


def analyze_portfolio(
    open_positions: Sequence[Any],
    *,
    btc_bias: str = "neutral",
    equity_quote: float = 0.0,
    unrealized_quote: float = 0.0,
) -> dict[str, Any]:
    """
    Portfolio-aware stress metrics for veto / sizing hints.
    """
    positions = list(open_positions or [])
    bases: list[str] = []
    groups: dict[str, int] = {"high": 0, "medium": 0, "low": 0}
    sector_meme = 0
    sector_major = 0

    meme_bases = set(getattr(config, "MEME_COIN_BASES", ()) or ())
    major_bases = set(getattr(config, "MAJOR_CRYPTO_BASES", ()) or ())

    for pos in positions:
        pair = str(getattr(pos, "pair", "") or getattr(pos, "symbol", "") or "")
        base = _base_symbol(pair)
        if not base:
            continue
        bases.append(base)
        g = _corr_group(base)
        groups[g] = groups.get(g, 0) + 1
        if base in meme_bases:
            sector_meme += 1
        if base in major_bases:
            sector_major += 1

    n = len(bases)
    max_high = int(getattr(config, "MAX_HIGH_CORR_POSITIONS", 2) or 2)
    max_med = int(getattr(config, "MAX_MEDIUM_CORR_POSITIONS", 3) or 3)

    correlation_stress = 0.0
    if groups["high"] >= max_high:
        correlation_stress = 0.85
    elif groups["high"] >= max(1, max_high - 1):
        correlation_stress = 0.55
    elif groups["medium"] >= max_med:
        correlation_stress = 0.45

    concentration_risk = 0.0
    if n >= 3 and sector_meme >= max(2, n - 1):
        concentration_risk = 0.75
    elif n >= 2 and len(set(bases)) == 1:
        concentration_risk = 0.9

    btc_dependency = 0.0
    if str(btc_bias).lower() == "bearish" and sector_meme >= 1:
        btc_dependency = 0.5
    if "BTC" in bases and n >= 2:
        btc_dependency = max(btc_dependency, 0.35)

    systemic_vol_mode = "NORMAL"
    if sector_meme >= 2 and str(btc_bias).lower() == "bearish":
        systemic_vol_mode = "STRESSED"

    deploy_compression = 1.0
    if correlation_stress >= 0.55 or concentration_risk >= 0.7:
        deploy_compression = float(
            getattr(config, "PORTFOLIO_STRESS_SIZE_MULT", 0.75) or 0.75
        )

    dynamic_max_positions = int(getattr(config, "MAX_OPEN_POSITIONS", 5) or 5)
    if systemic_vol_mode == "STRESSED":
        dynamic_max_positions = max(1, dynamic_max_positions - 1)

    out = {
        "open_count": n,
        "correlation_stress": round(correlation_stress, 4),
        "concentration_risk": round(concentration_risk, 4),
        "btc_dependency": round(btc_dependency, 4),
        "sector_meme": sector_meme,
        "sector_major": sector_major,
        "corr_groups": groups,
        "systemic_vol_mode": systemic_vol_mode,
        "deploy_compression": round(deploy_compression, 4),
        "dynamic_max_positions": dynamic_max_positions,
        "equity_quote": round(float(equity_quote or 0), 2),
        "unrealized_quote": round(float(unrealized_quote or 0), 2),
    }

    log.info(
        "[PORTFOLIO_INTEL] open=%s corr_stress=%.2f conc=%.2f btc_dep=%.2f mode=%s "
        "deploy_mult=%.2f max_pos=%s",
        n,
        correlation_stress,
        concentration_risk,
        btc_dependency,
        systemic_vol_mode,
        deploy_compression,
        dynamic_max_positions,
    )
    return out
