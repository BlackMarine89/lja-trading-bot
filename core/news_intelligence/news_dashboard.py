"""
News intelligence dashboard payloads — panel, ticker, Jarvis brief.
"""

from __future__ import annotations

import time
from typing import Any

_IMPACT_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3}


def build_ticker_items(
    items: list[dict[str, Any]],
    *,
    macro: dict[str, Any],
    sectors: dict[str, Any],
    narratives: dict[str, Any],
) -> list[dict[str, str]]:
    """Top 20 relevance-ranked ticker lines for dashboard header."""
    lines: list[dict[str, Any]] = []

    if macro.get("event_window_active") or macro.get("high_impact_event"):
        evt = str(macro.get("next_event") or "MACRO")
        rem = str(macro.get("time_remaining") or "")
        lines.append(
            {
                "impact": "CRITICAL",
                "text": f"FOMC / {evt}" + (f" in {rem}" if rem else ""),
                "score": 100,
            }
        )

    inst = macro  # placeholder — institutional merged below via sectors
    _ = inst

    heatmap = sectors.get("heatmap") or []
    for row in heatmap[:4]:
        sec = str(row.get("sector") or "")
        sc = float(row.get("score") or 0)
        arrow = str(row.get("arrow") or "→")
        if abs(sc) >= 10:
            lines.append(
                {
                    "impact": "HIGH" if abs(sc) >= 40 else "MEDIUM",
                    "text": f"{sec} Sector {sc:+.0f} {arrow}",
                    "score": abs(sc),
                }
            )

    narr_map = narratives.get("narratives") if isinstance(narratives.get("narratives"), dict) else {}
    for label, row in narr_map.items():
        if not isinstance(row, dict):
            continue
        strength = str(row.get("strength") or "")
        if strength in ("STRONG", "VERY_STRONG", "WEAK", "VERY_WEAK"):
            imp = "HIGH" if strength in ("STRONG", "VERY_STRONG") else "LOW"
            trend = str(row.get("trend") or "")
            suffix = f" ({trend})" if trend in ("RISING", "FALLING") else ""
            lines.append(
                {
                    "impact": imp,
                    "text": f"{label.replace('_', ' ')} {strength}{suffix}",
                    "score": 50 if imp == "HIGH" else 20,
                }
            )

    for it in items:
        imp = str(it.get("impact") or "LOW")
        if imp not in ("HIGH", "CRITICAL"):
            continue
        title = str(it.get("title") or "")[:100]
        if not title:
            continue
        if "etf" in title.lower():
            lines.append({"impact": imp, "text": title, "score": 60})
        elif str(it.get("category")) == "ETF":
            lines.append({"impact": "HIGH", "text": title, "score": 55})

    lines.sort(key=lambda x: (-int(x.get("score") or 0), _IMPACT_ORDER.get(str(x.get("impact")), 9)))
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for row in lines:
        text = str(row.get("text") or "")
        if text in seen:
            continue
        seen.add(text)
        out.append({"impact": str(row.get("impact") or "LOW"), "text": text})
        if len(out) >= 20:
            break
    return out


def build_intelligence_brief(
    *,
    macro: dict[str, Any],
    sectors: dict[str, Any],
    narratives: dict[str, Any],
    institutional: dict[str, Any],
) -> dict[str, Any]:
    """Jarvis News Brief — generated every 30 minutes."""
    scores = sectors.get("scores") or {}
    heatmap = sectors.get("heatmap") or []
    strongest = heatmap[0] if heatmap else {}
    weakest = heatmap[-1] if heatmap else {}

    emerging = narratives.get("emerging") or []
    macro_label = str(macro.get("macro_label") or "Neutral")
    flow_bias = str(institutional.get("bias") or "Neutral")

    if flow_bias == "BULLISH" and macro_label in ("Calm", "Neutral"):
        overall = "MODERATELY BULLISH"
    elif flow_bias == "BEARISH" or macro.get("risk_level") == "RED":
        overall = "CAUTIOUS"
    elif flow_bias == "BULLISH":
        overall = "BULLISH"
    else:
        overall = "NEUTRAL"

    confidence = 78.0
    confidence -= float(macro.get("macro_risk_score") or 0) * 0.2
    confidence += float(institutional.get("institutional_flow_score") or 0) * 0.15
    confidence = max(20.0, min(95.0, confidence))

    risk_warning = ""
    if macro.get("event_window_active"):
        risk_warning = f"{macro.get('next_event', 'MACRO')} in {macro.get('time_remaining', '—')}"

    brief = {
        "generated_at": time.time(),
        "macro": macro_label,
        "institutional_flow": flow_bias,
        "strongest_sector": str(strongest.get("sector") or "—"),
        "strongest_sector_score": strongest.get("score"),
        "weakest_sector": str(weakest.get("sector") or "—"),
        "weakest_sector_score": weakest.get("score"),
        "emerging_narrative": str(emerging[0] if emerging else "—").replace("_", " "),
        "risk_warning": risk_warning,
        "overall_bias": overall,
        "confidence": round(confidence, 0),
        "sector_scores": scores,
        "narrative_momentum": narratives,
        "institutional": institutional,
        "macro_risk": macro,
        "principle": "News is advisory. Price action remains final authority.",
    }
    return brief


def build_news_intel_panel() -> dict[str, Any]:
    """Full NEWS INTELLIGENCE dashboard section."""
    try:
        from core.news_intelligence.news_cache import load_state

        state = load_state()
    except Exception:
        state = {}

    if not state.get("enabled") and not state.get("items"):
        return {"enabled": False, "message": "News intelligence warming up"}

    macro = state.get("macro_risk") or {}
    institutional = state.get("institutional_flow") or {}
    brief = state.get("brief") or {}
    heatmap = state.get("sector_heatmap") or []
    narratives = state.get("narrative_momentum") or {}
    narr_map = narratives.get("narratives") if isinstance(narratives.get("narratives"), dict) else narratives

    narrative_rows = []
    if isinstance(narr_map, dict):
        for label, row in sorted(
            narr_map.items(),
            key=lambda kv: -float((kv[1] or {}).get("mention_velocity") or 0),
        )[:12]:
            if not isinstance(row, dict):
                continue
            narrative_rows.append(
                {
                    "label": str(label).replace("_", " "),
                    "strength": row.get("strength"),
                    "trend": row.get("trend"),
                }
            )

    return {
        "enabled": True,
        "updated_at": state.get("updated_at"),
        "macro_risk": {
            "risk_level": macro.get("risk_level", "GREEN"),
            "score": macro.get("macro_risk_score"),
            "next_event": macro.get("next_event"),
            "time_remaining": macro.get("time_remaining"),
            "high_impact_event": macro.get("high_impact_event"),
            "event_window_active": macro.get("event_window_active"),
        },
        "sector_heatmap": heatmap,
        "narrative_momentum": narrative_rows,
        "institutional_flow": {
            "etf_flow": institutional.get("etf_flow"),
            "open_interest": institutional.get("open_interest"),
            "liquidations": institutional.get("liquidations"),
            "bias": institutional.get("bias"),
            "score": institutional.get("institutional_flow_score"),
            "interpretation": institutional.get("interpretation"),
        },
        "brief": brief,
        "ticker": state.get("ticker") or [],
        "flags": state.get("flags") or {},
        "recent_headlines": [
            {
                "title": i.get("title"),
                "category": i.get("category"),
                "impact": i.get("impact"),
                "sentiment": i.get("sentiment"),
                "sectors": i.get("sectors"),
            }
            for i in (state.get("items") or [])[-15:]
            if isinstance(i, dict)
        ],
        "disclaimer": "News is advisory. Price action remains the final authority.",
    }
