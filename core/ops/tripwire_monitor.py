"""
Conditional entry pause tripwires — monitor-only exits stay active.

Pauses **new entries only** when risk tripwires fire and recovery is not detected.
Open positions exit naturally via the normal monitor path. Deep evaluation runs
once all tripwires were active, entries are paused, and the book is flat.
"""

from __future__ import annotations

import csv
import json
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "ops" / "tripwire_state.json"
_EQUITY_CSV = Path(__file__).resolve().parents[2] / "data" / "equity_curve.csv"
_LEDGER_PATH = Path(__file__).resolve().parents[2] / "data" / "live" / "trade_ledger.jsonl"
_DAILY_SUMMARY_PATH = Path(__file__).resolve().parents[2] / "data" / "daily_summary.json"


def _enabled() -> bool:
    return bool(getattr(config, "TRIPWIRE_MONITOR_ENABLED", True))


def _cfg_float(name: str, default: float) -> float:
    try:
        return float(getattr(config, name, default) or default)
    except (TypeError, ValueError):
        return default


def _cfg_int(name: str, default: int) -> int:
    try:
        return int(getattr(config, name, default) or default)
    except (TypeError, ValueError):
        return default


def _load_state() -> dict[str, Any]:
    if not _STATE_PATH.is_file():
        return {}
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.time()
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")
    tmp.replace(_STATE_PATH)


def _equity_rolling_delta(hours: float) -> float | None:
    if not _EQUITY_CSV.is_file():
        return None
    cut = (datetime.now() - timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")
    rows: list[tuple[str, float]] = []
    try:
        with open(_EQUITY_CSV, encoding="utf-8") as f:
            for row in csv.DictReader(f):
                ts = str(row.get("timestamp") or "")
                if ts >= cut:
                    rows.append((ts, float(row.get("equity") or 0)))
    except (OSError, ValueError, TypeError):
        return None
    if len(rows) < 2:
        return None
    return rows[-1][1] - rows[0][1]


def _hard_stops_today(*, exchange: str = "bybit") -> int:
    if not _LEDGER_PATH.is_file():
        return 0
    today = datetime.now().date()
    count = 0
    try:
        for line in _LEDGER_PATH.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            t = json.loads(line)
            if str(t.get("exchange") or "").lower() != exchange.lower():
                continue
            ts = float(t.get("timestamp") or 0)
            if datetime.fromtimestamp(ts).date() != today:
                continue
            reason = str(t.get("exit_reason") or "").upper()
            status = str(t.get("status") or "").upper()
            if "STOP" in reason or status == "STOPLOSS":
                count += 1
    except (OSError, json.JSONDecodeError, ValueError, TypeError):
        return 0
    return count


def _consecutive_bad_days(threshold_quote: float) -> int:
    """Count trailing calendar days with portfolio PnL below threshold."""
    try:
        from core.recovery.trade_memory import compute_daily_summary
    except Exception:
        return 0
    bad = 0
    for offset in range(0, 7):
        day = datetime.now().date() - timedelta(days=offset)
        try:
            snap = compute_daily_summary(for_date=day)
        except Exception:
            break
        pnl = float(snap.get("total_pnl_quote") or 0)
        trades = int(snap.get("total_trades") or 0)
        if trades <= 0 and offset > 0:
            break
        if trades > 0 and pnl <= threshold_quote:
            bad += 1
        elif offset == 0 and trades > 0 and pnl > threshold_quote:
            break
        elif offset > 0:
            break
    return bad


def _today_pnl_quote() -> float:
    if _DAILY_SUMMARY_PATH.is_file():
        try:
            raw = json.loads(_DAILY_SUMMARY_PATH.read_text(encoding="utf-8"))
            if str(raw.get("date") or "") == datetime.now().strftime("%Y-%m-%d"):
                return float(raw.get("total_pnl_quote") or 0)
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            pass
    return 0.0


def _collect_signals(*, equity: float, net_capital: float) -> dict[str, Any]:
    equity_floor = _cfg_float("TRIPWIRE_EQUITY_FLOOR", 1030.0)
    dd_pct_limit = _cfg_float("TRIPWIRE_DD_PCT", 5.0)
    hard_stop_limit = _cfg_int("TRIPWIRE_HARD_STOPS_DAY", 8)
    drop_6h_limit = _cfg_float("TRIPWIRE_6H_DROP", 10.0)
    bad_day_pnl = _cfg_float("TRIPWIRE_BAD_DAY_PNL", -10.0)
    bad_days_need = _cfg_int("TRIPWIRE_CONSECUTIVE_BAD_DAYS", 2)

    dd_pct = ((equity - net_capital) / net_capital * 100.0) if net_capital > 0 else 0.0
    hard_stops = _hard_stops_today()
    delta_6h = _equity_rolling_delta(6.0)
    today_pnl = _today_pnl_quote()
    bad_days = _consecutive_bad_days(bad_day_pnl)

    triggers: dict[str, bool] = {
        "equity_floor": equity > 0 and equity <= equity_floor,
        "drawdown_pct": dd_pct <= -dd_pct_limit,
        "hard_stops_day": hard_stops >= hard_stop_limit,
        "equity_drop_6h": delta_6h is not None and delta_6h <= -drop_6h_limit,
        "consecutive_bad_days": bad_days >= bad_days_need,
    }
    recovery_equity = _cfg_float("TRIPWIRE_RECOVERY_EQUITY", 1045.0)
    recovery_6h_gain = _cfg_float("TRIPWIRE_RECOVERY_6H_GAIN", 5.0)
    recovery_today_pnl = _cfg_float("TRIPWIRE_RECOVERY_TODAY_PNL", 0.0)

    recovery: dict[str, bool] = {
        "equity_above": equity >= recovery_equity,
        "gain_6h": delta_6h is not None and delta_6h >= recovery_6h_gain,
        "today_pnl_positive": today_pnl >= recovery_today_pnl,
    }
    return {
        "equity": round(equity, 2),
        "net_capital": round(net_capital, 2),
        "dd_pct": round(dd_pct, 3),
        "hard_stops_today": hard_stops,
        "delta_6h": round(delta_6h, 2) if delta_6h is not None else None,
        "today_pnl_quote": round(today_pnl, 2),
        "consecutive_bad_days": bad_days,
        "triggers": triggers,
        "trigger_count": sum(1 for v in triggers.values() if v),
        "recovery": recovery,
        "recovery_active": any(recovery.values()),
    }


def _entry_pause_triggers() -> frozenset[str]:
    raw = str(getattr(config, "TRIPWIRE_ENTRY_PAUSE_TRIGGERS", "equity_floor,drawdown_pct") or "")
    parts = {x.strip() for x in raw.replace(";", ",").split(",") if x.strip()}
    return frozenset(parts) if parts else frozenset({"equity_floor", "drawdown_pct"})


def _should_pause_entries(signals: dict[str, Any]) -> tuple[bool, str]:
    if signals.get("recovery_active"):
        return False, ""
    triggers = signals.get("triggers") if isinstance(signals.get("triggers"), dict) else {}
    pause_keys = _entry_pause_triggers()
    active = [k for k, v in triggers.items() if v and k in pause_keys]
    if not active:
        return False, ""
    return True, ",".join(active)


def _maybe_notify(state: dict[str, Any], *, entries_paused: bool, reason: str) -> None:
    prev = bool(state.get("entries_paused"))
    if entries_paused == prev:
        return
    try:
        from core.ops.telegram_notifier import send_telegram_message

        if entries_paused:
            send_telegram_message(
                f"⚠️ Tripwire: new entries PAUSED ({reason}). "
                f"Open positions will exit naturally.",
                critical=True,
            )
        else:
            send_telegram_message(
                "✅ Tripwire: recovery detected — new entries RESUMED.",
                critical=True,
            )
    except Exception:
        log.debug("[TRIPWIRE] telegram notify skipped", exc_info=True)


def evaluate_tripwire(
    *,
    total_equity: float,
    open_position_count: int,
    net_capital: float | None = None,
    cycle: int = 0,
) -> dict[str, Any]:
    """
    Returns tripwire snapshot. ``entries_paused`` blocks new entries only.
    ``run_deep_evaluation`` is True once when paused book is flat and all
    tripwires that fired at pause time have been satisfied for evaluation.
    """
    if not _enabled():
        return {"enabled": False, "entries_paused": False, "mode": "disabled"}

    net = float(net_capital or getattr(config, "NET_INVESTED_CAPITAL", 0) or 1080.68)
    signals = _collect_signals(equity=float(total_equity or 0), net_capital=net)
    pause, reason = _should_pause_entries(signals)
    state = _load_state()
    prev_paused = bool(state.get("entries_paused"))
    prev_triggers = state.get("pause_triggers") if isinstance(state.get("pause_triggers"), list) else []

    mode = "watching"
    if signals.get("recovery_active"):
        mode = "recovery_watch"
        pause = False
        reason = ""
    elif pause:
        mode = "entries_paused"

    if pause and not prev_paused:
        state["pause_started_at"] = time.time()
        state["pause_triggers"] = [k for k, v in (signals.get("triggers") or {}).items() if v]
        log.warning(
            "[TRIPWIRE] entries paused triggers=%s equity=%.2f dd=%.2f%% hard_stops=%s delta_6h=%s",
            state["pause_triggers"],
            signals.get("equity"),
            signals.get("dd_pct"),
            signals.get("hard_stops_today"),
            signals.get("delta_6h"),
        )
    elif not pause and prev_paused:
        log.info("[TRIPWIRE] entries resumed — recovery or tripwires cleared")
        state.pop("pause_started_at", None)
        state.pop("pause_triggers", None)
        state.pop("evaluation_done", None)

    state["entries_paused"] = pause
    state["entries_pause_reason"] = reason
    state["mode"] = mode
    state["signals"] = signals
    state["open_positions_at_eval"] = int(open_position_count)

    all_triggers_met = int(signals.get("trigger_count") or 0) >= _cfg_int(
        "TRIPWIRE_EVAL_MIN_TRIGGERS", 3
    )
    run_deep_eval = False
    if (
        pause
        and open_position_count <= 0
        and all_triggers_met
        and not state.get("evaluation_done")
    ):
        run_deep_eval = True
        state["evaluation_done"] = True
        state["evaluation_requested_at"] = time.time()

    # Light evaluation when recovery watch (PnL improving, no pause)
    run_light_eval = bool(signals.get("recovery_active")) and not pause

    _maybe_notify(state, entries_paused=pause, reason=reason)
    _save_state(state)

    return {
        "enabled": True,
        "entries_paused": pause,
        "entries_pause_reason": reason,
        "mode": mode,
        "signals": signals,
        "run_deep_evaluation": run_deep_eval,
        "run_light_evaluation": run_light_eval,
        "evaluation_done": bool(state.get("evaluation_done")),
        "pause_triggers": state.get("pause_triggers") or [],
    }


def dashboard_snapshot() -> dict[str, Any]:
    state = _load_state()
    signals = state.get("signals") if isinstance(state.get("signals"), dict) else {}
    return {
        "enabled": _enabled(),
        "mode": state.get("mode", "watching"),
        "entries_paused": bool(state.get("entries_paused")),
        "entries_pause_reason": str(state.get("entries_pause_reason") or ""),
        "trigger_count": int(signals.get("trigger_count") or 0),
        "recovery_active": bool(signals.get("recovery_active")),
        "signals": signals,
        "evaluation_done": bool(state.get("evaluation_done")),
        "updated_at": float(state.get("updated_at") or 0),
    }
