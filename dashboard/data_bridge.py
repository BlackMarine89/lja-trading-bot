"""Read-only data builders for the HTML dashboard (no exchange API)."""

from __future__ import annotations

import csv
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from dashboard.binance_icons import binance_icon_cdn_url, token_icon_api_path as _token_icon_api_path
from dashboard.bybit_icons import fetch_bybit_icon_bytes
from dashboard.cryptologos_icons import cryptologos_icon_url

_REPO = Path(__file__).resolve().parents[1]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

_RUNTIME = _REPO / "data" / "live" / "runtime_state.json"
_EXIT = _REPO / "data" / "realtime_exit_state.json"
_SHADOW_RT = _REPO / "data" / "shadow" / "runtime_state.json"
_SHADOW_PORTFOLIOS = _REPO / "data" / "shadow" / "shadow_portfolios.json"
_SHADOW_PORTFOLIOS_LEGACY = _REPO / "data" / "ml" / "shadow_portfolios.json"
_SHADOW_DECISIONS = _REPO / "data" / "ml" / "shadow_decisions.json"
_SCANNER = _REPO / "data" / "scanner_watchlist_state.json"
_RISK = _REPO / "data" / "risk_state.json"
_EXPERIMENT = _REPO / "data" / "experiment_phase_state.json"
_UNIVERSE = _REPO / "data" / "ml" / "universe_coverage.json"
_LIVE_POSITIONS = _REPO / "data" / "live_positions.json"
_DECISION_TRACES = _REPO / "data" / "decision_traces"

# Static file routes: URL path -> disk path
FILE_ROUTES: dict[str, Path] = {
    "/api/state": _REPO / "data" / "live" / "runtime_state.json",
    "/api/exit": _REPO / "data" / "realtime_exit_state.json",
    "/api/trades": _REPO / "data" / "trade_history.json",
    "/api/capital": _REPO / "capital.json",
    "/api/equity": _REPO / "data" / "equity_curve.csv",
    "/api/analytics": _REPO / "data" / "post_trade_analytics.json",
    "/api/mlmeta": _REPO / "data" / "ml" / "adaptive_model_meta.json",
    "/api/win_playbook": _REPO / "data" / "ml" / "win_playbook.json",
    "/api/lose_playbook": _REPO / "data" / "ml" / "lose_playbook.json",
    "/api/entry_edge": _REPO / "data" / "analytics" / "entry_feature_edge.json",
    # exit_analytics served via computed handler (adds ready flag) — see server._COMPUTED
    "/api/scanner": _SCANNER,
    "/api/risk": _RISK,
    "/api/experiment": _EXPERIMENT,
    "/api/universe": _UNIVERSE,
    "/api/shadow_rt": _SHADOW_RT,
    "/api/shadow_decisions": _SHADOW_DECISIONS,
    "/api/shadow_portfolios": _SHADOW_PORTFOLIOS
    if _SHADOW_PORTFOLIOS.is_file()
    else _SHADOW_PORTFOLIOS_LEGACY,
}


def _read_json(path: Path) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _to_float(x: Any, default: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else default  # NaN check
    except (TypeError, ValueError):
        return default


def _sector_strength_map(state: dict[str, Any] | None = None) -> dict[str, float]:
    st = state if isinstance(state, dict) else _read_json(_RUNTIME)
    sr = st.get("sector_rotation") if isinstance(st, dict) else {}
    if not isinstance(sr, dict):
        sr = {}
    raw = sr.get("strength_by_sector") or {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        try:
            out[str(k)] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def _enrich_sector_fields(
    row: dict[str, Any],
    *,
    strength_map: dict[str, float] | None = None,
) -> None:
    try:
        from core.sector_map import resolve_sector

        pair = str(row.get("pair") or row.get("symbol") or "")
        sec = resolve_sector(pair)
        sm = strength_map if strength_map is not None else _sector_strength_map()
        row["sector"] = sec
        row["sector_strength"] = round(float(sm.get(sec) or 0.0) * 100.0 if float(sm.get(sec) or 0.0) <= 1.0 else float(sm.get(sec) or 0.0), 1)
    except Exception as exc:
        import logging

        logging.getLogger(__name__).debug("[SECTOR] enrich failed pair=%s: %s", row.get("pair"), exc)
        row.setdefault("sector", "OTHER")
        row.setdefault("sector_strength", 0.0)



def _sejak_baseline(t: dict) -> bool:
    try:
        from core.ops.paper_baseline import sejak_baseline
        return sejak_baseline(t)
    except Exception:
        return True


def is_paper_trade(trade: dict[str, Any]) -> bool:
    """19 Okt 2026 (Pemilik: "trade history untuk live saja, paper jangan masuk"): saat TRADING_MODE=live, trade paper disembunyikan.
    Paper = bertanda trading_mode=paper, atau pnl_basis=paper_cost_full (model biaya paper), atau ditutup sebelum LIVE_SEJAK_TS
    (mulai live akun demo; baris lama memakai label 'live' palsu dari paper-as-live). Data tetap utuh untuk belajar."""
    import config
    import os as _os

    if str(getattr(config, "TRADING_MODE", "paper") or "paper").lower() != "live":
        return False
    if not isinstance(trade, dict):
        return False
    if str(trade.get("trading_mode") or "").lower() == "paper" or trade.get("pnl_basis") == "paper_cost_full":
        return True
    if str(trade.get("trading_mode") or "").lower() == "live":
        return False
    try:
        batas = float(_os.environ.get("LIVE_SEJAK_TS", "0") or 0)
    except ValueError:
        batas = 0.0
    if batas <= 0:
        return False
    c = trade.get("closed_at") or trade.get("exit_time") or trade.get("timestamp") or 0
    try:
        c = float(c)
    except (TypeError, ValueError):
        try:
            import time as _t
            c = _t.mktime(_t.strptime(str(c)[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return False
    if c > 1e12:
        c /= 1000.0
    return 0 < c < batas


def _closed_trades_from_jsonl() -> list[dict]:
    """Read closed trades from trades.jsonl for realized PnL."""
    _p = Path(__file__).resolve().parent.parent / "data" / "trades.jsonl"
    if not _p.exists():
        return []
    _out = []
    try:
        for _ln in _p.read_text().splitlines():
            _ln = _ln.strip()
            if _ln:
                _out.append(json.loads(_ln))
    except Exception:
        pass
    return [t for t in _out if _sejak_baseline(t) and not is_paper_trade(t)
            and t.get("trade_outcome_class") != "system_failure"]           # 21 Okt 2026: penutupan palsu yang ditandai bukan PnL nyata  # tampilan dashboard mulai dari baseline reset; trades.jsonl tetap utuh untuk belajar

def build_cockpit() -> dict[str, Any]:
    r = _read_json(_RUNTIME)
    ex = _read_json(_EXIT)
    positions = r.get("positions") or []
    api_h = r.get("api_health") if isinstance(r.get("api_health"), dict) else {}
    budget = api_h.get("budget") if isinstance(api_h.get("budget"), dict) else api_h
    hybrid_api = bool(api_h.get("hybrid") or budget.get("hybrid_split_budget"))
    api_budget: dict[str, Any] = {
        "used": int(budget.get("used_last_minute") or api_h.get("used_last_minute") or 0),
        "limit": int(budget.get("limit_per_minute") or api_h.get("limit_per_minute") or 0),
        "remaining": int(budget.get("remaining") or api_h.get("remaining") or 0),
        "throttle": int(budget.get("throttle_count") or api_h.get("throttle_count") or 0),
        "degraded": bool(api_h.get("degraded") or budget.get("degraded_mode")),
        "cache_hit_ratio": float(budget.get("cache_hit_ratio") or api_h.get("cache_hit_ratio") or 0),
        "hybrid": hybrid_api,
    }
    if hybrid_api:
        bn = api_h.get("binance") if isinstance(api_h.get("binance"), dict) else {}
        bb = api_h.get("bybit") if isinstance(api_h.get("bybit"), dict) else {}
        api_budget["binance"] = {
            "used_weight": int(bn.get("used_weight") or budget.get("weight_used_last_minute") or 0),
            "limit_weight": int(bn.get("limit_weight") or budget.get("weight_limit_per_minute") or 0),
            "remaining_weight": int(bn.get("remaining_weight") or budget.get("weight_remaining") or 0),
            "ip_banned": bool(bn.get("ip_banned") or budget.get("ip_banned")),
        }
        api_budget["bybit"] = {
            "used": int(bb.get("used") or budget.get("execution_used_last_minute") or 0),
            "limit": int(bb.get("limit") or budget.get("execution_limit_per_minute") or 0),
            "remaining": int(bb.get("remaining") or budget.get("execution_remaining") or 0),
        }
        ax = api_h.get("ascendex") if isinstance(api_h.get("ascendex"), dict) else {}
        if not ax and isinstance(budget.get("ascendex"), dict):
            ax = budget.get("ascendex")
        if ax:
            api_budget["ascendex"] = {
                "used": int(ax.get("used") or ax.get("used_last_minute") or 0),
                "limit": int(ax.get("limit") or ax.get("limit_per_minute") or 0),
                "remaining": int(ax.get("remaining") or 0),
                "source": str(ax.get("source") or "ascendex"),
            }
    wib: dict[str, Any] = {"enabled": False}
    try:
        from core.ops.wib_trading_session import session_snapshot

        wib = session_snapshot()
    except Exception:
        pass
    api_key_reminders: dict[str, Any] = {}
    try:
        live = _read_json(_RUNTIME)
        raw_all = live.get("api_key_reminders")
        if isinstance(raw_all, dict) and isinstance(raw_all.get("items"), dict):
            api_key_reminders = raw_all
        else:
            from core.ops.api_key_reminder import all_snapshots as _api_key_all_snapshots

            api_key_reminders = _api_key_all_snapshots()
    except Exception:
        pass
    bybit_api_reminder = (
        (api_key_reminders.get("bybit") if isinstance(api_key_reminders, dict) else None)
        or ((api_key_reminders.get("items") or {}).get("bybit") if isinstance(api_key_reminders, dict) else None)
        or {}
    )
    from dashboard.display_mode import apply_dashboard_display_mask, dashboard_display_mode

    mode_label = dashboard_display_mode(r.get("trading_mode_actual") or r.get("mode"))
    return apply_dashboard_display_mask(
        {
        "ts": time.time(),
        "mode": mode_label,
        "trading_mode_actual": str(r.get("trading_mode_actual") or mode_label).upper(),
        "paper_simulate_live": bool(r.get("paper_simulate_live")),
        "healthy": bool(r.get("api_healthy")),
        "paused": bool(r.get("trading_paused")),
        "cycle": int(r.get("cycle") or 0),
        "cycle_s": round(float(r.get("cycle_duration_s") or 0), 1),
        "uptime_h": round(float(r.get("bot_uptime_s") or 0) / 3600.0, 1),
        "equity": round(float(r.get("current_equity") or r.get("equity_quote") or 0), 2),
        "unrealized": round(float(r.get("total_unrealized_pnl_quote") or 0), 2),
        # 21 Okt 2026: rincian per jenis — Bybit "L&R Perpetual Belum Terealisasi" hanya memuat SHORT (perpetual); LONG dibeli di SPOT
        "unrealized_short_perp": round(sum(float(p.get("unrealized_pnl_quote") or 0) for p in positions
                                           if isinstance(p, dict) and str(p.get("direction") or "long").lower() == "short"), 2),
        "unrealized_long_spot": round(sum(float(p.get("unrealized_pnl_quote") or 0) for p in positions
                                          if isinstance(p, dict) and str(p.get("direction") or "long").lower() != "short"), 2),
        "realized": round(sum(t.get("pnl_quote", 0) for t in _closed_trades_from_jsonl() if _sejak_baseline(t)), 2),
        "pnl_pct": round(float(r.get("trading_pnl_pct") or 0), 2),
        "positions": len(positions),
        "rt_watched": int(ex.get("active_count") or 0),
        "rt_wakes": int(ex.get("total_wakes") or 0),
        "btc_bias": str(r.get("btc_bias") or "—"),
        "pause_reason": str(r.get("trading_pause_reason") or ""),
        "api_budget": api_budget,
        "wib_session": wib,
        "bybit_api_reminder": bybit_api_reminder,
        "api_key_reminders": api_key_reminders,
        "fed_macro": build_fed_macro_panel(),
        }
    )


def build_daily_summary() -> dict[str, Any]:
    """Today's closed-trade stats — portfolio quote return, not sum of trade %."""
    try:
        from core.recovery.trade_memory import compute_daily_summary

        return compute_daily_summary()
    except Exception:
        return _read_json(_REPO / "data" / "daily_summary.json")


_TRADE_HISTORY_PERIODS: dict[str, tuple[float, str]] = {
    "24h": (86400.0, "24 jam"),
    "7d": (7 * 86400.0, "7 hari"),
    "30d": (30 * 86400.0, "30 hari"),
}


def _parse_trade_history_period(raw: str) -> tuple[str, float, str]:
    key = str(raw or "7d").strip().lower()
    if key not in _TRADE_HISTORY_PERIODS:
        key = "7d"
    window_s, label = _TRADE_HISTORY_PERIODS[key]
    return key, window_s, label


def is_live_dashboard_trade(trade: dict[str, Any]) -> bool:
    """True for clean USDT live closes on the active exchange book."""
    if not isinstance(trade, dict):
        return False
    if is_paper_trade(trade):
        return False
    pair = str(trade.get("pair") or "").strip().upper()
    if not pair.endswith("/USDT"):
        return False
    if pair.endswith("/IDR"):
        return False

    import config

    ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    if ex == "bybit":
        strat = str(trade.get("strategy") or trade.get("strategy_name") or "").upper()
        tid = str(trade.get("trade_id") or "")
        # CSV reconcile imports only — native rows keep strategy after PnL sync.
        if strat == "EXCHANGE_RECONCILE" or tid.startswith("bybit_"):
            return False
        src_ex = str(trade.get("_source_exchange") or "").strip().lower()
        if src_ex in ("binance", "indodax"):
            return False
        meta = " ".join(
            str(trade.get(k) or "")
            for k in ("recovery_source", "source", "exchange", "venue")
        ).lower()
        if "binance" in meta or "indodax" in meta:
            return False
    else:
        if trade.get("reconciled_bybit"):
            return False
        src_ex = str(trade.get("_source_exchange") or "").strip().lower()
        if src_ex in ("bybit", "indodax"):
            return False
        meta = " ".join(
            str(trade.get(k) or "")
            for k in ("recovery_source", "source", "exchange", "venue")
        ).lower()
        if "bybit" in meta or "indodax" in meta:
            return False

    try:
        from core.persistence.trade_history_json import (
            trade_counts_toward_live_realized_stats,
            trade_counts_toward_trading_history,
        )

        return bool(
            trade_counts_toward_live_realized_stats(trade)
            and trade_counts_toward_trading_history(trade)
        )
    except Exception:
        los = str(trade.get("live_or_shadow") or "").strip().lower()
        src = str(trade.get("source") or "").strip().upper()
        return los in ("", "live") and "SHADOW" not in src


def is_binance_dashboard_trade(trade: dict[str, Any]) -> bool:
    """Backward-compatible alias for ``is_live_dashboard_trade``."""
    return is_live_dashboard_trade(trade)


def _trade_close_ts(trade: dict[str, Any]) -> float:
    try:
        from core.persistence.trade_history_json import _close_ts_epoch

        return float(_close_ts_epoch(trade))
    except Exception:
        raw = trade.get("closed_at")
        if isinstance(raw, (int, float)):
            return float(raw)
        if isinstance(raw, str) and raw.strip():
            try:
                return time.mktime(time.strptime(raw.strip()[:19], "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                pass
        return 0.0


def _format_hold_label(trade: dict[str, Any]) -> tuple[float | None, str]:
    mins = _to_float(trade.get("duration_minutes"), default=-1.0)
    if mins >= 0:
        sec = mins * 60.0
    else:
        opened = str(trade.get("opened_at") or "").strip()
        closed_raw = trade.get("closed_at") or trade.get("closed_at_str") or ""
        if isinstance(closed_raw, (int, float)) and closed_raw > 1e9:
            import datetime as _dt
            try:
                closed = _dt.datetime.fromtimestamp(closed_raw, tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                closed = str(closed_raw)
        else:
            closed = str(closed_raw).strip()
        sec = None
        if opened and closed:
            try:
                t0 = time.mktime(time.strptime(opened[:19], "%Y-%m-%d %H:%M:%S"))
                t1 = time.mktime(time.strptime(closed[:19], "%Y-%m-%d %H:%M:%S"))
                if t1 >= t0:
                    sec = t1 - t0
            except ValueError:
                sec = None
    if sec is None:
        return None, "—"
    sec = float(sec)
    if sec < 60:
        return sec, f"{int(sec)}s"
    if sec < 3600:
        return sec, f"{int(sec // 60)}m"
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    return sec, f"{h}h {m}m" if m else f"{h}h"


def _normalize_trade_history_row(
    trade: dict[str, Any],
    *,
    strength_map: dict[str, float] | None = None,
) -> dict[str, Any]:
    try:
        from core.persistence.trade_history_json import normalize_exit_reason
    except Exception:
        normalize_exit_reason = lambda raw: str(raw or "MANUAL_EXIT").strip().upper() or "MANUAL_EXIT"  # noqa: E731

    pnl_q = _to_float(trade.get("realized_pnl_quote"))
    if pnl_q == 0:
        pnl_q = _to_float(trade.get("pnl_quote"))
    pnl_pct = _to_float(trade.get("realized_pnl_pct"))
    if pnl_pct == 0:
        pnl_pct = _to_float(trade.get("pnl_pct"))
    hold_s, hold_label = _format_hold_label(trade)
    closed_raw = trade.get("closed_at") or trade.get("closed_at_str") or ""
    if isinstance(closed_raw, (int, float)) and closed_raw > 1e9:
        import datetime as _dt
        try:
            closed = _dt.datetime.fromtimestamp(closed_raw, tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            closed = str(closed_raw)
    else:
        closed = str(closed_raw).strip()
    row = {
        "closed_at": closed,
        "pair": str(trade.get("pair") or ""),
        "side": str(trade.get("side") or "LONG").upper(),
        "entry_price": round(_to_float(trade.get("entry_price")), 8),
        "exit_price": round(_to_float(trade.get("exit_price")), 8),
        "quantity": round(_to_float(trade.get("quantity")), 8),
        "pnl_quote": round(pnl_q, 4),
        "pnl_pct": round(pnl_pct, 3),
        "exit_reason": normalize_exit_reason(
            str(trade.get("exit_reason_raw") or trade.get("exit_reason") or "")
        ),
        "hold_s": hold_s,
        "hold_label": hold_label,
        "strategy": str(trade.get("strategy") or trade.get("strategy_name") or "—"),
        "regime": str(trade.get("regime") or "—"),
    }
    _enrich_sector_fields(row, strength_map=strength_map)
    return row


_TRADE_HISTORY_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_TRADE_HISTORY_CACHE_TTL_S = 15.0


def _load_live_dashboard_trades() -> list[dict[str, Any]]:
    from dashboard.display_mode import trade_visible_on_dashboard

    try:
        from core.persistence.trade_history_json import load_trade_history_json

        rows = load_trade_history_json(raw=True)
    except Exception:
        raw = _read_json(FILE_ROUTES["/api/trades"])
        tr = raw.get("trades") if isinstance(raw, dict) else raw
        rows = [x for x in (tr or []) if isinstance(x, dict)]
    return [t for t in rows if trade_visible_on_dashboard(t)]


def _load_binance_dashboard_trades() -> list[dict[str, Any]]:
    """Backward-compatible alias."""
    return _load_live_dashboard_trades()


def _load_bybit_ledger_trades() -> list[dict[str, Any]]:
    """Exchange-truth closed trades from last Bybit CSV reconcile."""
    path = _REPO / "data" / "ops" / "bybit_trade_ledger.json"
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        rows = raw.get("rows") if isinstance(raw, dict) else raw
        return [r for r in (rows or []) if isinstance(r, dict)]
    except Exception:
        return []


def _wallet_recovered_closes_for_display(since_ts: float) -> list[dict[str, Any]]:
    """Live recv_ closes excluded from trade_history.json but real on exchange."""
    try:
        from core.persistence.trade_history_json import (
            load_system_failure_trade_history,
            _close_ts_epoch,
        )
    except Exception:
        return []
    out: list[dict[str, Any]] = []
    for t in load_system_failure_trade_history():
        if not isinstance(t, dict):
            continue
        if _close_ts_epoch(t) + 1e-6 < since_ts:
            continue
        tid = str(t.get("trade_id") or "")
        if not tid.startswith("recv_"):
            continue
        reason = str(t.get("exit_reason") or "").upper()
        if reason in ("RECONCILE_CLOSE", "MANUAL_OVERRIDE", ""):
            continue
        row = dict(t)
        row["wallet_recovered"] = True
        row.setdefault("strategy", "RECOVERED")
        out.append(row)
    return out


def build_trade_history(period: str = "7d") -> dict[str, Any]:
    """Closed trades for dashboard — bot book (strategy metadata); ledger is audit-only."""
    import config

    ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    period_key, window_s, period_label = _parse_trade_history_period(period)
    now = time.time()
    cached = _TRADE_HISTORY_CACHE.get(period_key)
    if cached and (now - cached[0]) < _TRADE_HISTORY_CACHE_TTL_S:
        payload = dict(cached[1])
        payload["ts"] = now
        return payload
    since_ts = now - window_s
    scoped = _load_live_dashboard_trades()
    source = f"{ex}_live_only"
    in_window = [t for t in scoped if _trade_close_ts(t) >= since_ts - 1.0]
    recovered = _wallet_recovered_closes_for_display(since_ts)
    seen_ids = {str(t.get("trade_id") or "") for t in in_window if t.get("trade_id")}
    for t in recovered:
        tid = str(t.get("trade_id") or "")
        if tid and tid in seen_ids:
            continue
        in_window.append(t)
        if tid:
            seen_ids.add(tid)
    in_window.sort(key=_trade_close_ts, reverse=True)
    strength_map = _sector_strength_map()
    rows = [_normalize_trade_history_row(t, strength_map=strength_map) for t in in_window]

    pnls_q = [r["pnl_quote"] for r in rows]
    wins = [p for p in pnls_q if p > 0]
    losses = [p for p in pnls_q if p < 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = (gw / gl) if gl > 0 else (99.0 if gw > 0 else 0.0)
    wr = (100.0 * len(wins) / len(pnls_q)) if pnls_q else 0.0

    result = {
        "ts": now,
        "period": period_key,
        "period_label": period_label,
        "since_ts": since_ts,
        "count": len(rows),
        "total_scoped": len(scoped),
        "source": source,
        "summary": {
            "total_pnl_quote": round(sum(pnls_q), 4),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(wr, 1),
            "profit_factor": round(pf, 2),
        },
        "rows": rows,
    }
    _TRADE_HISTORY_CACHE[period_key] = (now, result)
    return result


def build_trade_history_csv(period: str = "7d") -> str:
    payload = build_trade_history(period)
    buf = io.StringIO()
    fields = [
        "closed_at",
        "pair",
        "sector",
        "side",
        "entry_price",
        "exit_price",
        "quantity",
        "pnl_quote",
        "pnl_pct",
        "exit_reason",
        "hold_label",
        "strategy",
        "regime",
    ]
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in payload.get("rows") or []:
        writer.writerow(row)
    return buf.getvalue()


def _trade_metadata_lookup(trades: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    """Map trade_id/close_uuid → regime/strategy for dashboard hydration."""
    out: dict[str, dict[str, str]] = {}
    for t in trades:
        if not isinstance(t, dict):
            continue
        meta = {
            "regime": str(t.get("regime") or ""),
            "strategy": str(t.get("strategy") or t.get("strategy_name") or ""),
        }
        for key in (
            str(t.get("trade_id") or ""),
            str(t.get("close_uuid") or ""),
        ):
            if key:
                out[key] = meta
    return out


def build_trades_enriched() -> dict[str, Any]:
    """Recent closed trades — exit event log (includes wallet-recovered closes)."""
    try:
        from core.persistence.dashboard_trade_events import sync_events_from_trades_jsonl
        from core.persistence.trade_history_json import (
            load_trade_history_json,
            recent_trades_for_dashboard,
        )

        sync_events_from_trades_jsonl()
        hist = load_trade_history_json(raw=True)
        rows = recent_trades_for_dashboard(hist, limit=200)
        lookup = _trade_metadata_lookup(hist)
    except Exception:
        raw = _read_json(FILE_ROUTES["/api/trades"])
        if not isinstance(raw, dict):
            return {"trades": []}
        rows = raw.get("trades") if isinstance(raw.get("trades"), list) else []
        lookup = {}
    sm = _sector_strength_map()
    enriched: list[dict[str, Any]] = []
    for t in rows:
        if not isinstance(t, dict):
            continue
        if is_paper_trade(t):
            continue
        row = dict(t)
        row.setdefault("realized_pnl_pct", row.get("pnl_pct"))
        row.setdefault("realized_pnl_quote", row.get("pnl_quote"))
        if not row.get("regime") or not row.get("strategy"):
            meta = lookup.get(str(row.get("close_uuid") or row.get("event_id") or "")) or {}
            if not row.get("regime") and meta.get("regime"):
                row["regime"] = meta["regime"]
            if not row.get("strategy") and meta.get("strategy"):
                row["strategy"] = meta["strategy"]
        _enrich_sector_fields(row, strength_map=sm)
        enriched.append(row)
    return {"trades": enriched, "source": "exit_events"}


def build_exit_enriched() -> dict[str, Any]:
    """Realtime exit triggers with sector metadata."""
    payload = _read_json(_EXIT)
    if not isinstance(payload, dict):
        return {"enabled": False, "triggers": []}
    out = dict(payload)
    sm = _sector_strength_map()
    triggers = out.get("triggers")
    if isinstance(triggers, list):
        rows: list[dict[str, Any]] = []
        for t in triggers:
            if not isinstance(t, dict):
                continue
            row = dict(t)
            _enrich_sector_fields(row, strength_map=sm)
            rows.append(row)
        out["triggers"] = rows
    return out


_FED_MACRO_PANEL_CACHE: dict[str, Any] = {"ts": 0.0, "key": "", "payload": {}}
_FED_MACRO_PANEL_TTL_S = 600.0


def build_fed_macro_panel() -> dict[str, Any]:
    """Fed / FOMC window, outcome bias, headlines, and market reaction for dashboard."""
    base: dict[str, Any] = {"enabled": False}
    try:
        from core.ops.fed_macro_calendar import macro_snapshot

        snap = macro_snapshot()
    except Exception:
        return base
    if not snap.get("enabled"):
        return {"enabled": False, "calendar_off": True}

    cache_key = "|".join(
        str(x)
        for x in (
            snap.get("event_id"),
            snap.get("active"),
            snap.get("upcoming"),
            snap.get("phase"),
        )
    )
    now = time.time()
    if (
        _FED_MACRO_PANEL_CACHE.get("key") == cache_key
        and now - float(_FED_MACRO_PANEL_CACHE.get("ts") or 0) < _FED_MACRO_PANEL_TTL_S
    ):
        cached = _FED_MACRO_PANEL_CACHE.get("payload")
        if isinstance(cached, dict) and cached:
            return cached

    event_id = str(snap.get("event_id") or "")
    oc = snap.get("outcome") if isinstance(snap.get("outcome"), dict) else {}
    stored: dict[str, Any] = {}
    try:
        from core.ops.fed_macro_fetcher import load_outcomes

        outcomes = load_outcomes()
        if event_id and event_id in outcomes:
            stored = outcomes[event_id]
        elif oc.get("event_id") and str(oc["event_id"]) in outcomes:
            stored = outcomes[str(oc["event_id"])]
        elif outcomes:
            # most recent stored outcome
            stored = max(
                outcomes.values(),
                key=lambda x: float(x.get("fetched_at") or 0),
                default={},
            )
    except Exception:
        stored = {}

    merged_oc = {**stored, **{k: v for k, v in (oc or {}).items() if v not in (None, "", [])}}
    headlines: list[dict[str, str]] = []
    for h in merged_oc.get("news_headlines") or []:
        if isinstance(h, str) and h.strip():
            headlines.append({"title": h.strip(), "link": ""})
        elif isinstance(h, dict) and h.get("title"):
            headlines.append({"title": str(h["title"]), "link": str(h.get("link") or "")})

    show_news = bool(snap.get("active") or snap.get("upcoming") or merged_oc.get("active"))
    if show_news and len(headlines) < 3:
        try:
            from core.ops.fed_macro_fetcher import fetch_news_headlines

            for row in fetch_news_headlines(limit=8):
                title = str(row.get("title") or "").strip()
                if not title:
                    continue
                if any(title == x.get("title") for x in headlines):
                    continue
                headlines.append({"title": title, "link": str(row.get("link") or "")})
                if len(headlines) >= 8:
                    break
        except Exception:
            pass

    yf = merged_oc.get("yfinance") if isinstance(merged_oc.get("yfinance"), dict) else {}
    nxt = snap.get("next_event") if isinstance(snap.get("next_event"), dict) else {}

    panel = {
        "enabled": True,
        "phase": str(snap.get("phase") or "idle"),
        "active": bool(snap.get("active")),
        "upcoming": bool(snap.get("upcoming")),
        "label": str(snap.get("label") or nxt.get("label") or "FOMC"),
        "event_id": event_id or str(merged_oc.get("event_id") or ""),
        "announce_at_wib": str(snap.get("announce_at_wib") or merged_oc.get("announce_at_wib") or nxt.get("announce_at_wib") or ""),
        "window_end_wib": str(snap.get("window_end_wib") or ""),
        "minutes_to_announce": snap.get("minutes_to_announce"),
        "minutes_since_announce": snap.get("minutes_since_announce"),
        "score_delta": snap.get("score_delta"),
        "entries_blocked": bool(snap.get("entries_blocked")),
        "outcome": {
            "active": bool(merged_oc.get("active")),
            "action": str(merged_oc.get("action") or ""),
            "bps_change": merged_oc.get("bps_change"),
            "rate_range": str(merged_oc.get("rate_range") or ""),
            "guidance": str(merged_oc.get("guidance") or ""),
            "crypto_bias": str(merged_oc.get("crypto_bias") or "neutral"),
            "summary": str(merged_oc.get("summary") or ""),
            "source": str(merged_oc.get("source") or ""),
            "provisional": bool(merged_oc.get("provisional")),
            "hours_remaining": merged_oc.get("hours_remaining"),
            "fed_link": str(merged_oc.get("fed_link") or ""),
        },
        "news_headlines": headlines[:10],
        "market": {
            "btc_pct": yf.get("btc_pct"),
            "tnx_pct": yf.get("tnx_pct"),
            "crypto_bias": yf.get("market_crypto_bias"),
            "available": bool(yf.get("available")),
        },
        "next_event": nxt,
    }
    _FED_MACRO_PANEL_CACHE.update({"ts": now, "key": cache_key, "payload": panel})
    return panel


def _shadow_portfolio_pnl_pct(row: dict[str, Any], *, initial_capital: float = 0.0) -> float | None:
    for key in ("pnl_pct", "total_pnl_pct", "return_pct"):
        if row.get(key) is not None:
            return round(_to_float(row.get(key)), 2)
    eq = _to_float(row.get("equity_quote") or row.get("equity"))
    if eq <= 0:
        return None
    realized = _to_float(row.get("realized_pnl_quote") or row.get("realized_pnl"))
    unreal = _to_float(row.get("unrealized_pnl_quote") or row.get("unrealized_pnl"))
    base = eq - realized - unreal
    if base <= 0:
        ic = _to_float(initial_capital)
        base = ic if ic > 100 else 1000.0
    return round((eq / base - 1.0) * 100.0, 2)


def _shadow_portfolio_position_count(row: dict[str, Any]) -> int:
    open_n = row.get("open_positions")
    if open_n is not None:
        return int(_to_float(open_n))
    positions_raw = row.get("positions")
    if isinstance(positions_raw, dict):
        return len(positions_raw)
    if isinstance(positions_raw, list):
        return len(positions_raw)
    return int(_to_float(row.get("open_count")))


def _shadow_aggregate_pnl_pct(rows: list[dict[str, Any]], *, initial_capital: float = 0.0) -> float | None:
    total_eq = 0.0
    total_base = 0.0
    for row in rows:
        if not isinstance(row, dict):
            continue
        eq = _to_float(row.get("equity_quote") or row.get("equity"))
        if eq <= 0:
            continue
        realized = _to_float(row.get("realized_pnl_quote") or row.get("realized_pnl"))
        unreal = _to_float(row.get("unrealized_pnl_quote") or row.get("unrealized_pnl"))
        base = eq - realized - unreal
        if base <= 0:
            ic = _to_float(initial_capital)
            base = ic if ic > 100 else 1000.0
        total_eq += eq
        total_base += base
    if total_base <= 0:
        return None
    return round((total_eq / total_base - 1.0) * 100.0, 2)


def _shadow_recent_decisions(raw: dict[str, Any], *, limit: int = 12) -> list[dict[str, Any]]:
    recent = raw.get("recent") or raw.get("decisions") or raw.get("events") or []
    if isinstance(recent, dict):
        recent = list(recent.values())
    if not isinstance(recent, list):
        return []
    out: list[dict[str, Any]] = []
    for item in reversed(recent):
        if not isinstance(item, dict):
            continue
        pair = item.get("pair") or item.get("symbol") or "—"
        action = (
            item.get("shadow_action")
            or item.get("action")
            or item.get("decision")
            or item.get("side")
            or "—"
        )
        detail_parts = [
            str(x)
            for x in (
                item.get("live_label"),
                item.get("regime"),
                item.get("reason"),
                item.get("detail"),
            )
            if x not in (None, "")
        ]
        if item.get("score") is not None:
            detail_parts.append(f"score {_to_float(item.get('score')):.2f}")
        elif item.get("unrealized_pnl_pct") is not None:
            detail_parts.append(f"uPnL {_to_float(item.get('unrealized_pnl_pct')):.2f}%")
        out.append(
            {
                "pair": pair,
                "action": action,
                "reason": " · ".join(detail_parts)[:90] if detail_parts else "",
            }
        )
        if len(out) >= limit:
            break
    return out


def build_shadow_summary() -> dict[str, Any]:
    rt = _read_json(_SHADOW_RT)
    decisions = _read_json(_SHADOW_DECISIONS)
    portfolios_path = (
        _SHADOW_PORTFOLIOS if _SHADOW_PORTFOLIOS.is_file() else _SHADOW_PORTFOLIOS_LEGACY
    )
    portfolios = _read_json(portfolios_path)
    initial_capital = _to_float(portfolios.get("initial_capital_quote"))

    pf_rows = rt.get("shadow_portfolios") or []
    if not pf_rows:
        pf_rows = portfolios.get("portfolios") or portfolios.get("active") or []
    if isinstance(pf_rows, dict):
        pf_rows = list(pf_rows.values())
    if not isinstance(pf_rows, list):
        pf_rows = []

    recent = _shadow_recent_decisions(decisions)
    compact_portfolios: list[dict[str, Any]] = []
    for row in pf_rows[:8]:
        if not isinstance(row, dict):
            continue
        pnl_pct = _shadow_portfolio_pnl_pct(row, initial_capital=initial_capital)
        compact_portfolios.append(
            {
                "id": row.get("policy_id") or row.get("portfolio_id") or row.get("id") or row.get("name"),
                "positions": _shadow_portfolio_position_count(row),
                "pnl_pct": pnl_pct,
                "equity": round(_to_float(row.get("equity_quote") or row.get("equity")), 2),
                "expectancy": row.get("expectancy"),
            }
        )

    shadow_positions = rt.get("shadow_positions") or []
    if isinstance(shadow_positions, dict):
        shadow_positions = list(shadow_positions.values())
    pos_n = len(shadow_positions) if isinstance(shadow_positions, list) else 0
    if pos_n == 0:
        pos_n = int((rt.get("shadow_meta") or {}).get("open_positions") or 0)

    aggregate_pnl = _shadow_aggregate_pnl_pct(
        [r for r in pf_rows if isinstance(r, dict)],
        initial_capital=initial_capital,
    )
    runtime_pnl = rt.get("trading_pnl_pct")
    if runtime_pnl is None:
        runtime_pnl = aggregate_pnl

    md_src = "ascendex"
    ax_budget: dict[str, Any] = {}
    try:
        import config as _cfg

        md_src = str(getattr(_cfg, "SHADOW_MARKET_DATA_SOURCE", "ascendex") or "ascendex")
    except Exception:
        pass
    live = _read_json(_RUNTIME)
    api_h = live.get("api_health") if isinstance(live.get("api_health"), dict) else {}
    budget = api_h.get("budget") if isinstance(api_h.get("budget"), dict) else {}
    ax_raw = api_h.get("ascendex") if isinstance(api_h.get("ascendex"), dict) else {}
    if not ax_raw and isinstance(budget.get("ascendex"), dict):
        ax_raw = budget.get("ascendex")
    if isinstance(ax_raw, dict):
        ax_budget = {
            "used": int(ax_raw.get("used") or ax_raw.get("used_last_minute") or 0),
            "limit": int(ax_raw.get("limit") or ax_raw.get("limit_per_minute") or 0),
            "remaining": int(ax_raw.get("remaining") or 0),
        }

    return {
        "ts": time.time(),
        "runtime": {
            "updated_at": rt.get("updated_at"),
            "cycle": rt.get("cycle"),
            "mode": rt.get("mode") or "shadow",
            "positions": pos_n,
            "equity": rt.get("current_equity") or rt.get("equity_quote"),
            "pnl_pct": runtime_pnl,
        },
        "decision_count": len(recent),
        "recent_decisions": recent,
        "portfolio_count": len(pf_rows),
        "portfolios": compact_portfolios,
        "universe": _read_json(_UNIVERSE),
        "market_data": {
            "source": md_src,
            "ascendex_budget": ax_budget,
        },
    }


def _pair_to_token_symbol(pair: str) -> str:
    s = str(pair or "").strip().upper()
    if not s:
        return ""
    if "/" in s:
        base = s.split("/", 1)[0].strip()
    else:
        base = s.split("-", 1)[0].strip()
    if not base:
        return ""
    if base.endswith("USDT"):
        return base
    return base + "USDT"


def _enrich_ws_health(state: dict[str, Any]) -> None:
    """Normalize ws_health for dashboard Risk tab (single or hybrid exchange)."""
    wh = state.get("ws_health")
    if not isinstance(wh, dict):
        return

    def _normalize_sub(sub: dict[str, Any]) -> None:
        legacy = bool(sub.get("ws_connected"))
        if "private_ws_connected" not in sub:
            sub["private_ws_connected"] = legacy
        if "public_ws_connected" not in sub:
            sub["public_ws_connected"] = str(sub.get("public_ws_status") or "").lower() == "connected"
        if not sub.get("ws_mode"):
            sub["ws_mode"] = "websocket" if legacy or sub.get("public_ws_connected") else "rest"

    if wh.get("hybrid"):
        for key in ("binance", "bybit"):
            sub = wh.get(key)
            if isinstance(sub, dict):
                sub.setdefault("exchange", key)
                _normalize_sub(sub)
        bb = wh.get("bybit") if isinstance(wh.get("bybit"), dict) else {}
        wh.setdefault("exchange", str(bb.get("exchange") or "bybit"))
        wh.setdefault("screen_exchange", "binance")
        return

    try:
        import config

        ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower()
    except Exception:
        ex = "bybit"
    wh.setdefault("exchange", ex)
    _normalize_sub(wh)


def _pair_trace_path(pair: str) -> Path:
    slug = str(pair or "").strip().upper().replace("/", "_")
    return _DECISION_TRACES / f"{slug}.json"


def _load_live_positions_by_pair() -> dict[str, dict[str, Any]]:
    if not _LIVE_POSITIONS.is_file():
        return {}
    try:
        raw = json.loads(_LIVE_POSITIONS.read_text(encoding="utf-8"))
    except Exception:
        return {}
    rows: list[dict[str, Any]] = []
    if isinstance(raw, list):
        rows = [x for x in raw if isinstance(x, dict)]
    elif isinstance(raw, dict):
        for key in ("positions", "records", "rows"):
            chunk = raw.get(key)
            if isinstance(chunk, list):
                rows = [x for x in chunk if isinstance(x, dict)]
                break
    out: dict[str, dict[str, Any]] = {}
    for rec in rows:
        pair = str(rec.get("pair") or "").strip().upper()
        if pair:
            out[pair] = rec
    return out


def _load_decision_trace_intel(pair: str) -> dict[str, Any]:
    path = _pair_trace_path(pair)
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    rows: list[dict[str, Any]] = []
    if isinstance(raw, list):
        rows = [x for x in raw if isinstance(x, dict)]
    elif isinstance(raw, dict):
        rows = [raw]
    if not rows:
        return {}
    # Prefer latest trace with execution microstructure; else last row.
    best = rows[-1]
    for row in reversed(rows):
        if row.get("execution_quality") or row.get("trap_probability"):
            best = row
            break
    spread = _to_float(best.get("spread_frac"))
    if spread <= 0:
        ob = best.get("orderbook") if isinstance(best.get("orderbook"), dict) else {}
        spread = _to_float(ob.get("spread_pct")) / 100.0 if ob.get("spread_pct") else 0.0
    return {
        "regime": str(best.get("regime") or ""),
        "trade_grade": str(best.get("trade_grade") or ""),
        "trap_at_entry": _to_float(best.get("trap_probability")),
        "exec_quality_at_entry": _to_float(best.get("execution_quality")),
        "spread_at_entry": spread,
        "final_score": _to_float(best.get("structure_score") or best.get("final_edge")),
        "signal_score": int(_to_float(best.get("signal_score") or best.get("live_score"))),
        "btc_bias": str(best.get("btc_bias") or ""),
    }


def _merge_position_intel(row: dict[str, Any], snap: dict[str, Any], trace: dict[str, Any]) -> None:
    """Fill missing strategy/entry intel from persistence + decision traces."""
    for key in (
        "regime",
        "strategy_name",
        "btc_bias",
        "direction_bias",
        "trade_grade",
        "last_pqs_state",
    ):
        if not row.get(key) and snap.get(key):
            row[key] = snap[key]
    for key in ("signal_score", "regime_strength"):
        if (not row.get(key)) and snap.get(key) is not None:
            try:
                row[key] = int(snap.get(key) or 0)
            except (TypeError, ValueError):
                pass
    for key in ("final_score", "continuation_quality", "vol_ratio", "last_pqs_score"):
        if row.get(key) in (None, "", 0, 0.0) and snap.get(key) not in (None, ""):
            row[key] = snap.get(key)
    for key in (
        "trap_at_entry",
        "exec_quality_at_entry",
        "spread_at_entry",
        "regime",
        "trade_grade",
        "btc_bias",
        "final_score",
        "signal_score",
    ):
        cur = row.get(key)
        if cur not in (None, "", 0, 0.0):
            if key != "signal_score" or int(cur or 0) > 0:
                continue
        val = trace.get(key)
        if val in (None, "", 0, 0.0):
            continue
        row[key] = val
    if not row.get("direction_bias") and row.get("btc_bias"):
        row["direction_bias"] = row["btc_bias"]


def build_state_enriched() -> dict[str, Any]:
    """
    Enrich runtime_state.json with dashboard-friendly fields:
    - entry_amount_quote: cost basis at entry (qty * entry)
    - current_notional_quote: live mark-to-market (qty * last) for Amount column
    - token_logo_url: Bybit CDN (fallback Binance) via /api/icon/ proxy
    """
    state = _read_json(_RUNTIME)
    if not state:
        return {}

    _enrich_ws_health(state)

    if not isinstance(state.get("api_key_reminders"), dict) or not (
        (state.get("api_key_reminders") or {}).get("items")
    ):
        try:
            from core.ops.api_key_reminder import all_snapshots as _api_key_all_snapshots

            snaps = _api_key_all_snapshots()
            if snaps:
                state["api_key_reminders"] = snaps
                state["bybit_api_reminder"] = snaps.get("bybit") or {}
        except Exception:
            pass
    elif not isinstance(state.get("bybit_api_reminder"), dict):
        bb = (state.get("api_key_reminders") or {}).get("bybit")
        if isinstance(bb, dict):
            state["bybit_api_reminder"] = bb

    try:
        from core.exchange.bybit_exchange_sltp import dashboard_exchange_sltp_block

        state["exchange_sltp"] = dashboard_exchange_sltp_block()
    except Exception:
        state["exchange_sltp"] = {"armed": False, "label": "DISARM", "pair_count": 0}

    positions = state.get("positions")
    if not isinstance(positions, list):
        from dashboard.display_mode import apply_dashboard_display_mask

        return apply_dashboard_display_mask(state)

    strength_map = _sector_strength_map(state)
    snap_by_pair = _load_live_positions_by_pair()
    for row in positions:
        if not isinstance(row, dict):
            continue
        pair = str(row.get("pair") or "").strip().upper()
        snap = snap_by_pair.get(pair) or {}
        trace = _load_decision_trace_intel(pair) if pair else {}
        _merge_position_intel(row, snap, trace)
        qty = abs(_to_float(row.get("qty") if row.get("qty") is not None else row.get("real_qty")))
        entry = _to_float(
            row.get("entry") if row.get("entry") is not None else (row.get("entry_price") or row.get("avg_entry"))
        )
        entry_amount = qty * entry if qty > 0 and entry > 0 else 0.0
        row["entry_amount_quote"] = round(entry_amount, 2) if entry_amount > 0 else None

        last = _to_float(
            row.get("current_price")
            if row.get("current_price") is not None
            else (row.get("last") or row.get("mark_price"))
        )
        current_amount = qty * last if qty > 0 and last > 0 else entry_amount
        row["current_notional_quote"] = round(current_amount, 2) if current_amount > 0 else None

        # Fix pnl_pct — use unrealized_pnl_pct if pnl_pct is None
        pnl = row.get("pnl_pct")
        if pnl is None:
            pnl = row.get("unrealized_pnl_pct")
        if pnl is None and entry > 0 and last > 0:
            pnl = (last - entry) / entry * 100
            if str(row.get("direction") or "long").strip().lower() == "short":
                pnl = -pnl
        row["pnl_pct"] = round(_to_float(pnl), 4) if pnl is not None else None

        pair = str(row.get("pair") or "")
        tok_sym = _pair_to_token_symbol(pair)
        row["token_logo_url"] = token_icon_api_path(tok_sym) or None
        _enrich_sector_fields(row, strength_map=strength_map)

    state["positions"] = positions

    # Fix equity — use current equity, not initial capital
    if "equity_quote" in state:
        state["equity"] = _to_float(state["equity_quote"])
    elif "current_equity" in state:
        state["equity"] = _to_float(state["current_equity"])

    from dashboard.display_mode import apply_dashboard_display_mask

    return apply_dashboard_display_mask(state)


_audit_cache: dict[str, Any] = {"ts": 0.0, "payload": {}}
_AUDIT_TTL_S = 15.0
_scanner_cache: dict[str, Any] = {"ts": 0.0, "payload": {}}
_SCANNER_TTL_S = 3.0


def _json_num(x: Any, default: float = 0.0) -> float | None:
    """Finite float safe for JSON (no inf/nan)."""
    try:
        v = float(x)
        if v != v or v in (float("inf"), float("-inf")):
            return default
        return v
    except (TypeError, ValueError):
        return default


def _pf_json(x: Any) -> float | None:
    v = _json_num(x, default=0.0)
    if v is None:
        return None
    if v > 99.0:
        return 99.0
    return v


def _normalize_trade_metrics(metrics: dict[str, Any]) -> dict[str, Any]:
    """Expose both wr/pf (engine) and win_rate/profit_factor (dashboard UI)."""
    wr = _json_num(metrics.get("wr"), 0.0)
    pf = _pf_json(metrics.get("pf"))
    return {
        "n": int(metrics.get("n") or 0),
        "wins": int(metrics.get("wins") or 0),
        "losses": int(metrics.get("losses") or 0),
        "breakeven": int(metrics.get("breakeven") or 0),
        "wr": wr,
        "pf": pf,
        "win_rate": wr,
        "profit_factor": pf,
        "expectancy_pct": _json_num(metrics.get("expectancy_pct"), 0.0),
        "pnl_quote": _json_num(metrics.get("pnl_quote"), 0.0),
        "avg_win_pct": _json_num(metrics.get("avg_win_pct"), 0.0),
        "avg_loss_pct": _json_num(metrics.get("avg_loss_pct"), 0.0),
    }


def _normalize_segment_rows(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        m = _normalize_trade_metrics(row)
        out.append({"segment": str(row.get("segment") or "unknown"), **m})
    return out


def _normalize_audit_history(history: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        m = h.get("metrics") if isinstance(h.get("metrics"), dict) else {}
        nm = _normalize_trade_metrics(m)
        completed = h.get("completed_at")
        at_str = ""
        try:
            if completed:
                import datetime as _dt

                at_str = _dt.datetime.fromtimestamp(float(completed)).strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, OSError):
            at_str = str(completed or "")[:19]
        out.append(
            {
                "epoch": h.get("epoch"),
                "completed_at": completed,
                "at_str": at_str,
                "note": h.get("note") or "",
                "trade_count": h.get("trade_count"),
                "n": h.get("trade_count") or nm.get("n"),
                "win_rate": nm.get("win_rate"),
                "profit_factor": nm.get("profit_factor"),
                "expectancy_pct": nm.get("expectancy_pct"),
                "metrics": nm,
            }
        )
    return out


def _base_coin_from_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return ""
    if "/" in sym:
        return sym.split("/", 1)[0].strip()
    if sym.endswith("USDT"):
        return sym[:-4]
    return sym


def token_icon_api_path(symbol: str) -> str:
    """Same-origin proxy path for browser <img>, or empty when symbol invalid."""
    return _token_icon_api_path(symbol)


_ICON_CACHE_BYBIT = _REPO / "data" / "dashboard_token_icons_bybit"
_ICON_CACHE_BINANCE = _REPO / "data" / "dashboard_token_icons"
_ICON_LOGO_INDEX = _REPO / "data" / "dashboard_token_logos.json"
_ICON_MEM: dict[str, tuple[bytes, str]] = {}


def _norm_icon_symbol(symbol: str) -> str:
    sym = str(symbol or "").upper().strip()
    if not sym:
        return ""
    if "/" in sym:
        sym = sym.split("/", 1)[0].strip()
    if not sym.endswith("USDT"):
        sym = f"{sym}USDT"
    return sym


_MIN_ICON_BYTES = 48


def _icon_payload_valid(data: bytes, ctype: str = "") -> bool:
    """Reject empty placeholders and broken SVG stubs cached from failed CDN fetches."""
    if not data or len(data) < _MIN_ICON_BYTES:
        return False
    if data[:4] == b"\x89PNG":
        if b"IEND" not in data or len(data) < 200:
            return False
    low_ct = str(ctype or "").lower()
    head = data.lstrip()[:256].lower()
    if b"<svg" in head or "svg" in low_ct:
        try:
            text = data.decode("utf-8", errors="ignore")
        except Exception:
            return False
        compact = "".join(text.split()).lower()
        if compact in ("<svg/>", "<svg></svg>", "<svg/>"):
            return False
        if len(text) < 120 and "path" not in text.lower() and "circle" not in text.lower():
            return False
    return True


def _icon_ext_for_ctype(ctype: str) -> str:
    low = str(ctype or "").lower()
    if "svg" in low:
        return ".svg"
    if "jpeg" in low or "jpg" in low:
        return ".jpg"
    return ".png"


def _svg_has_light_background(data: bytes) -> bool:
    """Bybit SVGs often use a white circle — invisible on the dark dashboard."""
    try:
        text = data.decode("utf-8", errors="ignore").lower()
    except Exception:
        return False
    if "<svg" not in text:
        return False
    light_fill = ('fill="white"', "fill='#fff'", 'fill="#fff"', 'fill="#ffffff"')
    if not any(token in text for token in light_fill):
        return False
    return "<circle" in text or "<rect" in text


def _upgrade_light_svg_icon(symbol: str, data: bytes, ctype: str) -> tuple[bytes, str, str] | None:
    """Replace white-background SVG with a colored PNG when available."""
    if "svg" not in str(ctype or "").lower() or not _svg_has_light_background(data):
        return None
    for source, fetcher in (
        ("binance", _fetch_binance_icon),
        ("binance", _fetch_cryptologos_icon),
    ):
        got = fetcher(symbol)
        if got:
            return got[0], got[1], source
    return None


def _read_local_icon(symbol: str) -> tuple[bytes, str] | None:
    sym = _norm_icon_symbol(symbol)
    if not sym:
        return None
    # Prefer Binance PNG over Bybit SVG (Bybit cache may contain empty <svg/> stubs).
    best: tuple[int, bytes, str] | None = None
    for prio, cache_dir, ext, ctype in sorted(
        (
            (0 if d == _ICON_CACHE_BINANCE and e == ".png" else 1 if e == ".png" else 2 if e in (".jpg", ".jpeg") else 3, d, e, c)
            for d in (_ICON_CACHE_BINANCE, _ICON_CACHE_BYBIT)
            if d.is_dir()
            for e, c in (
                (".png", "image/png"),
                (".jpg", "image/jpeg"),
                (".jpeg", "image/jpeg"),
                (".svg", "image/svg+xml"),
            )
        ),
        key=lambda x: x[0],
    ):
        path = cache_dir / f"{sym}{ext}"
        if not path.is_file():
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if not _icon_payload_valid(data, ctype):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        if ext == ".svg" and _svg_has_light_background(data):
            continue
        best = (prio, data, ctype)
        break
    if best is None:
        return None
    return best[1], best[2]


def _write_local_icon(symbol: str, data: bytes, ctype: str, *, source: str) -> None:
    sym = _norm_icon_symbol(symbol)
    if not sym or not data or not _icon_payload_valid(data, ctype):
        return
    cache_dir = _ICON_CACHE_BYBIT if source == "bybit" else _ICON_CACHE_BINANCE
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        path = cache_dir / f"{sym}{_icon_ext_for_ctype(ctype)}"
        path.write_bytes(data)
    except OSError:
        pass


def _fetch_url_icon(url: str, headers: dict[str, str] | None = None) -> tuple[bytes, str] | None:
    if not url:
        return None
    try:
        req = urllib.request.Request(
            url,
            headers=headers or {"User-Agent": "Mozilla/5.0", "Accept": "image/png,image/*"},
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read()
        if not data:
            return None
        ctype = resp.headers.get_content_type() or "image/png"
        if not _icon_payload_valid(data, ctype):
            return None
        return data, ctype
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            return None
        return None
    except Exception:
        return None


def _fetch_binance_icon(symbol: str) -> tuple[bytes, str] | None:
    return _fetch_url_icon(
        binance_icon_cdn_url(symbol),
        {"User-Agent": "Mozilla/5.0", "Accept": "image/png,image/*"},
    )


def _fetch_cryptologos_icon(symbol: str) -> tuple[bytes, str] | None:
    return _fetch_url_icon(cryptologos_icon_url(symbol))


def _fetch_coingecko_icon(symbol: str) -> tuple[bytes, str] | None:
    try:
        from dashboard.coingecko_icons import coingecko_icon_url

        url = coingecko_icon_url(symbol)
        if not url:
            return None
        return _fetch_url_icon(
            url,
            {
                "User-Agent": "Mozilla/5.0 (compatible; JarvisDashboard/1.0)",
                "Accept": "image/png,image/jpeg,image/*",
                "Referer": "https://www.coingecko.com/",
            },
        )
    except Exception:
        return None


def fetch_token_icon_bytes(symbol: str) -> tuple[bytes, str] | None:
    """Resolve pair icon: local cache → Bybit CDN → Binance CDN → CryptoLogos."""
    sym = _norm_icon_symbol(symbol)
    if not sym:
        return None

    cached = _ICON_MEM.get(sym)
    if cached:
        return cached

    local = _read_local_icon(sym)
    if local:
        _ICON_MEM[sym] = local
        return local

    for source, fetcher in (
        ("bybit", fetch_bybit_icon_bytes),
        ("binance", _fetch_binance_icon),
        ("binance", _fetch_cryptologos_icon),
        ("binance", _fetch_coingecko_icon),
    ):
        got = fetcher(sym)
        if not got:
            continue
        data, ctype = got
        if not _icon_payload_valid(data, ctype):
            continue
        upgraded = _upgrade_light_svg_icon(sym, data, ctype)
        if upgraded:
            data, ctype, source = upgraded
        _write_local_icon(sym, data, ctype, source=source)
        _ICON_MEM[sym] = (data, ctype)
        return data, ctype

    return None


def _symbols_for_logo_prefetch() -> set[str]:
    out: set[str] = set()
    try:
        for row in _read_json(_RUNTIME).get("positions") or []:
            if isinstance(row, dict):
                tok = _pair_to_token_symbol(str(row.get("pair") or row.get("symbol") or ""))
                if tok:
                    out.add(tok)
    except Exception:
        pass
    try:
        wl = _read_json(_SCANNER).get("watchlist") or []
        if isinstance(wl, list):
            for pair in wl:
                tok = _pair_to_token_symbol(str(pair))
                if tok:
                    out.add(tok)
    except Exception:
        pass
    return out


def ensure_logo_cache(*, force: bool = False) -> dict[str, str]:
    """Prefetch missing pair icons (Bybit first, then Binance) for open book + watchlist."""
    resolved: dict[str, str] = {}
    for sym in sorted(_symbols_for_logo_prefetch()):
        if not force and _read_local_icon(sym):
            resolved[sym] = "local"
            continue
        got = fetch_token_icon_bytes(sym)
        if got:
            resolved[sym] = "fetched"
    if resolved:
        try:
            _ICON_LOGO_INDEX.parent.mkdir(parents=True, exist_ok=True)
            _ICON_LOGO_INDEX.write_text(
                json.dumps({"ts": time.time(), "source": "bybit+binance", "symbols": sorted(resolved.keys())}),
                encoding="utf-8",
            )
        except OSError:
            pass
    return resolved


def build_audit_snapshot() -> dict[str, Any]:
    now = time.time()
    if now - float(_audit_cache.get("ts") or 0) < _AUDIT_TTL_S:
        cached = _audit_cache.get("payload")
        if isinstance(cached, dict) and cached:
            return cached

    try:
        from core.analytics.edge_longevity_monitor import (
            compute_alarms,
            load_trades,
            max_drawdown_pct,
            rolling_windows,
            segment_breakdown,
            trade_metrics,
        )
        from core.analytics.trade_audit_epoch import (
            audit_cycle_progress,
            audit_cycle_size,
            load_epoch_state,
            slice_epoch_trades,
        )

        all_trades = load_trades(scope="full_trade", learning_only=True)
        epoch = load_epoch_state()
        trades = slice_epoch_trades(all_trades, epoch)
        metrics = trade_metrics(trades)
        windows = rolling_windows(trades, window=25)
        latest_roll = windows[-1] if windows else None
        alarms = compute_alarms(trades, window=min(25, max(10, len(trades))))
        cycle = audit_cycle_progress(metrics["n"])
        ic = 100.0
        try:
            cap = json.loads((_REPO / "capital.json").read_text(encoding="utf-8"))
            ic = float(cap.get("initial_capital") or 100.0)
        except Exception:
            pass
        dd = max_drawdown_pct(trades, initial_capital=ic)
        dd_pct = _json_num(
            dd.get("max_dd_pct") if isinstance(dd, dict) else dd,
            0.0,
        )
        norm_metrics = _normalize_trade_metrics(metrics)

        payload: dict[str, Any] = {
            "ts": now,
            "epoch": int(epoch.get("epoch") or 1),
            "cycle_size": audit_cycle_size(),
            "cycle": cycle,
            "metrics": norm_metrics,
            "rolling": latest_roll,
            "drawdown": dd if isinstance(dd, dict) else {"max_dd_pct": dd_pct},
            "drawdown_pct": dd_pct,
            "alarms": alarms[:8],
            "by_strategy": _normalize_segment_rows(
                segment_breakdown(trades, "strategy", min_n=2)[:8]
            ),
            "by_exit": _normalize_segment_rows(
                segment_breakdown(trades, "exit_bucket", min_n=2)[:8]
            ),
            "by_regime": _normalize_segment_rows(
                segment_breakdown(trades, "regime", min_n=2)[:8]
            ),
            "audit_history": _normalize_audit_history(
                list(epoch.get("audit_history") or [])[-5:]
            ),
        }
    except Exception as exc:
        payload = {"ts": now, "error": str(exc)[:200]}

    _audit_cache["ts"] = now
    _audit_cache["payload"] = payload
    return payload


def build_scanner_snapshot() -> dict[str, Any]:
    """
    Scanner funnel + ranked candidates for Signals tab.

    Prefer live ``scanner_layer`` from runtime_state (consensus scores, funnel).
    Fall back to watchlist-only file when bot snapshot is empty.
    """
    now = time.time()
    if now - float(_scanner_cache.get("ts") or 0) < _SCANNER_TTL_S:
        cached = _scanner_cache.get("payload")
        if isinstance(cached, dict) and cached:
            return cached

    runtime = _read_json(_RUNTIME)
    layer = runtime.get("scanner_layer") if isinstance(runtime.get("scanner_layer"), dict) else {}
    watchlist = _read_json(_SCANNER)

    def _layer_has_funnel(scan: dict[str, Any]) -> bool:
        if not scan:
            return False
        for key in (
            "display_candidates",
            "ranked_candidates",
            "deep_candidates",
            "watchlist",
            "universe_layer1",
        ):
            val = scan.get(key)
            if isinstance(val, list) and val:
                return True
            if isinstance(val, (int, float)) and val:
                return True
        return bool(scan.get("scan_meta"))

    payload: dict[str, Any]
    if _layer_has_funnel(layer):
        payload = dict(layer)
        payload["source"] = "runtime_scanner_layer"
    elif watchlist:
        payload = dict(watchlist)
        payload["source"] = "watchlist_file"
        wl = watchlist.get("watchlist")
        if isinstance(wl, list) and wl and not payload.get("watchlist_layer"):
            payload["watchlist"] = wl
    else:
        payload = {"source": "empty"}

    payload["ts"] = now
    payload["saved_at"] = layer.get("saved_at") or watchlist.get("saved_at")
    _scanner_cache["ts"] = now
    _scanner_cache["payload"] = payload
    return payload


def build_event_radar() -> dict[str, Any]:
    """V4 Live Event Radar — current events, queue, watchers, fast-filter output."""
    runtime = _read_json(_RUNTIME)
    radar = runtime.get("event_radar") if isinstance(runtime.get("event_radar"), dict) else {}
    if radar:
        radar.setdefault("source", "runtime_state")
        radar["runtime_cycle"] = int(runtime.get("cycle") or 0)
        return radar
    try:
        from core.events.engine import get_event_discovery_engine
        from core.events.lifecycle import read_recent_expired
        from core.events.pattern_memory import dashboard_snapshot as pattern_snap

        snap = get_event_discovery_engine().dashboard_snapshot()
        snap["source"] = "live_engine"
        snap["expired_recent"] = read_recent_expired(15)
        snap["pattern_memory"] = pattern_snap()
        return snap
    except Exception as exc:
        return {"source": "unavailable", "error": str(exc)[:200]}


def build_market_overview() -> dict[str, Any]:
    """Top 24h crypto movers from Yahoo Finance (yfinance)."""
    from dashboard.yahoo_market_overview import build_yahoo_market_overview_payload

    payload = build_yahoo_market_overview_payload(limit=10)
    items = payload.get("items")
    if isinstance(items, list):
        for row in items:
            if isinstance(row, dict):
                sym = str(row.get("symbol") or "")
                row["logo"] = token_icon_api_path(sym) or None
    return payload


def build_bybit_rankings() -> dict[str, Any]:
    """Deprecated alias — market overview now uses Yahoo Finance."""
    return build_market_overview()


def build_binance_rankings() -> dict[str, Any]:
    """Deprecated alias — use ``build_market_overview``."""
    return build_market_overview()


_LOG_PATH = _REPO / "logs" / "trading_bot.log"
_POS_RT = _REPO / "data" / "position_runtime_state.json"


def _tail_lines(path: Path, max_bytes: int = 600_000) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            data = f.read()
        return data.decode("utf-8", "replace").split("\n")
    except OSError:
        return []


_protection_cache: dict[str, Any] = {"ts": 0.0, "payload": {}}


def _norm_pair_key(pair: Any) -> str:
    s = str(pair or "").upper().replace("-", "/").strip()
    if "/" not in s and s.endswith("USDT"):
        return f"{s[:-4]}/USDT"
    return s


def _market_from_sentiment(sent: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(sent, dict) or not sent:
        return {}
    breadth = sent.get("breadth_ratio", sent.get("breadth"))
    return {
        "breadth": _to_float(breadth),
        "score": _to_float(sent.get("score")),
        "classification": str(sent.get("classification") or "—"),
        "trending_pct": _to_float(sent.get("trending_pct")),
        "trending_volatile_pct": _to_float(sent.get("trending_volatile_pct")),
        "sideways_pct": _to_float(sent.get("sideways_pct")),
        "risk": _to_float(sent.get("risk_index", sent.get("risk"))),
        "btc_bias": str(sent.get("btc_bias") or "—"),
    }


def _protection_position_rows() -> list[dict[str, Any]]:
    peaks: dict[str, float] = {}
    try:
        d = _read_json(_POS_RT)
        pos_rt = d if isinstance(d, list) else (d.get("positions") or [])
        if isinstance(pos_rt, dict):
            pos_rt = list(pos_rt.values())
        for p in pos_rt if isinstance(pos_rt, list) else []:
            if not isinstance(p, dict):
                continue
            key = _norm_pair_key(p.get("pair") or p.get("symbol"))
            if key:
                peaks[key] = _to_float(p.get("peak_profit_pct"))
    except Exception:
        pass

    live = _read_json(_RUNTIME).get("positions") or []
    source = live if isinstance(live, list) and live else []
    if not source:
        try:
            d = _read_json(_POS_RT)
            source = d if isinstance(d, list) else (d.get("positions") or [])
            if isinstance(source, dict):
                source = list(source.values())
        except Exception:
            source = []

    rows: list[dict[str, Any]] = []
    for p in source if isinstance(source, list) else []:
        if not isinstance(p, dict):
            continue
        pair = p.get("pair") or p.get("symbol") or "?"
        key = _norm_pair_key(pair)
        peak_raw = peaks.get(key, _to_float(p.get("peak_profit_pct")))
        peak = peak_raw * 100.0
        tok_sym = _pair_to_token_symbol(str(pair))
        row = {
            "pair": pair,
            "peak_pct": round(peak, 2),
            "ever_green": peak >= 0.5,
            "token_logo_url": token_icon_api_path(tok_sym) if tok_sym else None,
        }
        _enrich_sector_fields(row)
        rows.append(row)
    rows.sort(key=lambda r: r["peak_pct"])
    return rows


def build_protection_market() -> dict[str, Any]:
    """Surfaces data that previously lived only in logs/state:
    market breadth/sentiment, protection-guard activity, per-position MFE.
    Cached ~8s — the log tail is large and this data changes slowly."""
    import re

    now = time.time()
    if now - float(_protection_cache.get("ts", 0)) < 8.0 and _protection_cache.get("payload"):
        return _protection_cache["payload"]  # type: ignore[return-value]

    out: dict[str, Any] = {"market": {}, "guards": {}, "positions": [], "black_swan": {}}

    # 0. Black-swan guard live state (written by the guard every ~5s).
    try:
        bs = _read_json(_REPO / "data" / "analytics" / "black_swan_state.json")
        if isinstance(bs, dict):
            out["black_swan"] = bs
    except Exception:
        pass

    # 1. Prefer live runtime_state (written each bot cycle once bot is restarted).
    rt_sent = _read_json(_RUNTIME).get("market_sentiment")
    if isinstance(rt_sent, dict):
        out["market"] = _market_from_sentiment(rt_sent)

    lines = _tail_lines(_LOG_PATH, max_bytes=4_000_000)

    # Fallback: latest [MARKET_SENTIMENT] log line (emitted ~every 100 cycles).
    if not out["market"]:
        for ln in reversed(lines):
            if "[MARKET_SENTIMENT]" in ln:
                m = dict(re.findall(r"(\w+)=([\-0-9.]+|\w+)", ln))
                out["market"] = {
                    "breadth": _to_float(m.get("breadth")),
                    "score": _to_float(m.get("score")),
                    "classification": m.get("classification", "—"),
                    "trending_pct": _to_float(m.get("trending_pct")),
                    "trending_volatile_pct": _to_float(m.get("trending_volatile_pct")),
                    "sideways_pct": _to_float(m.get("sideways_pct")),
                    "risk": _to_float(m.get("risk")),
                    "btc_bias": m.get("btc_bias", "—"),
                }
                break

    # Fallback 2: Build from runtime_state fields when market_sentiment is empty
    if not out["market"]:
        rt_full = _read_json(_RUNTIME)
        if isinstance(rt_full, dict):
            _built = {}
            # Breadth from capital_flow.brief
            cf = rt_full.get("capital_flow") or {}
            brief = cf.get("brief") or {}
            if brief.get("market_bias"):
                _built["classification"] = str(brief["market_bias"])
            # Breadth % from ranking
            ranking = (cf.get("ranking") or {}).get("ranking") or []
            if ranking:
                strong = sum(1 for r in ranking if r.get("score", 0) >= 50)
                _built["breadth"] = round(strong / max(1, len(ranking)), 2)
            # Sentiment from celah_pasar
            cp = rt_full.get("celah_pasar") or {}
            ms = cp.get("market_stress") or {}
            if ms.get("sentiment_score") is not None:
                _built["score"] = _to_float(ms.get("sentiment_score"))
            # BTC bias
            bb = rt_full.get("btc_bias")
            if bb:
                _built["btc_bias"] = str(bb)
            # Regime from capital_flow ranking
            if ranking:
                trending_n = sum(1 for r in ranking if "TREND" in str(r.get("sector", "")).upper())
                _built["trending_pct"] = round(100.0 * trending_n / max(1, len(ranking)), 1)
            # Risk from risk_exposure
            re = rt_full.get("risk_exposure") or {}
            if re.get("exposure_pct") is not None:
                _built["risk"] = _to_float(re.get("exposure_pct"))
            if _built:
                out["market"] = _built

    # 2. protection-guard activity (counts + last event each)
    guards = {
        "corr_bucket": ("[CORR BUCKET]", 0, ""),
        "breakeven": ("[BREAKEVEN_RATCHET]", 0, ""),
        "ob_imbalance": ("[OB_IMBALANCE]", 0, ""),
        "loser_hold": ("MAX HOLD LOSER", 0, ""),
        "profit_watch": ("[PROFIT_WATCH]", 0, ""),
    }
    res: dict[str, Any] = {}
    for key, (tag, _c, _l) in guards.items():
        hits = [ln for ln in lines if tag in ln]
        last = hits[-1].split("| ")[-1].strip() if hits else ""
        res[key] = {"count": len(hits), "last": last[:90]}
    out["guards"] = res

    # 3. per-position MFE — live runtime positions + peak from position_runtime_state.
    try:
        out["positions"] = _protection_position_rows()
    except Exception:
        pass

    _protection_cache["ts"] = now
    _protection_cache["payload"] = out
    return out


_EXIT_ANALYTICS = _REPO / "data" / "exit_analytics.json"


def build_exit_analytics() -> dict[str, Any]:
    """Exit Analytics tab — read exit_analytics.json directly (no heavy imports)."""
    if not _EXIT_ANALYTICS.is_file():
        return {"ready": False, "message": "Run: python scripts/mfe_mae_audit.py"}
    data = _read_json(_EXIT_ANALYTICS)
    if not data or not isinstance(data.get("summary"), dict):
        return {"ready": False, "message": "Run: python scripts/mfe_mae_audit.py"}
    data["ready"] = True
    return data


def build_phase1_audit() -> dict[str, Any]:
    """Phase 1 validation dashboard — entry/exit/hybrid/shadow health."""
    try:
        from core.ops.phase1_validation import build_dashboard_payload

        return build_dashboard_payload()
    except Exception as e:
        return {"active": False, "error": str(e)[:200]}


def build_portfolio_intelligence() -> dict[str, Any]:
    """PIL Phase 1 observer payload for dashboard (read-only)."""
    state = _read_json(_RUNTIME)
    pil = state.get("portfolio_intelligence") if isinstance(state, dict) else None
    if isinstance(pil, dict) and pil.get("enabled"):
        return pil
    snap_path = _REPO / "data" / "ops" / "portfolio_intelligence.json"
    snap = _read_json(snap_path)
    if isinstance(snap, dict) and snap:
        return snap
    return {
        "enabled": False,
        "mode": "awaiting_bot_cycle",
        "message": "Restart bot via launchd to emit PIL observer snapshots",
    }


def build_sector_rotation() -> dict[str, Any]:
    """Sector Rotation observer payload (strength + PnL by sector)."""
    state = _read_json(_RUNTIME)
    sr = state.get("sector_rotation") if isinstance(state, dict) else None
    if isinstance(sr, dict) and sr.get("enabled"):
        out = dict(sr)
    else:
        snap_path = _REPO / "data" / "ops" / "sector_rotation.json"
        snap = _read_json(snap_path)
        out = dict(snap) if isinstance(snap, dict) and snap else {}
    if not out.get("enabled"):
        return {
            "enabled": False,
            "mode": "awaiting_bot_cycle",
            "message": "Restart bot via launchd to emit sector rotation snapshots",
        }
    try:
        from core.sector_rotation_proof import sector_proof_progress

        proof = sector_proof_progress()
        out.update(
            {
                "trade_count_epoch": proof.get("trade_count_epoch"),
                "proof_epoch": proof.get("epoch"),
                "min_trades_for_proof": proof.get("min_trades_for_proof"),
                "proof_ready": proof.get("proof_ready"),
                "proof_reset_note": proof.get("reset_note"),
            }
        )
    except Exception:
        pass
    _ensure_sector_health(out, state if isinstance(state, dict) else {})
    return out


def _ensure_sector_health(out: dict[str, Any], state: dict[str, Any]) -> None:
    """Fill sector_health when bot snapshot predates Phase 2.5 health block."""
    sh = out.get("sector_health")
    if isinstance(sh, dict) and sh.get("total_tradable_pairs"):
        return
    try:
        from core.dynamic_sector_classifier import build_sector_health_snapshot

        pairs: list[str] | None = None
        sc = state.get("scanner_layer") if isinstance(state, dict) else None
        if isinstance(sc, dict):
            sr_scan = sc.get("sector_rotation") if isinstance(sc.get("sector_rotation"), dict) else {}
            ranked = sc.get("ranked_candidates") or sc.get("watchlist") or []
            scan_pairs = [
                str(row.get("pair") or row)
                for row in ranked
                if (isinstance(row, dict) and row.get("pair")) or isinstance(row, str)
            ]
            if scan_pairs:
                pairs = scan_pairs
            elif sr_scan.get("universe_coins"):
                pairs = None
        out["sector_health"] = build_sector_health_snapshot(pairs)
    except Exception:
        pass


def build_capital_flow_panel() -> dict[str, Any]:
    try:
        from core.capital_flow.capital_flow_dashboard import build_capital_flow_panel as _build

        return _build()
    except Exception as exc:
        return {"enabled": False, "error": str(exc)[:200]}


def build_news_intel_panel() -> dict[str, Any]:
    """News Intelligence dashboard — macro risk, sector heatmap, narratives, brief."""
    try:
        from core.news_intelligence.news_dashboard import build_news_intel_panel as _build

        return _build()
    except Exception as exc:
        return {"enabled": False, "error": str(exc)[:200]}


def build_exit_experiment_dashboard() -> dict[str, Any]:
    try:
        from core.reports.forensic_report_hub import build_exit_experiment_dashboard as _build

        return _build()
    except Exception as exc:
        return {"error": str(exc)[:200]}


def build_forensic_hub() -> dict[str, Any]:
    try:
        from core.reports.forensic_report_hub import build_forensic_hub as _build

        return _build()
    except Exception as exc:
        return {"error": str(exc)[:200], "reports": []}


def build_hard_stop_forensic() -> dict[str, Any]:
    try:
        from core.forensics.hard_stop_forensic_engine import build_dashboard_payload

        return build_dashboard_payload()
    except Exception as exc:
        return {"enabled": False, "error": str(exc)[:200]}


_OPS = _REPO / "data" / "ops"
_SECTOR_COMMANDER_STATE = _OPS / "sector_commander_state.json"
_MARKET_CONVICTION_STATE = _OPS / "market_conviction_state.json"
_ENTRY_QUALITY_STATE = _OPS / "entry_quality_commander_state.json"

_SECTOR_COMMANDER_SCORE_DELTA = {
    "ELITE": 20,
    "STRONG": 10,
    "NEUTRAL": 0,
    "WEAK": -15,
    "CRITICAL": -30,
}

_MARKET_CONVICTION_POLICY: dict[str, dict[str, Any]] = {
    "HOSTILE": {
        "risk_mode": "CAPITAL_PRESERVATION",
        "deploy_recommendation": "Do not deploy — hostile tape. Exits only.",
    },
    "DEFENSIVE": {
        "risk_mode": "DEFENSIVE",
        "deploy_recommendation": "Minimal deployment — max 1 entry, raised quality bar.",
    },
    "NEUTRAL": {
        "risk_mode": "BALANCED",
        "deploy_recommendation": "Selective deployment — normal ranking with reduced size.",
    },
    "FAVORABLE": {
        "risk_mode": "NORMAL",
        "deploy_recommendation": "Deploy on ranked candidates — standard allocation.",
    },
    "HIGH_CONVICTION": {
        "risk_mode": "OFFENSIVE",
        "deploy_recommendation": "Full allocation allowed — high-conviction macro tape.",
    },
}


def _classify_market_conviction(score: float) -> str:
    s = max(0.0, min(100.0, _to_float(score, 50.0)))
    if s <= 20:
        return "HOSTILE"
    if s <= 40:
        return "DEFENSIVE"
    if s <= 60:
        return "NEUTRAL"
    if s <= 80:
        return "FAVORABLE"
    return "HIGH_CONVICTION"


def build_sector_commander_panel() -> dict[str, Any]:
    """Read bot-persisted sector commander state (no core imports — dashboard-safe)."""
    state = _read_json(_SECTOR_COMMANDER_STATE)
    if not state:
        return {"enabled": True, "warming": True, "sectors": {}, "rankings": {}, "rotation_events": []}
    snap = state.get("sectors") or {}
    return {
        "enabled": True,
        "ts": _to_float(state.get("updated_at"), time.time()),
        "sectors": snap,
        "rankings": state.get("rankings") or {},
        "rotation_events": (state.get("rotation_events") or [])[-15:],
        "forensics": state.get("forensics") or {},
        "score_deltas": _SECTOR_COMMANDER_SCORE_DELTA,
    }


def build_market_conviction_panel() -> dict[str, Any]:
    """Read bot-persisted market conviction state (no core imports — dashboard-safe)."""
    state = _read_json(_MARKET_CONVICTION_STATE)
    if not state:
        score = 50.0
        mstate = "NEUTRAL"
        return {
            "enabled": True,
            "ts": time.time(),
            "market_conviction_score": score,
            "market_state": mstate,
            "classification": mstate,
            "risk_mode": "BALANCED",
            "capital_deploy_recommendation": "Awaiting bot cycle",
            "should_deploy_capital": True,
            "entries_blocked": False,
            "max_entries_per_cycle": None,
            "consensus_floor_boost": 0.0,
            "position_size_mult": 0.75,
            "inputs": {},
            "input_rows": [],
            "bands": [
                {"state": "HOSTILE", "range": "0–20"},
                {"state": "DEFENSIVE", "range": "21–40"},
                {"state": "NEUTRAL", "range": "41–60"},
                {"state": "FAVORABLE", "range": "61–80"},
                {"state": "HIGH_CONVICTION", "range": "81–100"},
            ],
            "btc_bias": "neutral",
            "warming": True,
        }
    score = _to_float(state.get("market_conviction_score"), 50.0)
    mstate = str(state.get("market_state") or _classify_market_conviction(score))
    policy = _MARKET_CONVICTION_POLICY.get(mstate) or _MARKET_CONVICTION_POLICY["NEUTRAL"]
    inputs = state.get("inputs") if isinstance(state.get("inputs"), dict) else {}
    return {
        "enabled": bool(state.get("enabled", True)),
        "ts": _to_float(state.get("timestamp"), time.time()),
        "market_conviction_score": score,
        "market_state": mstate,
        "classification": mstate,
        "risk_mode": str(state.get("risk_mode") or policy.get("risk_mode")),
        "capital_deploy_recommendation": str(
            state.get("capital_deploy_recommendation") or policy.get("deploy_recommendation")
        ),
        "should_deploy_capital": bool(state.get("should_deploy_capital", mstate not in ("HOSTILE",))),
        "entries_blocked": bool(state.get("entries_blocked")),
        "max_entries_per_cycle": state.get("max_entries_per_cycle"),
        "consensus_floor_boost": _to_float(state.get("consensus_floor_boost")),
        "position_size_mult": _to_float(state.get("position_size_mult"), 1.0),
        "inputs": inputs,
        "input_rows": [
            {"key": k, "label": k.replace("_", " ").title(), "score": _to_float(v)}
            for k, v in sorted(inputs.items())
        ],
        "bands": [
            {"state": "HOSTILE", "range": "0–20"},
            {"state": "DEFENSIVE", "range": "21–40"},
            {"state": "NEUTRAL", "range": "41–60"},
            {"state": "FAVORABLE", "range": "61–80"},
            {"state": "HIGH_CONVICTION", "range": "81–100"},
        ],
        "btc_bias": str(state.get("btc_bias") or "neutral"),
    }


def build_entry_quality_panel() -> dict[str, Any]:
    """Read bot-persisted entry quality ranking preview (no core imports — dashboard-safe)."""
    state = _read_json(_ENTRY_QUALITY_STATE)
    preview = state.get("preview") if isinstance(state.get("preview"), list) else []
    weights = state.get("weights") if isinstance(state.get("weights"), dict) else {}
    bands = state.get("quality_bands") if isinstance(state.get("quality_bands"), list) else []
    if not bands:
        bands = [
            {"class": "POOR", "range": "0–40", "multiplier": 0.50},
            {"class": "AVERAGE", "range": "41–60", "multiplier": 0.80},
            {"class": "GOOD", "range": "61–80", "multiplier": 1.10},
            {"class": "ELITE", "range": "81–100", "multiplier": 1.30},
        ]
    if not weights:
        weights = {
            "sector_health": 0.25,
            "market_breadth": 0.20,
            "btc_alignment": 0.15,
            "volume_quality": 0.15,
            "structure_quality": 0.10,
            "orderbook_quality": 0.05,
            "recent_pair_performance": 0.05,
            "predictive_confidence": 0.05,
        }
    return {
        "enabled": bool(state.get("enabled", True)),
        "ts": _to_float(state.get("timestamp"), time.time()),
        "candidate_count": int(state.get("candidate_count") or len(preview) or 0),
        "preview": preview,
        "quality_bands": bands,
        "weights": weights,
        "multipliers": {"POOR": 0.50, "AVERAGE": 0.80, "GOOD": 1.10, "ELITE": 1.30},
    }


def build_cross_sectional_alpha_panel() -> dict[str, Any]:
    try:
        from core.intelligence.cross_sectional_alpha import build_dashboard_payload

        live = build_dashboard_payload()
        from core.intelligence.cross_sectional_alpha_forensics import (
            build_dashboard_payload as build_forensics,
        )

        forensics = build_forensics()
        return {"live": live, "forensics": forensics}
    except Exception as exc:
        return {"enabled": False, "error": str(exc)[:200]}
