"""
Capital flow sector rotation detector — capital moving between sectors.
"""

from __future__ import annotations

from typing import Any


def detect_rotation(
    prior_scores: dict[str, Any],
    current_scores: dict[str, Any],
    *,
    min_delta: float = 12.0,
) -> dict[str, Any]:
    """
    Compare prior vs current capital_flow_score per sector.
  """
    deltas: list[tuple[str, float]] = []
    for sec, row in current_scores.items():
        if not isinstance(row, dict):
            continue
        cur = float(row.get("capital_flow_score") or 0)
        prev_row = prior_scores.get(sec) if isinstance(prior_scores.get(sec), dict) else {}
        prev = float(prev_row.get("capital_flow_score") or cur)
        deltas.append((sec, cur - prev))

    if not deltas:
        return {"active": False}

    deltas.sort(key=lambda x: x[1], reverse=True)
    source = deltas[-1]
    dest = deltas[0]
    strength = abs(dest[1] - source[1])
    if strength < min_delta:
        return {"active": False, "strength": round(strength, 1)}

    confidence = "HIGH" if strength >= 25 else "MEDIUM" if strength >= 15 else "LOW"
    return {
        "active": True,
        "rotation": f"{source[0]} -> {dest[0]}",
        "source_sector": source[0],
        "destination_sector": dest[0],
        "rotation_strength": round(strength, 1),
        "confidence": confidence,
        "source_delta": round(source[1], 1),
        "dest_delta": round(dest[1], 1),
    }


def detect_sector_collapse(
    breadth: dict[str, Any],
    volume: dict[str, Any],
    leaders: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    Sector distribution collapse — breadth falling + volume contracting + weak leaders.
    """
    warnings: list[dict[str, Any]] = []
    b_secs = breadth.get("sectors") or {}
    v_secs = volume.get("sectors") or {}
    l_secs = leaders.get("leaders") or {}

    for sec, brow in b_secs.items():
        if sec == "OTHER":
            continue
        b_pct = float(brow.get("breadth_pct") or brow.get("breadth", 0) * 100)
        vol_label = str((v_secs.get(sec) or {}).get("label") or "NORMAL")
        leader_n = len(l_secs.get(sec) or [])
        if b_pct < 35 and vol_label == "CONTRACTING":
            warnings.append(
                {
                    "sector": sec,
                    "type": "SECTOR_COLLAPSE_WARNING",
                    "breadth_pct": b_pct,
                    "volume": vol_label,
                    "leaders": leader_n,
                    "severity": "HIGH" if b_pct < 25 else "MEDIUM",
                }
            )
        elif b_pct < 45 and leader_n == 0:
            warnings.append(
                {
                    "sector": sec,
                    "type": "SECTOR_COLLAPSE_WARNING",
                    "breadth_pct": b_pct,
                    "volume": vol_label,
                    "leaders": 0,
                    "severity": "MEDIUM",
                }
            )
    return warnings
