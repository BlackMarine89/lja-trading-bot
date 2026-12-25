"""
POST_EXIT_RUNNER — live audit of price movement after exit.

Checkpoints: 30 minutes and 2 hours after close.
Answers: did the market keep running after we exited?
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_PENDING_PATH = _REPO / "data" / "ops" / "post_exit_runner_pending.json"
_LOG_PATH = _REPO / "data" / "ops" / "post_exit_runner.jsonl"

# label → seconds after exit
CHECKPOINTS: dict[str, int] = {
    "30m": 30 * 60,
    "120m": 120 * 60,
}


def _enabled() -> bool:
    return bool(getattr(config, "POST_EXIT_RUNNER_ENABLED", True))


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _load_pending() -> dict[str, Any]:
    if not _PENDING_PATH.is_file():
        return {"version": 1, "rows": []}
    try:
        raw = json.loads(_PENDING_PATH.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {"version": 1, "rows": []}
        raw.setdefault("rows", [])
        return raw
    except Exception:
        return {"version": 1, "rows": []}


def _save_pending(data: dict[str, Any]) -> None:
    _PENDING_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _PENDING_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, _PENDING_PATH)


def _append_log(row: dict[str, Any]) -> None:
    _LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _LOG_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def _classify_runner_profile(
    *,
    exit_pnl_pct: float,
    mfe_pct: float,
    post_max_pct: float,
) -> str:
    if exit_pnl_pct > 0 and post_max_pct >= 2.0:
        return "WINNER_LEFT_ON_TABLE"
    if exit_pnl_pct <= 0 and mfe_pct < 0.3:
        return "LOSER_CORRECT_CUT"
    if exit_pnl_pct <= 0 and post_max_pct >= 2.0:
        return "LOSER_RUNNER_MISSED"
    if post_max_pct >= 2.0:
        return "RUNNER_PRESENT"
    return "NO_RUNNER"


def register_post_exit_runner(rec: dict[str, Any], pos: Any = None) -> None:
    if not _enabled():
        return
    exit_ts = _f(rec.get("closed_at") or rec.get("closed_at_ts"))
    if exit_ts <= 0:
        exit_ts = time.time()
    exit_px = _f(rec.get("exit_price"))
    if exit_px <= 0 and pos is not None:
        exit_px = _f(getattr(pos, "current_price", 0) or getattr(pos, "entry_price", 0))
    if exit_px <= 0:
        return
    mfe = _f(rec.get("mfe_pct") or rec.get("max_profit_pct"))
    exit_pnl = _f(rec.get("realized_pnl_pct") or rec.get("pnl_pct"))
    row = {
        "trade_id": str(rec.get("trade_id") or ""),
        "pair": str(rec.get("pair") or getattr(pos, "pair", "") or ""),
        "exit_ts": exit_ts,
        "exit_px": exit_px,
        "exit_pnl_pct": round(exit_pnl, 4),
        "mfe_pct": round(mfe, 4),
        "result": str(rec.get("result") or ""),
        "exit_reason": str(rec.get("exit_reason") or ""),
        "strategy": str(rec.get("strategy") or ""),
        "checkpoints": {
            label: {"due_ts": exit_ts + delay, "price": None, "move_pct": None, "done": False}
            for label, delay in CHECKPOINTS.items()
        },
        "post_max_pct": None,
        "runner_profile": None,
        "finalized": False,
        "registered_at": time.time(),
    }
    data = _load_pending()
    rows = list(data.get("rows") or [])
    rows.append(row)
    data["rows"] = rows[-200:]
    _save_pending(data)
    log.info(
        "[POST_EXIT_RUNNER] registered pair=%s exit=%.2f%% mfe=%.2f%%",
        row["pair"],
        exit_pnl,
        mfe,
    )


def _fetch_price(pair: str) -> float:
    try:
        import data as d

        t = d.fetch_ticker(str(pair))
        if isinstance(t, dict):
            return _f(t.get("last") or t.get("close"))
    except Exception:
        log.debug("[POST_EXIT_RUNNER] price fetch failed pair=%s", pair, exc_info=True)
    return 0.0


def finalize_due(now: float | None = None) -> int:
    """Sample due checkpoints; finalize rows when all checkpoints done."""
    if not _enabled():
        return 0
    now = float(now or time.time())
    max_fetch = max(1, int(getattr(config, "POST_EXIT_RUNNER_MAX_FETCH_PER_CYCLE", 4) or 4))
    data = _load_pending()
    rows = list(data.get("rows") or [])
    updated = 0
    fetches = 0
    for row in rows:
        if row.get("finalized"):
            continue
        pair = str(row.get("pair") or "")
        exit_px = _f(row.get("exit_px"))
        if not pair or exit_px <= 0:
            continue
        cps = row.get("checkpoints") or {}
        post_moves: list[float] = []
        for label, cp in cps.items():
            if not isinstance(cp, dict) or cp.get("done"):
                if cp.get("move_pct") is not None:
                    post_moves.append(_f(cp.get("move_pct")))
                continue
            due = _f(cp.get("due_ts"))
            if due <= 0 or now < due:
                continue
            if fetches >= max_fetch:
                break
            px = _fetch_price(pair)
            fetches += 1
            if px <= 0:
                continue
            move = (px - exit_px) / exit_px * 100.0
            cp["price"] = round(px, 8)
            cp["move_pct"] = round(move, 4)
            cp["done"] = True
            cp["sampled_at"] = now
            updated += 1
            post_moves.append(move)
            log.info(
                "[POST_EXIT_RUNNER] %s pair=%s move=%+.2f%% (exit=%.4f now=%.4f)",
                label,
                pair,
                move,
                exit_px,
                px,
            )
        if post_moves:
            row["post_max_pct"] = round(max(post_moves), 4)
        all_done = all(
            isinstance(cp, dict) and cp.get("done") for cp in (row.get("checkpoints") or {}).values()
        )
        if all_done and not row.get("finalized"):
            row["runner_profile"] = _classify_runner_profile(
                exit_pnl_pct=_f(row.get("exit_pnl_pct")),
                mfe_pct=_f(row.get("mfe_pct")),
                post_max_pct=_f(row.get("post_max_pct")),
            )
            row["finalized"] = True
            row["finalized_at"] = now
            _append_log(row)
    data["rows"] = rows
    _save_pending(data)
    return updated


def build_audit_summary(*, limit: int = 200) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    if _LOG_PATH.is_file():
        with _LOG_PATH.open(encoding="utf-8") as fh:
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
    rows = rows[-limit:]
    finalized = [r for r in rows if r.get("finalized")]
    n = len(finalized)
    if n == 0:
        pending = _load_pending().get("rows") or []
        return {
            "ready": False,
            "pending": len([r for r in pending if not r.get("finalized")]),
            "message": "Menunggu checkpoint 30m/120m setelah exit",
        }
    profiles = Counter(str(r.get("runner_profile") or "UNKNOWN") for r in finalized)
    left_table = sum(1 for r in finalized if r.get("runner_profile") == "WINNER_LEFT_ON_TABLE")
    runners_2pct = sum(1 for r in finalized if _f(r.get("post_max_pct")) >= 2.0)
    return {
        "ready": True,
        "n": n,
        "runner_2pct_rate_pct": round(100.0 * runners_2pct / n, 1),
        "winner_left_on_table": left_table,
        "winner_left_on_table_pct": round(100.0 * left_table / n, 1),
        "profiles": dict(profiles),
        "recent": finalized[-10:],
    }
