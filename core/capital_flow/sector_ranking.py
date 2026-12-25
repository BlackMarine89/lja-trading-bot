"""
Sector ranking for capital flow intelligence.
"""

from __future__ import annotations

from typing import Any


def build_sector_ranking(
    scores: dict[str, Any],
    breadth: dict[str, Any],
    volume: dict[str, Any],
    momentum: dict[str, Any],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    b_secs = breadth.get("sectors") or {}
    v_secs = volume.get("sectors") or {}
    m_secs = momentum.get("sectors") or {}

    for sec, sc_row in scores.items():
        if sec == "OTHER" or not isinstance(sc_row, dict):
            continue
        score = float(sc_row.get("capital_flow_score") or 0)
        label = str(sc_row.get("label") or "NEUTRAL")
        rows.append(
            {
                "sector": sec,
                "score": score,
                "label": label,
                "breadth_pct": (b_secs.get(sec) or {}).get("breadth_pct"),
                "volume_label": (v_secs.get(sec) or {}).get("label"),
                "momentum": (m_secs.get(sec) or {}).get("state"),
            }
        )

    rows.sort(key=lambda x: -float(x.get("score") or 0))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i

    strongest = rows[0] if rows else {}
    weakest = rows[-1] if rows else {}
    emerging = [
        r["sector"]
        for r in rows
        if str(r.get("momentum")) == "ACCELERATING" and float(r.get("score") or 0) >= 55
    ]
    fading = [
        r["sector"]
        for r in rows
        if str(r.get("momentum")) == "DECELERATING" and float(r.get("score") or 0) < 45
    ]

    return {
        "ranking": rows,
        "strongest_sector": strongest.get("sector"),
        "weakest_sector": weakest.get("sector"),
        "emerging_sectors": emerging[:3],
        "fading_sectors": fading[:3],
        "top_3": [r["sector"] for r in rows[:3]],
    }


def sector_rank_for_pair(pair: str, engine: Any) -> tuple[str, int, float, str]:
    """Return (sector, rank, score, label) for entry hooks."""
    from core.capital_flow.sector_classifier import classify_asset

    cf = getattr(engine, "_capital_flow", None) or {}
    ranking = cf.get("ranking", {}) if isinstance(cf.get("ranking"), dict) else {}
    ranked = ranking.get("ranking") or []
    cls = classify_asset(pair)
    sec = cls["sector"]
    for row in ranked:
        if row.get("sector") == sec:
            return sec, int(row.get("rank") or 99), float(row.get("score") or 0), str(row.get("label") or "NEUTRAL")
    return sec, 99, 0.0, "NEUTRAL"
