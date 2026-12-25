"""
Classify closed trades: clean bot execution vs system/exit failure vs excluded.

System failures must not inflate loss streaks or poison strategy learning (OPN, HBAR, etc.).
Applies to **all pairs** — not pair-specific.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

from typing import Any

import config

TRADE_OUTCOME_CLEAN = "clean"
TRADE_OUTCOME_SYSTEM_FAILURE = "system_failure"
TRADE_OUTCOME_EXCLUDED = "excluded"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _peak_min_frac() -> float:
    return float(
        getattr(config, "EXIT_INFRA_PEAK_MIN_PCT", 0)
        or getattr(config, "PROFIT_LOCK_TRIGGER", 0.012)
        or 0.012
    )


def _streak_exclude_enabled() -> bool:
    return bool(getattr(config, "EXIT_INFRA_EXCLUDE_FROM_STREAK", True))


def _stale_hold_minutes() -> float:
    return float(getattr(config, "EXIT_INFRA_STALE_HOLD_MINUTES", 1440) or 1440)


def _known_system_failure_ids() -> set[str]:
    raw = getattr(config, "KNOWN_SYSTEM_FAILURE_TRADE_IDS", None)
    if isinstance(raw, (set, frozenset)):
        return {str(x) for x in raw}
    if isinstance(raw, (list, tuple)):
        return {str(x) for x in raw}
    return set()


def _known_peak_pct(trade_id: str) -> float:
    """Historical peak override when MFE was not persisted (fraction, e.g. 0.0818)."""
    peaks = getattr(config, "KNOWN_TRADE_PEAK_PCT", None) or {}
    if not isinstance(peaks, dict):
        return 0.0
    raw = _f(peaks.get(trade_id))
    if raw <= 0:
        return 0.0
    return raw / 100.0 if raw > 1.0 else raw


def _peak_pct_points_to_frac(raw: float) -> float:
    """Convert stored peak field to profit fraction (0.0073 = 0.73%)."""
    v = _f(raw)
    if v <= 0:
        return 0.0
    # trades.jsonl stores mfe_pct / max_profit_pct as percent points (0.73 = 0.73%).
    if v <= 5.0:
        return v / 100.0
    return v / 100.0 if v > 1.0 else v


def peak_profit_frac_from_trade(trade: dict[str, Any]) -> float:
    """Best-effort peak profit as fraction from a closed-trade row."""
    tid = str(trade.get("trade_id") or "")
    known = _known_peak_pct(tid)
    if known > 0:
        return known
    for key in ("mfe_pct", "max_profit_pct"):
        pts = _f(trade.get(key))
        if pts > 0:
            return _peak_pct_points_to_frac(pts)
    raw = _f(trade.get("peak_profit_pct"))
    if raw > 0:
        # Position.peak_profit_pct at close time is already a fraction.
        if raw > 1.0:
            return raw / 100.0
        return raw
    return 0.0


def _is_accounting_corruption_trade(trade: dict[str, Any]) -> bool:
    """Flat-price MANUAL_OVERRIDE with large booked PnL — ledger corruption, not market loss."""
    reason = str(trade.get("exit_reason") or trade.get("reason") or "").upper()
    if "MANUAL_OVERRIDE" not in reason:
        return False
    ep = _f(trade.get("entry_price"))
    xp = _f(trade.get("exit_price"))
    if ep <= 0 or xp <= 0:
        return False
    flat = abs(xp - ep) / ep < 0.003
    if not flat:
        return False
    pnl = abs(
        _f(trade.get("realized_pnl_quote") or trade.get("realized_pnl_idr") or trade.get("pnl"))
    )
    return pnl >= float(getattr(config, "ACCOUNTING_CORRUPTION_MIN_PNL", 5.0) or 5.0)


def is_reconciliation_phantom_trade(trade: dict[str, Any]) -> bool:
    """
    Wallet-reconcile / recovery rows that must not affect realized PnL or win rate.

    Lessons from Jun 2026 incident: ``recv_*``, ``MANUAL_OVERRIDE``, and ``excluded``
    closes with bogus ``pnl_idr`` inflated dashboard losses by hundreds of USDT.
    """
    if not isinstance(trade, dict):
        return False
    if str(trade.get("trade_outcome_class") or "").lower() == TRADE_OUTCOME_EXCLUDED:
        return True
    if trade.get("counts_toward_strategy_learning") is False:
        return True
    return _is_excluded_trade(trade)


def _is_excluded_trade(trade: dict[str, Any]) -> bool:
    tid = str(trade.get("trade_id") or "")
    if tid.startswith("recv_"):
        return True
    if tid.startswith("bybit_"):
        return True
    if _is_accounting_corruption_trade(trade):
        return True
    strat = str(trade.get("strategy") or trade.get("strategy_name") or "").upper()
    if strat in ("EXCHANGE_RECOVERY", "EXCHANGE_RECONCILE"):
        return True
    src = str(trade.get("source") or "").upper()
    if "SHADOW" in src:
        return True
    los = str(trade.get("live_or_shadow") or "").lower()
    if los == "shadow":
        return True
    if str(trade.get("strategy") or trade.get("strategy_name") or "").upper() in (
        "TEST",
        "TESTHERMES",
        "DUMMY",
    ):
        return True
    _pair = str(trade.get("pair") or "").upper()
    if any(_k in _pair for _k in ("TEST", "MAETEST", "DUMMY", "SAMPLE")):
        return True
    _tid = str(trade.get("trade_id") or trade.get("trade_uuid") or "").upper()
    if any(_k in _tid for _k in ("TESTP", "MAETEST", "TESTHERMES")):
        return True
    return False


def _system_failure_reason(
    *,
    reason: str = "",
    pnl: float = 0,
    peak_profit_pct: float = 0,
    hold_minutes: float = 0,
    trade_id: str = "",
    trade: dict[str, Any] | None = None,
) -> str:
    """Return non-empty reason tag when this close is a system/exit failure."""
    if trade is not None:
        try:
            from core.execution.equity_floor_incident import (
                is_equity_floor_forced_liquidation_trade,
            )

            if is_equity_floor_forced_liquidation_trade(trade):
                return "equity_floor_forced_liquidation"
        except Exception:
            pass
    if trade_id and trade_id in _known_system_failure_ids():
        return "known_historical_failure"
    u = (reason or "").upper()
    if "EQUITY FLOOR" in u or "EQUITY_FLOOR" in u:
        return "equity_floor_forced_liquidation"
    if "MANUAL_OVERRIDE" in u:
        return "manual_override"
    if any(k in u for k in ("EXIT_FAILED", "170131", "INSUFFICIENT")):
        return "exit_failed"
    if bool(getattr(config, "EXIT_INFRA_PEAK_GIVEBACK_AS_FAILURE", False)):
        peak = _f(peak_profit_pct)
        if peak > 1.0:
            peak = peak / 100.0
        peak_min = _peak_min_frac()
        if _f(pnl) < 0 and peak >= peak_min:
            if "STOP LOSS" in u or "TRAILING" in u or "PROFIT LOCK" in u:
                return "peak_giveback"
            if peak >= peak_min:
                return "peak_giveback_unrecorded"
    if _f(pnl) < 0 and _f(hold_minutes) >= _stale_hold_minutes():
        if "PQS" in u or "QUALITY" in u or "POSITION QUALITY" in u:
            return "stale_monitor_pqs_exit"
    return ""


def is_exit_infrastructure_loss(
    *,
    reason: str = "",
    pnl: float = 0,
    peak_profit_pct: float = 0,
    hold_minutes: float = 0,
    trade_id: str = "",
) -> bool:
    """
    True when the position was materially in profit but closed red — exit path fault,
    or when monitoring/exit infrastructure failed (long-hold PQS decay, manual rescue).

    Screening/signal quality is not implicated; do not tighten global entry gates.
    """
    if not _streak_exclude_enabled():
        return False
    if _f(pnl) >= 0 and "MANUAL_OVERRIDE" not in (reason or "").upper():
        if trade_id not in _known_system_failure_ids():
            return False
    return bool(
        _system_failure_reason(
            reason=reason,
            pnl=pnl,
            peak_profit_pct=peak_profit_pct,
            hold_minutes=hold_minutes,
            trade_id=trade_id,
        )
    )


def is_exit_infrastructure_trade_record(trade: dict[str, Any]) -> bool:
    """Backward-compatible alias — True for system_failure trades affecting streak."""
    return is_system_failure_trade_record(trade)


def is_system_failure_trade_record(trade: dict[str, Any]) -> bool:
    if _is_excluded_trade(trade):
        return False
    pnl = _f(trade.get("realized_pnl_quote") or trade.get("pnl_quote") or trade.get("pnl"))
    if pnl == 0:
        pnl_pct = _f(trade.get("pnl_pct"))
        if pnl_pct < 0:
            pnl = -1.0
    return is_exit_infrastructure_loss(
        reason=str(trade.get("exit_reason") or trade.get("reason") or ""),
        pnl=pnl,
        peak_profit_pct=peak_profit_frac_from_trade(trade),
        hold_minutes=_f(trade.get("hold_minutes") or trade.get("duration_minutes")),
        trade_id=str(trade.get("trade_id") or ""),
    )


def classify_trade_outcome(trade: dict[str, Any]) -> dict[str, Any]:
    """
    Two-book classification for closed trades.

    Returns:
      trade_outcome_class: clean | system_failure | excluded
      system_failure_reason: str (empty when not system_failure)
      counts_toward_strategy_learning: bool
    """
    try:
        from core.execution.equity_floor_incident import (
            is_equity_floor_forced_liquidation_trade,
        )

        if is_equity_floor_forced_liquidation_trade(trade):
            return {
                "trade_outcome_class": TRADE_OUTCOME_SYSTEM_FAILURE,
                "system_failure_reason": "equity_floor_forced_liquidation",
                "counts_toward_strategy_learning": False,
            }
    except Exception:
        pass
    if _is_excluded_trade(trade):
        return {
            "trade_outcome_class": TRADE_OUTCOME_EXCLUDED,
            "system_failure_reason": "",
            "counts_toward_strategy_learning": False,
        }
    pnl = _f(trade.get("realized_pnl_quote") or trade.get("pnl_quote") or trade.get("pnl"))
    if pnl == 0:
        pnl_pct = _f(trade.get("pnl_pct"))
        if pnl_pct < 0:
            pnl = -1.0
    reason = str(trade.get("exit_reason") or trade.get("reason") or "")
    peak = peak_profit_frac_from_trade(trade)
    hold = _f(trade.get("hold_minutes") or trade.get("duration_minutes"))
    tid = str(trade.get("trade_id") or "")
    sf_reason = _system_failure_reason(
        reason=reason,
        pnl=pnl,
        peak_profit_pct=peak,
        hold_minutes=hold,
        trade_id=tid,
        trade=trade,
    )
    if sf_reason:
        return {
            "trade_outcome_class": TRADE_OUTCOME_SYSTEM_FAILURE,
            "system_failure_reason": sf_reason,
            "counts_toward_strategy_learning": False,
        }
    return {
        "trade_outcome_class": TRADE_OUTCOME_CLEAN,
        "system_failure_reason": "",
        "counts_toward_strategy_learning": True,
    }


def counts_toward_strategy_learning(trade: dict[str, Any]) -> bool:
    """True only for clean bot trades that should shape adaptive gates."""
    return bool(classify_trade_outcome(trade).get("counts_toward_strategy_learning"))


def counts_toward_quality_memory(trade: dict[str, Any]) -> bool:
    """
    True for trades that should shape pair expectancy memory (not strategy playbook).

    Includes clean closes and exit-infrastructure givebacks so realized losses
    affect pair memory even when excluded from strategy learning.
    """
    oc = classify_trade_outcome(trade)
    if oc.get("trade_outcome_class") == TRADE_OUTCOME_EXCLUDED:
        return False
    if oc.get("counts_toward_strategy_learning"):
        return True
    reason = str(oc.get("system_failure_reason") or trade.get("system_failure_reason") or "")
    return reason in ("peak_giveback", "peak_giveback_unrecorded")


def classify_position_close(pos: Any) -> dict[str, Any]:
    """Classify from an open Position object at close time."""
    entry = _f(getattr(pos, "entry_price", 0))
    exit_p = _f(getattr(pos, "exit_price", 0))
    pnl = _f(getattr(pos, "pnl", 0))
    opened = _f(getattr(pos, "opened_at", 0))
    closed = _f(getattr(pos, "closed_at", 0)) or 0.0
    hold = (closed - opened) / 60.0 if closed > opened else 0.0
    if hold <= 0:
        hold = _f(getattr(pos, "hold_minutes", 0))
    peak = _f(getattr(pos, "peak_profit_pct", 0) or getattr(pos, "max_profit_pct", 0))
    if peak > 1.0:
        peak = peak / 100.0
    if di_perpetual(pos):
        # 25 Okt 2026: apply_fees_to_position memakai rumus LONG dan MENIMPA pos.pnl -> short rugi tercatat menang
        # (HYPE TESIS BATAL -72,56 -> +62,51 di riwayat/pelajaran). Short: pakai PnL bersih mesin live / angka Bybit, pos tidak diubah.
        _bursa = getattr(pos, "pnl_bursa", None)
        pnl = _f(_bursa) if _bursa is not None else pnl
        qty = _f(getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0))
        if entry > 0 and qty > 0:
            pnl_pct = pnl / (entry * qty) * 100.0
        else:
            pnl_pct = ((entry - exit_p) / entry * 100.0) if entry > 0 else 0.0
    else:
        from core.exchange.bybit_fee import apply_fees_to_position

        fee_bd = apply_fees_to_position(pos)
        pnl = float(fee_bd.get("pnl_quote") or pnl)
        pnl_pct = float(fee_bd.get("pnl_pct_net") or 0.0)
        if pnl_pct == 0.0 and entry > 0:
            pnl_pct = ((exit_p / entry) - 1) * 100
    trade = {
        "trade_id": str(getattr(pos, "id", "") or ""),
        "pair": str(getattr(pos, "pair", "") or ""),
        "strategy": str(getattr(pos, "strategy_name", "") or getattr(pos, "strategy_type", "")),
        "exit_reason": str(getattr(pos, "exit_reason", "") or ""),
        "pnl_quote": pnl,
        "pnl_pct": pnl_pct,
        "hold_minutes": hold,
        "peak_profit_pct": peak,
        "max_profit_pct": peak * 100.0 if peak > 0 else 0.0,
        "mfe_pct": _f(getattr(pos, "max_profit_pct", 0) or getattr(pos, "mfe_pct", 0)),
        "live_or_shadow": str(getattr(pos, "position_type", "live") or "live"),
    }
    return classify_trade_outcome(trade)


def apply_outcome_tags(trade: dict[str, Any]) -> dict[str, Any]:
    """Mutate/copy trade dict with outcome classification fields."""
    tags = classify_trade_outcome(trade)
    out = dict(trade)
    out.update(tags)
    return out
