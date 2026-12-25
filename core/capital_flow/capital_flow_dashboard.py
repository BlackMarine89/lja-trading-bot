"""
Capital Flow dashboard — panel, ticker, Jarvis report.
"""

from __future__ import annotations

import time
from typing import Any

from core.capital_flow.sector_flow import load_state


def build_ticker_items(
    ranking: dict[str, Any],
    rotation: dict[str, Any],
    collapse: list[dict[str, Any]],
    audit: dict[str, Any],
    leaders: dict[str, Any],
) -> list[dict[str, str]]:
    lines: list[dict[str, Any]] = []
    for row in (ranking.get("ranking") or [])[:4]:
        sec = str(row.get("sector") or "")
        score = float(row.get("score") or 0)
        label = str(row.get("label") or "")
        if label in ("HOT", "STRONG"):
            lines.append({"impact": "HIGH", "text": f"{label} {sec} Sector Score {score:.0f}", "score": score})

    if rotation.get("active"):
        lines.append(
            {
                "impact": "HIGH",
                "text": f"ROTATION Capital Moving {rotation.get('rotation')}",
                "score": float(rotation.get("rotation_strength") or 50),
            }
        )

    lmap = leaders.get("leaders") or {}
    for sec, rows in list(lmap.items())[:2]:
        if rows:
            top = rows[0]
            lines.append(
                {
                    "impact": "MEDIUM",
                    "text": f"LEADER {top.get('base')} Leading {sec} Sector",
                    "score": 45,
                }
            )

    for w in collapse[:2]:
        lines.append(
            {
                "impact": "WARNING",
                "text": f"WARNING {w.get('sector')} Breadth Falling ({w.get('breadth_pct')}%)",
                "score": 40,
            }
        )

    for row in (ranking.get("ranking") or []):
        if str(row.get("volume_label")) == "SURGING":
            lines.append(
                {
                    "impact": "HIGH",
                    "text": f"SURGE {row.get('sector')} Volume Expanding",
                    "score": 55,
                }
            )
            break

    if float(audit.get("other_ratio") or 1) <= float(audit.get("target_pct") or 10) / 100.0 + 0.02:
        lines.append(
            {
                "impact": "LOW",
                "text": f"AUDIT OTHER Ratio {audit.get('other_ratio_pct')}%",
                "score": 20,
            }
        )

    lines.sort(key=lambda x: -float(x.get("score") or 0))
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for row in lines:
        t = str(row.get("text") or "")
        if t in seen:
            continue
        seen.add(t)
        out.append({"impact": str(row.get("impact") or "MEDIUM"), "text": t})
        if len(out) >= 20:
            break
    return out


def build_flow_report(
    *,
    ranking: dict[str, Any],
    rotation: dict[str, Any],
    audit: dict[str, Any],
    scores: dict[str, Any],
    collapse: list[dict[str, Any]],
) -> dict[str, Any]:
    ranked = ranking.get("ranking") or []
    flow_conf = round(
        sum(float(r.get("score") or 0) for r in ranked[:3]) / max(min(3, len(ranked)), 1),
        0,
    )
    if flow_conf >= 65:
        bias = "Moderately Bullish"
    elif flow_conf <= 35:
        bias = "Cautious"
    else:
        bias = "Neutral"

    top_leader = "—"
    try:
        from core.capital_flow.sector_flow import load_state as _ls

        st = _ls()
        lmap = (st.get("leaders") or {}).get("leaders") or {}
        for rows in lmap.values():
            if rows:
                top_leader = str(rows[0].get("base") or "—")
                break
    except Exception:
        pass

    return {
        "generated_at": time.time(),
        "market_bias": bias,
        "strongest_sector": ranking.get("strongest_sector") or "—",
        "weakest_sector": ranking.get("weakest_sector") or "—",
        "emerging_sector": (ranking.get("emerging_sectors") or ["—"])[0],
        "rotation": rotation.get("rotation") if rotation.get("active") else "—",
        "top_leader": top_leader,
        "sector_health": "Good" if not collapse else "Stressed",
        "other_ratio_pct": audit.get("other_ratio_pct"),
        "capital_flow_confidence": flow_conf,
        "principle": "Price is truth. If market disagrees with model, trust market.",
    }


def build_capital_flow_panel() -> dict[str, Any]:
    state = load_state()
    if not state.get("scores") and not state.get("ranking"):
        return {"enabled": False, "message": "Capital flow warming up — awaiting market scan"}

    ranking = state.get("ranking") or {}
    audit = state.get("audit") or {}
    rotation = state.get("rotation") or {}
    breadth = state.get("breadth") or {}
    leaders = state.get("leaders") or {}

    return {
        "enabled": True,
        "updated_at": state.get("updated_at"),
        "sector_ranking": ranking.get("ranking") or [],
        "sector_breadth": [
            {"sector": s, **v} for s, v in (breadth.get("sectors") or {}).items() if s != "OTHER"
        ],
        "top_leaders": leaders.get("leaders") or {},
        "rotation_alert": rotation,
        "flow_bias": state.get("flow_bias"),
        "flow_confidence": state.get("flow_confidence"),
        "other_audit": {
            "other_ratio_pct": audit.get("other_ratio_pct"),
            "unclassified_count": audit.get("unclassified_count"),
            "status": audit.get("status"),
            "warning": audit.get("SECTOR_CLASSIFICATION_WARNING"),
            "unclassified_assets": (audit.get("unclassified_assets") or [])[:12],
        },
        "collapse_warnings": state.get("collapse_warnings") or [],
        "brief": state.get("brief") or {},
        "ticker": state.get("ticker") or [],
        "disclaimer": "Capital flow supports decisions — never replaces price action.",
    }
