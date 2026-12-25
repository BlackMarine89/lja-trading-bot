"""
Exit efficiency analytics — MFE/MAE, capture ratio, runner loss, path replay.

Read-only: reconstructs trade paths from exchange candles (Bybit primary, Binance fallback).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import math
import os
import statistics as st
import time
from collections import defaultdict
from typing import Any
from core.exchange import wilayah

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
WIB_OFFSET_S = 7 * 3600
FEE_RT = 0.002
DEFAULT_STOP_PCT = 0.02
POST_EXIT_HOURS = 24

PATH_CACHE = os.path.join(_REPO, "data", "_exit_path_cache.json")
ANALYTICS_OUT = os.path.join(_REPO, "data", "exit_analytics.json")
REPORT_OUT = os.path.join(_REPO, "data", "exit_analytics_report.json")

CONFIGS = {
    "A_current": {"trigger": 0.010, "retrace": 0.006, "min_lock": 0.004},
    "B": {"trigger": 0.015, "retrace": 0.010, "min_lock": 0.004},
    "C": {"trigger": 0.020, "retrace": 0.012, "min_lock": 0.005},
    "D": {"trigger": 0.025, "retrace": 0.015, "min_lock": 0.006},
}

PW_EXIT_REASONS = frozenset(
    {"PROFIT_WATCH", "PROFIT_FLOOR_STOP", "CONSENSUS_EXIT", "PROFIT_LOCK"}
)

RUNNER_THRESHOLDS = (0.02, 0.05, 0.10, 0.15)


def _ts_wib_to_ms(s: str) -> int:
    d = dt.datetime.strptime(s.strip(), "%Y-%m-%d %H:%M:%S")
    return int((d.replace(tzinfo=dt.timezone.utc).timestamp() - WIB_OFFSET_S) * 1000)


def _pctile(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return s[int(k)]
    return s[f] * (c - k) + s[c] * (k - f)


def _hist_buckets(vals: list[float], edges: list[float]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in range(len(edges) - 1):
        lo, hi = edges[i], edges[i + 1]
        label = f"{lo:g}-{hi:g}%"
        out[label] = sum(1 for v in vals if lo <= v < hi)
    hi_label = f">={edges[-1]:g}%"
    out[hi_label] = sum(1 for v in vals if v >= edges[-1])
    return out


def _efficiency_label(score: float) -> str:
    if score < 0.2:
        return "severe_leakage"
    if score < 0.4:
        return "weak"
    if score < 0.6:
        return "acceptable"
    if score < 0.8:
        return "strong"
    return "exceptional"


def load_live_trades(*, include_archive: bool = False) -> list[dict[str, Any]]:
    paths = [os.path.join(_REPO, "data", "trade_history.json")]
    if include_archive:
        paths.append(
            os.path.join(_REPO, "archive", "pre_reset_20260618_201824", "data", "trade_history.json")
        )
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for p in paths:
        if not os.path.isfile(p):
            continue
        try:
            data = json.load(open(p, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for t in data.get("trades") or []:
            if not isinstance(t, dict):
                continue
            src = str(t.get("source") or "").upper()
            los = str(t.get("live_or_shadow") or "").lower()
            if src and src not in ("LIVE",) and los != "live":
                continue
            if los == "shadow":
                continue
            tid = str(t.get("trade_id") or "")
            key = tid or f"{t.get('pair')}|{t.get('closed_at')}|{t.get('entry_price')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(dict(t))
    out.sort(key=lambda x: str(x.get("closed_at") or x.get("closed_at_str") or ""))
    return out


def normalize_reason(trade: dict[str, Any]) -> str:
    raw = str(trade.get("exit_reason_raw") or trade.get("exit_reason") or "")
    ep = float(trade.get("entry_price") or 0)
    sl = float(trade.get("stop_loss") or 0)
    try:
        from core.execution.exit_layers import normalize_exit_reason

        code = normalize_exit_reason(raw)
        if code in ("STOP_LOSS", "HARD_STOP_LOSS") and ep > 0 and sl > ep * 1.001:
            return "PROFIT_FLOOR_STOP"
        return code
    except Exception:
        return str(trade.get("exit_reason") or "BOT_EXIT").upper()


def _make_exchange():
    import ccxt

    ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True, "options": {"defaultType": "spot"}}))
    try:
        ex.load_markets()
    except Exception as e:
        log.warning("Bybit markets load failed: %s", e)
    return ex


def _fetch_ohlcv_range(
    ex: Any,
    pair: str,
    start_ms: int,
    end_ms: int,
    timeframe: str = "1m",
) -> list[list]:
    """Paginated OHLCV; returns [ts, o, h, l, c, v] rows in range."""
    tf_ms = {"1m": 60_000, "5m": 300_000, "15m": 900_000}.get(timeframe, 60_000)
    rows: list[list] = []
    since = start_ms - tf_ms
    limit = 1000
    attempts = 0
    while since < end_ms and attempts < 50:
        attempts += 1
        try:
            batch = ex.fetch_ohlcv(pair, timeframe=timeframe, since=since, limit=limit)
        except Exception as e:
            log.debug("fetch_ohlcv %s %s: %s", pair, timeframe, e)
            break
        if not batch:
            break
        for r in batch:
            ts = int(r[0])
            if start_ms <= ts <= end_ms:
                rows.append(r)
        since = int(batch[-1][0]) + tf_ms
        if len(batch) < limit:
            break
    rows.sort(key=lambda r: r[0])
    # dedupe timestamps
    dedup: list[list] = []
    last_ts = -1
    for r in rows:
        if r[0] != last_ts:
            dedup.append(r)
            last_ts = r[0]
    return dedup


def fetch_trade_paths(
    trades: list[dict[str, Any]],
    *,
    post_exit_hours: float = POST_EXIT_HOURS,
    use_cache: bool = True,
    save_cache: bool = True,
) -> dict[str, dict]:
    cache: dict[str, dict] = {}
    if use_cache and os.path.isfile(PATH_CACHE):
        try:
            cache = json.load(open(PATH_CACHE, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    ex = _make_exchange()
    fb_ex = None

    for i, t in enumerate(trades):
        tid = str(t.get("trade_id") or i)
        if cache.get(tid, {}).get("in_trade"):
            continue
        pair = str(t.get("pair") or "")
        o, c = t.get("opened_at"), t.get("closed_at")
        if not (pair and o and c):
            cache[tid] = {"err": "missing fields"}
            continue
        try:
            oms = _ts_wib_to_ms(str(o))
            cms = _ts_wib_to_ms(str(c))
        except ValueError:
            cache[tid] = {"err": "bad timestamps"}
            continue
        post_end = cms + int(post_exit_hours * 3600 * 1000)
        best_tf = "1m"
        in_rows: list[list] = []
        post_rows: list[list] = []
        for tf in ("1m", "5m", "15m"):
            in_rows = _fetch_ohlcv_range(ex, pair, oms - 60_000, cms + 120_000, tf)
            if in_rows:
                best_tf = tf
                post_rows = _fetch_ohlcv_range(ex, pair, cms, post_end, tf)
                break
        if not in_rows and fb_ex is None:
            import ccxt

            fb_ex = ccxt.binance({"enableRateLimit": True})
            try:
                fb_ex.load_markets()
            except Exception:
                pass
        if not in_rows and fb_ex is not None:
            for tf in ("1m", "5m", "15m"):
                in_rows = _fetch_ohlcv_range(fb_ex, pair, oms - 60_000, cms + 120_000, tf)
                if in_rows:
                    best_tf = f"binance_{tf}"
                    post_rows = _fetch_ohlcv_range(fb_ex, pair, cms, post_end, tf)
                    break
        if not in_rows:
            cache[tid] = {"err": "no candles"}
            continue
        cache[tid] = {
            "timeframe": best_tf,
            "in_trade": in_rows,
            "post_exit": post_rows,
            "opened_ms": oms,
            "closed_ms": cms,
        }
        if i % 10 == 0 and save_cache:
            json.dump(cache, open(PATH_CACHE, "w", encoding="utf-8"))

    if save_cache:
        json.dump(cache, open(PATH_CACHE, "w", encoding="utf-8"))
    return cache


def _path_extremes(candles: list[list], entry: float, *, long: bool = True) -> tuple[float, float]:
    if not candles or entry <= 0:
        return 0.0, 0.0
    hi = max(float(r[2]) for r in candles)
    lo = min(float(r[3]) for r in candles)
    if long:
        mfe = (hi - entry) / entry * 100.0
        mae = (lo - entry) / entry * 100.0
    else:
        mfe = (entry - lo) / entry * 100.0
        mae = (entry - hi) / entry * 100.0
    return mfe, mae


def _post_exit_runner(candles: list[list], exit_px: float, *, long: bool = True) -> dict[str, Any]:
    if not candles or exit_px <= 0:
        return {"post_max_pct": 0.0, "runners": {str(int(t * 100)): False for t in RUNNER_THRESHOLDS}}
    hi = max(float(r[2]) for r in candles)
    lo = min(float(r[3]) for r in candles)
    if long:
        post_max = (hi - exit_px) / exit_px * 100.0
        runners = {f"{int(t * 100)}": hi >= exit_px * (1 + t) for t in RUNNER_THRESHOLDS}
    else:
        post_max = (exit_px - lo) / exit_px * 100.0
        runners = {f"{int(t * 100)}": lo <= exit_px * (1 - t) for t in RUNNER_THRESHOLDS}
    return {"post_max_pct": post_max, "runners": runners}


def _realized_pct(trade: dict[str, Any]) -> float:
    v = float(trade.get("realized_pnl_pct") or trade.get("pnl_pct") or 0)
    return v


def _original_stop_px(trade: dict[str, Any], entry: float) -> float:
    sl_pct = float(trade.get("sl_pct") or 0)
    ep = entry
    reason = normalize_reason(trade)
    if reason in ("HARD_STOP_LOSS", "STOP_LOSS") and 0.004 <= abs(sl_pct) <= 0.05 and sl_pct > 0:
        return ep * (1 - sl_pct)
    if ep > 0 and float(trade.get("stop_loss") or 0) < ep * 0.995:
        return float(trade["stop_loss"])
    return ep * (1 - DEFAULT_STOP_PCT)


def _floor_pct(peak: float, cfg: dict[str, float]) -> float:
    f = max(cfg["min_lock"], peak - cfg["retrace"])
    if peak >= FEE_RT:
        f = max(FEE_RT, f)
    return f


def simulate_path_policy(
    entry: float,
    stop_px: float,
    tp_px: float,
    candles: list[list],
    cfg: dict[str, float],
) -> tuple[float, str]:
    """Replay in-trade candles under profit-watch policy. Returns pnl decimal, reason."""
    peak = 0.0
    armed = False
    for _ts, _o, hi, lo, close, _v in candles:
        peak = max(peak, (hi - entry) / entry)
        if lo <= stop_px:
            return (stop_px - entry) / entry - FEE_RT, "HARD_SL"
        if hi >= tp_px:
            return (tp_px - entry) / entry - FEE_RT, "TAKE_PROFIT"
        cur = (close - entry) / entry
        if peak >= cfg["trigger"]:
            armed = True
        if armed:
            if cur <= 0:
                return cur - FEE_RT, "PW_ANTILOSS"
            fl = _floor_pct(peak, cfg)
            if cur <= fl:
                return cur - FEE_RT, "PW_RETRACE"
    if not candles:
        return 0.0, "NO_PATH"
    last = float(candles[-1][4])
    return (last - entry) / entry - FEE_RT, "WINDOW_END"


def analyze_trade(
    trade: dict[str, Any],
    path: dict[str, Any],
) -> dict[str, Any] | None:
    entry = float(trade.get("entry_price") or 0)
    exit_px = float(trade.get("exit_price") or 0)
    if entry <= 0 or exit_px <= 0:
        return None
    in_c = path.get("in_trade") or []
    post_c = path.get("post_exit") or []
    if not in_c:
        return None

    long = str(trade.get("side") or "LONG").upper() != "SHORT"
    mfe, mae = _path_extremes(in_c, entry, long=long)
    realized = _realized_pct(trade)
    capture = (realized / mfe) if mfe > 0.01 and realized > 0 else None
    eff = capture
    post = _post_exit_runner(post_c, exit_px, long=long)

    return {
        "trade_id": trade.get("trade_id"),
        "pair": trade.get("pair"),
        "strategy": trade.get("strategy_name") or trade.get("strategy"),
        "regime": trade.get("regime"),
        "exit_reason": normalize_reason(trade),
        "exit_reason_raw": trade.get("exit_reason_raw"),
        "duration_minutes": float(trade.get("duration_minutes") or 0),
        "entry_price": entry,
        "exit_price": exit_px,
        "realized_pnl_pct": realized,
        "mfe_pct": round(mfe, 4),
        "mae_pct": round(mae, 4),
        "capture_ratio": round(capture, 4) if capture is not None else None,
        "exit_efficiency": round(eff, 4) if eff is not None else None,
        "efficiency_label": _efficiency_label(eff) if eff is not None else "n/a",
        "post_exit_max_pct": round(post["post_max_pct"], 4),
        "runner_2pct": post["runners"].get("2", False),
        "runner_5pct": post["runners"].get("5", False),
        "runner_10pct": post["runners"].get("10", False),
        "runner_15pct": post["runners"].get("15", False),
        "timeframe": path.get("timeframe"),
        "is_winner": realized > 0,
    }


def _agg_block(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"n": 0}
    pnls = [_realized_pct(r) for r in rows]
    mfes = [r["mfe_pct"] for r in rows]
    maes = [r["mae_pct"] for r in rows]
    caps = [r["capture_ratio"] for r in rows if r.get("capture_ratio") is not None]
    effs = [r["exit_efficiency"] for r in rows if r.get("exit_efficiency") is not None]
    winner_caps = [c for c in caps if c is not None and c >= 0]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    n = len(rows)
    gw, gl = sum(wins), abs(sum(losses)) or 1e-9
    runners = {
        f"runner_{k}pct": sum(1 for r in rows if r.get(f"runner_{k}pct"))
        for k in (2, 5, 10, 15)
    }
    return {
        "n": n,
        "win_rate": round(100 * len(wins) / n, 1),
        "avg_pnl_pct": round(st.mean(pnls), 4),
        "avg_mfe_pct": round(st.mean(mfes), 4),
        "avg_mae_pct": round(st.mean(maes), 4),
        "avg_capture_ratio": round(st.mean(winner_caps), 4) if winner_caps else None,
        "median_capture_ratio": round(st.median(winner_caps), 4) if winner_caps else None,
        "capture_p25": round(_pctile(winner_caps, 25), 4) if winner_caps else None,
        "capture_p50": round(_pctile(winner_caps, 50), 4) if winner_caps else None,
        "capture_p75": round(_pctile(winner_caps, 75), 4) if winner_caps else None,
        "capture_p90": round(_pctile(winner_caps, 90), 4) if winner_caps else None,
        "avg_exit_efficiency": round(st.mean(effs), 4) if effs else None,
        "profit_leakage_pct": round((1 - st.mean(winner_caps)) * 100, 2) if winner_caps else None,
        "winner_count_for_capture": len(winner_caps),
        "avg_hold_min": round(st.mean([r["duration_minutes"] for r in rows]), 1),
        "profit_factor": round(gw / gl, 2) if gl else None,
        "expectancy_pct": round(st.mean(pnls), 4),
        **runners,
        "runner_loss_rate_2pct": round(100 * runners["runner_2pct"] / n, 1),
        "runner_loss_rate_5pct": round(100 * runners["runner_5pct"] / n, 1),
    }


def _max_drawdown_pct(pnls: list[float]) -> float:
    eq = peak = 0.0
    max_dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = peak - eq
        max_dd = max(max_dd, dd)
    return max_dd


def run_config_replay(
    trades: list[dict[str, Any]],
    paths: dict[str, dict],
    configs: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    configs = configs or CONFIGS
    results: dict[str, Any] = {}
    for name, cfg in configs.items():
        pnls: list[float] = []
        caps: list[float] = []
        for i, t in enumerate(trades):
            tid = str(t.get("trade_id") or i)
            p = paths.get(tid, {})
            candles = p.get("in_trade") or []
            if not candles:
                continue
            entry = float(t.get("entry_price") or 0)
            if entry <= 0:
                continue
            stop_px = _original_stop_px(t, entry)
            tp_px = entry * (1 + float(t.get("tp_pct") or 0.04))
            sim_pnl, _ = simulate_path_policy(entry, stop_px, tp_px, candles, cfg)
            pnls.append(sim_pnl * 100)
            peak = max((float(r[2]) - entry) / entry * 100 for r in candles)
            if peak > 0.01:
                caps.append((sim_pnl * 100) / peak)
        wins = [x for x in pnls if x > 0]
        losses = [x for x in pnls if x <= 0]
        n = len(pnls) or 1
        gw, gl = sum(wins), abs(sum(losses)) or 1e-9
        results[name] = {
            "trigger_pct": cfg["trigger"] * 100,
            "retrace_pct": cfg["retrace"] * 100,
            "n": len(pnls),
            "net_pnl_pct": round(sum(pnls), 3),
            "win_rate": round(100 * len(wins) / n, 1),
            "profit_factor": round(gw / gl, 2),
            "expectancy_pct": round(st.mean(pnls), 4) if pnls else 0,
            "max_drawdown_pct": round(_max_drawdown_pct(pnls), 3),
            "avg_capture_ratio": round(st.mean(caps), 4) if caps else None,
        }
    best = max(results.items(), key=lambda x: x[1].get("expectancy_pct", -1e9))
    return {"configs": results, "recommended": best[0], "recommended_metrics": best[1]}


def profit_watch_audit(rows: list[dict[str, Any]]) -> dict[str, Any]:
    pw = [r for r in rows if r.get("exit_reason") in PW_EXIT_REASONS]
    if not pw:
        return {"n": 0, "note": "no profit-watch class exits in sample"}
    caps = [r["capture_ratio"] for r in pw if r.get("capture_ratio") is not None]
    mfes = [r["mfe_pct"] for r in pw]
    r2 = sum(1 for r in pw if r.get("runner_2pct"))
    r5 = sum(1 for r in pw if r.get("runner_5pct"))
    r10 = sum(1 for r in pw if r.get("runner_10pct"))
    n = len(pw)
    early = sum(1 for r in pw if r["mfe_pct"] < 1.5)
    tight = sum(1 for r in pw if r.get("capture_ratio") is not None and r["capture_ratio"] < 0.4)
    return {
        "n": n,
        "avg_mfe_at_exit_context_pct": round(st.mean(mfes), 3),
        "avg_capture_ratio": round(st.mean(caps), 4) if caps else None,
        "pct_peak_below_1_5pct": round(100 * early / n, 1),
        "pct_capture_below_40pct": round(100 * tight / len(caps), 1) if caps else None,
        "runner_after_exit_2pct": r2,
        "runner_after_exit_5pct": r5,
        "runner_after_exit_10pct": r10,
        "runner_loss_rate_2pct": round(100 * r2 / n, 1),
        "runner_loss_rate_5pct": round(100 * r5 / n, 1),
        "trigger_too_fast_signal": early / n > 0.5 if n else False,
        "retrace_too_tight_signal": (st.mean(caps) < 0.35) if caps else False,
    }


def run_full_audit(
    *,
    include_archive: bool = False,
    fetch_paths: bool = True,
    post_exit_hours: float = POST_EXIT_HOURS,
) -> dict[str, Any]:
    trades = load_live_trades(include_archive=include_archive)
    if fetch_paths:
        paths = fetch_trade_paths(
            trades,
            post_exit_hours=post_exit_hours,
            use_cache=True,
            save_cache=True,
        )
    elif os.path.isfile(PATH_CACHE):
        paths = json.load(open(PATH_CACHE, encoding="utf-8"))
    else:
        paths = {}

    analyzed: list[dict[str, Any]] = []
    errors = 0
    for i, t in enumerate(trades):
        tid = str(t.get("trade_id") or i)
        row = analyze_trade(t, paths.get(tid, {}))
        if row:
            analyzed.append(row)
        else:
            errors += 1

    mfes = [r["mfe_pct"] for r in analyzed]
    maes = [r["mae_pct"] for r in analyzed]
    caps = [r["capture_ratio"] for r in analyzed if r.get("capture_ratio") is not None]
    effs = [r["exit_efficiency"] for r in analyzed if r.get("exit_efficiency") is not None]

    by_reason: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_strategy: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_regime: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in analyzed:
        by_reason[r["exit_reason"]].append(r)
        by_strategy[str(r.get("strategy") or "unknown")].append(r)
        by_regime[str(r.get("regime") or "unknown")].append(r)

    reason_ranking = sorted(
        [
            {"exit_reason": k, **_agg_block(v)}
            for k, v in by_reason.items()
        ],
        key=lambda x: -(x.get("profit_leakage_pct") or 0 if x.get("winner_count_for_capture") else 0),
    )

    config_replay = run_config_replay(trades, paths)

    summary = _agg_block(analyzed)
    summary["paths_ok"] = len(analyzed)
    summary["paths_failed"] = errors
    summary["trade_count"] = len(trades)

    pw_audit = profit_watch_audit(analyzed)

    # Shift simulations for 8F using path replay
    shift_results: dict[str, Any] = {}
    base_a = CONFIGS["A_current"]
    shifts = [
        ("trigger_1.0_to_1.5", {**base_a, "trigger": 0.015}),
        ("trigger_1.0_to_2.0", {**base_a, "trigger": 0.020}),
        ("retrace_0.6_to_1.0", {**base_a, "retrace": 0.010}),
        ("retrace_0.6_to_1.2", {**base_a, "retrace": 0.012}),
    ]
    base_pnls: list[float] = []
    for i, t in enumerate(trades):
        tid = str(t.get("trade_id") or i)
        candles = (paths.get(tid) or {}).get("in_trade") or []
        if not candles:
            continue
        entry = float(t.get("entry_price") or 0)
        if entry <= 0:
            continue
        stop_px = _original_stop_px(t, entry)
        tp_px = entry * (1 + float(t.get("tp_pct") or 0.04))
        pnl, _ = simulate_path_policy(entry, stop_px, tp_px, candles, base_a)
        base_pnls.append(pnl * 100)
    base_total = sum(base_pnls)
    for label, cfg in shifts:
        pnls: list[float] = []
        for i, t in enumerate(trades):
            tid = str(t.get("trade_id") or i)
            candles = (paths.get(tid) or {}).get("in_trade") or []
            if not candles:
                continue
            entry = float(t.get("entry_price") or 0)
            if entry <= 0:
                continue
            stop_px = _original_stop_px(t, entry)
            tp_px = entry * (1 + float(t.get("tp_pct") or 0.04))
            pnl, _ = simulate_path_policy(entry, stop_px, tp_px, candles, cfg)
            pnls.append(pnl * 100)
        shift_results[label] = {
            "net_pnl_pct": round(sum(pnls), 3),
            "delta_vs_current_pct": round(sum(pnls) - base_total, 3),
            "n": len(pnls),
        }

    report = {
        "updated_at": time.time(),
        "updated_at_str": dt.datetime.now(dt.timezone(dt.timedelta(hours=7))).strftime(
            "%Y-%m-%d %H:%M:%S WIB"
        ),
        "summary": summary,
        "mfe_distribution": _hist_buckets(mfes, [0, 0.5, 1, 2, 5]),
        "mae_distribution": _hist_buckets([abs(x) for x in maes], [0, 0.5, 1, 2, 5]),
        "capture_ratio_distribution": _hist_buckets(
            [c * 100 for c in caps], [0, 20, 40, 60, 80]
        ),
        "exit_efficiency_distribution": _hist_buckets(
            [e * 100 for e in effs], [0, 20, 40, 60, 80]
        ),
        "exit_reason_ranking": reason_ranking,
        "exit_reason_comparison": {k: _agg_block(v) for k, v in by_reason.items()},
        "by_strategy": {k: _agg_block(v) for k, v in by_strategy.items()},
        "by_regime": {k: _agg_block(v) for k, v in by_regime.items()},
        "profit_watch_audit": pw_audit,
        "profit_watch_shift_simulation": shift_results,
        "config_recommendation": config_replay,
        "trades": analyzed,
    }
    return report


def save_report(report: dict[str, Any]) -> tuple[str, str]:
    os.makedirs(os.path.dirname(ANALYTICS_OUT), exist_ok=True)
    dashboard_payload = {
        k: report[k]
        for k in (
            "updated_at",
            "updated_at_str",
            "summary",
            "mfe_distribution",
            "mae_distribution",
            "capture_ratio_distribution",
            "exit_efficiency_distribution",
            "exit_reason_ranking",
            "exit_reason_comparison",
            "profit_watch_audit",
            "profit_watch_shift_simulation",
            "config_recommendation",
            "by_strategy",
        )
        if k in report
    }
    dashboard_payload["ready"] = True
    json.dump(dashboard_payload, open(ANALYTICS_OUT, "w", encoding="utf-8"), indent=2)
    json.dump(report, open(REPORT_OUT, "w", encoding="utf-8"), indent=2)
    return ANALYTICS_OUT, REPORT_OUT


def load_dashboard_analytics() -> dict[str, Any]:
    if not os.path.isfile(ANALYTICS_OUT):
        return {
            "ready": False,
            "message": "Run: python scripts/mfe_mae_audit.py",
        }
    try:
        data = json.load(open(ANALYTICS_OUT, encoding="utf-8"))
        data["ready"] = True
        return data
    except (OSError, json.JSONDecodeError):
        return {"ready": False, "message": "exit_analytics.json corrupt — re-run audit"}
