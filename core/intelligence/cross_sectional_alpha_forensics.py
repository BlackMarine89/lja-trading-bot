"""
Cross-Sectional Alpha forensics — entry/exit audit tables.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_JSONL = _REPO / "data" / "analytics" / "cross_sectional_alpha_forensics.jsonl"
_AUDIT_PATH = _REPO / "data" / "analytics" / "cross_sectional_alpha_audit.json"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def record_alpha_entry(
    *,
    pair: str,
    strategy: str,
    regime: str,
    ctx: dict[str, Any],
    trade_uuid: str = "",
) -> None:
    row = {
        "event": "entry",
        "ts": time.time(),
        "trade_uuid": trade_uuid,
        "pair": pair,
        "strategy": strategy,
        "regime": regime,
        "sector": ctx.get("sector"),
        "relative_strength_rank": ctx.get("relative_strength_rank"),
        "relative_strength_percentile": ctx.get("relative_strength_percentile"),
        "sector_breadth": ctx.get("sector_breadth"),
        "sector_state": ctx.get("sector_state"),
        "sector_leader": ctx.get("sector_leader"),
        "leader_distance": ctx.get("leader_distance"),
        "leader_follower_bonus": ctx.get("leader_follower_bonus"),
        "alpha_score": ctx.get("alpha_score"),
        "alpha_class": ctx.get("alpha_class"),
    }
    _append_jsonl(row)


def record_alpha_close(
    *,
    pair: str,
    strategy: str,
    regime: str,
    trade_uuid: str,
    pnl: float,
    pnl_pct: float,
    mfe: float = 0.0,
    mae: float = 0.0,
    exit_reason: str = "",
    ctx: dict[str, Any] | None = None,
) -> None:
    ctx = ctx if isinstance(ctx, dict) else {}
    row = {
        "event": "close",
        "ts": time.time(),
        "trade_uuid": trade_uuid,
        "pair": pair,
        "strategy": strategy,
        "regime": regime,
        "pnl": round(_f(pnl), 4),
        "pnl_pct": round(_f(pnl_pct), 4),
        "mfe": round(_f(mfe), 4),
        "mae": round(_f(mae), 4),
        "exit_reason": exit_reason,
        "sector": ctx.get("sector") or getattr(ctx, "sector", ""),
        "alpha_score": ctx.get("alpha_score") if isinstance(ctx, dict) else getattr(ctx, "alpha_score", None),
        "alpha_class": ctx.get("alpha_class") if isinstance(ctx, dict) else getattr(ctx, "alpha_class", None),
        "relative_strength_percentile": (
            ctx.get("relative_strength_percentile")
            if isinstance(ctx, dict)
            else getattr(ctx, "relative_strength_percentile", None)
        ),
        "sector_state": ctx.get("sector_state") if isinstance(ctx, dict) else getattr(ctx, "sector_state", None),
    }
    _append_jsonl(row)
    try:
        _refresh_audit_tables()
    except Exception:
        log.debug("[ALPHA_FORENSICS] audit refresh skipped", exc_info=True)


def _append_jsonl(row: dict[str, Any]) -> None:
    try:
        _JSONL.parent.mkdir(parents=True, exist_ok=True)
        with open(_JSONL, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, default=str) + "\n")
    except Exception:
        log.debug("[ALPHA_FORENSICS] append failed", exc_info=True)


def _read_closes(max_rows: int = 5000) -> list[dict[str, Any]]:
    if not _JSONL.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_JSONL, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict) and obj.get("event") == "close":
                    rows.append(obj)
    except Exception:
        return []
    return rows[-max_rows:]


def _bucket_stats(rows: list[dict[str, Any]], key_fn) -> dict[str, Any]:
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        k = str(key_fn(r) or "UNKNOWN")
        buckets[k].append(r)

    out: dict[str, Any] = {}
    for k, items in buckets.items():
        n = len(items)
        wins = sum(1 for i in items if _f(i.get("pnl")) > 0)
        pnl_sum = sum(_f(i.get("pnl")) for i in items)
        losses = [abs(_f(i.get("pnl"))) for i in items if _f(i.get("pnl")) < 0]
        gains = [_f(i.get("pnl")) for i in items if _f(i.get("pnl")) > 0]
        pf = (sum(gains) / sum(losses)) if losses and sum(losses) > 0 else None
        out[k] = {
            "trades": n,
            "wins": wins,
            "win_rate": round(100.0 * wins / max(n, 1), 1),
            "pnl_sum": round(pnl_sum, 4),
            "expectancy": round(pnl_sum / max(n, 1), 4),
            "profit_factor": round(pf, 3) if pf is not None else None,
            "avg_mfe": round(sum(_f(i.get("mfe")) for i in items) / max(n, 1), 4),
            "avg_mae": round(sum(_f(i.get("mae")) for i in items) / max(n, 1), 4),
        }
    return out


def _refresh_audit_tables() -> dict[str, Any]:
    closes = _read_closes()
    audit = {
        "updated_at": time.time(),
        "closes": len(closes),
        "strategy_x_alpha_state": _bucket_stats(
            closes, lambda r: f"{r.get('strategy')}|{r.get('alpha_class')}"
        ),
        "strategy_x_sector": _bucket_stats(
            closes, lambda r: f"{r.get('strategy')}|{r.get('sector')}"
        ),
        "strategy_x_regime": _bucket_stats(
            closes, lambda r: f"{r.get('strategy')}|{r.get('regime')}"
        ),
        "alpha_state_x_pnl": _bucket_stats(closes, lambda r: r.get("alpha_class")),
        "sector_state_x_pnl": _bucket_stats(closes, lambda r: r.get("sector_state")),
    }
    _AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    _AUDIT_PATH.write_text(json.dumps(audit, indent=2, default=str), encoding="utf-8")
    return audit


def build_dashboard_payload() -> dict[str, Any]:
    try:
        if _AUDIT_PATH.is_file():
            return json.loads(_AUDIT_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return _refresh_audit_tables()
