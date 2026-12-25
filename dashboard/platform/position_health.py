"""Position Health Engine — per-position 0–100 health with actionable recommendation."""

from __future__ import annotations

import time
from typing import Any

from dashboard.data_bridge import (
    build_news_intel_panel,
    build_sector_rotation,
    build_state_enriched,
)


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, v))


def _recommendation(score: float, pnl_pct: float, dist_stop_pct: float) -> str:
    if dist_stop_pct < 1.5 or score < 30:
        return "Exit"
    if score < 45 or pnl_pct < -3.0:
        return "Exit Watch"
    if score < 58:
        return "Reduce"
    if score < 72:
        return "Hold"
    return "Strong Hold"


def _sector_news_score(sector: str, news: dict[str, Any]) -> float:
    heat = news.get("sector_heatmap") if isinstance(news.get("sector_heatmap"), list) else []
    for row in heat:
        if not isinstance(row, dict):
            continue
        if str(row.get("sector") or "").upper() == sector.upper():
            return _clamp(_f(row.get("score"), 50.0))
    return 50.0


def _health_for_position(
    pos: dict[str, Any],
    *,
    sector_strength: dict[str, float],
    news: dict[str, Any],
) -> dict[str, Any]:
    pair = str(pos.get("pair") or "")
    sector = str(pos.get("sector") or "OTHER")
    pnl_pct = _f(pos.get("pnl_pct") or pos.get("unrealized_pnl_pct"))
    entry = _f(pos.get("entry_price") or pos.get("avg_entry"))
    last = _f(pos.get("last_price") or pos.get("current_price"))
    stop = _f(pos.get("stop_loss") or pos.get("hard_stop_loss"))
    peak = _f(pos.get("peak_profit_pct"))

    regime = str(pos.get("regime") or "")
    trend_health = 70.0
    if "TRENDING" in regime.upper():
        trend_health = 78.0
    elif "SIDEWAYS" in regime.upper():
        trend_health = 52.0
    elif "VOLATILE" in regime.upper():
        trend_health = 58.0
    if pnl_pct > 0:
        trend_health += min(12.0, pnl_pct * 2.0)
    else:
        trend_health += max(-20.0, pnl_pct * 2.5)

    momentum_health = 55.0 + peak * 8.0 + pnl_pct * 3.0
    pqs = str(pos.get("last_pqs_state") or "").upper()
    if "HIGH" in pqs:
        momentum_health += 10.0
    elif "LOW" in pqs:
        momentum_health -= 12.0

    sec_raw = _f(sector_strength.get(sector))
    sector_health = sec_raw * 100.0 if sec_raw <= 1.0 else sec_raw
    sector_health = _clamp(sector_health + _f(pos.get("sector_strength")) * 0.15)

    news_health = _sector_news_score(sector, news)

    spread = _f(pos.get("spread_at_entry"), 0.001)
    liquidity_health = _clamp(85.0 - spread * 10000.0)

    dist_stop_pct = 100.0
    if entry > 0 and stop > 0 and last > 0:
        dist_stop_pct = abs((last - stop) / last) * 100.0
    risk_health = _clamp(40.0 + dist_stop_pct * 4.0 - abs(min(0.0, pnl_pct)) * 3.0)
    if pos.get("trailing_active"):
        risk_health += 8.0

    weights = {
        "trend": 0.22,
        "momentum": 0.20,
        "sector": 0.18,
        "news": 0.12,
        "liquidity": 0.10,
        "risk": 0.18,
    }
    subscores = {
        "trend_health": round(_clamp(trend_health), 1),
        "momentum_health": round(_clamp(momentum_health), 1),
        "sector_health": round(_clamp(sector_health), 1),
        "news_health": round(_clamp(news_health), 1),
        "liquidity_health": round(_clamp(liquidity_health), 1),
        "risk_health": round(_clamp(risk_health), 1),
    }
    score = round(
        sum(
            subscores[f"{k}_health"] * weights[k]
            for k in ("trend", "momentum", "sector", "news", "liquidity", "risk")
        ),
        1,
    )
    rec = _recommendation(score, pnl_pct, dist_stop_pct)

    return {
        "pair": pair,
        "sector": sector,
        "pnl_pct": round(pnl_pct, 3),
        "position_health_score": score,
        "recommendation": rec,
        "subscores": subscores,
        "dist_to_stop_pct": round(dist_stop_pct, 2),
        "strategy": str(pos.get("strategy_name") or ""),
        "regime": regime,
    }


def build_position_health() -> dict[str, Any]:
    state = build_state_enriched()
    sector = build_sector_rotation()
    news = build_news_intel_panel()
    strengths = sector.get("strength_by_sector") if isinstance(sector.get("strength_by_sector"), dict) else {}
    positions = state.get("positions") if isinstance(state.get("positions"), list) else []

    rows = [
        _health_for_position(p, sector_strength=strengths, news=news)
        for p in positions
        if isinstance(p, dict)
    ]
    rows.sort(key=lambda x: x["position_health_score"])

    avg = round(sum(r["position_health_score"] for r in rows) / len(rows), 1) if rows else 0.0

    return {
        "enabled": True,
        "positions": rows,
        "count": len(rows),
        "portfolio_health_avg": avg,
        "updated_at": time.time(),
    }
