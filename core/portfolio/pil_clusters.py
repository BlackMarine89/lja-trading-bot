"""PIL cluster exposure — greedy correlation clustering (read-only)."""

from __future__ import annotations

from typing import Any, Sequence

from core.portfolio.pil_correlation import pair_btc_correlations
from core.portfolio.pil_sectors import base_symbol, classify_sector


def _pair_corr(a: str, b: str) -> float:
    if a == b:
        return 1.0
    ca = pair_btc_correlations(a)
    cb = pair_btc_correlations(b)
    # Proxy: similar BTC beta + same sector → elevated cluster similarity
    c30a = float(ca.get("corr_30d") or 0)
    c30b = float(cb.get("corr_30d") or 0)
    beta_sim = 1.0 - min(1.0, abs(c30a - c30b))
    sector_boost = 0.25 if classify_sector(a) == classify_sector(b) else 0.0
    return min(1.0, beta_sim * 0.75 + sector_boost + 0.15)


def build_clusters(
    positions: Sequence[Any],
    *,
    threshold: float = 0.72,
) -> dict[str, Any]:
    pairs: list[str] = []
    for pos in positions or []:
        pair = str(getattr(pos, "pair", "") or (pos.get("pair") if isinstance(pos, dict) else "") or "")
        if pair and pair not in pairs:
            pairs.append(pair)
    if not pairs:
        return {"clusters": [], "cluster_count": 0, "cluster_score": 0.0}

    # Greedy union-find style clustering
    clusters: list[list[str]] = []
    for pair in pairs:
        placed = False
        for cl in clusters:
            if any(_pair_corr(pair, other) >= threshold for other in cl):
                cl.append(pair)
                placed = True
                break
        if not placed:
            clusters.append([pair])

    # Merge overlapping clusters (transitive closure lite)
    merged = True
    while merged:
        merged = False
        out: list[list[str]] = []
        for cl in clusters:
            if not cl:
                continue
            hit = False
            for i, existing in enumerate(out):
                if any(_pair_corr(a, b) >= threshold for a in cl for b in existing):
                    out[i] = list(dict.fromkeys(existing + cl))
                    hit = True
                    merged = True
                    break
            if not hit:
                out.append(list(cl))
        clusters = out

    cluster_rows: list[dict[str, Any]] = []
    max_cluster = 0
    for i, cl in enumerate(clusters, start=1):
        n = len(cl)
        max_cluster = max(max_cluster, n)
        bases = [base_symbol(p) for p in cl]
        cluster_rows.append(
            {
                "cluster_id": f"Cluster_{chr(64 + i)}" if i <= 26 else f"Cluster_{i}",
                "pairs": cl,
                "bases": bases,
                "size": n,
                "dominant_sector": _dominant_sector(cl),
            }
        )

    # cluster_score: 0=balanced, 1=concentrated
    n_pos = len(pairs)
    score = max_cluster / max(1, n_pos) if n_pos else 0.0
    return {
        "clusters": cluster_rows,
        "cluster_count": len(cluster_rows),
        "max_cluster_size": max_cluster,
        "cluster_score": round(score, 4),
        "threshold": threshold,
    }


def _dominant_sector(pairs: list[str]) -> str:
    counts: dict[str, int] = {}
    for p in pairs:
        s = classify_sector(p)
        counts[s] = counts.get(s, 0) + 1
    if not counts:
        return "OTHER"
    return max(counts, key=counts.get)
