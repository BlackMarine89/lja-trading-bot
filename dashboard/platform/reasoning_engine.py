"""
AI Reasoning Engine — human-readable explanations for trading decisions.

Actions: ENTRY, EXIT, REJECT, HOLD, RISK_REDUCTION, RISK_INCREASE
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from dashboard.data_bridge import (
    _read_json,
    build_market_conviction_panel,
    build_sector_rotation,
    build_state_enriched,
    build_trades_enriched,
)

_REPO = Path(__file__).resolve().parents[2]
_TRACES = _REPO / "data" / "decision_traces"
_RUNTIME = _REPO / "data" / "live" / "runtime_state.json"


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _pair_trace_file(pair: str) -> Path:
    safe = str(pair or "").replace("/", "_").upper()
    return _TRACES / f"{safe}.json"


def load_decision_trace(pair: str) -> dict[str, Any]:
    fp = _pair_trace_file(pair)
    if fp.is_file():
        return _read_json(fp)
    return {}


def _sector_rank(sector: str, rotation: dict[str, Any]) -> int | None:
    top = rotation.get("top_sectors") if isinstance(rotation.get("top_sectors"), list) else []
    for i, s in enumerate(top, start=1):
        if str(s).upper() == sector.upper():
            return i
    strengths = rotation.get("strength_by_sector") if isinstance(rotation.get("strength_by_sector"), dict) else {}
    if not strengths:
        return None
    ordered = sorted(strengths.items(), key=lambda kv: _f(kv[1]), reverse=True)
    for i, (name, _) in enumerate(ordered, start=1):
        if str(name).upper() == sector.upper():
            return i
    return None


def _format_reasoning(lines: list[str]) -> str:
    return "\n".join(f"• {ln}" for ln in lines if ln)


def explain_from_trace(
    trace: dict[str, Any],
    *,
    sector: str = "",
    conviction_score: float = 50.0,
    ml_confidence: float | None = None,
) -> dict[str, Any]:
    pair = str(trace.get("pair") or "")
    edge = _f(trace.get("final_edge_score") or trace.get("edge_confidence"))
    score = round(edge * 100.0, 1)
    grade = str(trace.get("trade_grade") or "")
    allowed = bool(trace.get("execution_allowed"))
    reject = str(trace.get("reject_reason") or "").strip()
    structure = str(trace.get("structure_state") or "")
    trap = _f(trace.get("trap_probability"))
    spread_snap = trace.get("structure_snapshot") if isinstance(trace.get("structure_snapshot"), dict) else {}
    spread = _f(spread_snap.get("spread_pct") or spread_snap.get("spread"))

    lines: list[str] = []
    if sector:
        lines.append(f"Sector: {sector}.")
    if structure:
        lines.append(f"Market structure: {structure}.")
    if grade and grade != "REJECT":
        lines.append(f"Trade grade: {grade}.")
    if trap > 0:
        lines.append(f"Trap probability: {trap * 100:.0f}%.")
    if spread > 0:
        lines.append(f"Spread: {spread * 100:.3f}%.")
    lines.append(f"Market conviction score: {conviction_score:.0f}.")
    if ml_confidence is not None:
        lines.append(f"ML confidence: {ml_confidence * 100:.0f}%.")

    if allowed and not reject:
        action = "ENTRY"
        decision = "APPROVED"
        title = "ENTRY APPROVED"
        lines.append("Expected reward/risk ratio acceptable.")
    elif reject:
        action = "REJECT"
        decision = "REJECTED"
        title = "ENTRY REJECTED"
        lines.append(f"Reject layer: {trace.get('reject_layer') or 'gate'}.")
        lines.append(f"Reason: {reject}.")
        if trap >= 0.4:
            lines.append("Trap risk elevated.")
        if conviction_score < 45:
            lines.append("Market conviction deteriorating.")
        lines.append("Expected edge insufficient.")
    else:
        action = "HOLD"
        decision = "HOLD"
        title = "HOLD"
        lines.append("No new entry — monitoring conditions.")

    return {
        "action": action,
        "title": title,
        "asset": pair,
        "score": score,
        "reasoning": lines,
        "reasoning_text": _format_reasoning(lines),
        "decision": decision,
        "ts": _f(trace.get("ts"), time.time()),
    }


def explain_exit(position: dict[str, Any], exit_reason: str = "") -> dict[str, Any]:
    pair = str(position.get("pair") or "")
    pnl = _f(position.get("pnl_pct"))
    peak = _f(position.get("peak_profit_pct"))
    reason = exit_reason or str(position.get("exit_reason") or "EXIT")
    lines = [
        f"Exit trigger: {reason}.",
        f"Realized move: {pnl:+.2f}%.",
    ]
    if peak > 0:
        lines.append(f"Peak profit before exit: {peak:+.2f}%.")
        capture = (pnl / peak * 100.0) if peak > 0 else 0.0
        lines.append(f"MFE capture: {capture:.0f}%.")
    if position.get("trailing_active"):
        lines.append("Trailing stop was active.")
    return {
        "action": "EXIT",
        "title": "EXIT",
        "asset": pair,
        "score": round(abs(pnl), 1),
        "reasoning": lines,
        "reasoning_text": _format_reasoning(lines),
        "decision": reason.upper(),
        "ts": time.time(),
    }


def explain_risk_change(
  *,
    pair: str,
    direction: str,
    old_mult: float,
    new_mult: float,
    reason: str,
) -> dict[str, Any]:
    action = "RISK_INCREASE" if new_mult > old_mult else "RISK_REDUCTION"
    lines = [
        f"Position size multiplier: {old_mult:.2f} → {new_mult:.2f}.",
        reason or "Risk engine adjustment.",
    ]
    return {
        "action": action,
        "title": action.replace("_", " "),
        "asset": pair,
        "score": round(new_mult * 100.0, 1),
        "reasoning": lines,
        "reasoning_text": _format_reasoning(lines),
        "decision": direction.upper(),
        "ts": time.time(),
    }


def build_decision_feed(*, limit: int = 25) -> dict[str, Any]:
    conviction = build_market_conviction_panel()
    rotation = build_sector_rotation()
    conv_score = _f(conviction.get("market_conviction_score"), 50.0)
    state = build_state_enriched()
    trades = build_trades_enriched()
    runtime = _read_json(_RUNTIME)

    feed: list[dict[str, Any]] = []

    hb = runtime.get("last_decision") if isinstance(runtime.get("last_decision"), dict) else {}
    if hb.get("pair"):
        trace = load_decision_trace(str(hb.get("pair")))
        if not trace:
            trace = {"pair": hb.get("pair"), **hb}
        sec = str(hb.get("sector") or trace.get("sector") or "")
        feed.append(
            explain_from_trace(
                trace,
                sector=sec,
                conviction_score=conv_score,
                ml_confidence=_f(hb.get("ml_confidence") or trace.get("predictive_confidence")) or None,
            )
        )

    for pos in (state.get("positions") or [])[:8]:
        if not isinstance(pos, dict):
            continue
        pair = str(pos.get("pair") or "")
        trace = load_decision_trace(pair)
        sec = str(pos.get("sector") or "")
        rank = _sector_rank(sec, rotation)
        item = explain_from_trace(trace or {"pair": pair, "execution_allowed": True}, sector=sec, conviction_score=conv_score)
        if rank:
            item["reasoning"].insert(0, f"{sec} sector currently ranks #{rank}.")
            item["reasoning_text"] = _format_reasoning(item["reasoning"])
        item["action"] = "HOLD"
        item["title"] = "POSITION HOLD"
        item["decision"] = str(pos.get("last_pqs_state") or "MONITORING")
        feed.append(item)

    closed = trades.get("closed") if isinstance(trades.get("closed"), list) else trades.get("trades")
    if isinstance(closed, list):
        for t in closed[:5]:
            if not isinstance(t, dict):
                continue
            feed.append(explain_exit(t, str(t.get("exit_reason") or "")))

    pos_mult = _f(conviction.get("position_size_mult"), 1.0)
    if pos_mult != 1.0:
        feed.append(
            explain_risk_change(
                pair="PORTFOLIO",
                direction="portfolio",
                old_mult=1.0,
                new_mult=pos_mult,
                reason=str(conviction.get("capital_deploy_recommendation") or "Market conviction throttle."),
            )
        )

    feed.sort(key=lambda x: _f(x.get("ts")), reverse=True)
    return {
        "enabled": True,
        "decisions": feed[:limit],
        "count": len(feed[:limit]),
        "updated_at": time.time(),
    }


def explain_pair(pair: str) -> dict[str, Any]:
    conviction = build_market_conviction_panel()
    rotation = build_sector_rotation()
    trace = load_decision_trace(pair)
    if not trace:
        return {"enabled": False, "error": "no_trace", "pair": pair}
    sec = ""
    try:
        from core.sector_map import resolve_sector

        sec = resolve_sector(pair)
    except Exception:
        pass
    rank = _sector_rank(sec, rotation)
    out = explain_from_trace(
        trace,
        sector=sec,
        conviction_score=_f(conviction.get("market_conviction_score"), 50.0),
        ml_confidence=_f(trace.get("predictive_confidence")) or None,
    )
    if rank:
        out["reasoning"].insert(0, f"{sec} sector currently ranks #{rank}.")
        out["reasoning_text"] = _format_reasoning(out["reasoning"])
    out["sector_rank"] = rank
    return {"enabled": True, **out}
