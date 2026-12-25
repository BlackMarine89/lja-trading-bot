"""
Hybrid entry gate forensics — log blocked commits with forward return labels.

Does not change hybrid thresholds; measures protect vs missed opportunity.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_LOG_PATH = os.path.join(_REPO, "data", "analytics", "hybrid_gate_blocks.jsonl")
_SUMMARY_PATH = os.path.join(_REPO, "data", "analytics", "hybrid_gate_summary.json")

_FUTURE_HORIZONS_S = (30 * 60, 60 * 60, 120 * 60)


def _append_jsonl(path: str, row: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, default=str) + "\n")


def _read_jsonl(path: str, *, limit: int = 5000) -> list[dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    raw = json.loads(line)
                    if isinstance(raw, dict):
                        rows.append(raw)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    return rows[-limit:]


def _parse_block_metrics(reason: str) -> tuple[float, float]:
    """Extract price deviation % and spread % from hybrid block reason string."""
    dev = 0.0
    spread = 0.0
    r = str(reason or "")
    if "hybrid_price_dev_" in r:
        try:
            tail = r.split("hybrid_price_dev_", 1)[1]
            dev = float(tail.replace("pct", "").strip())
        except (IndexError, ValueError):
            pass
    if "hybrid_bybit_spread_" in r:
        try:
            tail = r.split("hybrid_bybit_spread_", 1)[1]
            spread = float(tail.replace("pct", "").strip())
        except (IndexError, ValueError):
            pass
    return dev, spread


def log_hybrid_block(
    *,
    pair: str,
    block_reason: str,
    consensus_score: float = 0.0,
    signal_price: float = 0.0,
    spread: float | None = None,
    price_deviation: float | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    if not str(block_reason or "").startswith("hybrid"):
        return
    dev, spr = _parse_block_metrics(block_reason)
    if price_deviation is not None:
        dev = float(price_deviation)
    if spread is not None:
        spr = float(spread)
    row: dict[str, Any] = {
        "ts": time.time(),
        "pair": pair,
        "consensus_score": round(float(consensus_score or 0), 2),
        "block_reason": block_reason,
        "price_deviation": round(dev, 4),
        "spread": round(spr, 4),
        "signal_price": round(float(signal_price or 0), 8),
        "future_return_30m": None,
        "future_return_60m": None,
        "future_return_120m": None,
    }
    if extra:
        row.update(extra)
    _append_jsonl(_LOG_PATH, row)
    log.info(
        "[HYBRID_FORENSICS] pair=%s reason=%s consensus=%.1f dev=%.2f%% spread=%.3f%%",
        pair,
        block_reason,
        consensus_score,
        dev,
        spr,
    )


def backfill_future_returns(*, max_rows: int = 40) -> int:
    """Fill forward returns for pending block records (no exchange if price cache miss)."""
    rows = _read_jsonl(_LOG_PATH, limit=5000)
    if not rows:
        return 0
    now = time.time()
    updated = 0
    out: list[dict[str, Any]] = []
    for row in rows:
        r = dict(row)
        ts = float(r.get("ts") or 0)
        if ts <= 0:
            out.append(r)
            continue
        pair = str(r.get("pair") or "")
        base_px = float(r.get("signal_price") or r.get("block_price") or 0)
        if base_px <= 0:
            out.append(r)
            continue
        pending = any(r.get(k) is None for k in ("future_return_30m", "future_return_60m", "future_return_120m"))
        if not pending:
            out.append(r)
            continue
        if now - ts < _FUTURE_HORIZONS_S[-1]:
            out.append(r)
            continue
        if updated >= max_rows:
            out.append(r)
            continue
        try:
            cur = _fetch_last_price(pair)
        except Exception:
            cur = 0.0
        if cur <= 0:
            out.append(r)
            continue
        ret_pct = (cur - base_px) / base_px * 100.0
        for horizon_s, key in zip(_FUTURE_HORIZONS_S, ("future_return_30m", "future_return_60m", "future_return_120m")):
            if r.get(key) is None and now - ts >= horizon_s:
                r[key] = round(ret_pct, 4)
        r["backfill_price"] = cur
        r["backfill_at"] = now
        updated += 1
        out.append(r)
    if updated:
        _rewrite_jsonl(_LOG_PATH, out)
        _refresh_summary(out)
    return updated


def _fetch_last_price(pair: str) -> float:
    import data as market_data
    from core.data.api_budget import PRIORITY_LOW

    ticker = market_data.fetch_ticker(pair, priority=PRIORITY_LOW)
    return float(ticker.get("last") or ticker.get("close") or 0)


def _rewrite_jsonl(path: str, rows: list[dict[str, Any]]) -> None:
    tmp = path + ".tmp"
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, default=str) + "\n")
    os.replace(tmp, path)


def _refresh_summary(rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    rows = rows if rows is not None else _read_jsonl(_LOG_PATH)
    hybrid_rows = [r for r in rows if str(r.get("block_reason", "")).startswith("hybrid")]
    n = len(hybrid_rows)
    filled = [r for r in hybrid_rows if r.get("future_return_60m") is not None]
    avg_60 = 0.0
    if filled:
        avg_60 = sum(float(r["future_return_60m"]) for r in filled) / len(filled)
    summary = {
        "updated_at": time.time(),
        "blocked_count": n,
        "blocked_with_forward_labels": len(filled),
        "avg_future_return_60m_pct": round(avg_60, 3),
        "blocked_pct_of_logged": round(100.0 * n / max(1, len(rows)), 2) if rows else 0.0,
        "recent": hybrid_rows[-5:],
    }
    os.makedirs(os.path.dirname(_SUMMARY_PATH) or ".", exist_ok=True)
    with open(_SUMMARY_PATH, "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2, default=str)
    return summary


def load_forensics_summary() -> dict[str, Any]:
    if os.path.isfile(_SUMMARY_PATH):
        try:
            with open(_SUMMARY_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                return raw
        except (OSError, json.JSONDecodeError):
            pass
    return _refresh_summary()
