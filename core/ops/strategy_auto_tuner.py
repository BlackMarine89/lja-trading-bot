"""
Strategy auto-tuner — walk-forward evaluation + random search.

Shadow-safe: writes recommendations only; does not mutate live runtime.
"""

from __future__ import annotations

import json
import logging
import math
import os
import random
import time
from dataclasses import asdict, dataclass, field
from typing import Any

import pandas as pd

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TUNE_DIR = os.path.join(_REPO, "data", "auto_tune")


# ── Search space (bounded — no live risk sizing) ─────────────────────────────

SEARCH_SPACE: dict[str, list[Any]] = {
    "TECH_FILTER_MIN_COMPOSITE": [0.38, 0.42, 0.46, 0.50],
    "TECH_FILTER_SCORE_MULT": [0.10, 0.14, 0.18, 0.22],
    "TECH_EMA_MIN_SCORE": [0.40, 0.45, 0.50],
    "VOLUME_EXPANSION_MULT": [1.3, 1.5, 1.8, 2.0],
    "FIB_TP_DEFAULT": [0.618, 0.786, 1.0],
    "FIB_TP_MAX_EXTENSION_MULT": [1.20, 1.35, 1.50],
    "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE": [1.05, 1.20, 1.35],
    "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE_FULL": [0.95, 1.05, 1.15],
    "MIN_RISK_REWARD": [1.8, 2.0, 2.2],
    "ABSOLUTE_MIN_SIGNAL_SCORE_FLOOR": [0.44, 0.468, 0.50, 0.52],
    "EARLY_MOMENTUM_MIN_STRENGTH": [0.45, 0.55, 0.65],
    "MACD_FAST": [10, 12, 14],
    "MACD_SLOW": [22, 26, 30],
}

# Live score gate — evaluate in search but flagged shadow-only in output
SHADOW_ONLY_PARAMS = frozenset(
    {
        "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE",
        "SHADOW_CAP_PRESSURE_MIN_INCOMING_SCORE_FULL",
    }
)

LIVE_SENSITIVE_PARAMS = frozenset(
    {
        "LIVE_MIN_ENTRY_SCORE",
        "MAX_RISK_PER_TRADE_PCT",
        "MAX_PORTFOLIO_USAGE_PCT",
    }
)


@dataclass
class TuneTrial:
    trial_id: int
    params: dict[str, Any]
    score: float = 0.0
    profit_factor: float = 0.0
    win_rate: float = 0.0
    expectancy: float = 0.0
    trade_count: int = 0
    total_pnl_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    pairs_tested: int = 0
    duration_s: float = 0.0
    ts: float = field(default_factory=time.time)
    # Walk-forward out-of-sample metrics
    oos_score: float = 0.0
    oos_profit_factor: float = 0.0
    oos_win_rate: float = 0.0
    oos_expectancy: float = 0.0
    oos_trade_count: int = 0
    is_score: float = 0.0
    overfit_gap: float = 0.0


def _ensure_tune_dir() -> str:
    os.makedirs(TUNE_DIR, exist_ok=True)
    return TUNE_DIR


def sample_params(rng: random.Random | None = None) -> dict[str, Any]:
    r = rng or random.Random()
    return {k: r.choice(v) for k, v in SEARCH_SPACE.items()}


def _mock_orderbook(*_a: Any, **_k: Any) -> dict[str, list]:
    return {"bids": [[100.0, 1.0]], "asks": [[100.03, 1.0]]}


def _load_pair_data(
    pairs: list[str],
    *,
    limit: int = 200,
) -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]]:
    import data as d

    out: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]] = {}
    tf_p = str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h")
    tf_t = str(getattr(config, "TIMEFRAME_TREND", "4h") or "4h")
    tf_d = str(getattr(config, "TIMEFRAME_DAILY", "1d") or "1d")
    daily_limit = int(getattr(config, "DAILY_CANDLES_LIMIT", 120) or 120)
    for pair in pairs:
        try:
            df_p = d.fetch_ohlcv(pair, tf_p, limit=limit)
            df_t = d.fetch_ohlcv(pair, tf_t, limit=max(80, limit // 4))
            df_d = d.fetch_ohlcv(pair, tf_d, limit=daily_limit)
            if df_p is not None and not df_p.empty and len(df_p) >= 80:
                if df_t is None or df_t.empty:
                    df_t = df_p
                df_daily = df_d if df_d is not None and not df_d.empty else None
                out[pair] = (df_p.copy(), df_t.copy(), df_daily.copy() if df_daily is not None else None)
        except Exception as exc:
            log.debug("[AUTO_TUNE] ohlcv skip %s: %s", pair, exc)
    return out


def _apply_params(params: dict[str, Any]) -> dict[str, Any]:
    """Monkeypatch config attributes; return snapshot of originals."""
    orig: dict[str, Any] = {}
    for k, v in params.items():
        if k in LIVE_SENSITIVE_PARAMS:
            continue
        if hasattr(config, k):
            orig[k] = getattr(config, k)
        setattr(config, k, v)
    return orig


def _restore_params(orig: dict[str, Any]) -> None:
    for k, v in orig.items():
        setattr(config, k, v)


@dataclass
class _SimTrade:
    entry: float
    sl: float
    tp: float
    entry_i: int
    pnl_pct: float = 0.0
    win: bool = False


def _detect_regime_light(df: pd.DataFrame) -> str:
    try:
        from strategies.indicators import classify_regime_from_indicators

        return str(classify_regime_from_indicators(df).get("regime") or "UNKNOWN")
    except Exception:
        return "UNKNOWN"


def _walk_forward_pair(
    pair: str,
    df_primary: pd.DataFrame,
    df_trend: pd.DataFrame,
    *,
    start_bar: int = 80,
    step: int = 6,
    end_bar: int | None = None,
    df_daily: pd.DataFrame | None = None,
) -> list[_SimTrade]:
    """
    Fast walk-forward via technical filter composite + ATR/Fib SL/TP simulation.
    Differentiates param combos reliably on cached OHLCV.
    """
    from core.analysis.technical_filters import (
        evaluate_technical_filters,
        fibonacci_dynamic_tp,
        refine_take_profit_with_fib,
    )
    from strategy import _prepare

    trades: list[_SimTrade] = []
    open_t: _SimTrade | None = None
    n = len(df_primary)
    end = min(n - 4, end_bar) if end_bar is not None else n - 4
    min_comp = float(getattr(config, "TECH_FILTER_MIN_COMPOSITE", 0.42) or 0.42)
    daily_filter = bool(getattr(config, "DAILY_TREND_FILTER_ENABLED", True))

    for i in range(start_bar, end, step):
        if open_t is not None:
            bar = df_primary.iloc[i]
            hi = float(bar["high"])
            lo = float(bar["low"])
            if lo <= open_t.sl:
                open_t.pnl_pct = (open_t.sl - open_t.entry) / open_t.entry
                open_t.win = False
                trades.append(open_t)
                open_t = None
                continue
            if hi >= open_t.tp:
                open_t.pnl_pct = (open_t.tp - open_t.entry) / open_t.entry
                open_t.win = True
                trades.append(open_t)
                open_t = None
                continue

        if open_t is not None:
            continue

        if daily_filter and df_daily is not None and not df_daily.empty:
            try:
                from core.analysis.daily_trend import daily_macro_allows_entry

                allow, _macro = daily_macro_allows_entry(df_daily.iloc[: max(1, min(len(df_daily), (i // max(step, 1)) + 1))])
                if not allow:
                    continue
            except Exception:
                pass

        window_p = df_primary.iloc[: i + 1].copy()
        trend_idx = min(len(df_trend) - 1, max(0, (i * len(df_trend)) // max(n, 1)))
        window_t = df_trend.iloc[: trend_idx + 1].copy()
        if len(window_p) < 55:
            continue

        try:
            prep = _prepare(window_p)
            close = float(prep["close"].iloc[-1])
            atr_val = float(prep["atr"].iloc[-1])
            if close <= 0 or atr_val <= 0:
                continue
            atr_pct = atr_val / close
            regime = _detect_regime_light(prep)

            vol_now = float(window_p["volume"].iloc[-1]) if "volume" in window_p else 1.0
            vol_avg = float(window_p["volume"].iloc[-21:-1].mean()) if len(window_p) > 21 else vol_now
            vol_ratio = vol_now / max(vol_avg, 1.0)

            tech = evaluate_technical_filters(
                pair=pair,
                df_primary=window_p,
                df_trend=window_t if len(window_t) >= 30 else window_p,
                atr_pct=atr_pct,
                regime=regime,
                vol_ratio=vol_ratio,
            )
            composite = float(tech.get("composite_score") or 0)
            if composite < min_comp:
                continue

            entry = close
            sl_mult = 1.5
            tp_mult = 2.0 + composite * 1.5
            sl = entry - atr_val * sl_mult
            tp = entry + atr_val * tp_mult
            fib = fibonacci_dynamic_tp(entry=entry, df=window_p, direction="long")
            if fib.get("ok"):
                tp = refine_take_profit_with_fib(
                    entry=entry,
                    stop_loss=sl,
                    take_profit=tp,
                    fib=dict(fib),
                )
            if sl >= entry or tp <= entry:
                continue
            open_t = _SimTrade(entry=entry, sl=sl, tp=tp, entry_i=i)
        except Exception:
            continue

    if open_t is not None:
        last = float(df_primary["close"].iloc[-1])
        open_t.pnl_pct = (last - open_t.entry) / open_t.entry
        open_t.win = open_t.pnl_pct > 0
        trades.append(open_t)

    return trades


def _score_trades(trades: list[_SimTrade]) -> dict[str, float]:
    if not trades:
        return {
            "score": 0.0,
            "profit_factor": 0.0,
            "win_rate": 0.0,
            "expectancy": 0.0,
            "trade_count": 0,
            "total_pnl_pct": 0.0,
            "max_drawdown_pct": 0.0,
        }

    wins = [t for t in trades if t.win]
    losses = [t for t in trades if not t.win]
    gross_win = sum(t.pnl_pct for t in wins)
    gross_loss = abs(sum(t.pnl_pct for t in losses))
    pf = gross_win / max(gross_loss, 1e-9)
    wr = len(wins) / len(trades)
    exp = sum(t.pnl_pct for t in trades) / len(trades)
    total = sum(t.pnl_pct for t in trades)

    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for t in trades:
        equity *= 1.0 + t.pnl_pct
        peak = max(peak, equity)
        dd = (peak - equity) / peak
        max_dd = max(max_dd, dd)

    n = len(trades)
    score = (
        min(pf, 4.0) / 4.0 * 0.30
        + wr * 0.22
        + max(-0.05, min(exp * 50, 0.15)) / 0.15 * 0.23
        + min(n / 25.0, 1.0) * 0.15
        - min(max_dd, 0.25) / 0.25 * 0.10
    )
    if n < 3:
        score *= 0.35

    return {
        "score": round(score, 5),
        "profit_factor": round(pf, 4),
        "win_rate": round(wr, 4),
        "expectancy": round(exp, 6),
        "trade_count": n,
        "total_pnl_pct": round(total * 100, 4),
        "max_drawdown_pct": round(max_dd * 100, 4),
    }


def evaluate_params(
    params: dict[str, Any],
    pair_data: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]],
    *,
    trial_id: int = 0,
) -> TuneTrial:
    t0 = time.monotonic()
    orig = _apply_params(params)
    all_trades: list[_SimTrade] = []
    try:
        for pair, bundle in pair_data.items():
            df_p, df_t = bundle[0], bundle[1]
            df_d = bundle[2] if len(bundle) > 2 else None
            all_trades.extend(_walk_forward_pair(pair, df_p, df_t, df_daily=df_d))
    finally:
        _restore_params(orig)

    metrics = _score_trades(all_trades)
    return TuneTrial(
        trial_id=trial_id,
        params=dict(params),
        pairs_tested=len(pair_data),
        duration_s=round(time.monotonic() - t0, 2),
        **metrics,
    )


def _split_train_test(
    df: pd.DataFrame,
    *,
    train_pct: float,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    n = len(df)
    split = max(80, min(n - 20, int(n * train_pct)))
    return df.iloc[:split].copy(), df.iloc[split:].copy()


def _combine_walk_forward_score(
    is_metrics: dict[str, float],
    oos_metrics: dict[str, float],
    *,
    min_oos_trades: int = 5,
) -> dict[str, float]:
    is_score = float(is_metrics.get("score") or 0)
    oos_score = float(oos_metrics.get("score") or 0)
    oos_n = int(oos_metrics.get("trade_count") or 0)
    overfit_gap = max(0.0, is_score - oos_score)
    if oos_n < min_oos_trades:
        combined = oos_score * 0.35
    else:
        combined = is_score * 0.35 + oos_score * 0.65 - overfit_gap * 0.25
    return {
        "score": round(max(0.0, combined), 5),
        "is_score": round(is_score, 5),
        "oos_score": round(oos_score, 5),
        "overfit_gap": round(overfit_gap, 5),
    }


def evaluate_params_walk_forward(
    params: dict[str, Any],
    pair_data: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame | None]],
    *,
    trial_id: int = 0,
    train_pct: float = 0.70,
    min_oos_trades: int = 5,
) -> TuneTrial:
    """In-sample train window + out-of-sample test window per pair."""
    t0 = time.monotonic()
    orig = _apply_params(params)
    is_trades: list[_SimTrade] = []
    oos_trades: list[_SimTrade] = []
    try:
        for pair, bundle in pair_data.items():
            df_p, df_t = bundle[0], bundle[1]
            df_d = bundle[2] if len(bundle) > 2 else None
            df_p_is, df_p_oos = _split_train_test(df_p, train_pct=train_pct)
            n_is = len(df_p_is)
            trend_split = max(20, min(len(df_t) - 1, (n_is * len(df_t)) // max(len(df_p), 1)))
            df_t_is = df_t.iloc[: trend_split + 1].copy()
            df_t_oos = df_t.iloc[trend_split:].copy() if trend_split < len(df_t) else df_t.copy()
            is_trades.extend(
                _walk_forward_pair(
                    pair,
                    df_p_is,
                    df_t_is,
                    end_bar=len(df_p_is) - 1,
                    df_daily=df_d,
                )
            )
            oos_trades.extend(
                _walk_forward_pair(
                    pair,
                    df_p_oos,
                    df_t_oos,
                    start_bar=max(20, min(40, len(df_p_oos) // 4)),
                    df_daily=df_d,
                )
            )
    finally:
        _restore_params(orig)

    is_metrics = _score_trades(is_trades)
    oos_metrics = _score_trades(oos_trades)
    wf = _combine_walk_forward_score(is_metrics, oos_metrics, min_oos_trades=min_oos_trades)
    all_metrics = _score_trades(is_trades + oos_trades)
    return TuneTrial(
        trial_id=trial_id,
        params=dict(params),
        pairs_tested=len(pair_data),
        duration_s=round(time.monotonic() - t0, 2),
        score=wf["score"],
        is_score=wf["is_score"],
        oos_score=wf["oos_score"],
        overfit_gap=wf["overfit_gap"],
        profit_factor=float(oos_metrics.get("profit_factor") or 0),
        win_rate=float(oos_metrics.get("win_rate") or 0),
        expectancy=float(oos_metrics.get("expectancy") or 0),
        trade_count=int(all_metrics.get("trade_count") or 0),
        total_pnl_pct=float(oos_metrics.get("total_pnl_pct") or 0),
        max_drawdown_pct=float(oos_metrics.get("max_drawdown_pct") or 0),
        oos_profit_factor=float(oos_metrics.get("profit_factor") or 0),
        oos_win_rate=float(oos_metrics.get("win_rate") or 0),
        oos_expectancy=float(oos_metrics.get("expectancy") or 0),
        oos_trade_count=int(oos_metrics.get("trade_count") or 0),
    )


def apply_recommended_params(params: dict[str, Any]) -> dict[str, Any]:
    """Apply tunable params to live config (respects LIVE_SENSITIVE_PARAMS)."""
    applied: dict[str, Any] = {}
    for k, v in params.items():
        if k in LIVE_SENSITIVE_PARAMS or k in SHADOW_ONLY_PARAMS:
            continue
        if hasattr(config, k):
            setattr(config, k, v)
            applied[k] = v
    return applied


def run_walk_forward_reoptimization(
    *,
    trials: int = 40,
    seed: int = 42,
    pairs: list[str] | None = None,
    train_pct: float = 0.70,
    min_oos_trades: int = 5,
    auto_apply: bool = False,
) -> TuneTrial | None:
    """Fixed-trial walk-forward re-optimization with OOS scoring."""
    _ensure_tune_dir()
    started = time.time()
    rng = random.Random(seed)
    test_pairs = pairs or default_pairs()
    pair_data = _load_pair_data(test_pairs, limit=int(getattr(config, "CANDLES_LIMIT", 250) or 250))
    if not pair_data:
        log.error("[WALK_FORWARD] no OHLCV data — abort")
        return None

    log.info(
        "[WALK_FORWARD] reopt trials=%s pairs=%s train_pct=%.0f%%",
        trials,
        list(pair_data.keys()),
        train_pct * 100,
    )
    best: TuneTrial | None = None
    for trial_n in range(1, max(1, trials) + 1):
        params = sample_params(rng)
        try:
            trial = evaluate_params_walk_forward(
                params,
                pair_data,
                trial_id=trial_n,
                train_pct=train_pct,
                min_oos_trades=min_oos_trades,
            )
            append_trial(trial)
            best = update_leaderboard(trial, best)
            log.info(
                "[WALK_FORWARD] trial=%s score=%.4f oos=%.4f pf=%.2f wr=%.1f%% "
                "oos_trades=%s gap=%.3f best=%.4f",
                trial_n,
                trial.score,
                trial.oos_score,
                trial.oos_profit_factor,
                trial.oos_win_rate * 100,
                trial.oos_trade_count,
                trial.overfit_gap,
                best.score if best else 0,
            )
        except Exception as exc:
            log.warning("[WALK_FORWARD] trial=%s failed: %s", trial_n, exc)

    if best:
        env_path = write_recommended_env(best)
        wf_path = os.path.join(TUNE_DIR, "walk_forward_result.json")
        with open(wf_path, "w", encoding="utf-8") as f:
            json.dump(asdict(best), f, indent=2, allow_nan=False)
        log.info("[WALK_FORWARD] complete best_score=%.4f env=%s", best.score, env_path)
        if auto_apply:
            applied = apply_recommended_params(best.params)
            log.warning("[WALK_FORWARD] auto-applied %s params to live config", len(applied))

    write_status(
        started_at=started,
        ends_at=time.time(),
        trials_done=trials,
        best=best,
        last_trial=best,
        phase="walk_forward_complete",
    )
    return best


def load_shadow_baseline() -> dict[str, Any]:
    """Current shadow portfolio aggregate for reference."""
    path = os.path.join(_REPO, "data", "ml", "shadow_portfolios.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, encoding="utf-8") as f:
            store = json.load(f)
        ports = store.get("portfolios") if isinstance(store, dict) else {}
        if not isinstance(ports, dict):
            return {}
        total_trades = 0
        total_pnl = 0.0
        wins = 0
        for port in ports.values():
            if not isinstance(port, dict):
                continue
            st = port.get("stats") if isinstance(port.get("stats"), dict) else {}
            total_trades += int(st.get("trade_count") or 0)
            total_pnl += float(st.get("total_pnl_quote") or 0)
            wins += int(st.get("win_count") or 0)
        return {
            "shadow_trades": total_trades,
            "shadow_pnl": round(total_pnl, 4),
            "shadow_win_rate": round(wins / max(total_trades, 1), 4),
        }
    except Exception:
        return {}


def append_trial(trial: TuneTrial) -> None:
    _ensure_tune_dir()
    path = os.path.join(TUNE_DIR, "trials.jsonl")
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(trial), allow_nan=False) + "\n")


def update_leaderboard(trial: TuneTrial, best: TuneTrial | None) -> TuneTrial:
    _ensure_tune_dir()
    if best is None or trial.score > best.score:
        best = trial
    path = os.path.join(TUNE_DIR, "leaderboard.json")
    payload = {
        "updated_at": time.time(),
        "best": asdict(best),
        "top_score": best.score,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, allow_nan=False)
    return best


def write_recommended_env(best: TuneTrial) -> str:
    _ensure_tune_dir()
    lines = [
        "# Auto-tune recommended config — review before applying",
        f"# Generated {time.strftime('%Y-%m-%d %H:%M:%S %z')}",
        f"# Score={best.score} PF={best.profit_factor} WR={best.win_rate} trades={best.trade_count}",
        "",
    ]
    for k, v in sorted(best.params.items()):
        if k in LIVE_SENSITIVE_PARAMS:
            continue
        lines.append(f"{k}={v}")
    path = os.path.join(TUNE_DIR, "recommended.env")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def write_status(
    *,
    started_at: float,
    ends_at: float,
    trials_done: int,
    best: TuneTrial | None,
    last_trial: TuneTrial | None,
    phase: str = "running",
) -> None:
    _ensure_tune_dir()
    remain = max(0.0, ends_at - time.time())
    payload = {
        "phase": phase,
        "started_at": started_at,
        "ends_at": ends_at,
        "remaining_s": round(remain),
        "remaining_h": round(remain / 3600, 2),
        "trials_done": trials_done,
        "best": asdict(best) if best else None,
        "last_trial": asdict(last_trial) if last_trial else None,
        "shadow_baseline": load_shadow_baseline(),
        "updated_at": time.time(),
    }
    path = os.path.join(TUNE_DIR, "status.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, allow_nan=False)


def default_pairs() -> list[str]:
    raw = getattr(config, "FALLBACK_PAIRS", None) or [
        "BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "HBAR/USDT", "DOGE/USDT",
    ]
    return list(raw)[:6]


def run_search_loop(
    *,
    duration_s: float = 8 * 3600,
    seed: int = 42,
    pairs: list[str] | None = None,
    checkpoint_every: int = 10,
) -> TuneTrial | None:
    """Random search until duration elapsed."""
    _ensure_tune_dir()
    started = time.time()
    ends = started + duration_s
    rng = random.Random(seed)
    test_pairs = pairs or default_pairs()

    log.info(
        "[AUTO_TUNE] start duration_h=%.1f pairs=%s ends=%s",
        duration_s / 3600,
        test_pairs,
        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ends)),
    )

    pair_data = _load_pair_data(test_pairs)
    if not pair_data:
        log.error("[AUTO_TUNE] no OHLCV data — abort")
        write_status(
            started_at=started,
            ends_at=ends,
            trials_done=0,
            best=None,
            last_trial=None,
            phase="failed_no_data",
        )
        return None

    log.info("[AUTO_TUNE] loaded %s pairs with OHLCV", len(pair_data))
    best: TuneTrial | None = None
    trial_n = 0

    while time.time() < ends:
        trial_n += 1
        params = sample_params(rng)
        try:
            trial = evaluate_params(params, pair_data, trial_id=trial_n)
            append_trial(trial)
            best = update_leaderboard(trial, best)
            log.info(
                "[AUTO_TUNE] trial=%s score=%.4f pf=%.2f wr=%.1f%% trades=%s dur=%.1fs best=%.4f",
                trial_n,
                trial.score,
                trial.profit_factor,
                trial.win_rate * 100,
                trial.trade_count,
                trial.duration_s,
                best.score if best else 0,
            )
        except Exception as exc:
            log.warning("[AUTO_TUNE] trial=%s failed: %s", trial_n, exc)

        if trial_n % checkpoint_every == 0:
            write_status(
                started_at=started,
                ends_at=ends,
                trials_done=trial_n,
                best=best,
                last_trial=trial,
            )

    if best:
        env_path = write_recommended_env(best)
        log.info("[AUTO_TUNE] complete best_score=%.4f env=%s", best.score, env_path)

    write_status(
        started_at=started,
        ends_at=ends,
        trials_done=trial_n,
        best=best,
        last_trial=trial,
        phase="complete",
    )
    _write_morning_summary(best, trial_n, started, ends)
    return best


def _write_morning_summary(
    best: TuneTrial | None,
    trials: int,
    started: float,
    ends: float,
) -> None:
    path = os.path.join(TUNE_DIR, "morning_summary.md")
    lines = [
        "# Auto-Tune 8H Summary",
        "",
        f"- Started: {time.strftime('%Y-%m-%d %H:%M', time.localtime(started))}",
        f"- Ended: {time.strftime('%Y-%m-%d %H:%M', time.localtime(ends))}",
        f"- Trials: {trials}",
        "",
    ]
    if best:
        lines.extend(
            [
                "## Best Strategy",
                "",
                f"| Metric | Value |",
                f"|--------|-------|",
                f"| Score | {best.score} |",
                f"| Profit Factor | {best.profit_factor} |",
                f"| Win Rate | {best.win_rate * 100:.1f}% |",
                f"| Trades | {best.trade_count} |",
                f"| Total PnL % | {best.total_pnl_pct}% |",
                f"| Max DD % | {best.max_drawdown_pct}% |",
                "",
                "### Parameters",
                "```",
                *[f"{k}={v}" for k, v in sorted(best.params.items())],
                "```",
                "",
                "Apply: `source data/auto_tune/recommended.env` then restart bot.",
            ]
        )
    else:
        lines.append("No valid trials completed.")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
