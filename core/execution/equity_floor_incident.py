"""Jun-2026 equity floor false breach — forced liquidation incident helpers."""

from __future__ import annotations

from typing import Any

# Closed via force_deadlock_exit during equity floor mass liquidation (2026-06-18 ~17:58–17:59).
EQUITY_FLOOR_INCIDENT_TRADE_IDS: frozenset[str] = frozenset(
    {
        "f4ade943",
        "686fb323",
        "c7870d06",
        "4d2dc23c",
        "a7424244",
        "f35a97d4",
        "3ee31ffe",
        "be49e996",
        "89cf4520",
        "6c3f5458",
        "e5c009a2",
        "f0b95f7b",
    }
)

EQUITY_FLOOR_INCIDENT_DAY = "2026-06-18"
EQUITY_FLOOR_INCIDENT_CLOSE_PREFIXES = (
    f"{EQUITY_FLOOR_INCIDENT_DAY} 17:58",
    f"{EQUITY_FLOOR_INCIDENT_DAY} 17:59",
)

SYSTEM_FAILURE_REASON = "equity_floor_forced_liquidation"


def is_equity_floor_forced_liquidation_trade(trade: dict[str, Any]) -> bool:
    """True for trades closed by the false equity-floor mass liquidation."""
    if not isinstance(trade, dict):
        return False
    if str(trade.get("incident_kind") or "") == SYSTEM_FAILURE_REASON:
        return True
    if str(trade.get("system_failure_reason") or "") == SYSTEM_FAILURE_REASON:
        return True
    tid = str(trade.get("trade_id") or trade.get("event_id") or trade.get("close_uuid") or "")
    if tid in EQUITY_FLOOR_INCIDENT_TRADE_IDS:
        return True
    reason = " ".join(
        str(trade.get(k) or "")
        for k in ("exit_reason", "exit_reason_raw", "reason")
    ).upper()
    if "EQUITY FLOOR" in reason or "EQUITY_FLOOR" in reason:
        return True
    closed = str(trade.get("closed_at_str") or trade.get("closed_at") or "")
    if any(closed.startswith(p) for p in EQUITY_FLOOR_INCIDENT_CLOSE_PREFIXES):
        if "DEADLOCK" in reason:
            return True
    return False


def tag_equity_floor_incident_trade(trade: dict[str, Any]) -> dict[str, Any]:
    """Return trade dict tagged as system failure (does not count toward history/stats)."""
    out = dict(trade)
    out["trade_outcome_class"] = "system_failure"
    out["system_failure_reason"] = SYSTEM_FAILURE_REASON
    out["counts_toward_strategy_learning"] = False
    out["incident_kind"] = SYSTEM_FAILURE_REASON
    out["counts_toward_live_stats"] = False
    if not str(out.get("exit_reason_note") or "").strip():
        out["exit_reason_note"] = (
            "Equity floor false breach (API stale MTM) — forced liquidation; not strategy PnL"
        )
    return out
