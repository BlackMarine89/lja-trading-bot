"""PIL loss cascade monitor — hard stop clustering in time windows."""

from __future__ import annotations

import json
import os
import time
from typing import Any

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_TRADES_JSONL = os.path.join(_REPO, "data", "trades.jsonl")


def _is_hard_stop(reason: str) -> bool:
    r = str(reason or "").upper()
    if not r:
        return False
    if "HARD STOP" in r:
        return True
    if r in ("STOP LOSS", "HARD STOP LOSS"):
        return True
    if "STOP" in r and "LOSS" in r and "TRAIL" not in r and "PROFIT" not in r:
        return True
    return False


def _load_closed_trades(path: str | None = None) -> list[dict[str, Any]]:
    p = path or _TRADES_JSONL
    rows: list[dict[str, Any]] = []
    if not os.path.isfile(p):
        return rows
    try:
        with open(p, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    rows.append(obj)
    except OSError:
        pass
    return rows


def _closed_ts(trade: dict[str, Any]) -> float:
    for key in ("closed_at", "closed_at_ts"):
        v = trade.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    s = str(trade.get("closed_at_str") or "")
    if s:
        try:
            import datetime as dt

            return dt.datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").timestamp()
        except ValueError:
            pass
    return 0.0


def hard_stops_in_window(trades: list[dict[str, Any]], *, window_s: float, now: float | None = None) -> list[dict[str, Any]]:
    now = float(now or time.time())
    cutoff = now - window_s
    out: list[dict[str, Any]] = []
    for t in trades:
        if not _is_hard_stop(str(t.get("exit_reason") or "")):
            continue
        ts = _closed_ts(t)
        if ts >= cutoff:
            out.append(
                {
                    "pair": str(t.get("pair") or ""),
                    "closed_at": ts,
                    "pnl_quote": float(t.get("pnl_quote") or t.get("realized_pnl_quote") or 0),
                    "exit_reason": str(t.get("exit_reason") or ""),
                }
            )
    out.sort(key=lambda x: x["closed_at"])
    return out


def detect_sl_cluster_events(
    trades: list[dict[str, Any]],
    *,
    window_s: float = 900.0,
    min_count: int = 3,
) -> list[dict[str, Any]]:
    """Events where >= min_count hard stops occur within window_s."""
    stops = [
        {"pair": str(t.get("pair") or ""), "ts": _closed_ts(t), "pnl": float(t.get("pnl_quote") or 0)}
        for t in trades
        if _is_hard_stop(str(t.get("exit_reason") or "")) and _closed_ts(t) > 0
    ]
    stops.sort(key=lambda x: x["ts"])
    events: list[dict[str, Any]] = []
    for i, anchor in enumerate(stops):
        window = [anchor]
        for j in range(i + 1, len(stops)):
            if stops[j]["ts"] - anchor["ts"] <= window_s:
                window.append(stops[j])
            else:
                break
        if len(window) >= min_count:
            pairs = [w["pair"] for w in window]
            total_pnl = sum(w["pnl"] for w in window)
            events.append(
                {
                    "start_ts": anchor["ts"],
                    "count": len(window),
                    "pairs": pairs,
                    "total_pnl_quote": round(total_pnl, 2),
                    "window_minutes": round(window_s / 60.0, 1),
                }
            )
    # Deduplicate overlapping events — keep largest count per start bucket
    dedup: dict[int, dict[str, Any]] = {}
    for ev in events:
        bucket = int(ev["start_ts"] // window_s)
        if bucket not in dedup or ev["count"] > dedup[bucket]["count"]:
            dedup[bucket] = ev
    return sorted(dedup.values(), key=lambda x: x["start_ts"], reverse=True)


def build_cascade_monitor(*, trades_path: str | None = None) -> dict[str, Any]:
    trades = _load_closed_trades(trades_path)
    now = time.time()
    w15 = hard_stops_in_window(trades, window_s=900, now=now)
    w30 = hard_stops_in_window(trades, window_s=1800, now=now)
    w60 = hard_stops_in_window(trades, window_s=3600, now=now)
    events = detect_sl_cluster_events(trades)
    return {
        "hard_stop_last_15m": len(w15),
        "hard_stop_last_30m": len(w30),
        "hard_stop_last_60m": len(w60),
        "hard_stops_15m": w15[-8:],
        "hard_stops_30m": w30[-12:],
        "sl_cluster_events": events[:20],
        "sl_cluster_event_count": len(events),
        "updated_at": now,
    }
