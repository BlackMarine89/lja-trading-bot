"""Top Opportunities ranking engine for subscriber layer."""

from __future__ import annotations

import time
from typing import Any

from dashboard.data_bridge import (
    build_entry_quality_panel,
    build_market_conviction_panel,
    build_scanner_snapshot,
    build_sector_rotation,
)
from dashboard.platform.intelligence_score import build_jarvis_intelligence_score


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _pair_key(pair: str) -> str:
    return str(pair or "").replace("/", "").upper()


def _risk_label(trap: float, spread_penalty: float, momentum_state: str) -> str:
    trap = _f(trap)
    if trap >= 0.55 or spread_penalty >= 0.15:
        return "HIGH"
    if trap >= 0.35 or str(momentum_state).upper() in ("OVEREXTENDED", "EUPHORIC"):
        return "ELEVATED"
    return "NORMAL"


def _composite_score(
    row: dict[str, Any],
    *,
    eq_map: dict[str, float],
    sector_strength: dict[str, float],
    conviction: float,
) -> float:
    market = _f(row.get("market_score")) * 100.0 if _f(row.get("market_score")) <= 1.5 else _f(row.get("market_score"))
    momentum = _f(row.get("momentum_score")) * 100.0
    liquidity = _f(row.get("liquidity_score")) * 100.0
    predictive = _f(row.get("predictive_confidence")) * 100.0
    sector = str(row.get("sector") or "OTHER")
    sec_s = _f(sector_strength.get(sector))
    if sec_s <= 1.0:
        sec_s *= 100.0
    eq = eq_map.get(_pair_key(str(row.get("pair") or "")), 50.0)
    trap_pen = _f(row.get("trap_risk")) * 20.0
    raw = (
        market * 0.22
        + momentum * 0.16
        + liquidity * 0.12
        + predictive * 0.14
        + sec_s * 0.18
        + eq * 0.18
        + conviction * 0.10
        - trap_pen
    )
    return max(0.0, min(100.0, raw))


def build_top_opportunities(*, limit: int = 15) -> dict[str, Any]:
    scanner = build_scanner_snapshot()
    conviction = build_market_conviction_panel()
    sector = build_sector_rotation()
    entry_q = build_entry_quality_panel()
    jis = build_jarvis_intelligence_score()

    candidates = (
        scanner.get("ranked_candidates")
        or scanner.get("display_candidates")
        or scanner.get("deep_candidates")
        or []
    )
    if not isinstance(candidates, list):
        candidates = []

    strengths = sector.get("strength_by_sector") if isinstance(sector.get("strength_by_sector"), dict) else {}
    conv = _f(conviction.get("market_conviction_score"), 50.0)

    eq_map: dict[str, float] = {}
    preview = entry_q.get("preview") if isinstance(entry_q.get("preview"), list) else []
    for row in preview:
        if not isinstance(row, dict):
            continue
        pk = _pair_key(str(row.get("pair") or ""))
        eq_map[pk] = _f(row.get("final_rank_score") or row.get("quality_score")) * 100.0

    ranked: list[dict[str, Any]] = []
    for row in candidates:
        if not isinstance(row, dict):
            continue
        if row.get("protected"):
            continue
        pair = str(row.get("pair") or "")
        if not pair:
            continue
        score = _composite_score(row, eq_map=eq_map, sector_strength=strengths, conviction=conv)
        sector_name = str(row.get("sector") or "OTHER")
        ranked.append(
            {
                "rank": 0,
                "asset": pair,
                "pair": pair,
                "score": round(score, 1),
                "sector": sector_name,
                "conviction": round(conv, 1),
                "risk": _risk_label(
                    _f(row.get("trap_risk")),
                    _f(row.get("spread_penalty")),
                    str(row.get("momentum_state") or ""),
                ),
                "regime": str(row.get("regime") or ""),
                "momentum_state": str(row.get("momentum_state") or ""),
                "sector_strength": round(
                    _f(strengths.get(sector_name)) * 100.0 if _f(strengths.get(sector_name)) <= 1.0 else _f(strengths.get(sector_name)),
                    1,
                ),
                "market_score": round(_f(row.get("market_score")), 3),
                "predictive_confidence": round(_f(row.get("predictive_confidence")), 3),
            }
        )

    ranked.sort(key=lambda x: x["score"], reverse=True)
    for i, row in enumerate(ranked[:limit], start=1):
        row["rank"] = i

    return {
        "enabled": True,
        "jarvis_intelligence_score": jis.get("score"),
        "market_conviction": conv,
        "opportunities": ranked[:limit],
        "candidate_pool": len(candidates),
        "updated_at": time.time(),
    }


def build_ai_watchlist(*, limit: int = 20) -> dict[str, Any]:
    scanner = build_scanner_snapshot()
    watch = scanner.get("watchlist") if isinstance(scanner.get("watchlist"), list) else []
    ranked = build_top_opportunities(limit=limit)
    opp_pairs = {_pair_key(o["pair"]) for o in ranked.get("opportunities") or []}

    items: list[dict[str, Any]] = []
    for pair in watch[:limit]:
        pk = _pair_key(str(pair))
        match = next((o for o in ranked.get("opportunities") or [] if _pair_key(o["pair"]) == pk), None)
        items.append(
            {
                "pair": pair,
                "on_opportunity_board": pk in opp_pairs,
                "score": match.get("score") if match else None,
                "sector": match.get("sector") if match else None,
            }
        )

    return {
        "enabled": True,
        "watchlist": items,
        "count": len(items),
        "updated_at": time.time(),
    }


def build_sector_leaders(*, limit: int = 5) -> dict[str, Any]:
    from dashboard.data_bridge import build_capital_flow_panel

    cf = build_capital_flow_panel()
    ranking = cf.get("ranking", {}).get("ranking") if isinstance(cf.get("ranking"), dict) else []
    if not isinstance(ranking, list):
        ranking = []
    leaders_block = cf.get("leaders", {}).get("leaders") if isinstance(cf.get("leaders"), dict) else {}
    out: list[dict[str, Any]] = []
    for i, sec in enumerate(ranking[:limit], start=1):
        if not isinstance(sec, dict):
            continue
        name = str(sec.get("sector") or "")
        sec_leaders = leaders_block.get(name) if isinstance(leaders_block, dict) else []
        top_pair = sec_leaders[0] if isinstance(sec_leaders, list) and sec_leaders else {}
        out.append(
            {
                "rank": i,
                "sector": name,
                "score": round(_f(sec.get("score")), 1),
                "label": str(sec.get("label") or ""),
                "leader_pair": str(top_pair.get("pair") or "") if isinstance(top_pair, dict) else "",
                "leader_r24h_pct": round(_f(top_pair.get("r24h_pct")), 2) if isinstance(top_pair, dict) else 0.0,
            }
        )
    return {"enabled": True, "leaders": out, "updated_at": time.time()}


def build_risk_radar() -> dict[str, Any]:
    from dashboard.data_bridge import build_news_intel_panel, build_protection_market

    protection = build_protection_market()
    news = build_news_intel_panel()
    macro = news.get("macro_risk") if isinstance(news.get("macro_risk"), dict) else {}
    warnings: list[dict[str, Any]] = []

    if macro.get("event_window_active") or macro.get("high_impact_event"):
        warnings.append(
            {
                "level": "HIGH",
                "category": "macro",
                "message": f"Macro event window: {macro.get('next_event') or 'scheduled'}",
            }
        )
    for w in (protection.get("black_swan_alerts") or [])[:5]:
        if isinstance(w, dict):
            warnings.append({"level": "HIGH", "category": "protection", "message": str(w.get("message") or w)})

    collapse = protection.get("collapse_warnings") if isinstance(protection.get("collapse_warnings"), list) else []
    for c in collapse[:5]:
        if isinstance(c, dict):
            warnings.append({"level": "MEDIUM", "category": "sector", "message": str(c.get("message") or c.get("sector") or c)})

    return {
        "enabled": True,
        "risk_score": round(_f(protection.get("risk_score"), 50.0), 1),
        "sentiment": str(protection.get("sentiment_class") or ""),
        "btc_bias": str(protection.get("btc_bias") or ""),
        "market_breadth_pct": round(_f(protection.get("market_breadth_pct")), 1),
        "warnings": warnings,
        "updated_at": time.time(),
    }
