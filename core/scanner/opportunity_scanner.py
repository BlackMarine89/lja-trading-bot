"""
Opportunity Scanner — early expansion / relative strength discovery (OHLCV-only).

Designed to rank emerging moves before late chasing. No extra API when DataFrames supplied.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import pandas as pd

import config
from core.momentum.momentum_continuation_engine import relative_volume_score

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _volatility_contraction_score(df: pd.DataFrame) -> float:
    if df is None or len(df) < 25:
        return 0.45
    close = df["close"].astype(float)
    ret = close.pct_change().iloc[-20:]
    recent = _f(ret.iloc[-5:].std(), 0)
    prior = _f(ret.iloc[-20:-5].std(), 0)
    if prior <= 0:
        return 0.5
    ratio = recent / prior
    if ratio < 0.75:
        return 0.82
    if ratio < 0.9:
        return 0.65
    return 0.35


def _relative_strength_score(df: pd.DataFrame) -> float:
    if df is None or len(df) < 15:
        return 0.45
    close = df["close"].astype(float)
    ret_5 = _f(close.iloc[-1] / max(close.iloc[-6], 1e-12) - 1.0)
    ret_20 = _f(close.iloc[-1] / max(close.iloc[-21], 1e-12) - 1.0)
    accel = ret_5 - ret_20 * 0.25
    return _clamp(0.5 + accel * 25.0)


def _structure_quality_score(df: pd.DataFrame) -> float:
    if df is None or len(df) < 12:
        return 0.45
    hi = df["high"].astype(float)
    lo = df["low"].astype(float)
    close = df["close"].astype(float)
    highs = hi.iloc[-8:]
    lows = lo.iloc[-8:]
    hh = highs.iloc[-1] >= highs.iloc[:-1].max() * 0.998
    hl = lows.iloc[-1] > lows.iloc[:-1].min()
    bull = close.iloc[-1] > close.iloc[-2]
    score = 0.4
    if hh:
        score += 0.25
    if hl:
        score += 0.2
    if bull:
        score += 0.15
    return _clamp(score)


def _mtf_alignment_score(
    df_primary: Optional[pd.DataFrame],
    df_trend: Optional[pd.DataFrame],
) -> float:
    scores = []
    for df, span in ((df_primary, 20), (df_trend, 50)):
        if df is None or len(df) < span + 3:
            continue
        c = df["close"].astype(float)
        ef = c.ewm(span=9 if span == 20 else 20, adjust=False).mean()
        es = c.ewm(span=span, adjust=False).mean()
        if _f(c.iloc[-1]) > _f(ef.iloc[-1]) > _f(es.iloc[-1]):
            scores.append(0.85)
        elif _f(c.iloc[-1]) > _f(es.iloc[-1]):
            scores.append(0.55)
        else:
            scores.append(0.25)
    if not scores:
        return 0.45
    return sum(scores) / len(scores)


def score_opportunity(
    pair: str,
    df_primary: Optional[pd.DataFrame],
    df_trend: Optional[pd.DataFrame] = None,
    *,
    ob_met: Any = None,
    rank_hint: int = 0,
) -> dict[str, Any]:
    """
    Rank emerging opportunity (0..1). Logs [OPPORTUNITY] when enabled.
    """
    if not bool(getattr(config, "OPPORTUNITY_SCANNER_ENABLED", True)):
        return {"pair": pair, "opportunity_score": 0.0, "enabled": False}

    df_rv = df_primary if df_primary is not None and not df_primary.empty else pd.DataFrame()
    rv, _ = relative_volume_score(df_rv, pair=pair, log_diagnostics=False)
    vol_emergence = _clamp((rv - 1.0) / 2.5)
    contraction = _volatility_contraction_score(df_primary)
    rs = _relative_strength_score(df_primary)
    structure = _structure_quality_score(df_primary)
    mtf = _mtf_alignment_score(df_primary, df_trend)

    liq_exp = 0.5
    if ob_met is not None:
        try:
            imb = _f(getattr(ob_met, "imbalance_ratio", 1.0), 1.0)
            bid_v = _f(getattr(ob_met, "total_bid_volume", 0))
            ask_v = _f(getattr(ob_met, "total_ask_volume", 0))
            liq_exp = _clamp(0.35 + 0.25 * (imb - 1.0) + 0.15 * (1 if bid_v > ask_v else 0))
        except Exception:
            pass

    opportunity = _clamp(
        0.18 * vol_emergence
        + 0.16 * contraction
        + 0.20 * rs
        + 0.18 * structure
        + 0.14 * mtf
        + 0.14 * liq_exp
    )
    asymmetry = _clamp(rs * 0.6 + vol_emergence * 0.4)
    sustainability = _clamp(mtf * 0.5 + structure * 0.35 + (1.0 - contraction) * 0.15)
    clean_trend = _clamp(structure * 0.55 + mtf * 0.45)

    early_expansion = contraction >= 0.65 and vol_emergence >= 0.45 and rs >= 0.55
    accel_label = "HIGH" if rs >= 0.68 and vol_emergence >= 0.5 else (
        "MEDIUM" if rs >= 0.52 else "LOW"
    )

    out = {
        "pair": pair,
        "enabled": True,
        "opportunity_score": round(opportunity, 4),
        "asymmetry_score": round(asymmetry, 4),
        "clean_trend_score": round(clean_trend, 4),
        "sustainability_score": round(sustainability, 4),
        "acceleration": accel_label,
        "early_expansion": bool(early_expansion),
        "structure_quality": round(structure, 4),
        "rv_score": round(rv, 4),
        "rank": rank_hint,
    }

    if bool(getattr(config, "OPPORTUNITY_SCANNER_LOG", True)):
        log.info(
            "[OPPORTUNITY] pair=%s opportunity_score=%.2f acceleration=%s "
            "early_expansion=%s structure_quality=%.2f sustainability=%.2f rank=%s",
            pair,
            opportunity,
            accel_label,
            early_expansion,
            structure,
            sustainability,
            rank_hint,
        )
    return out


def rank_opportunities(
    candidates: list[dict[str, Any]],
    *,
    max_n: int = 15,
) -> list[dict[str, Any]]:
    """Sort candidate dicts that already contain opportunity_score."""
    rows = [c for c in candidates if isinstance(c, dict) and c.get("enabled", True)]
    rows.sort(key=lambda x: _f(x.get("opportunity_score")), reverse=True)
    for i, row in enumerate(rows[:max_n], start=1):
        row["rank"] = i
    return rows[:max_n]
