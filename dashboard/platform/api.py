"""Platform API — role-aware payload assembly reusing data_bridge pipelines."""

from __future__ import annotations

import time
from typing import Any

from dashboard.data_bridge import (
    build_capital_flow_panel,
    build_cockpit,
    build_market_conviction_panel,
    build_market_overview,
    build_news_intel_panel,
    build_protection_market,
    build_sector_commander_panel,
    build_sector_rotation,
    build_state_enriched,
    build_trade_history,
)
from dashboard.platform.auth import AuthContext, LAYER_MIN_ROLE, require_role
from dashboard.platform.intelligence_score import build_jarvis_intelligence_score
from dashboard.platform.opportunities import (
    build_ai_watchlist,
    build_risk_radar,
    build_sector_leaders,
    build_top_opportunities,
)
from dashboard.platform.position_health import build_position_health
from dashboard.platform.reasoning_engine import build_decision_feed, explain_pair


def build_platform_payload(path: str, auth: AuthContext, *, query: dict[str, list[str]] | None = None) -> tuple[int, dict[str, Any]]:
    """Return (http_status, json_body) for /intel/api/* routes."""
    qs = query or {}
    route = path[len("/intel/api") :].rstrip("/") or "/"

    if route == "/me":
        return 200, {"ok": True, **auth.to_dict()}

    if route == "/intelligence-score":
        return 200, {"ok": True, **build_jarvis_intelligence_score()}

    # --- Layer A: Investor ---
    if route == "/investor/overview":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        jis = build_jarvis_intelligence_score()
        conviction = build_market_conviction_panel()
        return 200, {
            "ok": True,
            "jarvis_intelligence_score": jis,
            "market_conviction": conviction,
            "market_overview": build_market_overview(),
            "cockpit_summary": {
                "equity": build_cockpit().get("equity_quote"),
                "pnl_pct": build_cockpit().get("pnl_pct"),
            },
            "updated_at": time.time(),
        }

    if route == "/investor/market-conviction":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_market_conviction_panel()}

    if route == "/investor/sector-rotation":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_sector_rotation()}

    if route == "/investor/capital-flow":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_capital_flow_panel()}

    if route == "/investor/news":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_news_intel_panel()}

    if route == "/investor/bundle":
        err = require_role(auth, LAYER_MIN_ROLE["investor"])
        if err:
            return 403, err
        return 200, {
            "ok": True,
            "jarvis_intelligence_score": build_jarvis_intelligence_score(),
            "market_conviction": build_market_conviction_panel(),
            "sector_rotation": build_sector_rotation(),
            "capital_flow": build_capital_flow_panel(),
            "news_intelligence": build_news_intel_panel(),
            "protection_summary": {
                "breadth": build_protection_market().get("market_breadth_pct"),
                "sentiment": build_protection_market().get("sentiment_class"),
                "btc_bias": build_protection_market().get("btc_bias"),
            },
            "updated_at": time.time(),
        }

    # --- Layer B: Opportunity ---
    if route == "/opportunity/scanner":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        from dashboard.data_bridge import build_scanner_snapshot

        return 200, {"ok": True, **build_scanner_snapshot()}

    if route == "/opportunity/watchlist":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_ai_watchlist()}

    if route == "/opportunity/top-ranked":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        limit = int((qs.get("limit") or ["15"])[0] or 15)
        return 200, {"ok": True, **build_top_opportunities(limit=limit)}

    if route == "/opportunity/sector-leaders":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_sector_leaders()}

    if route == "/opportunity/sector-commander":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_sector_commander_panel()}

    if route == "/opportunity/risk-radar":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_risk_radar()}

    if route == "/opportunity/bundle":
        err = require_role(auth, LAYER_MIN_ROLE["opportunity"])
        if err:
            return 403, err
        return 200, {
            "ok": True,
            "jarvis_intelligence_score": build_jarvis_intelligence_score(),
            "top_opportunities": build_top_opportunities(),
            "watchlist": build_ai_watchlist(),
            "sector_leaders": build_sector_leaders(),
            "sector_commander": build_sector_commander_panel(),
            "risk_radar": build_risk_radar(),
            "news_intelligence": build_news_intel_panel(),
            "updated_at": time.time(),
        }

    # --- Layer C: Client ---
    if route == "/client/portfolio":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        state = build_state_enriched()
        cockpit = build_cockpit()
        return 200, {
            "ok": True,
            "equity_quote": state.get("current_equity") or cockpit.get("equity_quote"),
            "true_pnl_quote": state.get("true_pnl_quote"),
            "true_pnl_pct": state.get("true_pnl_pct"),
            "total_realized_pnl_quote": state.get("total_realized_pnl_quote"),
            "total_unrealized_pnl_quote": state.get("total_unrealized_pnl_quote"),
            "position_count": len(state.get("positions") or []),
            "realized_stats": state.get("realized_stats") or {},
            "updated_at": time.time(),
        }

    if route == "/client/positions":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        state = build_state_enriched()
        return 200, {"ok": True, "positions": state.get("positions") or [], "updated_at": time.time()}

    if route == "/client/history":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        period = (qs.get("period") or ["7d"])[0]
        return 200, {"ok": True, **build_trade_history(period)}

    if route == "/client/position-health":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        return 200, {"ok": True, **build_position_health()}

    if route == "/client/decisions":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        limit = int((qs.get("limit") or ["25"])[0] or 25)
        return 200, {"ok": True, **build_decision_feed(limit=limit)}

    if route.startswith("/client/reasoning/"):
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        pair = route.split("/client/reasoning/", 1)[1].replace("_", "/")
        if "/" not in pair and pair.endswith("USDT"):
            pair = pair[:-4] + "/USDT"
        return 200, {"ok": True, **explain_pair(pair)}

    if route == "/client/bundle":
        err = require_role(auth, LAYER_MIN_ROLE["client"])
        if err:
            return 403, err
        period = (qs.get("period") or ["7d"])[0]
        state = build_state_enriched()
        cockpit = build_cockpit()
        return 200, {
            "ok": True,
            "portfolio": {
                "equity_quote": state.get("current_equity") or cockpit.get("equity_quote"),
                "true_pnl_quote": state.get("true_pnl_quote"),
                "true_pnl_pct": state.get("true_pnl_pct"),
                "position_count": len(state.get("positions") or []),
                "realized_stats": state.get("realized_stats") or {},
            },
            "positions": state.get("positions") or [],
            "position_health": build_position_health(),
            "decisions": build_decision_feed(),
            "history": build_trade_history(period),
            "updated_at": time.time(),
        }

    return 404, {"ok": False, "error": "not_found", "path": route}
