"""
Regime → best shadow policy learning from closed virtual trades.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from core.ml import shadow_portfolio_engine as spe
from core.ml.safe_stats import finite, regime_expectancy_from_bucket
from core.ml.shadow_policy_manager import POLICY_IDS

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


_REGIME_BUCKET_MAP: dict[str, str] = {
    "TRENDING": "TRENDING",
    "TRENDING_VOLATILE": "TRENDING",
    "TREND_BULL": "TRENDING",
    "TREND_BEAR": "TRENDING",
    "SIDEWAYS": "RANGING",
    "REVERSAL_ENVIRONMENT": "RANGING",
    "HIGH_VOLATILITY": "VOLATILE",
    "BREAKOUT_ENVIRONMENT": "VOLATILE",
    "LOW_LIQUIDITY": "RANGING",
    "LOW_PARTICIPATION": "RANGING",
    "UNKNOWN": "UNKNOWN",
}


def normalize_regime_bucket(regime: str) -> str:
    """Map detailed regime labels to broad buckets: TRENDING, RANGING, VOLATILE."""
    r = str(regime or "UNKNOWN").upper()
    return _REGIME_BUCKET_MAP.get(r, r)


def build_regime_map(store: dict[str, Any] | None = None) -> dict[str, Any]:
    store = store or spe.load_store()
    regime_agg: dict[str, dict[str, dict[str, float]]] = {}

    try:
        from core.ml.trend_conviction_filter import active_shadow_policies
        active_pids = active_shadow_policies()
    except Exception:
        active_pids = POLICY_IDS

    for pid in active_pids:
        port = (store.get("portfolios") or {}).get(pid) or {}
        regime_stats = port.get("regime_stats") or {}
        if not regime_stats and port.get("closed_trades"):
            regime_stats = spe.rebuild_regime_stats_from_closed(port)

        for rg, rs in regime_stats.items():
            trades = int(rs.get("trades") or 0)
            if trades < 2:
                continue
            pnl = finite(rs.get("pnl_quote"))
            wins = int(rs.get("wins") or 0)
            exp = regime_expectancy_from_bucket(
                pnl, trades, regime=str(rg).upper(), policy=pid
            )
            if abs(exp) <= 1e-9 and trades >= 2:
                continue
            raw_regime = str(rg).upper()
            broad = normalize_regime_bucket(raw_regime)
            bucket = regime_agg.setdefault(raw_regime, {})
            bucket[pid] = {
                "expectancy": round(exp, 4),
                "trades": trades,
                "winrate": round(wins / max(trades, 1), 4),
                "pnl_quote": round(pnl, 2),
            }
            if broad != raw_regime:
                broad_bucket = regime_agg.setdefault(broad, {})
                existing = broad_bucket.get(pid)
                if existing:
                    existing["trades"] += trades
                    existing["pnl_quote"] = round(existing["pnl_quote"] + pnl, 2)
                    existing["wins"] = int(existing.get("wins", 0)) + wins
                    existing["expectancy"] = round(
                        existing["pnl_quote"] / max(existing["trades"], 1), 4
                    )
                    existing["winrate"] = round(
                        (existing.get("wins", 0) + wins) / max(existing["trades"], 1),
                        4,
                    )
                else:
                    broad_bucket[pid] = {
                        "expectancy": round(exp, 4),
                        "trades": trades,
                        "winrate": round(wins / max(trades, 1), 4),
                        "pnl_quote": round(pnl, 2),
                        "wins": wins,
                    }

    mapping: dict[str, Any] = {}
    for rg, policies in regime_agg.items():
        if not policies:
            continue
        best = max(policies.keys(), key=lambda p: policies[p].get("expectancy", -999))
        best_exp = finite(policies[best].get("expectancy"))
        mapping[rg] = {
            "best_policy": best,
            "expectancy": round(best_exp, 4),
            "all": policies,
        }

    out = {"regimes": mapping, "updated_at": store.get("updated_at")}
    if mapping:
        lines = ["[REGIME_MAPPING]"]
        for rg, m in sorted(mapping.items(), key=lambda x: -abs(x[1].get("expectancy", 0))):
            lines.append(
                f"{rg}: best_policy={m.get('best_policy')} expectancy={m.get('expectancy'):+.2f}"
            )
        log.info("\n".join(lines[:8]))
    return out
