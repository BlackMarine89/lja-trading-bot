"""
EXECUTION_GATE_FORENSIC_V1 — decompose EXECUTION_GATE into specific blockers.

Maps decision trace fields to canonical tags:
  live_score, vol_gate, rr_guard, atr_limit, spread, liquidity_preflight,
  exposure_floor, edge_gate, exec_confidence, btc_regime, adaptive_reject, ...
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

# Canonical tags surfaced in forensic output.
EXEC_GATE_TAGS = (
    "live_score",
    "mq_soft",
    "conf_soft",
    "cont_soft",
    "vol_gate",
    "atr_limit",
    "rr_guard",
    "spread",
    "liquidity_preflight",
    "exposure_floor",
    "edge_gate",
    "exec_confidence",
    "btc_regime",
    "fear_tier_c",
    "adaptive_reject",
    "post_predictive",
    "speculative_denied",
    "risk_manager",
    "live_tier",
    "cap_block",
)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _tag_from_reason(raw: str) -> list[str]:
    r = str(raw or "").strip().upper()
    if not r:
        return []
    tags: list[str] = []
    if "LIVE_SCORE" in r or "LIVE_TIER" in r:
        tags.append("live_score" if "TIER" not in r else "live_tier")
    if "EXPOSURE" in r:
        tags.append("exposure_floor")
    if "LIQUIDITY" in r or "DEPLOY_LIQ" in r or "SPREAD" in r:
        tags.append("liquidity_preflight")
    if r == "EDGE_BELOW_REQUIRED" or "EDGE_BELOW" in r:
        tags.append("edge_gate")
    if "RISK_" in r:
        tags.append("risk_manager")
    if "VOL" in r and "GATE" in r:
        tags.append("vol_gate")
    if "ATR" in r:
        tags.append("atr_limit")
    if "RR" in r:
        tags.append("rr_guard")
    if "BTC" in r and "BEAR" in r:
        tags.append("btc_regime")
    if "EXEC_CONF" in r or "CONF_BELOW" in r:
        tags.append("exec_confidence")
    if "STRESS" in r or "FEAR" in r or "TIER_C" in r:
        tags.append("fear_tier_c")
    if "SPECULATIVE" in r:
        tags.append("speculative_denied")
    if "HARD_VETO" in r or "POST_" in r or "PREDICTIVE" in r:
        tags.append("post_predictive")
    if "ADAPTIVE" in r:
        tags.append("adaptive_reject")
    if "CAP" in r or "COMPRESSION" in r:
        tags.append("cap_block")
    return tags


def _tags_from_adaptive(adj: dict[str, Any]) -> list[str]:
    if not adj:
        return []
    tags: list[str] = []
    br = str(adj.get("block_reason") or "")
    tags.extend(_tag_from_reason(br))
    if adj.get("hard_reject") and not tags:
        tags.append("adaptive_reject")
    tier = str(adj.get("execution_tier") or "").upper()
    if tier == "D" and adj.get("hard_reject"):
        tags.append("exec_confidence")
    return tags


def _tags_from_live_score(lsg: dict[str, Any]) -> list[str]:
    if not lsg or lsg.get("skipped"):
        return []
    if lsg.get("live_score_pass"):
        return []
    tags = ["live_score"]
    for hint in lsg.get("live_score_fail_reasons") or lsg.get("live_score_soft_hints") or []:
        h = str(hint).strip().lower()
        if h in ("mq_soft", "conf_soft", "cont_soft"):
            tags.append(h)
    return tags


def diagnose_execution_gate_blocks(
    trace: dict[str, Any] | None,
    *,
    signal: Any = None,
    entry_analysis: dict[str, Any] | None = None,
) -> list[str]:
    """
    Return ordered unique blocker tags for a pair that failed execution gate.
    Works post-hoc on decision trace (live or replay).
    """
    dt = trace or {}
    ea = entry_analysis or {}
    blocks: list[str] = []

    if dt.get("execution_gate_blocks"):
        blocks.extend(str(x) for x in dt["execution_gate_blocks"] if x)

    reason = str(dt.get("reject_reason") or "")
    dom = str(dt.get("dominant_reject") or "")
    layer = str(dt.get("reject_layer") or "")

    for src in (reason, dom, layer):
        for t in _tag_from_reason(src):
            if t not in blocks:
                blocks.append(t)

    blocks.extend(t for t in _tags_from_live_score(dt.get("live_score_gate") or {}) if t not in blocks)
    blocks.extend(t for t in _tags_from_adaptive(dt.get("adaptive_execution") or {}) if t not in blocks)

    spec = dt.get("speculative_execution") or {}
    if spec and not spec.get("speculative_allowed"):
        br = str(spec.get("deny_reason") or spec.get("dominant_penalty") or "")
        for t in _tag_from_reason(br):
            if t not in blocks:
                blocks.append(t)
        if not blocks:
            blocks.append("speculative_denied")

    detail = str(dt.get("live_score_block_detail") or "")
    for t in _tag_from_reason(detail):
        if t not in blocks:
            blocks.append(t)

    # Signal-level guards (RR / vol) when signal exists but gate failed.
    if signal is not None:
        try:
            entry = _f(getattr(signal, "entry", 0))
            sl = _f(getattr(signal, "stop_loss", 0))
            tp = _f(getattr(signal, "take_profit", 0))
            if entry > 0 and sl > 0 and tp > entry:
                rr = (tp - entry) / max(entry - sl, 1e-9)
                min_rr = _f(getattr(__import__("config"), "MIN_RISK_REWARD"), 2.0)
                strat = str(getattr(signal, "strategy_name", "") or "").upper()
                if strat == "CONSENSUS_CONT":
                    try:
                        from core.intelligence.consensus_signal_fallback import (
                            consensus_fallback_min_rr,
                        )

                        min_rr = _f(consensus_fallback_min_rr(), 1.35)
                    except Exception:
                        min_rr = _f(
                            getattr(__import__("config"), "CONSENSUS_FALLBACK_MIN_RR", 1.35),
                            1.35,
                        )
                if rr + 1e-9 < min_rr and "rr_guard" not in blocks:
                    blocks.append("rr_guard")
        except Exception:
            pass

    ea_reason = str(ea.get("reason") or "")
    if ea_reason == "below_threshold" and "edge_gate" not in blocks:
        blocks.append("edge_gate")

    # Dedupe preserving order.
    seen: set[str] = set()
    out: list[str] = []
    for b in blocks:
        if b and b not in seen:
            seen.add(b)
            out.append(b)
    return out


def attach_execution_gate_forensic(trace: dict[str, Any]) -> dict[str, Any]:
    """Populate trace['execution_gate_blocks'] when execution is blocked."""
    if trace.get("execution_allowed") or trace.get("live_allow"):
        trace["execution_gate_blocks"] = []
        return trace
    blocks = diagnose_execution_gate_blocks(trace)
    trace["execution_gate_blocks"] = blocks
    if blocks:
        log.info(
            "[EXEC_GATE_FORENSIC] pair=%s blocked_by=%s reason=%s",
            trace.get("pair"),
            ",".join(blocks),
            trace.get("reject_reason"),
        )
    return trace


def format_execution_gate_forensic(
    pair: str,
    trace: dict[str, Any] | None,
    *,
    signal: Any = None,
    entry_analysis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured row for EXECUTION_GATE_FORENSIC_V1."""
    dt = trace or {}
    blocks = diagnose_execution_gate_blocks(trace, signal=signal, entry_analysis=entry_analysis)
    return {
        "pair": str(pair or dt.get("pair") or "").upper(),
        "consensus": round(_f(dt.get("consensus_score")), 1),
        "edge": round(_f(dt.get("final_edge_score")), 3),
        "live_score": round(_f(dt.get("final_live_score")), 2),
        "live_threshold": round(_f(dt.get("live_score_threshold")), 2),
        "execution_tier": str(dt.get("execution_tier") or ""),
        "blocked_by": blocks,
        "reject_reason": str(dt.get("reject_reason") or ""),
        "dominant_reject": str(dt.get("dominant_reject") or ""),
    }


def format_blocked_by_lines(rows: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for r in rows:
        blocks = list(r.get("blocked_by") or [])
        if not blocks:
            blocks = _tag_from_reason(
                str(r.get("reject_detail") or r.get("reject_reason") or r.get("dominant_reject") or "")
            )
        if not blocks:
            blocks = ["unknown_gate"]
        blk = "\n  ".join(f"- {b}" for b in blocks)
        lines.append(
            f"{r.get('pair','?'):14s} consensus={r.get('consensus', 0):.1f} "
            f"edge={r.get('edge', 0):.3f} live={r.get('live_score', 0):.2f}/"
            f"{r.get('live_threshold', r.get('live_score', 0)):.2f}\n"
            f"  blocked_by:\n  {blk}"
        )
    return "\n\n".join(lines)
