"""
JARVIS Market Sentiment Engine — Observation Only.

Computes a composite market sentiment score from scanner candidate data.
This module is READ-ONLY with respect to all trading systems.

It does NOT modify:
  - execution engine
  - shadow engine
  - live engine
  - governance
  - position sizing
  - risk rules
  - thresholds

Data source: engine._scanner_dashboard["ranked_candidates"] and
             engine._scanner_dashboard["deep_candidates"] (read-only).

Outputs:
  - market_sentiment dict (for runtime_state payload)
  - [MARKET_SENTIMENT] log telemetry every N cycles
"""

from __future__ import annotations

import logging
import time
from typing import Any

log = logging.getLogger(__name__)


# ── Classification bands ────────────────────────────────────────────────────

_BANDS = [
    (80.0, "Extreme Greed"),
    (60.0, "Greed"),
    (40.0, "Neutral"),
    (20.0, "Fear"),
    (0.0,  "Extreme Fear"),
]


def _classify(score: float) -> str:
    for threshold, label in _BANDS:
        if score >= threshold:
            return label
    return "Extreme Fear"


def _clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _safe_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v) if v is not None else default
    except (TypeError, ValueError):
        return default


# ── Core computation ────────────────────────────────────────────────────────

def compute_sentiment(
    candidates: list[dict[str, Any]],
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """
    Compute full market sentiment from scanner candidate rows.

    Parameters
    ----------
    candidates:
        All ranked + deep candidate rows from engine._scanner_dashboard.
        Each row is a dict as produced by market_scanner._scanner_candidate_row.
    btc_bias:
        Current BTC bias string ("bullish", "bearish", "neutral", etc.)

    Returns
    -------
    dict with all sentiment metrics (see module docstring).
    """
    if not candidates:
        return _empty_sentiment()

    # ── 1. Market Breadth ───────────────────────────────────────────────────
    # A pair is bullish if market_score >= 0.55 and trap_risk < 0.3.
    # A pair is bearish if market_score < 0.35 or trap_risk >= 0.4.
    # Everything else is neutral.
    bullish_count = 0
    bearish_count = 0
    neutral_count = 0

    for row in candidates:
        ms = _safe_float(row.get("market_score"))
        tr = _safe_float(row.get("trap_risk"))
        if ms >= 0.55 and tr < 0.30:
            bullish_count += 1
        elif ms < 0.35 or tr >= 0.40:
            bearish_count += 1
        else:
            neutral_count += 1

    total_classified = bullish_count + bearish_count
    breadth_ratio = bullish_count / max(1, total_classified)

    # BTC bias nudge: bullish BTC shifts breadth_ratio slightly upward
    if btc_bias in ("bullish", "strong_bullish"):
        breadth_ratio = _clamp(breadth_ratio + 0.05)
    elif btc_bias in ("bearish", "strong_bearish"):
        breadth_ratio = _clamp(breadth_ratio - 0.05)

    # ── 2. Regime Distribution ──────────────────────────────────────────────
    regime_counts: dict[str, int] = {}
    for row in candidates:
        rg = str(row.get("regime") or "UNKNOWN").upper()
        regime_counts[rg] = regime_counts.get(rg, 0) + 1

    n_cands = max(1, len(candidates))
    regime_distribution: dict[str, float] = {
        rg: round(100.0 * cnt / n_cands, 1)
        for rg, cnt in regime_counts.items()
    }
    trending_pct          = regime_distribution.get("TRENDING", 0.0)
    trending_volatile_pct = regime_distribution.get("TRENDING_VOLATILE", 0.0)
    sideways_pct          = regime_distribution.get("SIDEWAYS", 0.0)
    unknown_pct           = regime_distribution.get("UNKNOWN", 0.0)

    # ── 3. Volume Expansion Index ───────────────────────────────────────────
    # rv_score from MCE (0-1 normalised) used as proxy for relative volume.
    # volume_quality (0-1) used as fallback when rv_score absent.
    rv_values: list[float] = []
    for row in candidates:
        rv = _safe_float(row.get("rv_score"), default=-1.0)
        if rv < 0:
            rv = _safe_float(row.get("volume_quality"), default=-1.0)
        if rv >= 0:
            rv_values.append(rv)

    avg_rv = sum(rv_values) / max(1, len(rv_values)) if rv_values else 0.0
    # Normalise: rv_score is 0-1; treat > 0.6 as "expansion > 1.5x"
    pct_rv_gt_1_5 = 100.0 * sum(1 for v in rv_values if v >= 0.60) / max(1, len(rv_values))
    pct_rv_gt_2   = 100.0 * sum(1 for v in rv_values if v >= 0.80) / max(1, len(rv_values))

    # ── 4. Momentum Quality Index ───────────────────────────────────────────
    mq_scores: list[float] = []
    cont_scores: list[float] = []
    exec_scores: list[float] = []

    for row in candidates:
        ms_val = _safe_float(row.get("momentum_score"), -1.0)
        if ms_val >= 0:
            mq_scores.append(ms_val)
        cont = _safe_float(row.get("continuation_score"), -1.0)
        if cont < 0:
            cont = _safe_float(row.get("continuation_probability"), -1.0)
        if cont >= 0:
            cont_scores.append(cont)
        eq = _safe_float(row.get("execution_quality_prediction"), -1.0)
        if eq >= 0:
            exec_scores.append(eq)

    avg_momentum_quality  = sum(mq_scores)   / max(1, len(mq_scores))   if mq_scores   else 0.0
    avg_continuation      = sum(cont_scores) / max(1, len(cont_scores)) if cont_scores else 0.0
    avg_execution_quality = sum(exec_scores) / max(1, len(exec_scores)) if exec_scores else 0.0
    momentum_quality_index = (avg_momentum_quality + avg_continuation + avg_execution_quality) / 3.0

    # ── 5. Risk Index ───────────────────────────────────────────────────────
    trap_vals:      list[float] = []
    euphoria_vals:  list[float] = []
    spread_vals:    list[float] = []
    vol_pen_vals:   list[float] = []

    for row in candidates:
        tv = _safe_float(row.get("trap_risk"), -1.0)
        if tv >= 0:
            trap_vals.append(tv)
        ev = _safe_float(row.get("euphoria_risk"), -1.0)
        if ev >= 0:
            euphoria_vals.append(ev)
        sv = _safe_float(row.get("spread_penalty"), -1.0)
        if sv >= 0:
            spread_vals.append(sv)
        vv = _safe_float(row.get("volatility_penalty"), -1.0)
        if vv >= 0:
            vol_pen_vals.append(vv)

    avg_trap     = sum(trap_vals)     / max(1, len(trap_vals))     if trap_vals     else 0.0
    avg_euphoria = sum(euphoria_vals) / max(1, len(euphoria_vals)) if euphoria_vals else 0.0
    avg_spread   = sum(spread_vals)   / max(1, len(spread_vals))   if spread_vals   else 0.0
    avg_vol_pen  = sum(vol_pen_vals)  / max(1, len(vol_pen_vals))  if vol_pen_vals  else 0.0

    # Risk index 0–100: average of four risk dimensions scaled to 0-1 then × 100
    risk_raw = (avg_trap + avg_euphoria + avg_spread + avg_vol_pen) / 4.0
    risk_index = round(_clamp(risk_raw) * 100.0, 1)

    # ── 6. Fear-Greed Composite Score ──────────────────────────────────────
    # Weights: 40% breadth, 20% volume expansion, 20% momentum quality, 20% inverse risk
    w_breadth  = 0.40
    w_volume   = 0.20
    w_momentum = 0.20
    w_inv_risk = 0.20

    component_breadth  = breadth_ratio                              # already 0-1
    component_volume   = _clamp(avg_rv)                            # 0-1
    component_momentum = _clamp(momentum_quality_index)            # 0-1
    component_inv_risk = _clamp(1.0 - (risk_index / 100.0))       # 0-1

    raw_score = (
        w_breadth  * component_breadth
        + w_volume   * component_volume
        + w_momentum * component_momentum
        + w_inv_risk * component_inv_risk
    )
    market_sentiment_score = round(_clamp(raw_score) * 100.0, 1)
    classification = _classify(market_sentiment_score)

    return {
        # Core score
        "score":               market_sentiment_score,
        "classification":      classification,
        # Breadth
        "breadth_ratio":       round(breadth_ratio, 4),
        "bullish_count":       bullish_count,
        "bearish_count":       bearish_count,
        "neutral_count":       neutral_count,
        # Volume
        "avg_relative_volume": round(avg_rv, 4),
        "pct_rv_gt_1_5":       round(pct_rv_gt_1_5, 1),
        "pct_rv_gt_2":         round(pct_rv_gt_2, 1),
        # Momentum
        "momentum_quality_index":  round(momentum_quality_index, 4),
        "avg_momentum_score":      round(avg_momentum_quality, 4),
        "avg_continuation_score":  round(avg_continuation, 4),
        "avg_execution_quality":   round(avg_execution_quality, 4),
        # Risk
        "risk_index":          risk_index,
        "avg_trap":            round(avg_trap, 4),
        "avg_euphoria":        round(avg_euphoria, 4),
        "avg_spread_penalty":  round(avg_spread, 4),
        "avg_vol_penalty":     round(avg_vol_pen, 4),
        # Regime
        "regime_distribution":     regime_distribution,
        "trending_pct":            trending_pct,
        "trending_volatile_pct":   trending_volatile_pct,
        "sideways_pct":            sideways_pct,
        "unknown_pct":             unknown_pct,
        # Meta
        "candidate_count":     len(candidates),
        "btc_bias":            btc_bias,
        "timestamp":           round(time.time(), 2),
        # Components (for debug/dashboard)
        "_components": {
            "breadth":  round(component_breadth, 4),
            "volume":   round(component_volume, 4),
            "momentum": round(component_momentum, 4),
            "inv_risk": round(component_inv_risk, 4),
        },
    }


def _empty_sentiment() -> dict[str, Any]:
    """Return a zero-state sentiment when no candidates are available."""
    return {
        "score": 50.0,
        "classification": "Neutral",
        "breadth_ratio": 0.0,
        "bullish_count": 0,
        "bearish_count": 0,
        "neutral_count": 0,
        "avg_relative_volume": 0.0,
        "pct_rv_gt_1_5": 0.0,
        "pct_rv_gt_2": 0.0,
        "momentum_quality_index": 0.0,
        "avg_momentum_score": 0.0,
        "avg_continuation_score": 0.0,
        "avg_execution_quality": 0.0,
        "risk_index": 0.0,
        "avg_trap": 0.0,
        "avg_euphoria": 0.0,
        "avg_spread_penalty": 0.0,
        "avg_vol_penalty": 0.0,
        "regime_distribution": {},
        "trending_pct": 0.0,
        "trending_volatile_pct": 0.0,
        "sideways_pct": 0.0,
        "unknown_pct": 0.0,
        "candidate_count": 0,
        "btc_bias": "neutral",
        "timestamp": round(time.time(), 2),
        "_components": {"breadth": 0.0, "volume": 0.0, "momentum": 0.0, "inv_risk": 1.0},
    }


# ── Telemetry emitter ───────────────────────────────────────────────────────

def emit_sentiment_telemetry(
    sentiment: dict[str, Any],
    *,
    cycle: int = 0,
) -> None:
    """Emit [MARKET_SENTIMENT] log line. Call every N cycles."""
    log.info(
        "[MARKET_SENTIMENT] cycle=%s score=%.1f classification=%s "
        "breadth=%.3f avg_rv=%.3f risk=%.1f "
        "trending_pct=%.1f trending_volatile_pct=%.1f sideways_pct=%.1f "
        "candidates=%s btc_bias=%s",
        cycle,
        sentiment.get("score", 0.0),
        sentiment.get("classification", "—"),
        sentiment.get("breadth_ratio", 0.0),
        sentiment.get("avg_relative_volume", 0.0),
        sentiment.get("risk_index", 0.0),
        sentiment.get("trending_pct", 0.0),
        sentiment.get("trending_volatile_pct", 0.0),
        sentiment.get("sideways_pct", 0.0),
        sentiment.get("candidate_count", 0),
        sentiment.get("btc_bias", "neutral"),
    )


# ── Engine-level helper ─────────────────────────────────────────────────────

def compute_sentiment_from_engine(
    engine: Any,
    *,
    btc_bias: str = "neutral",
    cycle: int = 0,
    emit_every_n: int = 100,
) -> dict[str, Any]:
    """
    Compute sentiment from engine._scanner_dashboard.
    Emits telemetry every emit_every_n cycles.
    Caches result on engine._market_sentiment.

    READ-ONLY: does not modify any engine state except _market_sentiment cache.
    """
    try:
        scan = getattr(engine, "_scanner_dashboard", None) or {}
        ranked = list(scan.get("ranked_candidates") or [])
        deep   = list(scan.get("deep_candidates") or [])
        all_candidates = ranked + deep

        sentiment = compute_sentiment(all_candidates, btc_bias=btc_bias)

        # Telemetry
        if cycle == 0 or int(cycle) % max(1, emit_every_n) == 0:
            emit_sentiment_telemetry(sentiment, cycle=cycle)

        # Cache on engine (read by shadow_lab for runtime state)
        setattr(engine, "_market_sentiment", sentiment)
        return sentiment

    except Exception as exc:
        log.debug("[MARKET_SENTIMENT] compute failed: %s", exc, exc_info=True)
        empty = _empty_sentiment()
        setattr(engine, "_market_sentiment", empty)
        return empty
