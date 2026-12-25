#!/usr/bin/env python3
"""Append overnight live trading quality snapshots (read-only)."""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

WIB = timezone(timedelta(hours=7))
OUT = os.path.join(ROOT, "data", "ops", "overnight_quality.jsonl")
BOOT_TS = float(os.getenv("OVERNIGHT_BOOT_TS", "0") or 0)


def _load_json(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (json.JSONDecodeError, OSError):
        return {}


def _tail_trades(since_ts: float) -> list[dict]:
    path = os.path.join(ROOT, "data", "trades.jsonl")
    if not os.path.isfile(path):
        return []
    rows: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if float(r.get("closed_at") or 0) >= since_ts:
                    rows.append(r)
    except OSError:
        pass
    return rows


def _pnl(r: dict) -> float:
    for k in ("realized_pnl_quote", "pnl_quote", "pnl_idr"):
        v = float(r.get(k) or 0)
        if abs(v) > 1e-9:
            return v
    ep, xp, q = (
        float(r.get("entry_price") or 0),
        float(r.get("exit_price") or 0),
        float(r.get("qty") or r.get("quantity") or 0),
    )
    if ep and xp and q:
        return (xp - ep) * q
    return 0.0


def snapshot(*, since_ts: float | None = None) -> dict:
    now = time.time()
    since = since_ts if since_ts and since_ts > 0 else BOOT_TS or (now - 12 * 3600)
    cap = _load_json(os.path.join(ROOT, "capital.json"))
    risk = _load_json(os.path.join(ROOT, "data", "risk_state.json"))
    trades = _tail_trades(since)
    wins = sum(1 for t in trades if str(t.get("result")).lower() == "win")
    losses = sum(1 for t in trades if str(t.get("result")).lower() == "loss")
    gb = sum(
        1
        for t in trades
        if str(t.get("system_failure_reason") or "") in ("peak_giveback", "peak_giveback_unrecorded")
    )
    pnl_sum = sum(_pnl(t) for t in trades)
    exit_mix: dict[str, int] = {}
    for t in trades[-40:]:
        er = str(t.get("exit_reason") or "")[:28]
        exit_mix[er] = exit_mix.get(er, 0) + 1

    open_n = 0
    for p in (
        os.path.join(ROOT, "data", "live_positions.json"),
        os.path.join(ROOT, "data", "paper_positions.json"),
    ):
        if os.path.isfile(p):
            try:
                raw = json.load(open(p, encoding="utf-8"))
                if isinstance(raw, list):
                    open_n = max(open_n, len(raw))
                elif isinstance(raw, dict) and raw.get("positions"):
                    open_n = max(open_n, len(raw["positions"]))
            except (json.JSONDecodeError, OSError):
                pass

    last5 = []
    for t in trades[-5:]:
        last5.append(
            {
                "pair": t.get("pair"),
                "result": t.get("result"),
                "pnl": round(_pnl(t), 3),
                "exit": str(t.get("exit_reason") or "")[:40],
                "sf": t.get("system_failure_reason") or "",
            }
        )

    return {
        "ts": now,
        "ts_wib": datetime.fromtimestamp(now, tz=WIB).strftime("%Y-%m-%d %H:%M:%S"),
        "since_ts": since,
        "equity": cap.get("last_known_equity"),
        "peak_equity": cap.get("peak_equity"),
        "dd_usdt": round(
            float(cap.get("peak_equity") or 0) - float(cap.get("last_known_equity") or 0), 2
        )
        if cap.get("peak_equity")
        else None,
        "open_positions": open_n,
        "consecutive_losses": risk.get("consecutive_losses"),
        "session_closes": len(trades),
        "wins": wins,
        "losses": losses,
        "win_rate": round(wins / len(trades), 3) if trades else None,
        "giveback_count": gb,
        "giveback_rate": round(gb / max(losses, 1), 3) if losses else 0.0,
        "pnl_sum_usdt": round(pnl_sum, 3),
        "exit_mix_recent": exit_mix,
        "last_closes": last5,
    }


def main() -> None:
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    row = snapshot()
    with open(OUT, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(json.dumps(row, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
