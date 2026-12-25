"""
Memory epoch weighting — down-weight pre-V3 trades in ML aggregates.

Current epoch trades count fully; prior epoch trades count at EPOCH_LEGACY_WEIGHT.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)

MODEL_EPOCH = int(getattr(config, "SHADOW_MODEL_EPOCH", 2) or 2)


def current_model_epoch() -> int:
    return int(getattr(config, "SHADOW_MODEL_EPOCH", MODEL_EPOCH) or MODEL_EPOCH)


def epoch_weight(trade_epoch: int | None = None) -> float:
    ep = int(trade_epoch if trade_epoch is not None else 0)
    cur = current_model_epoch()
    if ep >= cur:
        return float(getattr(config, "SHADOW_EPOCH_CURRENT_WEIGHT", 1.0) or 1.0)
    if ep == cur - 1:
        return float(getattr(config, "SHADOW_EPOCH_LEGACY_WEIGHT", 0.10) or 0.10)
    return float(getattr(config, "SHADOW_EPOCH_LEGACY_WEIGHT", 0.10) or 0.10)


def stamp_trade_epoch(rec: dict[str, Any]) -> dict[str, Any]:
    rec["epoch"] = current_model_epoch()
    return rec


def weighted_pnl(trade: dict[str, Any]) -> float:
    try:
        pnl = float(trade.get("pnl_quote") or 0)
    except (TypeError, ValueError):
        pnl = 0.0
    return pnl * epoch_weight(trade.get("epoch"))


def weighted_trade_count(trade: dict[str, Any]) -> float:
    return epoch_weight(trade.get("epoch"))


def compute_weighted_expectancy(closed: list[dict[str, Any]]) -> dict[str, float]:
    """Epoch-weighted win/loss expectancy for portfolio stats."""
    from core.ml.safe_stats import finite, sanitize_trade_pnl

    if not closed:
        return {
            "expectancy": 0.0,
            "winrate": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_factor": 0.0,
            "avg_r": 0.0,
            "sample_ok": False,
            "effective_samples": 0.0,
        }

    weighted_pnls: list[tuple[float, float]] = []
    for t in closed:
        if not isinstance(t, dict):
            continue
        w = weighted_trade_count(t)
        if w <= 0:
            continue
        pnl = sanitize_trade_pnl(t) * w
        weighted_pnls.append((pnl, w))

    eff_n = sum(w for _, w in weighted_pnls)
    if eff_n < 1e-9:
        return {
            "expectancy": 0.0,
            "winrate": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "profit_factor": 0.0,
            "avg_r": 0.0,
            "sample_ok": False,
            "effective_samples": 0.0,
        }

    wins = [(p, w) for p, w in weighted_pnls if p > 0]
    losses = [(p, w) for p, w in weighted_pnls if p <= 0]
    w_win = sum(w for _, w in wins)
    w_loss = sum(w for _, w in losses)
    pw = w_win / eff_n
    pl = w_loss / eff_n
    aw = sum(p for p, _ in wins) / max(w_win, 1e-9) if wins else 0.0
    al = abs(sum(p for p, _ in losses) / max(w_loss, 1e-9)) if losses else 0.0
    exp = (pw * aw) - (pl * al)
    gross_win = sum(p for p, _ in wins)
    gross_loss = abs(sum(p for p, _ in losses))
    pf = gross_win / gross_loss if gross_loss > 1e-9 else (2.0 if gross_win > 0 else 0.0)

    return {
        "expectancy": round(exp, 4),
        "winrate": round(pw, 4),
        "avg_win": round(aw, 2),
        "avg_loss": round(al, 2),
        "profit_factor": round(min(pf, 20.0), 4),
        "avg_r": 0.0,
        "sample_ok": eff_n >= 3.0,
        "effective_samples": round(eff_n, 2),
    }


def effective_ml_samples_from_closed(closed: list[dict[str, Any]]) -> float:
    return round(
        sum(weighted_trade_count(t) for t in closed if isinstance(t, dict)),
        2,
    )


def effective_ml_samples_store(store: dict[str, Any]) -> float:
    total = 0.0
    for port in (store.get("portfolios") or {}).values():
        if not isinstance(port, dict):
            continue
        from core.ml.shadow_portfolio_engine import _accountable_closed_trades

        closed = _accountable_closed_trades(list(port.get("closed_trades") or []))
        total += effective_ml_samples_from_closed(closed)
    pt = store.get("parking_tower") or {}
    lpm = pt.get("lifetime_pair_memory") or {}
    for row in lpm.values():
        if isinstance(row, dict):
            total += float(row.get("weighted_samples") or row.get("total_samples") or 0) * float(
                getattr(config, "SHADOW_EPOCH_CURRENT_WEIGHT", 1.0) or 1.0
            )
    return round(total, 2)


def emit_memory_epoch_telemetry(*, effective_samples: float = 0.0) -> None:
    w1 = float(getattr(config, "SHADOW_EPOCH_LEGACY_WEIGHT", 0.10) or 0.10)
    w2 = float(getattr(config, "SHADOW_EPOCH_CURRENT_WEIGHT", 1.0) or 1.0)
    log.info(
        "[MEMORY_EPOCH] epoch=%s epoch1_weight=%.2f epoch2_weight=%.2f effective_samples=%.1f",
        current_model_epoch(),
        w1,
        w2,
        effective_samples,
    )
