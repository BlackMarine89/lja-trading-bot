"""Jarvis Intelligence Score — flagship 0–100 market readiness metric."""

from __future__ import annotations

import time
from typing import Any

from dashboard.data_bridge import (
    build_capital_flow_panel,
    build_market_conviction_panel,
    build_news_intel_panel,
    build_protection_market,
    build_scanner_snapshot,
    build_sector_rotation,
)


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _label_for_score(score: float) -> str:
    if score >= 80:
        return "HIGH CONVICTION"
    if score >= 65:
        return "FAVORABLE"
    if score >= 50:
        return "NEUTRAL"
    if score >= 35:
        return "CAUTIOUS"
    return "HOSTILE"


def _bias_to_score(bias: str) -> float:
    b = str(bias or "").upper()
    if b in ("BULLISH", "STRONG_BULLISH", "MODERATELY BULLISH"):
        return 75.0
    if b in ("BEARISH", "STRONG_BEARISH", "MODERATELY BEARISH"):
        return 25.0
    return 50.0


def build_jarvis_intelligence_score() -> dict[str, Any]:
    conviction = build_market_conviction_panel()
    capital = build_capital_flow_panel()
    news = build_news_intel_panel()
    protection = build_protection_market()
    sector = build_sector_rotation()
    scanner = build_scanner_snapshot()

    inputs = conviction.get("inputs") if isinstance(conviction.get("inputs"), dict) else {}
    market_health = _clamp(
        (
            _f(inputs.get("market_breadth_score"))
            + _f(inputs.get("risk_environment_score"))
            + _f(inputs.get("hard_stop_environment_score"))
        )
        / 3.0
    )

    strengths = sector.get("strength_by_sector") if isinstance(sector.get("strength_by_sector"), dict) else {}
    if strengths:
        vals = [_f(v) * 100.0 if _f(v) <= 1.0 else _f(v) for v in strengths.values()]
        sector_strength = _clamp(sum(vals) / len(vals))
    else:
        sector_strength = _f(inputs.get("sector_health_score"))

    flow_conf = _f(capital.get("flow_confidence"), 50.0)
    flow_bias = str(capital.get("flow_bias") or "NEUTRAL").upper()
    capital_flow = _clamp(flow_conf * (1.08 if flow_bias == "BULLISH" else 0.92 if flow_bias == "BEARISH" else 1.0))

    macro = news.get("macro_risk") if isinstance(news.get("macro_risk"), dict) else {}
    macro_level = str(macro.get("risk_level") or "GREEN").upper()
    macro_score = _f(macro.get("score"), 20.0)
    news_sentiment = _clamp(
        85.0 - macro_score if macro_level == "GREEN" else 55.0 - macro_score * 0.5 if macro_level == "YELLOW" else 25.0
    )
    brief = news.get("brief") if isinstance(news.get("brief"), dict) else {}
    if brief.get("overall_bias"):
        news_sentiment = (news_sentiment + _bias_to_score(str(brief.get("overall_bias")))) / 2.0

    breadth = _clamp(_f(inputs.get("market_breadth_score")))

    liq_candidates = scanner.get("ranked_candidates") or scanner.get("display_candidates") or []
    if isinstance(liq_candidates, list) and liq_candidates:
        liq_vals = [_f(c.get("liquidity_score")) * 100.0 for c in liq_candidates[:40] if isinstance(c, dict)]
        liquidity = _clamp(sum(liq_vals) / len(liq_vals)) if liq_vals else _f(inputs.get("volume_participation_score"))
    else:
        liquidity = _clamp(_f(inputs.get("volume_participation_score")))

    weights = {
        "market_health": 0.20,
        "sector_strength": 0.18,
        "capital_flow": 0.18,
        "news_sentiment": 0.14,
        "breadth": 0.15,
        "liquidity": 0.15,
    }
    components = {
        "market_health": round(market_health, 1),
        "sector_strength": round(sector_strength, 1),
        "capital_flow": round(capital_flow, 1),
        "news_sentiment": round(news_sentiment, 1),
        "breadth": round(breadth, 1),
        "liquidity": round(liquidity, 1),
    }
    score = sum(components[k] * weights[k] for k in weights)

    # Align with conviction when available
    conv_score = _f(conviction.get("market_conviction_score"))
    if conv_score > 0:
        score = score * 0.55 + conv_score * 0.45

    score = round(_clamp(score), 1)
    label = _label_for_score(score)
    deploy = bool(conviction.get("should_deploy_capital", score >= 50))

    interpretation = (
        f"Jarvis Intelligence Score {score:.0f}/100 — {label}. "
        + (
            "Conditions support selective capital deployment."
            if deploy
            else "Reduce deployment pace; prioritize defense and selectivity."
        )
    )

    return {
        "enabled": True,
        "score": score,
        "label": label,
        "deploy_recommended": deploy,
        "components": components,
        "weights": weights,
        "interpretation": interpretation,
        "market_conviction": conv_score,
        "market_state": str(conviction.get("market_state") or ""),
        "protection_sentiment": str(protection.get("sentiment_class") or ""),
        "updated_at": time.time(),
    }
