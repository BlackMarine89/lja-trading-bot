"""Portfolio Intelligence Layer — Phase 1 observer (read-only)."""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

import config

from core.portfolio.pil_cascade import build_cascade_monitor
from core.portfolio.pil_clusters import build_clusters
from core.portfolio.pil_correlation import portfolio_btc_exposure
from core.portfolio.pil_sectors import sector_exposure_rows

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SNAPSHOT_PATH = os.path.join(_REPO, "data", "ops", "portfolio_intelligence.json")


def pil_observer_enabled() -> bool:
    return bool(getattr(config, "PIL_OBSERVER_ENABLED", True))


def pil_enforcement_enabled() -> bool:
    return bool(getattr(config, "PIL_ENFORCEMENT_ENABLED", False))


def build_correlation_heatmap(positions: list) -> dict[str, Any]:
    """Pairwise similarity matrix for dashboard heatmap."""
    pairs: list[str] = []
    for pos in positions or []:
        pair = str(getattr(pos, "pair", "") or (pos.get("pair") if isinstance(pos, dict) else "") or "")
        if pair and pair not in pairs:
            pairs.append(pair)
    from core.portfolio.pil_clusters import _pair_corr

    matrix: list[list[float]] = []
    for a in pairs:
        row = [round(_pair_corr(a, b), 3) for b in pairs]
        matrix.append(row)
    return {"pairs": pairs, "matrix": matrix}


def build_portfolio_intelligence_snapshot(
    engine: Any,
    *,
    equity_quote: float = 0.0,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """
    Phase 1 read-only portfolio intelligence payload.
    Never blocks trading.
    """
    if not pil_observer_enabled():
        return {"enabled": False, "mode": "disabled"}

    positions = list(getattr(engine, "open_positions", []) or [])
    btc_block = portfolio_btc_exposure(positions, equity_quote=equity_quote)
    sectors = sector_exposure_rows(positions, equity_quote=equity_quote)
    clusters = build_clusters(positions)
    cascade = build_cascade_monitor()
    heatmap = build_correlation_heatmap(positions)

    # Legacy stress metrics (decision pipeline compatibility)
    legacy: dict[str, Any] = {}
    try:
        from core.portfolio.portfolio_intelligence import analyze_portfolio

        legacy = analyze_portfolio(
            positions,
            btc_bias=btc_bias,
            equity_quote=equity_quote,
        )
    except Exception:
        log.debug("[PIL] legacy analyze_portfolio skipped", exc_info=True)

    out: dict[str, Any] = {
        "enabled": True,
        "mode": "observer",
        "enforcement": pil_enforcement_enabled(),
        "updated_at": time.time(),
        "portfolio_btc_beta": btc_block.get("portfolio_btc_beta"),
        "portfolio_btc_beta_level": btc_block.get("portfolio_btc_beta_level"),
        "btc_correlation": btc_block,
        "sector_exposure": sectors,
        "clusters": clusters,
        "loss_cascade": cascade,
        "correlation_heatmap": heatmap,
        "legacy_stress": legacy,
        "open_count": len(positions),
    }
    return out


def persist_snapshot(snapshot: dict[str, Any]) -> None:
    if not snapshot or not isinstance(snapshot, dict):
        return
    path = str(getattr(config, "PIL_SNAPSHOT_PATH", _SNAPSHOT_PATH) or _SNAPSHOT_PATH)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(snapshot, fh, indent=2, default=str)
        os.replace(tmp, path)
    except OSError:
        log.debug("[PIL] snapshot persist failed", exc_info=True)


def tick_portfolio_observer(
    engine: Any,
    *,
    equity_quote: float = 0.0,
    btc_bias: str = "neutral",
) -> dict[str, Any]:
    """Called each cycle — observe only."""
    snap = build_portfolio_intelligence_snapshot(
        engine, equity_quote=equity_quote, btc_bias=btc_bias
    )
    if snap.get("enabled"):
        persist_snapshot(snap)
        log.info(
            "[PIL_OBSERVER] beta=%s level=%s clusters=%s cascade_15m=%s",
            snap.get("portfolio_btc_beta"),
            snap.get("portfolio_btc_beta_level"),
            (snap.get("clusters") or {}).get("cluster_count"),
            (snap.get("loss_cascade") or {}).get("hard_stop_last_15m"),
        )
    setattr(engine, "_portfolio_intelligence", snap)
    return snap
