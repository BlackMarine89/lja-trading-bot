"""
Strategy effectiveness monitor — all live strategies, 200-trade audit cycles.

Read-only analytics for HTML dashboard / ops. Primary source: ``data/trade_history.json``
(clean live closes); fallback ``data/trades.jsonl``.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

_REPO = Path(__file__).resolve().parents[2]
_TRADES_PATH = _REPO / "data" / "trades.jsonl"
_TRADE_HISTORY_PATH = _REPO / "data" / "trade_history.json"
_CAPITAL_PATH = _REPO / "capital.json"

Scope = Literal["full_trade", "consensus"]
DEFAULT_SCOPE: Scope = "full_trade"
DEFAULT_STRATEGY = "CONSENSUS_CONT"  # used when scope == consensus
DEFAULT_ROLLING_WINDOW = 25
DEFAULT_CUTOFF_STR = "2026-06-06 20:46:00"  # post RR-fix baseline (Fase 4)

FASE4_BASELINE = {
    "wr": 90.0,
    "pf": 5.33,
    "expectancy_pct": 1.06,
    "sample": 50,
}

ALARM_THRESHOLDS = {
    "rolling_wr_min": 75.0,
    "rolling_pf_min": 2.0,
    "rolling_exp_min": 0.5,
    "consecutive_sl": 3,
    "negative_window_streak": 2,
    "max_dd_pct": 15.0,
}


def _f(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _parse_ts(val: Any) -> float:
    if val is None:
        return 0.0
    try:
        ts = float(val)
        return ts if ts > 0 else 0.0
    except (TypeError, ValueError):
        pass
    s = str(val or "").strip()
    if not s:
        return 0.0
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).timestamp()
        except ValueError:
            continue
    return 0.0


def _counts_toward_learning(trade: dict[str, Any]) -> bool:
    if "counts_toward_strategy_learning" in trade:
        return bool(trade.get("counts_toward_strategy_learning"))
    try:
        from core.persistence.trade_history_json import trade_counts_toward_trading_history

        return bool(trade_counts_toward_trading_history(trade))
    except Exception:
        return str(trade.get("trade_outcome_class") or "clean") == "clean"


def _exit_bucket(exit_reason: str) -> str:
    er = str(exit_reason or "").upper()
    if "EARLY" in er and ("PROFIT" in er or "LOCK" in er):
        return "early_lock"
    if "PROFIT LOCK" in er or ("PROFIT" in er and "LOCK" in er):
        return "profit_lock"
    if "TAKE" in er and "PROFIT" in er:
        return "take_profit"
    if "TRAIL" in er:
        return "trailing"
    if "PROFIT" in er and "LOCK" in er:
        return "profit_lock"
    if "STOP" in er and "LOSS" in er:
        return "stop_loss"
    if "TIME" in er or "FUSE" in er or "HELD" in er:
        return "time_exit"
    if "ROTATION" in er:
        return "rotation"
    return "other"


def _trade_strategy_label(t: dict[str, Any]) -> str:
    return str(t.get("strategy") or t.get("strategy_name") or "unknown").strip().upper() or "UNKNOWN"


def _derive_pnl_quote(t: dict[str, Any], pnl_pct: float) -> float:
    direct = _f(t.get("pnl_quote") or t.get("realized_pnl_quote") or t.get("pnl"))
    if direct != 0:
        return direct
    entry = _f(t.get("entry_price"))
    exit_p = _f(t.get("exit_price"))
    qty = _f(t.get("qty") or t.get("quantity"))
    if entry > 0 and exit_p > 0 and qty > 0:
        side = str(t.get("side") or t.get("direction") or "LONG").strip().upper()
        if side in ("SHORT", "SELL"):
            return (entry - exit_p) * qty
        return (exit_p - entry) * qty
    if entry > 0 and pnl_pct != 0 and qty > 0:
        return entry * qty * (pnl_pct / 100.0)
    return direct


def _normalize_trade_row(t: dict[str, Any]) -> dict[str, Any] | None:
    """Unify trade_history.json and trades.jsonl rows for analytics (net-of-fee)."""
    try:
        from core.exchange.trade_result_accounting import enrich_trade_fee_accounting

        t = enrich_trade_fee_accounting(dict(t))
    except Exception:
        pass

    pnl_pct = _f(t.get("pnl_pct") or t.get("realized_pnl_pct"))
    pnl = _derive_pnl_quote(t, pnl_pct)
    result = str(t.get("result") or "").strip().lower()
    if result not in ("win", "loss", "breakeven"):
        try:
            from core.exchange.trade_result_accounting import classify_trade_result

            entry = _f(t.get("entry_price"))
            qty = _f(t.get("qty") or t.get("real_qty") or t.get("quantity"))
            notional = entry * qty if entry > 0 and qty > 0 else _f(
                t.get("notional") or t.get("notional_usdt") or 20.0
            )
            result = classify_trade_result(pnl, notional_quote=notional)
        except Exception:
            if pnl > 0:
                result = "win"
            elif pnl < 0:
                result = "loss"
            else:
                result = "breakeven"

    closed = _parse_ts(t.get("closed_at") or t.get("closed_at_ts") or t.get("closed_at_str"))
    if closed <= 0:
        return None

    closed_str = str(t.get("closed_at_str") or "").strip()
    if not closed_str:
        try:
            closed_str = datetime.fromtimestamp(closed).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, OverflowError, ValueError):
            closed_str = str(t.get("closed_at") or "")

    return {
        **t,
        "pair": str(t.get("pair") or ""),
        "strategy": _trade_strategy_label(t),
        "result": result,
        "pnl_quote": pnl,
        "pnl_pct": pnl_pct,
        "exit_reason": str(t.get("exit_reason") or ""),
        "btc_bias": str(t.get("btc_bias") or "unknown").strip().lower() or "unknown",
        "regime": str(t.get("regime") or "unknown").strip().lower() or "unknown",
        "closed_at_str": closed_str,
        "_closed_ts": closed,
    }


def _is_live_trade_row(t: dict[str, Any]) -> bool:
    try:
        from core.persistence.trade_history_json import trade_counts_toward_live_realized_stats

        return bool(trade_counts_toward_live_realized_stats(t))
    except Exception:
        try:
            from core.analytics.trade_source_labels import resolve_trade_source

            return resolve_trade_source(t) == "LIVE"
        except Exception:
            los = str(t.get("live_or_shadow") or "").lower()
            return los in ("", "live")


def _load_raw_trade_rows(
    *,
    learning_only: bool = True,
    trades_path: Path | None = None,
    history_path: Path | None = None,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    hist = history_path or _TRADE_HISTORY_PATH
    try:
        from core.persistence.trade_history_json import load_trade_history_json

        if hist.is_file():
            rows = load_trade_history_json(str(hist), clean_only=learning_only)
    except Exception:
        rows = []

    if not rows:
        path = trades_path or _TRADES_PATH
        if not path.is_file():
            return []
        try:
            with open(path, encoding="utf-8") as f:
                for line in f:
                    if not line.strip():
                        continue
                    t = json.loads(line)
                    if isinstance(t, dict):
                        rows.append(t)
        except Exception:
            return []

    return rows


def load_trades(
    *,
    scope: Scope = DEFAULT_SCOPE,
    strategy: str | None = None,
    learning_only: bool = True,
    live_only: bool = True,
    cutoff_ts: float | None = None,
    trades_path: Path | None = None,
    history_path: Path | None = None,
) -> list[dict[str, Any]]:
    strat = str(strategy or "").strip().upper()
    if scope == "consensus" and not strat:
        strat = DEFAULT_STRATEGY

    out: list[dict[str, Any]] = []
    for raw in _load_raw_trade_rows(
        learning_only=learning_only,
        trades_path=trades_path,
        history_path=history_path,
    ):
        if not isinstance(raw, dict):
            continue
        if scope == "consensus":
            if learning_only and not _counts_toward_learning(raw):
                continue
        elif learning_only and not _counts_toward_learning(raw):
            continue
        if live_only and not _is_live_trade_row(raw):
            continue
        norm = _normalize_trade_row(raw)
        if norm is None:
            continue
        if strat and _trade_strategy_label(norm) != strat:
            continue
        if cutoff_ts is not None and norm["_closed_ts"] < cutoff_ts:
            continue
        out.append(norm)

    out.sort(key=lambda x: x.get("_closed_ts", 0))
    return out


def trade_metrics(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    if n == 0:
        return {
            "n": 0,
            "wins": 0,
            "losses": 0,
            "wr": 0.0,
            "pf": 0.0,
            "expectancy_pct": 0.0,
            "pnl_quote": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct": 0.0,
        }

    wins = [t for t in trades if t.get("result") == "win"]
    losses = [t for t in trades if t.get("result") == "loss"]
    flat = [t for t in trades if t.get("result") == "breakeven"]
    pnl = sum(_f(t.get("pnl_quote")) for t in trades)
    gross_win = sum(_f(t.get("pnl_quote")) for t in wins)
    gross_loss = abs(sum(_f(t.get("pnl_quote")) for t in losses))
    pf = gross_loss and (gross_win / gross_loss) or (float("inf") if gross_win > 0 else 0.0)
    exp = sum(_f(t.get("pnl_pct")) for t in trades) / n
    decisive = len(wins) + len(losses)
    wr_base = decisive if decisive > 0 else n
    avg_win = (
        sum(_f(t.get("pnl_pct")) for t in wins) / len(wins) if wins else 0.0
    )
    avg_loss = (
        sum(_f(t.get("pnl_pct")) for t in losses) / len(losses) if losses else 0.0
    )

    return {
        "n": n,
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(flat),
        "wr": len(wins) / wr_base * 100.0,
        "pf": pf,
        "expectancy_pct": exp,
        "pnl_quote": pnl,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
    }


def rolling_windows(
    trades: list[dict[str, Any]], *, window: int = DEFAULT_ROLLING_WINDOW
) -> list[dict[str, Any]]:
    w = max(1, int(window))
    out: list[dict[str, Any]] = []
    if len(trades) < w:
        return out

    for end in range(w, len(trades) + 1):
        chunk = trades[end - w : end]
        m = trade_metrics(chunk)
        first = chunk[0]
        last = chunk[-1]
        out.append(
            {
                "window_end": end,
                "start_ts": first.get("_closed_ts", 0),
                "end_ts": last.get("_closed_ts", 0),
                "start_str": first.get("closed_at_str") or "",
                "end_str": last.get("closed_at_str") or "",
                **m,
            }
        )
    return out


def consecutive_stop_losses(trades: list[dict[str, Any]]) -> int:
    streak = 0
    for t in reversed(trades):
        er = str(t.get("exit_reason") or "").upper().replace("_", " ")
        if "STOP" in er and "LOSS" in er and t.get("result") == "loss":
            streak += 1
        else:
            break
    return streak


def max_drawdown_pct(trades: list[dict[str, Any]], *, initial_capital: float) -> dict[str, Any]:
    if not trades or initial_capital <= 0:
        return {"max_dd_pct": 0.0, "peak_equity": initial_capital, "trough_equity": initial_capital}

    equity = initial_capital
    peak = equity
    max_dd = 0.0
    trough = equity

    for t in trades:
        equity += _f(t.get("pnl_quote"))
        peak = max(peak, equity)
        if peak > 0:
            dd = (peak - equity) / peak * 100.0
            if dd > max_dd:
                max_dd = dd
                trough = equity

    return {
        "max_dd_pct": max_dd,
        "peak_equity": peak,
        "trough_equity": trough,
        "final_equity": equity,
    }


def segment_breakdown(
    trades: list[dict[str, Any]], key: str, *, min_n: int = 1
) -> list[dict[str, Any]]:
    buckets: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        if key == "exit_bucket":
            label = _exit_bucket(str(t.get("exit_reason") or ""))
        else:
            label = str(t.get(key) or "unknown").strip().lower() or "unknown"
        buckets.setdefault(label, []).append(t)

    rows: list[dict[str, Any]] = []
    for label, chunk in sorted(buckets.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(chunk) < min_n:
            continue
        m = trade_metrics(chunk)
        rows.append({"segment": label, **m})
    return rows


def compute_alarms(
    trades: list[dict[str, Any]],
    *,
    window: int = DEFAULT_ROLLING_WINDOW,
    thresholds: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    th = {**ALARM_THRESHOLDS, **(thresholds or {})}
    alarms: list[dict[str, Any]] = []
    n = len(trades)

    if n < window:
        alarms.append(
            {
                "severity": "info",
                "code": "sample_building",
                "message": f"Sample {n}/{window} — rolling alarms aktif setelah {window} trade.",
            }
        )
        return alarms

    windows = rolling_windows(trades, window=window)
    latest = windows[-1] if windows else None
    if not latest:
        return alarms

    if latest["wr"] < th["rolling_wr_min"]:
        alarms.append(
            {
                "severity": "critical",
                "code": "rolling_wr_low",
                "message": (
                    f"WR rolling {window} = {latest['wr']:.1f}% "
                    f"(alarm < {th['rolling_wr_min']:.0f}%)"
                ),
            }
        )

    pf = latest["pf"]
    if pf != float("inf") and pf < th["rolling_pf_min"]:
        alarms.append(
            {
                "severity": "critical",
                "code": "rolling_pf_low",
                "message": (
                    f"PF rolling {window} = {pf:.2f} "
                    f"(alarm < {th['rolling_pf_min']:.1f})"
                ),
            }
        )

    if latest["expectancy_pct"] < th["rolling_exp_min"]:
        alarms.append(
            {
                "severity": "warn",
                "code": "rolling_exp_low",
                "message": (
                    f"Expectancy rolling {window} = {latest['expectancy_pct']:+.2f}% "
                    f"(alarm < +{th['rolling_exp_min']:.1f}%)"
                ),
            }
        )

    if len(windows) >= th["negative_window_streak"]:
        tail = windows[-int(th["negative_window_streak"]) :]
        if all(w["expectancy_pct"] < 0 for w in tail):
            alarms.append(
                {
                    "severity": "critical",
                    "code": "exp_window_streak",
                    "message": (
                        f"{int(th['negative_window_streak'])} window rolling "
                        f"berturut expectancy negatif — pause & audit."
                    ),
                }
            )

    sl_streak = consecutive_stop_losses(trades)
    if sl_streak >= th["consecutive_sl"]:
        alarms.append(
            {
                "severity": "critical",
                "code": "consecutive_sl",
                "message": f"{sl_streak} STOP LOSS berturut — edge mungkin degradasi.",
            }
        )

    try:
        cap = json.loads(_CAPITAL_PATH.read_text(encoding="utf-8"))
        ic = _f(cap.get("initial_capital"))
        dd = max_drawdown_pct(trades, initial_capital=ic)
        if dd["max_dd_pct"] >= th["max_dd_pct"]:
            alarms.append(
                {
                    "severity": "warn",
                    "code": "drawdown_high",
                    "message": (
                        f"Max DD trade-path {dd['max_dd_pct']:.1f}% "
                        f"(budget {th['max_dd_pct']:.0f}%)"
                    ),
                }
            )
    except Exception:
        pass

    if not any(a["severity"] in ("critical", "warn") for a in alarms):
        alarms.append(
            {
                "severity": "ok",
                "code": "healthy",
                "message": f"Rolling {window} dalam batas normal — lanjut observasi.",
            }
        )

    return alarms


def milestone_progress(n: int) -> dict[str, Any]:
    """Backward-compatible alias — prefer ``audit_cycle_progress``."""
    from core.analytics.trade_audit_epoch import audit_cycle_progress

    prog = audit_cycle_progress(n)
    return {
        "n": prog["n"],
        "prev_target": 0,
        "next_target": prog["cycle_size"],
        "pct_to_next": prog["pct_complete"],
        "validated_150": prog["n"] >= 150,
        "validated_200": prog["audit_due"],
        **prog,
    }


def build_edge_longevity_view(
    *,
    scope: Scope = DEFAULT_SCOPE,
    strategy: str | None = None,
    learning_only: bool = True,
    post_rr_fix_only: bool = False,
    window: int = DEFAULT_ROLLING_WINDOW,
    use_audit_epoch: bool = True,
) -> dict[str, Any]:
    cutoff = None
    if post_rr_fix_only:
        cutoff = datetime.strptime(DEFAULT_CUTOFF_STR, "%Y-%m-%d %H:%M:%S").timestamp()

    strat_filter = strategy
    if scope == "consensus" and not strat_filter:
        strat_filter = DEFAULT_STRATEGY

    all_loaded = load_trades(
        scope="full_trade",
        strategy=None,
        learning_only=learning_only,
        cutoff_ts=cutoff,
    )

    epoch_state: dict[str, Any] = {}
    if use_audit_epoch:
        from core.analytics.trade_audit_epoch import (
            audit_cycle_progress,
            load_epoch_state,
            slice_epoch_trades,
        )

        epoch_state = load_epoch_state()
        trades = slice_epoch_trades(all_loaded, epoch_state)
    else:
        trades = load_trades(
            scope=scope,
            strategy=strat_filter,
            learning_only=learning_only,
            cutoff_ts=cutoff,
        )

    if scope == "consensus" and strat_filter:
        trades = [t for t in trades if _trade_strategy_label(t) == strat_filter]

    all_metrics = trade_metrics(trades)
    windows = rolling_windows(trades, window=window)
    latest_window = windows[-1] if windows else None
    alarms = compute_alarms(trades, window=window)

    from core.analytics.trade_audit_epoch import audit_cycle_progress

    cycle_prog = audit_cycle_progress(all_metrics["n"])
    if cycle_prog.get("audit_due"):
        alarms.insert(
            0,
            {
                "severity": "warn",
                "code": "audit_cycle_due",
                "message": (
                    f"Siklus audit: {all_metrics['n']}/{cycle_prog['cycle_size']} trade "
                    "— review metrik lalu restart siklus."
                ),
            },
        )

    chart_rows: list[dict[str, Any]] = []
    for w in windows:
        chart_rows.append(
            {
                "closed_at": w.get("end_ts"),
                "closed_at_str": w.get("end_str"),
                "wr_roll": w.get("wr"),
                "pf_roll": w.get("pf") if w.get("pf") != float("inf") else 99.0,
                "exp_roll": w.get("expectancy_pct"),
                "cum_pnl": sum(
                    _f(t.get("pnl_quote")) for t in trades[: int(w.get("window_end", 0))]
                ),
            }
        )

    initial_capital = 0.0
    try:
        cap = json.loads(_CAPITAL_PATH.read_text(encoding="utf-8"))
        initial_capital = _f(cap.get("initial_capital"))
    except Exception:
        pass

    dd = max_drawdown_pct(trades, initial_capital=initial_capital or 100.0)

    source_path = str(_TRADE_HISTORY_PATH if _TRADE_HISTORY_PATH.is_file() else _TRADES_PATH)
    scope_label = "SEMUA STRATEGI" if scope == "full_trade" else DEFAULT_STRATEGY
    epoch_n = int(epoch_state.get("epoch") or 1) if epoch_state else 1

    return {
        "scope": scope,
        "scope_label": scope_label,
        "strategy": strat_filter,
        "learning_only": learning_only,
        "post_rr_fix_only": post_rr_fix_only,
        "window": window,
        "cutoff_str": DEFAULT_CUTOFF_STR if post_rr_fix_only else None,
        "baseline": None,
        "audit_epoch": epoch_state,
        "audit_cycle": cycle_prog,
        "milestones": cycle_prog,
        "all_time": all_metrics,
        "all_trades_loaded": len(all_loaded),
        "latest_window": latest_window,
        "alarms": alarms,
        "segments": {
            "strategy": segment_breakdown(trades, "strategy"),
            "btc_bias": segment_breakdown(trades, "btc_bias"),
            "regime": segment_breakdown(trades, "regime"),
            "exit_bucket": segment_breakdown(trades, "exit_bucket"),
        },
        "chart_rows": chart_rows,
        "drawdown": dd,
        "consecutive_sl": consecutive_stop_losses(trades),
        "recent_trades": [
            {
                "closed_at_str": t.get("closed_at_str"),
                "pair": t.get("pair"),
                "strategy": t.get("strategy"),
                "pnl_pct": _f(t.get("pnl_pct")),
                "pnl_quote": _f(t.get("pnl_quote")),
                "result": t.get("result"),
                "exit_reason": str(t.get("exit_reason") or "")[:40],
                "btc_bias": t.get("btc_bias"),
            }
            for t in trades[-12:]
        ],
        "trades_loaded": len(trades),
        "source_path": source_path,
        "epoch_label": f"Siklus #{epoch_n}",
    }


build_strategy_effectiveness_view = build_edge_longevity_view
