"""
Deep / light tripwire evaluations — CONSENSUS_CONT forensic when book is flat.
"""

from __future__ import annotations

import json
import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_LEDGER = _REPO / "data" / "live" / "trade_ledger.jsonl"
_OUT_DEEP = _REPO / "data" / "ops" / "tripwire_evaluation_latest.json"
_OUT_LIGHT = _REPO / "data" / "ops" / "tripwire_evaluation_light.json"


def _load_bybit_closes(*, hours: float = 48) -> list[dict[str, Any]]:
    if not _LEDGER.is_file():
        return []
    cut = time.time() - hours * 3600.0
    out: list[dict[str, Any]] = []
    for line in _LEDGER.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            t = json.loads(line)
        except json.JSONDecodeError:
            continue
        if str(t.get("exchange") or "").lower() != "bybit":
            continue
        ts = float(t.get("timestamp") or 0)
        if ts < cut:
            continue
        out.append(t)
    out.sort(key=lambda x: float(x.get("timestamp") or 0))
    return out


def _summarize_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {"trades": 0}
    pnls = [float(t.get("pnl") or 0) for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    stops = [
        t
        for t in trades
        if "STOP" in str(t.get("exit_reason") or "").upper()
        or str(t.get("status") or "").upper() == "STOPLOSS"
    ]
    by_pair: dict[str, float] = defaultdict(float)
    by_strategy: dict[str, float] = defaultdict(float)
    for t in trades:
        by_pair[str(t.get("pair") or "?")] += float(t.get("pnl") or 0)
        strat = str(t.get("strategy") or t.get("policy") or "UNKNOWN")
        by_strategy[strat] += float(t.get("pnl") or 0)
    worst_pairs = sorted(by_pair.items(), key=lambda x: x[1])[:8]
    return {
        "trades": len(trades),
        "pnl_quote": round(sum(pnls), 2),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(100.0 * len(wins) / len(pnls), 1) if pnls else 0.0,
        "avg_win": round(sum(wins) / len(wins), 2) if wins else 0.0,
        "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0.0,
        "hard_stops": len(stops),
        "hard_stop_pnl": round(sum(float(t.get("pnl") or 0) for t in stops), 2),
        "by_strategy": {k: round(v, 2) for k, v in sorted(by_strategy.items(), key=lambda x: x[1])},
        "worst_pairs": [{"pair": p, "pnl": round(v, 2)} for p, v in worst_pairs],
    }


def _recommendations(summary: dict[str, Any], *, deep: bool) -> list[str]:
    recs: list[str] = []
    cc = (summary.get("by_strategy") or {}).get("CONSENSUS_CONT")
    if isinstance(cc, (int, float)) and cc < -5:
        recs.append(
            "CONSENSUS_CONT negative expectancy — tighten entry in TRENDING_VOLATILE or reduce size."
        )
    if float(summary.get("avg_loss") or 0) < -0.5 and float(summary.get("avg_win") or 0) < 0.5:
        recs.append("Loss asymmetry: avg loss larger than avg win — review hard stop distance vs trail.")
    if int(summary.get("hard_stops") or 0) >= 5:
        recs.append(
            f"Cluster of {summary.get('hard_stops')} hard stops — consider circuit cooldown on CONSENSUS_CONT."
        )
    if deep:
        recs.append("Book flat after tripwire pause — manual review before resuming entries.")
    elif not recs:
        recs.append("Recovery watch: monitor 6h equity trend; no config change yet.")
    return recs


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    tmp.replace(path)


def run_deep_evaluation(*, tripwire: dict[str, Any] | None = None) -> dict[str, Any]:
    trades = _load_bybit_closes(hours=48)
    cc_trades = [
        t
        for t in trades
        if str(t.get("strategy") or t.get("policy") or "").upper() == "CONSENSUS_CONT"
    ]
    summary_all = _summarize_trades(trades)
    summary_cc = _summarize_trades(cc_trades)
    payload = {
        "kind": "deep",
        "generated_at": time.time(),
        "generated_at_iso": datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        "tripwire": tripwire or {},
        "window_hours": 48,
        "all_trades": summary_all,
        "consensus_cont": summary_cc,
        "recommendations": _recommendations(summary_cc, deep=True),
    }
    _write(_OUT_DEEP, payload)
    log.warning(
        "[TRIPWIRE_EVAL] deep complete trades=%s cc_pnl=%s hard_stops=%s",
        summary_all.get("trades"),
        summary_cc.get("pnl_quote"),
        summary_all.get("hard_stops"),
    )
    try:
        from core.ops.telegram_notifier import send_telegram_message

        send_telegram_message(
            "📋 Tripwire deep evaluation ready — "
            f"48h PnL {summary_all.get('pnl_quote'):+.2f} USDT, "
            f"CONSENSUS_CONT {summary_cc.get('pnl_quote'):+.2f}. "
            f"See data/ops/tripwire_evaluation_latest.json",
            critical=True,
        )
    except Exception:
        pass
    return payload


def run_light_evaluation(*, tripwire: dict[str, Any] | None = None) -> dict[str, Any]:
    trades = _load_bybit_closes(hours=12)
    summary = _summarize_trades(trades)
    payload = {
        "kind": "light",
        "generated_at": time.time(),
        "tripwire": tripwire or {},
        "window_hours": 12,
        "summary": summary,
        "recommendations": _recommendations(summary, deep=False),
    }
    _write(_OUT_LIGHT, payload)
    log.info("[TRIPWIRE_EVAL] light complete 12h pnl=%s", summary.get("pnl_quote"))
    return payload
