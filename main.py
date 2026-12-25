"""
main.py — Trading Bot Main Loop  (PATCHED: Adaptive Swing Timing)
──────────────────────────────────────────────────────────────────
Key changes from previous version:
  • Scan interval changed from 15s → 90s (swing mode)
  • BTC bias cached — recalculated every BIAS_CACHE_SEC (5 min)
  • Regime cache per pair — skips redundant detect_regime calls
  • No repeated NO TRADE logging — throttled per pair
  • BTC bearish no longer hard-blocks altcoins in evaluate_pair
    (strategy.generate_signal() now owns that via weighted scoring)
  • Removed dead code from post-main() hybrid loop stubs
"""

import logging
import os
try:                                                       # 12 Okt 2026: jaringan cadangan lewat VPS (aktif hanya bila NET_BACKUP_PROXY_URL diisi; utama tetap jaringan Mac)
    from core.net import failover as _net_failover
    _net_failover.pasang()
except Exception:
    pass
try:                                                       # 10 Okt 2026: kill -USR1 <pid> menulis tumpukan semua utas ke logs/stacks.log (untuk menelusuri CPU tinggi)
    import faulthandler as _fh_mod
    import signal as _fh_sig
    _fh_file = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "stacks.log"), "a")
    _fh_mod.register(_fh_sig.SIGUSR1, file=_fh_file, all_threads=True)
except Exception:
    pass
import sys
import threading
try:
    from core.ops import cpu_profiler as _cpu_prof
    _cpu_prof.mulai()                                      # aktif hanya bila CPU_PROFILE=1 di .env
except Exception:
    pass
import time
import uuid
import signal
from pathlib import Path
from typing import Any, Callable

import pandas as pd

import config
from config import canon_pair as _cpair
from core.logging.logger import get_logger


def _install_fatal_hooks() -> None:
    """Persist unhandled exceptions to logs/fatal.log (survives stderr truncation)."""
    import traceback

    log_dir = Path(__file__).resolve().parent / "logs"
    log_dir.mkdir(exist_ok=True)
    crash_path = log_dir / "fatal.log"
    prev_hook = sys.excepthook

    def _log_unhandled(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            prev_hook(exc_type, exc, tb)
            return
        try:
            with open(crash_path, "a", encoding="utf-8") as f:
                f.write(
                    f"\n--- unhandled {time.strftime('%Y-%m-%d %H:%M:%S %z')} "
                    f"pid={os.getpid()} ---\n"
                )
                traceback.print_exception(exc_type, exc, tb, file=f)
        except OSError:
            pass
        prev_hook(exc_type, exc, tb)

    sys.excepthook = _log_unhandled
    try:
        import faulthandler

        fh = open(crash_path, "a", encoding="utf-8")
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        pass


_install_fatal_hooks()
import data as d
from strategy import generate_signal, get_btc_bias, get_last_btc_context, get_last_entry_analysis
from core.analysis.regime_detector import detect_regime, detect_regime_detail, LOW_PARTICIPATION
from core.risk.risk import RiskManager, effective_max_open_positions
from core.risk.exposure_governance import (
    soft_limit_open_positions,
    build_exposure_runtime_snapshot,
    collect_exposure_alerts,
    effective_exposure_count,
    standard_entry_min_final_score,
    merge_exposure_into_ml_shadow,
    grid_slots_remaining,
)
from core.analysis.market_scanner import scan_market_for_watchlist
from core.data.api_budget import get_budget_stats
from core.ops.trading_mode import (
    executes_on_exchange,
    live_learning_active,
    strategy_gates_active,
    wallet_gates_active,
)


def _merge_api_health_payload(circuit: dict, budget: dict) -> dict:
    """Single runtime ``api_health`` object — circuit breaker + request budget."""
    c = dict(circuit) if isinstance(circuit, dict) else {}
    b = dict(budget) if isinstance(budget, dict) else {}
    hybrid = bool(b.get("hybrid_split_budget"))
    out: dict = {
        "healthy": bool(c.get("healthy", True)),
        "degraded": bool(c.get("degraded", False)) or bool(b.get("degraded_mode", False)),
        "circuit": c,
        "budget": b,
        "limit_per_minute": b.get("limit_per_minute"),
        "used_last_minute": b.get("used_last_minute"),
        "remaining": b.get("remaining"),
        "throttle_count": b.get("throttle_count"),
        "cache_hit_ratio": b.get("cache_hit_ratio"),
        "paused_low_priority": b.get("paused_low_priority"),
        "cooldown_active": b.get("cooldown_active"),
        "hybrid": hybrid,
    }
    if hybrid:
        out["binance"] = {
            "used_weight": int(b.get("weight_used_last_minute") or 0),
            "limit_weight": int(b.get("weight_limit_per_minute") or 0),
            "remaining_weight": int(b.get("weight_remaining") or 0),
            "ip_banned": bool(b.get("ip_banned")),
        }
        out["bybit"] = {
            "used": int(b.get("execution_used_last_minute") or 0),
            "limit": int(b.get("execution_limit_per_minute") or 0),
            "remaining": int(b.get("execution_remaining") or 0),
        }
        ax = b.get("ascendex") if isinstance(b.get("ascendex"), dict) else {}
        if ax or str(getattr(config, "SHADOW_MARKET_DATA_SOURCE", "") or "").lower() in (
            "ascendex",
            "ascend",
        ):
            out["ascendex"] = {
                "used": int(ax.get("used_last_minute") or 0),
                "limit": int(ax.get("limit_per_minute") or 0),
                "remaining": int(ax.get("remaining") or 0),
                "source": str(getattr(config, "SHADOW_MARKET_DATA_SOURCE", "ascendex") or "ascendex"),
            }
    return out
from core.risk.adaptive_compression import (
    position_size_compression_multiplier,
    should_block_standard_entry_for_compression,
    trade_quality_min_final_score,
)
from ml.ml_engine import record_trade_learning_outcome
from execution import (
    ExecutionEngine,
    is_benign_open_position_skip,
    treasury_entry_blocked,
)
from strategy import get_skip_stats as _get_skip_stats, reset_skip_stats as _reset_skip_stats
from core.prediction.predictive_market_behavior import (
    assess_predictive_market_behavior,
    predictive_evaluate,
    predictive_finalize_full,
)
from core.prediction.pair_personality import observe_pair_session
from core.analysis.pair_execution_intelligence import record_trade_outcome
from core.prediction.prediction_accuracy_store import append_prediction_event, rollup_last_n
from core.recovery.position_recovery import (
    run_recovery,
    run_paper_recovery,
    save_position_on_open,
    remove_position_on_close,
    periodic_live_reconciliation,
    run_light_live_reconciliation,
)
from core.analysis.orderbook_analyzer import (
    check_entry_conditions,
    get_orderbook_metrics,
    liquidity_size_factor,
)
from core.recovery.trade_memory import (record_trade, log_learning_summary, compute_stats,
                          write_daily_summary, write_live_positions,
                          print_terminal_summary, append_equity_point,
                          TradePersistenceError)
from capital_tracker import CapitalTracker
from grid_strategy import build_grid_plan, grid_to_signal, should_disable_grid
from core.persistence.portfolio_state import log_portfolio_snapshot
from core.quote_money import fmt_money, quote_asset

log = get_logger("main")


def _maybe_record_missed(
    *,
    pair: str,
    reason: str,
    price_quote: float,
    predictive_pre: dict | None,
    btc_ctx: str = "",
    ml_score: float | None = None,
    conviction: float | None = None,
    spread_pct: float = 0.0,
    regime: str = "",
    trap_override: float | None = None,
) -> None:
    if not bool(getattr(config, "MISSED_OPPORTUNITY_TRACKING_ENABLED", True)):
        return
    try:
        from core.behavior.bot_hooks import record_skip_event

        pre = predictive_pre if isinstance(predictive_pre, dict) else {}
        tr = trap_override if trap_override is not None else float(pre.get("trap_probability") or 0)
        ml = ml_score if ml_score is not None else float(pre.get("predictive_confidence") or 0)
        record_skip_event(
            {
                "pair": pair,
                "decision": "SKIP",
                "reason": str(reason),
                "conviction": conviction,
                "ml_score": ml,
                "btc_context": str(btc_ctx or ""),
                "spread": spread_pct,
                "trap": tr,
                "regime": str(regime or ""),
                "price_at_skip": float(price_quote or 0),
                "timestamp": time.time(),
            }
        )
    except Exception:
        log.debug("[%s] missed_opp telemetry skipped", pair, exc_info=True)


def _build_execution_governance_snapshot(engine) -> dict:
    try:
        from core.execution.governance_trace import build_execution_governance_snapshot

        return build_execution_governance_snapshot(engine)
    except Exception:
        return {}


def _build_intelligence_layer_snapshot(engine) -> dict:
    try:
        from core.intelligence.trading_intelligence import build_intelligence_dashboard_snapshot

        return build_intelligence_dashboard_snapshot(engine)
    except Exception:
        return {}


_BOT_START_TIME = time.time()
_WARMUP_SECONDS = config.WARMUP_MINUTES * 60
_HQ_ML_LAST: dict[str, float] = {}


def _reconcile_dashboard_hint(engine, cycle: int) -> str:
    """
    Read-only dashboard text for periodic live reconciliation cadence.
    Does not invoke reconciliation (see periodic_live_reconciliation in-loop).
    """
    tm = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if tm != "live":
        return "n/a (paper mode)"
    ln = max(1, int(getattr(config, "LIGHT_RECONCILE_EVERY_N_CYCLES", 1) or 1))
    fast_on = int(cycle) % ln == 0
    fast_txt = "fast reconcile runs this cycle" if fast_on else f"fast next when cycle % {ln} == 0"
    if not bool(getattr(engine, "_exchange_ready", False)):
        return f"skipped (exchange not ready) at cycle {cycle} | {fast_txt}"
    n = int(getattr(config, "RECONCILE_LIVE_EVERY_N_CYCLES", 0) or 0)
    if n <= 0:
        return f"full reconcile disabled (RECONCILE_LIVE_EVERY_N_CYCLES=0); {fast_txt}"
    full_on = int(cycle) % n == 0
    full_txt = (
        "full reconcile runs this cycle — see [RECONCILE_FULL]"
        if full_on
        else f"full idle (cycle {cycle}; next when cycle % {n} == 0)"
    )
    return f"{full_txt}; {fast_txt}"


def _safe_mode_dashboard_block() -> dict:
    try:
        from core.ops.safe_mode import get_safe_mode

        return get_safe_mode().dashboard_block()
    except Exception:
        return {}


def _emit_wallet_consistency(
    engine: Any,
    risk: Any,
    *,
    cycle: int,
    total_equity: float,
) -> None:
    """Monitoring-only wallet vs bot vs risk vs dashboard equity check."""
    try:
        from core.ops.wallet_consistency import emit_wallet_reconcile

        emit_wallet_reconcile(
            engine,
            risk,
            cycle=cycle,
            cycle_total_equity=float(total_equity or 0),
        )
    except Exception:
        log.debug("[WALLET_RECONCILE] skipped", exc_info=True)


def _foundation_cycle_hooks(
    engine: Any,
    *,
    risk: Any,
    cycle: int,
    cycle_duration_s: float,
) -> None:
    """Snapshot, health monitor, cycle timing — never raises."""
    try:
        from core.ops.cycle_monitor import record_cycle_duration
        from core.ops.health_monitor import HealthMonitor
        from core.ops.structured_logging import set_log_context
        from core.ops.startup_lifecycle import trading_active

        set_log_context(cycle=int(cycle))
        setattr(engine, "_last_cycle_timing", record_cycle_duration(int(cycle), float(cycle_duration_s)))
        try:
            from core.ops.screening_perf import record_cycle_perf

            record_cycle_perf(int(cycle), float(cycle_duration_s))
        except Exception:
            pass
        hm = HealthMonitor()
        health_payload = hm.tick(
            engine, cycle=cycle, cycle_duration_s=cycle_duration_s, risk=risk
        )
        setattr(engine, "_last_health_tick", health_payload)
        if risk is not None:
            try:
                setattr(
                    engine,
                    "_runtime_open_positions",
                    int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0),
                )
            except Exception:
                pass
        setattr(engine, "_last_market_tick_ts", __import__("time").time())
        try:
            from core.ops.live_monitoring import emit_heartbeat, emit_status_summary

            emit_heartbeat(
                engine,
                cycle=cycle,
                risk=risk,
                cycle_duration_s=cycle_duration_s,
                health_payload=health_payload,
            )
            emit_status_summary(engine, cycle=cycle, risk=risk)
        except Exception:
            log.debug("[LIVE_MONITOR] heartbeat skipped", exc_info=True)
        try:
            from core.analytics.post_exit_runner import finalize_due

            finalize_due(time.time())
        except Exception:
            log.debug("[POST_EXIT_RUNNER] finalize skipped", exc_info=True)
        try:
            if str(getattr(config, "TRADING_MODE", "paper") or "paper").lower() == "paper":
                from core.ops.reconciliation_engine import try_release_paper_trading_gate
                from core.ops.startup_lifecycle import trading_active as _ta

                if not _ta(engine):
                    try_release_paper_trading_gate(engine)
        except Exception:
            log.debug("[PAPER GATE] release check skipped", exc_info=True)
        if trading_active(engine):
            setattr(engine, "_trading_enabled", True)
        elif float(getattr(engine, "_warmup_until", 0) or 0) > 0:
            until = float(getattr(engine, "_warmup_until", 0) or 0)
            if time.time() >= until and not bool(
                getattr(engine, "_safe_mode_active", False)
            ):
                setattr(engine, "_trading_enabled", bool(
                    getattr(engine, "_trading_eligible_after_warmup", False)
                ))
        try:
            import config as _cfg

            _ws_every = int(
                getattr(_cfg, "BINANCE_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", 30)
                if str(getattr(_cfg, "EXCHANGE", "")).lower() == "binance"
                else getattr(_cfg, "BYBIT_WS_MAIN_LOOP_ENSURE_EVERY_N_CYCLES", 5) or 5
            )
            _mode = str(
                getattr(engine, "mode", getattr(_cfg, "TRADING_MODE", "paper"))
                or "paper"
            ).strip().lower()
            if _ws_every > 0 and int(cycle) % _ws_every == 0:
                from core.exchange.exchange_ws_facade import ensure_private_ws_healthy

                _ws_st = ensure_private_ws_healthy(mode=_mode, cycle=int(cycle))
                setattr(engine, "_last_ws_ensure", _ws_st)
            from core.exchange.exchange_ws_facade import (
                ensure_public_ws_healthy,
                public_ws_ensure_every_n_cycles,
                public_ws_sync_every_n_cycles,
                sync_public_ws_subscriptions,
            )

            _pub_every = int(public_ws_ensure_every_n_cycles())
            if _pub_every > 0 and int(cycle) % _pub_every == 0:
                _pub_st = ensure_public_ws_healthy(cycle=int(cycle))
                setattr(engine, "_last_public_ws_ensure", _pub_st)
            _pub_sync_every = int(public_ws_sync_every_n_cycles())
            if _pub_sync_every > 0 and int(cycle) % _pub_sync_every == 0:
                _watchlist = _ws_sync_watchlist(engine)
                _pub_sync = sync_public_ws_subscriptions(
                    engine=engine,
                    watchlist=list(_watchlist or []),
                    cycle=int(cycle),
                )
                setattr(engine, "_last_public_ws_sync", _pub_sync)
        except Exception:
            log.debug("[BYBIT_WS_ENSURE] skipped", exc_info=True)

        # ── Binance Public WS (backup untuk live) — SEPARATE try/except ──
        try:
            from core.exchange.binance_public_ws_bootstrap import (
                maybe_start_binance_public_ws,
                ensure_binance_public_ws_healthy,
            )
            maybe_start_binance_public_ws()
            if int(cycle) % 30 == 0:
                _bws_st = ensure_binance_public_ws_healthy(cycle=int(cycle))
                if not _bws_st.get("ok") and not _bws_st.get("skipped"):
                    log.info("[BINANCE_WS] status: %s", _bws_st)
        except Exception as _bws_e:
            log.warning("[BINANCE_WS] non-fatal: %s", _bws_e)

        try:
            every = int(getattr(config, "TELEGRAM_COMMAND_POLL_EVERY_N_CYCLES", 3) or 3)
            if every > 0 and int(cycle) % every == 0:
                from core.ops.telegram_commands import poll_telegram_commands

                poll_telegram_commands(
                    engine,
                    risk,
                    cycle=int(cycle),
                    equity=float(getattr(engine, "_telegram_equity", 0) or 0),
                    cash=float(getattr(engine, "_telegram_cash", 0) or 0),
                )
        except Exception:
            log.debug("[TELEGRAM_CMD] poll skipped", exc_info=True)
        try:
            ups_every = int(getattr(config, "UPS_POWER_CHECK_EVERY_N_CYCLES", 1) or 1)
            if ups_every > 0 and int(cycle) % ups_every == 0:
                from core.ops.ups_power_guard import tick_ups_power_guard

                tick_ups_power_guard(engine=engine)
        except Exception:
            log.debug("[UPS_POWER] tick skipped", exc_info=True)
    except Exception:
        log.debug("[FOUNDATION] cycle hooks skipped", exc_info=True)


def _try_emit_runtime_dashboard_state(
    *,
    cycle: int,
    cycle_start: float,
    engine,
    risk,
    health,
    capital,
    quote_cash: float,
    total_equity: float,
    btc_bias_last: str,
    pairs_tracked: int,
    alerts: list,
    trading_paused: bool,
    trading_pause_reason: str,
) -> None:
    """
    Best-effort write for terminal UI (``data/runtime_state.json``).
    Never raises; must never affect trading.
    """
    try:
        setattr(engine, "_dashboard_equity", float(total_equity or 0))
        extra_alerts: list[str] = []
        try:
            pop = getattr(engine, "pop_ops_alerts", None)
            if callable(pop):
                extra_alerts = [str(x) for x in (pop() or []) if str(x).strip()]
        except Exception:
            log.debug("[DASHBOARD] pop_ops_alerts failed", exc_info=True)
        try:
            from core.ops.critical_alerts import drain_critical_alerts

            extra_alerts = drain_critical_alerts() + extra_alerts
        except Exception:
            log.debug("[DASHBOARD] drain_critical_alerts failed", exc_info=True)
        try:
            from core.ops.api_key_reminder import dashboard_alerts as _api_key_alerts

            extra_alerts = _api_key_alerts() + extra_alerts
        except Exception:
            log.debug("[DASHBOARD] api key reminder skipped", exc_info=True)
        merged_alerts = (extra_alerts + [str(x) for x in (alerts or [])])[:12]

        from ui.utils.runtime_state import (
            RUNTIME_STATE_PATH,
            write_runtime_state,
        )

        from core.persistence.capital_accounting import (
            calculate_trading_pnl,
            load_capital_accounting,
        )
        from core.persistence.open_positions_mtm import compute_unrealized_open_positions
        from core.persistence.trade_history_json import (
            compute_realized_stats,
            load_trade_history_json,
            recent_trades_for_dashboard,
        )
        from ui.utils.dashboard_metrics import compute_recovery_flags, compute_risk_exposure

        pnl_quote, pnl_pct = 0.0, 0.0
        try:
            if capital is not None and total_equity > 0:
                pnl_quote, pnl_pct = capital.true_pnl(total_equity)
        except Exception:
            log.warning("[DASHBOARD] true_pnl unavailable this cycle", exc_info=True)
        _acct = load_capital_accounting()
        _pnl_acct = calculate_trading_pnl(float(total_equity or 0), _acct)
        if capital is not None and total_equity > 0:
            # ── PENJAGA KONSISTENSI PnL (28 Sep 2026) ────────────────────
            #
            # Dua sumber akuntansi hidup berdampingan:
            #   calculate_trading_pnl() -> modal yang DIDEKLARASIKAN
            #   capital.true_pnl()      -> modal hasil DETEKSI ALIRAN
            #
            # Baris ini dulu menimpa yang pertama dengan yang kedua tanpa
            # syarat. Bila deteksi aliran memakai baseline yang salah, PnL yang
            # ditampilkan bisa berlawanan arah dengan ekuitas sebenarnya.
            #
            # Dashboard melaporkan UNTUNG padahal bot RUGI. Itu kesalahan
            # paling berbahaya yang bisa ditampilkan sebuah dashboard, dan
            # ia tidak melempar error apa pun.
            #
            # Aturannya sekarang: deteksi aliran hanya boleh menimpa kalau
            # ia CONSISTEN dengan identitas dasar
            #     pnl == ekuitas - modal - deposit + withdrawal
            # Kalau tidak, akuntansi deklaratif yang menang — ia yang bisa
            # diperiksa dengan tangan.
            _dek = float(_pnl_acct.get("trading_pnl", 0.0) or 0.0)
            _alir = float(pnl_quote)
            if _acct.get("aliran_sumber") == "bybit_transaction_log":
                # 21 Okt 2026: live -> setoran/penarikan dari Log Transaksi Bybit (core/exchange/bybit_aliran) adalah sumber resmi;
                # deteksi aliran capital.json (tebakan dari lonjakan ekuitas) tidak dipakai.
                _pnl_acct["pnl_sumber"] = "bybit (modal awal + setoran/penarikan dari Log Transaksi)"
            elif abs(_alir - _dek) <= 1.0:
                _pnl_acct["trading_pnl"] = _alir
                _pnl_acct["trading_pnl_pct"] = float(pnl_pct)
                _pnl_acct["net_invested_capital"] = float(capital.baseline)
                _pnl_acct["starting_capital"] = float(capital.baseline)
            else:
                _pnl_acct["pnl_sumber"] = "deklaratif (deteksi aliran ditolak)"
                _pnl_acct["pnl_selisih_sumber"] = round(_alir - _dek, 2)
                log.warning(
                    "[PNL_SUMBER] deteksi aliran ditolak: true_pnl=%.2f vs "
                    "deklaratif=%.2f (selisih %.2f) — capital.json kemungkinan "
                    "memuat aliran hantu; dashboard memakai angka deklaratif",
                    _alir, _dek, _alir - _dek,
                )
        crypto_mtm = max(0.0, float(total_equity) - float(quote_cash))
        try:
            h = health.status()
            if not isinstance(h, dict):
                h = {}
        except Exception:
            log.warning("[DASHBOARD] health.status() failed; using empty api_health", exc_info=True)
            h = {}
        _raw_mode = str(getattr(engine, "mode", config.TRADING_MODE) or "paper").strip().lower()
        from dashboard.display_mode import dashboard_display_mode

        mode = dashboard_display_mode(_raw_mode)
        reconcile_status = _reconcile_dashboard_hint(engine, int(cycle))
        _state_path = os.path.abspath(RUNTIME_STATE_PATH)
        _n_pos = len(getattr(engine, "open_positions", []) or [])
        log.info("[DASHBOARD] emitting runtime state path=%s", _state_path)
        log.info(
            "[DASHBOARD] equity=%s positions=%s mode=%s cycle=%s",
            total_equity,
            _n_pos,
            mode,
            cycle,
        )
        try:
            pos_rows, total_unrealized_quote = compute_unrealized_open_positions(engine)
        except Exception:
            log.warning("[DASHBOARD] unrealized MTM failed", exc_info=True)
            pos_rows, total_unrealized_quote = [], 0.0

        try:
            from core.recovery.position_recovery import merge_untracked_wallet_dashboard_rows

            _pre = len(pos_rows or [])
            pos_rows = merge_untracked_wallet_dashboard_rows(pos_rows, engine)
            _added = len(pos_rows or []) - _pre
            if _added > 0:
                log.info(
                    "[DASHBOARD] merged %s untracked wallet row(s) into positions view",
                    _added,
                )
        except Exception:
            log.debug("[DASHBOARD] untracked wallet merge skipped", exc_info=True)

        ml_shadow: dict = {}
        try:
            import config as cfg

            if not getattr(cfg, "ENABLE_SHADOW", 0):
                ml_shadow = {"enabled": False, "reason": "ENABLE_SHADOW=0"}
            else:
                from core.ml.shadow_engine import run_shadow_ml_tick

                b = float(getattr(cfg, "SHADOW_ML_BUDGET_S", 0.06) or 0.06)
                ml_shadow = run_shadow_ml_tick(
                    engine,
                    list(pos_rows or []),
                    int(cycle),
                    str(btc_bias_last or "neutral"),
                    budget_s=b,
                )
        except Exception:
            log.warning("[DASHBOARD] shadow ML tick failed", exc_info=True)
            ml_shadow = {
                "enabled": False,
                "observation_only": True,
                "no_live_orders": True,
                "learning_health": "emit_error",
                "last_error": "tick_failed",
                "disabled_reason": "emit_exception",
            }

        try:
            ml_shadow = merge_exposure_into_ml_shadow(ml_shadow, engine, risk)
        except Exception:
            log.debug("[DASHBOARD] merge_exposure_into_ml_shadow failed", exc_info=True)

        exp_snap: dict = {}
        try:
            exp_snap = build_exposure_runtime_snapshot(engine, risk)
        except Exception:
            exp_snap = {}
        try:
            ml_shadow = dict(ml_shadow) if isinstance(ml_shadow, dict) else {}
            ml_shadow["prediction_accuracy_rollups"] = rollup_last_n(120)
        except Exception:
            log.debug("[DASHBOARD] prediction rollup skipped", exc_info=True)
        pred_dash: dict = {}
        try:
            pred_dash = dict(getattr(engine, "_predictive_dashboard", {}) or {})
            pred_dash["prediction_accuracy_rollups"] = rollup_last_n(120)
        except Exception:
            pred_dash = {}
        cal_layer: dict = {}
        try:
            from core.risk.adaptive_compression import (
                compressed_operational_target,
                drawdown_compression_caps,
            )
            from core.risk.equity_spread_filter import effective_max_spread_frac

            caps = drawdown_compression_caps(risk)
            cal_layer = {
                **caps,
                "compressed_target": compressed_operational_target(risk),
                "spread_limit_pct": effective_max_spread_frac(
                    str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT"),
                    equity_quote=float(total_equity or 0),
                )
                * 100.0,
                "universe_mode": str(
                    (getattr(engine, "_scanner_dashboard", {}) or {})
                    .get("scan_meta", {})
                    .get("universe_mode", "")
                ),
            }
            try:
                import strategy as strat_mod

                _ea = strat_mod.get_last_entry_analysis()
                if isinstance(_ea, dict) and _ea:
                    cal_layer["entry_analysis"] = dict(_ea)
                _bc = strat_mod.get_last_btc_context()
                if isinstance(_bc, dict) and _bc:
                    cal_layer["btc_context"] = dict(_bc)
            except Exception:
                log.debug("[DASHBOARD] entry_analysis/btc_context merge skipped", exc_info=True)
        except Exception:
            cal_layer = {}
        try:
            eff0 = int(exp_snap.get("effective_exposure", 0) or 0)
            merged_alerts = (collect_exposure_alerts(eff0) + merged_alerts)[:12]
        except Exception:
            pass

        _net_inv = float(
            _pnl_acct.get("starting_capital", _pnl_acct.get("net_invested_capital", 0))
            or 0
        )
        try:
            _closed_trades = load_trade_history_json()
            _rstats = compute_realized_stats(_closed_trades, net_invested_capital=_net_inv)
            _leg_ex = int(_rstats.get("legacy_trades_excluded") or 0)
            if _leg_ex > 0:
                log.info(
                    "[REALIZED_STATS] scope=%s trades=%s excluded_legacy=%s pnl=%.2f",
                    _rstats.get("stats_scope"),
                    _rstats.get("total_trades"),
                    _leg_ex,
                    float(_rstats.get("total_realized_pnl_quote") or 0),
                )
            _recent = recent_trades_for_dashboard(_closed_trades, 5)
            try:
                from core.persistence.live_trade_ledger import load_live_history

                _ledger_recent = []
                for _row in load_live_history(limit=20):
                    if str(_row.get("status") or "").upper() in ("ENTRY", "OPEN"):
                        continue
                    _ledger_recent.append(
                        {
                            "pair": str(_row.get("pair") or ""),
                            "live_or_shadow": str(_row.get("live_or_shadow") or "live"),
                            "result": "WIN"
                            if float(_row.get("pnl") or 0) > 0
                            else ("LOSS" if float(_row.get("pnl") or 0) < 0 else "FLAT"),
                            "pnl_pct": float(_row.get("pnl_pct") or 0),
                            "exit_reason": str(_row.get("exit_reason") or ""),
                            "realized_pnl_quote": float(_row.get("pnl") or 0),
                            "hold_minutes": float(_row.get("hold_seconds") or 0) / 60.0,
                            "hold_label": "",
                        }
                    )
                    if len(_ledger_recent) >= 5:
                        break
                if _ledger_recent and not _recent:
                    try:
                        from core.analytics.trade_source_labels import enrich_row_source

                        _recent = [enrich_row_source(r) for r in _ledger_recent]
                    except Exception:
                        _recent = _ledger_recent
            except Exception:
                log.debug("[DASHBOARD] live ledger recent hydration skipped", exc_info=True)
        except Exception:
            log.warning("[DASHBOARD] realized trade stats failed", exc_info=True)
            _rstats = compute_realized_stats([], net_invested_capital=_net_inv)
            _recent = []

        _unreal_pct = (
            (float(total_unrealized_quote) / _net_inv * 100.0) if _net_inv > 0 else 0.0
        )

        _untracked_exp: dict = {}
        try:
            from core.execution.wallet_entry_guard import summarize_untracked_wallet_exposure

            _untracked_exp = summarize_untracked_wallet_exposure(engine)
        except Exception:
            _untracked_exp = {}

        _risk_exposure = compute_risk_exposure(
            pos_rows,
            equity_quote=float(total_equity or 0),
            total_unrealized_quote=float(total_unrealized_quote or 0),
            total_realized_quote=float(_rstats.get("total_realized_pnl_quote", 0) or 0),
            exposure_snapshot=exp_snap,
            untracked_wallet=_untracked_exp,
        )
        _recovery_flags = compute_recovery_flags(pos_rows, reconcile_status)

        _op_status: dict = {}
        try:
            from core.ops.overnight_safety import compute_live_status

            _scan_meta = (
                (getattr(engine, "_scanner_dashboard", {}) or {}).get("scan_meta") or {}
            )
            _op_status = compute_live_status(
                api_healthy=bool(health.is_healthy()),
                trading_paused=bool(trading_paused),
                scanner_meta=_scan_meta,
                skip_stats=_get_skip_stats(),
                cycles_since_signal=int(_cycles_since_signal),
            )
        except Exception:
            _op_status = {}

        behavior_layer: dict = {}
        try:
            from core.behavior.bot_hooks import build_behavior_dashboard_snapshot
            from core.ml import missed_opportunity_tracker as mot

            lp = str((pred_dash or {}).get("last_pair") or "")
            pre = (pred_dash or {}).get("pre")
            if isinstance(pre, dict) and lp:
                behavior_layer = build_behavior_dashboard_snapshot(
                    pair=lp,
                    predictive_pre=pre,
                    btc_context=str(btc_bias_last or ""),
                )
            mot.finalize_due(time.time())
            from core.ml import blocked_continuation_tracker as bct

            bct.finalize_due(time.time())
            try:
                from core.analytics import missed_edge_tracker as met

                met.finalize_due(time.time())
            except Exception:
                pass
            try:
                from core.ml import missed_opportunity_engine as smoe

                smoe.finalize_due(time.time())
            except Exception:
                pass
            from core.ml.online_learning_feedback import process_missed_outcomes_rollups

            process_missed_outcomes_rollups()
        except Exception:
            behavior_layer = {}

        shadow_lab: dict = {}
        try:
            import config as cfg

            if not getattr(cfg, "ENABLE_SHADOW", 0):
                shadow_lab = {"enabled": False, "reason": "ENABLE_SHADOW=0"}
            else:
                from core.ml.shadow_lab import run_shadow_lab_tick

                lab_budget = float(getattr(cfg, "SHADOW_LAB_BUDGET_S", 0.35) or 0.35)
                shadow_lab = run_shadow_lab_tick(
                    engine,
                    cycle=int(cycle),
                    btc_bias=str(btc_bias_last or "neutral"),
                    budget_s=lab_budget,
                )
                if isinstance(ml_shadow, dict):
                    ml_shadow["shadow_lab"] = shadow_lab
        except Exception as _shadow_err:
            log.error(
                "[DASHBOARD] shadow lab tick failed: %s",
                _shadow_err,
                exc_info=True,
            )
            try:
                from core.ml.shadow_lab import get_last_shadow_lab_payload

                shadow_lab = get_last_shadow_lab_payload() or {
                    "enabled": False,
                    "learning_health": "emit_error",
                }
                if shadow_lab.get("enabled"):
                    shadow_lab["learning_health"] = "emit_error_using_last_payload"
                shadow_lab["last_error"] = f"{type(_shadow_err).__name__}: {_shadow_err}"
                shadow_lab["last_error_ts"] = time.time()
            except Exception:
                shadow_lab = {
                    "enabled": False,
                    "learning_health": "emit_error",
                    "last_error": f"{type(_shadow_err).__name__}: {_shadow_err}",
                    "last_error_ts": time.time(),
                }
            if isinstance(ml_shadow, dict):
                ml_shadow["shadow_lab"] = shadow_lab
                # Hoist regime_diversity to top-level ml_shadow so it survives
                # the shadow_lab pop in write_runtime_state() and is visible
                # in the dashboard without digging into the sub-dict.
                if isinstance(shadow_lab, dict) and shadow_lab.get("regime_diversity"):
                    ml_shadow["regime_diversity"] = shadow_lab["regime_diversity"]

        shadow_live_rec: dict = {}
        try:
            from core.ml.shadow_live_recommendations import (
                build_recommendation_snapshot,
                process_disagreement_alerts,
                refresh_shadow_live_cache,
            )

            refresh_shadow_live_cache(
                engine,
                ml_shadow=ml_shadow if isinstance(ml_shadow, dict) else {},
                shadow_lab=shadow_lab if isinstance(shadow_lab, dict) else {},
            )
            _disag_alerts, _ = process_disagreement_alerts(
                engine,
                ml_shadow if isinstance(ml_shadow, dict) else {},
                list(pos_rows or []),
            )
            if _disag_alerts:
                merged_alerts = (_disag_alerts + merged_alerts)[:12]
            shadow_live_rec = build_recommendation_snapshot(engine)
            setattr(engine, "_shadow_live_recommendations", shadow_live_rec)
        except Exception:
            log.debug("[DASHBOARD] shadow_live_recommendations skipped", exc_info=True)

        celah_pasar: dict = {}
        try:
            from core.intelligence.opportunity_under_stress import build_celah_pasar_snapshot

            celah_pasar = build_celah_pasar_snapshot(engine)
            setattr(engine, "_celah_pasar", celah_pasar)
        except Exception:
            log.debug("[DASHBOARD] celah_pasar snapshot skipped", exc_info=True)

        portfolio_intel: dict = {}
        try:
            from core.portfolio.pil_observer import tick_portfolio_observer

            portfolio_intel = tick_portfolio_observer(
                engine,
                equity_quote=float(total_equity or 0),
                btc_bias=str(btc_bias_last or "neutral"),
            )
        except Exception:
            log.debug("[DASHBOARD] PIL observer tick skipped", exc_info=True)
            portfolio_intel = dict(getattr(engine, "_portfolio_intelligence", {}) or {})

        sector_rotation: dict = {}
        try:
            from core.sector_rotation import tick_sector_rotation_observer

            sector_rotation = tick_sector_rotation_observer(engine)
        except Exception:
            log.debug("[DASHBOARD] sector rotation observer skipped", exc_info=True)
            sector_rotation = dict(getattr(engine, "_sector_rotation", {}) or {})

        news_intelligence: dict = {}
        try:
            from core.news_intelligence.news_collector import tick_news_intelligence

            news_intelligence = tick_news_intelligence(engine)
            _news_fail_streak = 0
        except Exception:
            # PATCH-2C: sebelumnya log.debug (tidak terlihat). Kegagalan
            # berulang di sini berarti data berita tidak terkumpul sama sekali
            # dan itu pernah terjadi diam-diam (hanya 38 dari 358 hari punya
            # berita). Sekarang terlihat di log normal.
            _news_fail_streak = int(globals().get("_NEWS_FAIL_STREAK", 0)) + 1
            globals()["_NEWS_FAIL_STREAK"] = _news_fail_streak
            if _news_fail_streak >= 3:
                log.error(
                    "[DASHBOARD] news intelligence gagal %d siklus berturut-turut "
                    "— data berita TIDAK terkumpul", _news_fail_streak,
                    exc_info=True,
                )
            else:
                log.warning("[DASHBOARD] news intelligence tick gagal (ke-%d)",
                            _news_fail_streak, exc_info=True)
            news_intelligence = dict(getattr(engine, "_news_intelligence", {}) or {})

        capital_flow: dict = {}
        try:
            from core.capital_flow.sector_flow import tick_capital_flow_intelligence

            capital_flow = tick_capital_flow_intelligence(engine)
        except Exception:
            log.debug("[DASHBOARD] capital flow tick skipped", exc_info=True)
            capital_flow = dict(getattr(engine, "_capital_flow", {}) or {})

        sector_commander: dict = {}
        try:
            from core.intelligence.sector_commander import tick_sector_commander

            sector_commander = tick_sector_commander(engine)
        except Exception:
            log.debug("[DASHBOARD] sector commander tick skipped", exc_info=True)
            sector_commander = dict(getattr(engine, "_sector_commander", {}) or {})

        cross_sectional_alpha: dict = {}
        try:
            from core.intelligence.cross_sectional_alpha import tick_cross_sectional_alpha

            cross_sectional_alpha = tick_cross_sectional_alpha(engine)
        except Exception:
            log.debug("[DASHBOARD] cross-sectional alpha tick skipped", exc_info=True)
            cross_sectional_alpha = dict(getattr(engine, "_cross_sectional_alpha", {}) or {})

        exit_tuning: dict = {}
        entry_gate_cal: dict = {}
        post_patch_val: dict = {}
        full_ml_exp: dict = {}
        try:
            from core.ops.post_patch_validation import dashboard_snapshot as post_patch_dashboard

            post_patch_val = post_patch_dashboard()
            exit_tuning = post_patch_val  # legacy dashboard key
        except Exception:
            log.debug("[DASHBOARD] post-patch validation skipped", exc_info=True)
            post_patch_val = {}
            exit_tuning = {}
        try:
            from core.ops.entry_gate_calibration import dashboard_snapshot

            entry_gate_cal = dashboard_snapshot()
        except Exception:
            log.debug("[DASHBOARD] entry gate calibration skipped", exc_info=True)
            entry_gate_cal = {}
        try:
            from core.ml.full_ml_experiment import dashboard_snapshot as full_ml_dashboard

            full_ml_exp = full_ml_dashboard(engine)
            from core.ml.full_ml_exit_model import dashboard_snapshot as full_ml_exit_dashboard

            full_ml_exp["exit"] = full_ml_exit_dashboard()
        except Exception:
            log.debug("[DASHBOARD] full ml experiment skipped", exc_info=True)
            full_ml_exp = {}

        _ws_dash: dict = {}
        try:
            from core.exchange.exchange_ws_facade import get_ws_dashboard_snapshot

            _ws_dash = get_ws_dashboard_snapshot()
        except Exception:
            _ws_dash = {"ws_connected": False, "ws_mode": "rest", "exchange": str(getattr(config, "EXCHANGE", ""))}

        _api_key_reminders: dict = {}
        try:
            from core.ops.api_key_reminder import all_snapshots as _api_key_all_snapshots

            _api_key_reminders = _api_key_all_snapshots()
        except Exception:
            pass

        _tripwire_dash: dict = {}
        try:
            from core.ops.tripwire_monitor import dashboard_snapshot as _tripwire_dashboard

            _tripwire_dash = _tripwire_dashboard()
        except Exception:
            pass

        write_runtime_state(
            cycle=int(cycle),
            cycle_duration_s=max(0.0, time.time() - cycle_start),
            bot_started_at=float(_BOT_START_TIME),
            bot_uptime_s=max(0.0, time.time() - float(_BOT_START_TIME)),
            mode=mode,
            trading_mode_actual=_raw_mode.upper(),
            paper_simulate_live=bool(getattr(config, "PAPER_SIMULATE_LIVE", False)),
            equity_quote=float(total_equity or 0),
            current_equity=float(_pnl_acct.get("current_equity", total_equity or 0)),
            true_pnl_quote=float(pnl_quote),
            true_pnl_pct=float(pnl_pct),
            starting_capital=float(_pnl_acct.get("starting_capital", 0) or 0),
            total_deposit=float(_pnl_acct.get("total_deposit", 0) or 0),
            total_withdrawal=float(_pnl_acct.get("total_withdrawal", 0) or 0),
            net_invested_capital=float(_pnl_acct.get("net_invested_capital", 0) or 0),
            trading_pnl_quote=float(_pnl_acct.get("trading_pnl", 0) or 0),
            trading_pnl_pct=float(_pnl_acct.get("trading_pnl_pct", 0) or 0),
            total_realized_pnl_quote=float(_rstats.get("total_realized_pnl_quote", 0) or 0),
            realized_pnl_pct_vs_net=float(_rstats.get("realized_pnl_pct_vs_net", 0) or 0),
            total_unrealized_pnl_quote=float(total_unrealized_quote or 0),
            unrealized_pnl_pct_vs_net=float(_unreal_pct),
            realized_stats=dict(_rstats),
            recent_trades=list(_recent),
            cash_quote=float(quote_cash or 0),
            crypto_mtm_quote=float(crypto_mtm),
            btc_bias=str(btc_bias_last or "neutral"),
            open_positions_engine=len(getattr(engine, "open_positions", []) or []),
            open_positions_risk=int(
                getattr(getattr(risk, "state", None), "open_positions", 0) or 0
            ),
            api_healthy=bool(health.is_healthy()),
            exchange_ready=bool(getattr(engine, "_exchange_ready", False)),
            reconcile_every_n_cycles=int(
                getattr(config, "RECONCILE_LIVE_EVERY_N_CYCLES", 0) or 0
            ),
            light_reconcile_every_n_cycles=int(
                getattr(config, "LIGHT_RECONCILE_EVERY_N_CYCLES", 1) or 1
            ),
            reconcile_status=str(reconcile_status),
            pairs_tracked=int(pairs_tracked),
            positions=list(pos_rows),
            risk_exposure=dict(_risk_exposure),
            recovery_status=dict(_recovery_flags),
            alerts=merged_alerts,
            trading_paused=bool(trading_paused),
            trading_pause_reason=str(trading_pause_reason or ""),
            wallet_inventory_audit=dict(getattr(engine, "_last_wallet_inventory", {}) or {}),
            exposure_governance=dict(exp_snap) if isinstance(exp_snap, dict) else {},
            predictive_layer=dict(pred_dash) if isinstance(pred_dash, dict) else {},
            calibration_layer=dict(cal_layer) if isinstance(cal_layer, dict) else {},
            scanner_layer=dict(getattr(engine, "_scanner_dashboard", {}) or {}),
            api_health=_merge_api_health_payload(h, get_budget_stats()),
            api_key_reminders=dict(_api_key_reminders),
            bybit_api_reminder=dict(_api_key_reminders.get("bybit") or {}),
            tripwire=dict(_tripwire_dash),
            operational_status=dict(_op_status),
            cycle_focus=dict(getattr(engine, "_cycle_focus", {}) or {}),
            behavior_layer=dict(behavior_layer) if isinstance(behavior_layer, dict) else {},
            momentum_layer=dict(getattr(engine, "_mce_by_pair", {}) or {}),
            execution_governance=_build_execution_governance_snapshot(engine),
            intelligence_layer=_build_intelligence_layer_snapshot(engine),
            decision_trace=dict(getattr(engine, "_last_decision_trace", {}) or {}),
            shadow_live_recommendations=dict(shadow_live_rec) if isinstance(shadow_live_rec, dict) else {},
            celah_pasar=dict(celah_pasar) if isinstance(celah_pasar, dict) else {},
            portfolio_intelligence=dict(portfolio_intel) if isinstance(portfolio_intel, dict) else {},
            sector_rotation=dict(sector_rotation) if isinstance(sector_rotation, dict) else {},
            news_intelligence=dict(news_intelligence) if isinstance(news_intelligence, dict) else {},
            capital_flow=dict(capital_flow) if isinstance(capital_flow, dict) else {},
            sector_commander=dict(sector_commander) if isinstance(sector_commander, dict) else {},
            cross_sectional_alpha=dict(cross_sectional_alpha) if isinstance(cross_sectional_alpha, dict) else {},
            market_conviction=dict(getattr(engine, "_market_conviction", {}) or {}),
            exit_tuning_experiment=dict(exit_tuning) if isinstance(exit_tuning, dict) else {},
            entry_gate_calibration=dict(entry_gate_cal) if isinstance(entry_gate_cal, dict) else {},
            post_patch_validation=dict(post_patch_val) if isinstance(post_patch_val, dict) else {},
            full_ml_experiment=dict(full_ml_exp) if isinstance(full_ml_exp, dict) else {},
            _wallet_reconcile=dict(getattr(engine, "_last_wallet_reconcile", {}) or {}),
            capital_rebased_at=str(getattr(capital.state, "last_updated_str", "") or ""),
            drawdown_source="LIVE_ACCOUNT",
            ml_shadow=(
                {k: v for k, v in (ml_shadow or {}).items() if k != "shadow_lab"}
                if isinstance(ml_shadow, dict)
                else {}
            ),
            safe_mode=_safe_mode_dashboard_block(),
            market_sentiment=dict(getattr(engine, "_market_sentiment", {}) or {}),
            foundation_health=dict(getattr(engine, "_last_health_tick", {}) or {}),
            cycle_timing=dict(getattr(engine, "_last_cycle_timing", {}) or {}),
            fd_telemetry=dict(
                (getattr(engine, "_last_health_tick", {}) or {}).get("fd_telemetry", {})
            ),
            ws_status=str(_ws_dash.get("ws_status") or "off"),
            ws_last_event=_ws_dash.get("ws_last_event"),
            ws_reconnects=int(_ws_dash.get("ws_reconnects") or 0),
            ws_health=dict(_ws_dash) if isinstance(_ws_dash, dict) else {},
            event_radar=dict(getattr(engine, "_event_radar", {}) or {}),
        )
        try:
            from core.ops.shadow_runtime_manager import get_shadow_runtime_manager
            from ui.utils.shadow_dashboard_state import check_shadow_dashboard_desync
            from core.ml.shadow_execution_engine import get_last_shadow_activity

            get_shadow_runtime_manager().write_from_shadow_lab(
                shadow_lab if isinstance(shadow_lab, dict) else {},
                cycle=int(cycle),
                ml_shadow=dict(ml_shadow) if isinstance(ml_shadow, dict) else None,
            )
            lab = shadow_lab if isinstance(shadow_lab, dict) else {}
            activity = get_last_shadow_activity()
            check_shadow_dashboard_desync(
                entries_this_cycle=int(lab.get("entries_this_cycle") or 0),
                shadow_positions_n=len(lab.get("shadow_positions") or []),
                last_entry_ts=float(activity.get("last_entry_ts") or 0),
            )
        except Exception:
            log.debug("[DASHBOARD] isolated shadow runtime write skipped", exc_info=True)
    except Exception:
        from core.ops.runtime_paths import LIVE_RUNTIME_STATE

        _path_hint = os.path.abspath(str(LIVE_RUNTIME_STATE))
        log.exception(
            "[DASHBOARD] runtime emit failed (trading continues) path_hint=%s",
            _path_hint,
        )


# ══════════════════════════════════════════════
# GRACEFUL SHUTDOWN
# ══════════════════════════════════════════════
_running = True


def _handle_signal(sig, frame) -> None:
    global _running
    log.warning("🛑 Shutdown received — finishing current cycle...")
    _running = False
    try:
        import config as _cfg

        if bool(getattr(_cfg, "EXCHANGE_SLTP_ENABLED", True)) and bool(
            getattr(_cfg, "EXCHANGE_SLTP_ARM_ON_SHUTDOWN", True)
        ):
            from core.exchange.bybit_exchange_sltp import arm_exchange_sltp

            arm_exchange_sltp(source="shutdown")
    except Exception:
        log.warning("[EXCHANGE_SLTP] shutdown arm failed", exc_info=True)
    try:
        from core.exchange.exchange_ws_facade import maybe_stop_all_ws

        maybe_stop_all_ws()
    except Exception:
        log.debug("[SHUTDOWN] exchange ws stop skipped", exc_info=True)
    try:
        from core.ops.runtime_authority import (
            release_analytics_rebuild_lease,
            release_runtime_lock,
        )

        release_analytics_rebuild_lease()
        release_runtime_lock()
    except Exception:
        log.debug("[SHUTDOWN] runtime lock release skipped", exc_info=True)


signal.signal(signal.SIGINT,  _handle_signal)
signal.signal(signal.SIGTERM, _handle_signal)
try:
    # Ignore hangup when started via `script &` — otherwise the process dies
    # mid-cycle with no shutdown log when the parent shell exits.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
except (AttributeError, ValueError):
    pass


# ══════════════════════════════════════════════
# API HEALTH MONITOR
# ══════════════════════════════════════════════
class ApiHealthMonitor:
    WINDOW       = 20
    THRESHOLD    = 0.40
    COOLDOWN_SEC = 120.0

    def __init__(self) -> None:
        from collections import deque
        self._window:      "deque[bool]" = __import__("collections").deque(maxlen=self.WINDOW)
        self._degraded:    bool  = False
        self._degraded_at: float = 0.0
        self._total        = 0
        self._errors       = 0

    def record_success(self) -> None:
        self._total += 1
        self._window.append(True)
        if self._degraded:
            rate = self._error_rate()
            if rate < self.THRESHOLD / 2:
                self._degraded = False
                log.info(f"[API-HEALTH] ✅ Recovered | rate={rate*100:.1f}%")

    def record_error(self, context: str = "", category: str = "exchange") -> None:
        """
        Record a failure for API health. Only ``category == "exchange"`` (or unknown
        network-style faults) should degrade the circuit breaker.
        """
        self._total += 1
        cat = (category or "exchange").strip().lower()
        if cat in ("internal_logic", "persistence", "reconciliation"):
            self._window.append(True)
            log.warning(
                "[API-HEALTH] non_exchange_error | category=%s ctx=%s — "
                "not counted toward circuit breaker",
                cat,
                context,
            )
            return

        self._errors += 1
        self._window.append(False)
        rate = self._error_rate()
        log.warning(f"[API-HEALTH] Error | rate={rate*100:.1f}% ctx={context} cat={cat}")
        if rate >= self.THRESHOLD and len(self._window) >= 5:
            if not self._degraded:
                self._degraded    = True
                self._degraded_at = time.time()
                log.error(f"[API-HEALTH] 🔴 DEGRADED — new entries paused {self.COOLDOWN_SEC:.0f}s")

    def is_healthy(self) -> bool:
        if getattr(config, "STABILIZATION_BYPASS_API_HEALTH_CB", False):
            return True
        if not self._degraded:
            return True
        if time.time() - self._degraded_at >= self.COOLDOWN_SEC:
            self._degraded = False
            self._window.clear()
            return True
        return False

    def _error_rate(self) -> float:
        if not self._window:
            return 0.0
        return sum(1 for ok in self._window if not ok) / len(self._window)

    def status(self) -> dict:
        rate = self._error_rate()
        return {
            "healthy":    self.is_healthy(),
            "degraded":   self._degraded,
            "error_rate": f"{rate*100:.1f}%",
            "window":     f"{len(self._window)}/{self.WINDOW}",
            "total":      self._total,
            "errors":     self._errors,
        }


# ══════════════════════════════════════════════
# CANDLE CACHE
# ══════════════════════════════════════════════
_cache:      dict = {}
_cache_time: dict = {}

_CACHE_TTL = {
    config.TIMEFRAME_PRIMARY: 55,
    config.TIMEFRAME_TREND:   3_600,
    config.TIMEFRAME_DAILY:   14_400,
}


def _get_candles(pair: str, timeframe: str):
    key = f"{pair}|{timeframe}"
    ttl = _CACHE_TTL.get(timeframe, 300)
    now = time.time()
    if key not in _cache_time or (now - _cache_time[key]) > ttl:
        try:
            lim = config.CANDLES_LIMIT
            if timeframe == getattr(config, "TIMEFRAME_DAILY", "1d"):
                lim = int(getattr(config, "DAILY_CANDLES_LIMIT", 120) or 120)
            df = d.fetch_ohlcv(pair, timeframe, lim)
            ok = False
            if df is not None:
                ok = (not df.empty) if hasattr(df, "empty") else len(df) > 0
            if ok:
                _cache[key]      = df
                _cache_time[key] = now
        except Exception as e:
            log.warning(f"Candle fetch error [{pair} {timeframe}]: {e}")
    return _cache.get(key)


# ══════════════════════════════════════════════
# BTC BIAS CACHE  (NEW: avoids repeated computation)
# ══════════════════════════════════════════════
_btc_bias_cache:       str   = "neutral"
_btc_bias_last_update: float = 0.0
_BTC_BIAS_CACHE_SEC    = 300   # recompute every 5 min


def _get_btc_bias_cached(health: ApiHealthMonitor) -> str:
    """Return cached BTC bias, refreshing every 5 minutes."""
    global _btc_bias_cache, _btc_bias_last_update
    now = time.time()
    if (now - _btc_bias_last_update) < _BTC_BIAS_CACHE_SEC:
        return _btc_bias_cache
    try:
        df_btc    = _get_candles(config.BTC_PAIR, config.TIMEFRAME_TREND)
        df_btc_1h = _get_candles(config.BTC_PAIR, config.TIMEFRAME_PRIMARY)
        bias = get_btc_bias(df_btc, df_btc_1h) if df_btc is not None else "neutral"
        _btc_bias_cache      = bias
        _btc_bias_last_update = now
        health.record_success()
    except Exception as e:
        log.warning(f"BTC bias fetch error: {e} — using cached={_btc_bias_cache}")
        health.record_error("btc_bias", category="internal_logic")
    return _btc_bias_cache


# ══════════════════════════════════════════════
# NO-TRADE SPAM SUPPRESSOR  (NEW)
# ══════════════════════════════════════════════
_last_no_trade_log: dict = {}   # {pair: last_log_time}
_NO_TRADE_LOG_INTERVAL = 180    # only log NO TRADE once every 3 min per pair


def _should_log_skip(pair: str) -> bool:
    now  = time.time()
    last = _last_no_trade_log.get(pair, 0.0)
    if (now - last) >= _NO_TRADE_LOG_INTERVAL:
        _last_no_trade_log[pair] = now
        return True
    return False


# ══════════════════════════════════════════════
# DYNAMIC PAIR LIST
# ══════════════════════════════════════════════
_active_pairs:         list = []
_pairs_last_refreshed: int  = -1
_scanner_dashboard:    dict = {}
_cycles_since_signal:  int  = 0


def _merge_active_pairs(additions: list[str]) -> None:
    global _active_pairs
    adds = [config.normalize_pair(p) for p in (additions or []) if p]
    if not adds:
        return
    _active_pairs = list(dict.fromkeys(list(_active_pairs or []) + adds))


def _ws_sync_watchlist(engine) -> list:
    """Daftar pair untuk sinkron langganan WS publik — SATU sumber untuk semua pemanggil.

    sync_public_ws_subscriptions() MENGGANTI seluruh himpunan langganan (bukan
    menambah). Dulu dua pemanggil memberi daftar berbeda: loop utama memakai
    global ``_active_pairs`` (terkini), sedangkan _foundation_cycle_hooks memakai
    cermin ``engine._active_pairs`` yang hanya diperbarui di ujung _get_active_pairs
    dan terlewat oleh jalur return dini. Pada tiap siklus kelipatan 30 keduanya
    jalan berurutan, himpunan langganan berayun 16<->23 pair (Bybit) dan
    48<->69 spec (Binance), dan burst UNSUBSCRIBE memicu 'Too many requests'.
    """
    wl = list(_active_pairs or [])
    if not wl:
        wl = list(
            getattr(engine, "_last_active_pairs", None)
            or getattr(engine, "_active_pairs", None)
            or []
        )
    return wl


def _get_active_pairs(
    cycle: int,
    health: ApiHealthMonitor,
    *,
    risk: RiskManager,
    engine: ExecutionEngine,
    btc_bias: str,
) -> list:
    global _active_pairs, _pairs_last_refreshed, _scanner_dashboard
    from core.analysis.discovery_profile import pair_refresh_cycles

    due = (
        _pairs_last_refreshed < 0
        or (cycle - _pairs_last_refreshed) >= pair_refresh_cycles()
    )
    budget = get_budget_stats()
    scan_allowed = health.is_healthy() and not bool(budget.get("cooldown_active"))
    try:
        from core.ops.boot_api_grace import should_defer_market_scan

        if due and scan_allowed and should_defer_market_scan(engine):
            held: list[str] = list(config.FALLBACK_PAIRS)
            held.extend(
                config.normalize_pair(getattr(p, "pair", "") or "")
                for p in (getattr(engine, "open_positions", []) or [])
                if getattr(p, "pair", None)
            )
            if _active_pairs:
                held.extend(_active_pairs)
            out = list(dict.fromkeys(p for p in held if p))
            log.warning(
                "[BOOT_API_GRACE] deferring market scan cycle=%s — held pairs only n=%s",
                cycle,
                len(out),
            )
            return out or list(config.FALLBACK_PAIRS)
    except Exception:
        log.debug("[BOOT_API_GRACE] defer scan check skipped", exc_info=True)
    # H52+H57: skip scan kalau slot penuh ATAU modal >=80% terpakai
    _n_pos = len(getattr(engine, "open_positions", []) or [])
    _max_pos = int(getattr(config, "MAX_OPEN_POSITIONS", 8) or 8)
    _slots_full = _n_pos >= _max_pos

    # H57: hitung capital usage dari posisi terbuka
    _capital_used_pct = 0.0
    try:
        _eq = float(getattr(engine, "equity", 0) or getattr(engine, "_balance", 0) or 0)
        if _eq > 0:
            _total_notional = 0.0
            for _p in (getattr(engine, "open_positions", []) or []):
                # Position objects: entry_price (object attr) or entry (dict key)
                _p_entry = float(getattr(_p, "entry_price", 0) or getattr(_p, "entry", 0) or 0)
                _p_qty = float(getattr(_p, "qty", 0) or getattr(_p, "real_qty", 0) or 0)
                _p_notional = float(getattr(_p, "entry_amount_quote", 0) or 0)
                _total_notional += _p_notional if _p_notional > 0 else _p_entry * _p_qty
            _capital_used_pct = _total_notional / _eq * 100
    except Exception:
        pass

    _capital_full = _capital_used_pct >= 80.0

    if _slots_full or _capital_full:
        if _slots_full:
            log.info("[H52] slot penuh (%d/%d), mode observasi — scan ringan", _n_pos, _max_pos)
        if _capital_full:
            log.info("[H57] modal %.0f%% terpakai (>=80%%), mode observasi — scan ringan", _capital_used_pct)

    # F1b: skip scan saat slot penuh — fokus kelola posisi, hemat resource
    if due and scan_allowed and not _slots_full and not _capital_full:
        try:
            from core.events.phase_config import full_event_discovery

            if full_event_discovery():
                from core.analysis.on_demand_scanner import refresh_watchlist_stage1_only

                light_every = int(getattr(config, "EVENT_UNIVERSE_REFRESH_CYCLES", 60) or 60)
                full_every = int(getattr(config, "EVENT_FULL_SCAN_EVERY_N_CYCLES", 0) or 0)
                since = (
                    cycle - _pairs_last_refreshed
                    if _pairs_last_refreshed >= 0
                    else light_every + 1
                )
                if full_every <= 0 or since < full_every:
                    if since >= light_every or _pairs_last_refreshed < 0:
                        log.info(
                            "[EVENT_PHASE4] stage1 universe refresh (no bulk stage2) cycle=%s",
                            cycle,
                        )
                        _prot: list[str] = list(config.FALLBACK_PAIRS)
                        try:
                            from core.intelligence.bybit_radar_pairs import merge_radar_into_protected

                            _prot = merge_radar_into_protected(_prot)
                        except Exception:
                            pass
                        lite = refresh_watchlist_stage1_only(protected_pairs=_prot)
                        if isinstance(lite, dict) and lite.get("watchlist"):
                            _active_pairs = [
                                config.normalize_pair(p) for p in lite["watchlist"] if p
                            ]
                            _scanner_dashboard = dict(lite)
                            try:
                                setattr(engine, "_scanner_dashboard", _scanner_dashboard)
                            except Exception:
                                pass
                            _pairs_last_refreshed = cycle
                            log.info(
                                "[EVENT_PHASE4] watchlist n=%d (stage1 only)",
                                len(_active_pairs),
                            )
                        return _active_pairs or list(config.FALLBACK_PAIRS)
                    return _active_pairs or list(config.FALLBACK_PAIRS)
                log.info(
                    "[EVENT_PHASE4] periodic full scan fallback every %s cycles",
                    full_every,
                )
        except Exception:
            log.debug("[EVENT_PHASE4] scan path skipped", exc_info=True)

        log.info("Market scan: generating dynamic watchlist (cycle #%s)...", cycle)
        protected: list[str] = list(config.FALLBACK_PAIRS)
        try:
            from core.intelligence.bybit_radar_pairs import merge_radar_into_protected

            protected = merge_radar_into_protected(protected)
        except Exception:
            log.debug("[BYBIT_RADAR] protected merge skipped", exc_info=True)
        try:
            from core.ops.wallet_monitoring import merge_scanner_protected

            protected = merge_scanner_protected(engine, protected)
        except Exception:
            log.debug("[WALLET_MONITOR] protected merge skipped", exc_info=True)
        protected.extend(_active_pairs)
        try:
            _eq_scan = float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0)

            def _run_scan():
                return scan_market_for_watchlist(
                    risk=risk,
                    btc_bias=btc_bias,
                    protected_pairs=protected,
                    equity_quote=_eq_scan,
                )

            try:
                from core.ops.scan_performance import run_scan_with_timeout

                scan = run_scan_with_timeout(_run_scan)
            except ImportError:
                scan = _run_scan()
            if scan is None:
                log.warning(
                    "Market scan aborted by timeout — keeping prior watchlist n=%s",
                    len(_active_pairs),
                )
            elif isinstance(scan, dict) and isinstance(scan.get("watchlist"), list):
                _scanner_dashboard = dict(scan)
                try:
                    setattr(engine, "_scanner_dashboard", _scanner_dashboard)
                    cfr = scan.get("capital_flow_coin_rows")
                    if isinstance(cfr, list) and cfr:
                        setattr(engine, "_capital_flow_coin_rows", cfr)
                except Exception:
                    pass
                # Apply live watchlist immediately — never block on shadow universe work.
                _active_pairs = [config.normalize_pair(p) for p in scan["watchlist"] if p]

                # ── Pair pilihan Hermes ikut dievaluasi (25 Sep 2026) ──
                #
                # Tanpa ini bot tidak akan pernah membuka posisi saat
                # Hermes memegang kendali: scanner memilih kandidatnya
                # sendiri, Hermes memilih pair-nya sendiri, dan irisannya
                # kosong. Gerbang menolak semuanya — benar secara logika,
                # mematikan secara praktik.
                #
                # Disisipkan di DEPAN, bukan mengganti: pair scanner tetap
                # dievaluasi lalu ditolak gerbang, dan penolakan itu
                # tercatat sebagai bayangan — bahan pembanding yang nanti
                # menjawab "Hermes lebih baik, atau pasarnya yang bagus?".
                try:
                    from core.brain import watchlist as _bwl

                    _active_pairs, _disisip = _bwl.sisipkan(
                        _active_pairs, normalisasi=config.normalize_pair
                    )
                    if _disisip:
                        log.info("[OTAK] %d pair Hermes disisipkan ke watchlist: %s",
                                 len(_disisip), ", ".join(_disisip[:8]))
                except Exception:
                    log.debug("[OTAK] penyisipan watchlist dilewati", exc_info=True)

                _pairs_last_refreshed = cycle
                log.info(
                    "Market scan produced watchlist n=%d (ranked=%d rejected=%d)",
                    len(_active_pairs),
                    len(scan.get("ranked_candidates") or []),
                    len(scan.get("rejected_pairs") or []),
                )

                def _post_scan_shadow_work() -> None:
                    # H76 (27 Sep 2026): modul shadow_* dihapus pada H72
                    # (commit f28f487). Sisa pemanggil di sini dulu melempar
                    # ModuleNotFoundError ke ThreadPoolExecutor -> scan
                    # dilaporkan GAGAL -> smart fallback menurunkan watchlist
                    # 64 -> 53 tiap siklus, padahal market_scanner sehat.
                    # Ingat: impor level-modul DI LUAR try akan membatalkan
                    # seluruh fungsi; impor di dalam try aman.
                    from core.intelligence.market_sentiment_engine import (
                        compute_sentiment_from_engine,
                    )

                    compute_sentiment_from_engine(engine, btc_bias=btc_bias)

                    try:
                        from core.ml.shadow_universe_diversity import (
                            refresh_universe_layers,
                        )

                        refresh_universe_layers(engine, cycle=int(cycle))
                    except Exception:
                        pass  # modul shadow dihapus H72 — non-fatal

                    try:
                        from core.protection import black_swan_guard
                        _ms = getattr(engine, "_market_sentiment", {}) or {}
                        black_swan_guard.note_breadth(_ms.get("breadth_ratio"))
                    except Exception:
                        pass

                try:
                    from core.ops.scan_performance import run_post_scan_with_timeout

                    ok = run_post_scan_with_timeout(
                        _post_scan_shadow_work,
                        cycle=int(cycle),
                    )
                    setattr(engine, "_shadow_universe_refresh_deferred", not ok)
                except ImportError:
                    _post_scan_shadow_work()
                except Exception:
                    log.warning(
                        "[POST_SCAN] shadow universe work failed (non-fatal)",
                        exc_info=True,
                    )
        except Exception as e:
            import traceback

            log.error(
                "Market scan failed: %s — smart fallback\n%s",
                e,
                traceback.format_exc(),
            )
            try:
                from core.ops.scanner_fallback import build_smart_fallback_watchlist

                fb = build_smart_fallback_watchlist(
                    protected_pairs=protected,
                    max_size=int(getattr(config, "SCANNER_WATCHLIST_MAX", 18) or 18),
                    reason=str(e)[:60],
                )
                _scanner_dashboard = dict(fb)
                _active_pairs = [
                    config.normalize_pair(p) for p in fb.get("watchlist", []) if p
                ]
                log.warning(
                    "Smart fallback watchlist n=%d reason=%s",
                    len(_active_pairs),
                    fb.get("scan_meta", {}).get("fallback_reason"),
                )
            except Exception as fb_err:
                log.error("Smart fallback failed: %s", fb_err, exc_info=True)
        else:
            try:
                from core.ops.overnight_safety import record_scan_success

                record_scan_success()
            except Exception:
                pass
        if not _active_pairs:
            _active_pairs = list(config.FALLBACK_PAIRS)
        try:
            from core.ml.shadow_live_recommendations import boost_watchlist_with_shadow

            _active_pairs, _wl_boost = boost_watchlist_with_shadow(
                _active_pairs,
                engine=engine,
            )
            if _wl_boost.get("injected"):
                _scanner_dashboard = dict(_scanner_dashboard or {})
                _scanner_dashboard["shadow_live_boost"] = _wl_boost
                setattr(engine, "_scanner_dashboard", _scanner_dashboard)
            from core.intelligence.opportunity_under_stress import inject_celah_into_watchlist

            _active_pairs, _celah_wl = inject_celah_into_watchlist(
                _active_pairs,
                engine=engine,
            )
            if _celah_wl.get("injected"):
                _scanner_dashboard = dict(getattr(engine, "_scanner_dashboard", {}) or {})
                _scanner_dashboard["celah_watchlist_boost"] = _celah_wl
                setattr(engine, "_scanner_dashboard", _scanner_dashboard)
                log.info("[CELAH] watchlist inject %s", _celah_wl.get("injected"))
        except Exception:
            log.debug("[SHADOW_LIVE_REC] watchlist boost skipped", exc_info=True)
        _pairs_last_refreshed = cycle
    elif due and not scan_allowed:
        log.info(
            "Pair scan skipped — api_healthy=%s cooldown=%s remaining=%s",
            health.is_healthy(),
            budget.get("cooldown_active"),
            budget.get("remaining"),
        )
    out_pairs = _active_pairs or list(config.FALLBACK_PAIRS)
    if engine is not None:
        try:
            setattr(engine, "_active_pairs", list(out_pairs))
            dash = _scanner_dashboard if isinstance(_scanner_dashboard, dict) else {}
            tg = dash.get("top_gainers")
            if isinstance(tg, list):
                setattr(engine, "_top_gainers_board", list(tg))
        except Exception:
            log.debug("[SCANNER] engine watchlist mirror skipped", exc_info=True)
    return out_pairs


def _attach_mce_metadata_to_position(engine, pair: str, pos) -> None:
    """Copy last MCE evaluation onto an open position for learning + dashboard."""
    if pos is None:
        return
    cache = getattr(engine, "_mce_by_pair", None)
    if not isinstance(cache, dict):
        return
    snap = cache.get(pair)
    if not isinstance(snap, dict):
        return
    for key, attr in (
        ("momentum_state", "momentum_state"),
        ("continuation_score", "mce_continuation_score"),
        ("rv_score", "mce_rv_score"),
        ("expansion_quality", "mce_expansion_quality"),
        ("euphoria_risk", "mce_euphoria_risk"),
    ):
        try:
            setattr(pos, attr, snap.get(key))
        except Exception:
            pass


# ══════════════════════════════════════════════
# EQUITY UPDATE
# ══════════════════════════════════════════════
def _update_equity(risk, engine, health, cycle, capital=None) -> tuple[float, float]:
    """
    Mark-to-market portfolio equity (cash + open position MTM) for risk + capital.

    Returns:
        (paper_cash, total_equity) where total_equity = cash + open position value.
        Sizing uses paper_cash; drawdown / true PnL use total_equity.
    """
    try:
        if config.TRADING_MODE == "paper":
            paper_cash = float(engine.get_balance() or 0.0)

            open_val, unrealized = (0.0, 0.0)
            try:
                open_val, unrealized = engine.paper_open_mtm()
            except AttributeError:
                pass
            total_equity = paper_cash + open_val

            risk.update_equity(total_equity, paper_cash, open_val)

            if capital is not None and total_equity > 0:
                capital.update(total_equity, risk=risk)
                capital.log_equity_line(
                    total_equity, quote_cash=paper_cash, crypto_mtm=open_val
                )
                pnl_quote_now, _ = capital.true_pnl(total_equity)
                append_equity_point(total_equity, capital.net_capital, pnl_quote_now)

                log.info(
                    "[EQUITY_BREAKDOWN] cash=%.2f open_value=%.4f unrealized=%+.4f "
                    "total_equity=%.4f baseline=%.2f true_pnl=%+.4f",
                    paper_cash,
                    open_val,
                    unrealized,
                    total_equity,
                    capital.baseline,
                    pnl_quote_now,
                )

            health.record_success()
            setattr(engine, "_last_quote_cash", paper_cash)
            setattr(engine, "_dashboard_equity", total_equity)
            return paper_cash, total_equity

        full_balance = d.fetch_balance()
        quote_cash, crypto_mtm, total_equity = d.total_equity_from_balances(full_balance)

        eq_ctx: dict | None = None
        try:
            from core.risk.equity_snapshot import assess_equity_snapshot

            eq_ctx = assess_equity_snapshot(
                engine,
                quote_cash=quote_cash,
                crypto_mtm=crypto_mtm,
                total_equity=total_equity,
            )
            quote_cash = float(eq_ctx.get("quote_cash", quote_cash))
            crypto_mtm = float(eq_ctx.get("crypto_mtm", crypto_mtm))
            total_equity = float(eq_ctx.get("total_equity", total_equity))
        except Exception:
            log.debug("[EQUITY_SNAPSHOT] assess skipped", exc_info=True)

        risk.update_equity(total_equity, quote_cash, crypto_mtm)

        if capital is not None and total_equity > 0:
            capital.update(total_equity, risk=risk, equity_context=eq_ctx)
            capital.log_equity_line(
                total_equity, quote_cash=quote_cash, crypto_mtm=crypto_mtm
            )
            pnl_quote_now, _ = capital.true_pnl(total_equity)
            append_equity_point(total_equity, capital.net_capital, pnl_quote_now)

        health.record_success()
        setattr(engine, "_last_quote_cash", quote_cash)
        setattr(engine, "_dashboard_equity", total_equity)
        return quote_cash, total_equity

    except (AttributeError, TypeError) as e:
        # Capital / equity glue bugs must not trip the API health circuit breaker.
        import traceback
        log.error(f"[EQUITY] Bookkeeping error (not scored as API fault): {e}")
        log.debug(traceback.format_exc())
        cc = max(0.0, float(risk.state.current_capital or 0.0))
        return 0.0, cc
    except Exception as e:
        import traceback
        log.error(f"fetch_balance / equity path failed: {e} | type={type(e).__name__}")
        log.debug(traceback.format_exc())
        health.record_error("fetch_balance")
        cc = max(0.0, float(risk.state.current_capital or 0.0))
        return 0.0, cc


def _finalize_closed_positions(engine, risk, health, closed) -> None:
    """
    Risk + persistence for positions already removed from engine lists.

    Used by _monitor_positions and by forced exits (deadlock) that bypass check_positions.
    """
    for pos in closed or []:
        try:
            # TELEGRAM NOTIFY: sent BEFORE finalization gate
            # (finalization may skip already-finalized positions)
            try:
                from core.ops.telegram_notifier import notify_trade_exit
                from core.exchange.trade_result_accounting import classify_trade_result, position_notional_quote
                _tg_pnl = float(getattr(pos, "pnl", 0) or 0)
                _tg_ep = float(getattr(pos, "entry_price", 0) or 0)
                _tg_qty = float(getattr(pos, "qty", 0) or 0)
                _tg_notional = _tg_ep * _tg_qty
                # 6 Okt 2026: persen = BERSIH (selaras dengan USDT bersih dari model biaya paper); pnl_pct posisi = selisih harga
                # mid (kotor) dan ditampilkan terpisah sebagai "Kotor".
                _tg_gross_pct = float(getattr(pos, "pnl_pct", 0) or 0)
                _tg_gross_q = getattr(pos, "pnl_gross_quote", None)
                _tg_pnl_pct = (_tg_pnl / _tg_notional) * 100.0 if _tg_notional > 0 else _tg_gross_pct
                _tg_opened = float(getattr(pos, "opened_at", 0) or 0)
                _tg_hold = (time.time() - _tg_opened) / 60.0 if _tg_opened > 0 else 0.0
                _tg_peak = float(getattr(pos, "peak_profit_pct", 0) or 0)
                if _tg_peak and _tg_peak < 1:
                    _tg_peak = _tg_peak * 100
                notify_trade_exit(
                    direction=str(getattr(pos, "direction", "long") or "long"),
                    pair=str(getattr(pos, "pair", "") or ""),
                    pnl_quote=_tg_pnl,
                    pnl_pct=_tg_pnl_pct,
                    result=classify_trade_result(_tg_pnl, notional_quote=_tg_notional),
                    exit_reason=str(getattr(pos, "exit_reason", "") or ""),
                    strategy=str(getattr(pos, "strategy_name", "") or ""),
                    hold_minutes=_tg_hold,
                    entry_reason=str(getattr(pos, "entry_reason", "") or ""),
                    peak_pct=_tg_peak,
                    trading_style=str(getattr(pos, "gaya", "") or getattr(pos, "trading_style", "") or ""),
                    gross_quote=(float(_tg_gross_q) if _tg_gross_q else None),
                    gross_pct=(_tg_gross_pct if _tg_gross_q else None),
                )
                log.info("[TELEGRAM] exit notify sent for %s pnl_pct=%.2f%% pnl_quote=%.2f", str(getattr(pos, "pair", "")), _tg_pnl_pct, _tg_pnl)
            except Exception as _tg_err:
                log.warning("[TELEGRAM] exit notify FAILED: %s", _tg_err)

            from core.ml.exit_finalization import try_begin_close_finalization

            exit_src = str(getattr(pos, "exit_reason", "") or "STOP_LOSS")
            allowed, _cu, _norm = try_begin_close_finalization(
                pos,
                source=exit_src,
                close_ts=float(getattr(pos, "closed_at", 0) or 0) or None,
            )
            if not allowed:
                continue
            pos_type = getattr(pos, "position_type", "live")
            log.info(
                "[POSITION_CLOSED] pair=%s id=%s type=%s pnl=%.2f USDT reason=%s",
                getattr(pos, "pair", "?"),
                getattr(pos, "id", "?"),
                pos_type,
                float(getattr(pos, "pnl", 0.0) or 0.0),
                getattr(pos, "exit_reason", ""),
            )
            # POST-EXIT REVIEW: register for price tracking after exit
            try:
                from core.brain.exit_review import register_exit
                try:
                    from core.brain.exit_review_queue import register_exit as _erq_reg
                    _erq_reg(
                        pair=str(getattr(pos, "pair", "")),
                        exit_reason=str(getattr(pos, "exit_reason", "")),
                        pnl_pct=_compute_pnl_pct(pos),
                        pnl_quote=float(getattr(pos, "pnl", 0) or 0),
                        hold_min=float(getattr(pos, "hold_minutes", 0) or 0),
                        entry_price=float(getattr(pos, "entry_price", 0) or 0),
                        exit_price=float(getattr(pos, "exit_price", 0) or 0),
                    )
                except Exception:
                    pass
                register_exit(
                    pair=str(getattr(pos, "pair", "")),
                    exit_price=float(getattr(pos, "exit_price", 0) or 0),
                    exit_reason=str(getattr(pos, "exit_reason", "")),
                    pnl_pct=float(_compute_pnl_pct(pos) or 0),
                    hold_min=float(getattr(pos, "hold_minutes", 0) or 0),
                    entry_price=float(getattr(pos, "entry_price", 0) or 0),
                )
            except Exception:
                pass
            # H59: _paper_pnl already updated in execution.py check_positions
            # DO NOT add again here — that was the double-count bug
            _closed_pnl = float(getattr(pos, "pnl", 0.0) or 0.0)
            log.info("[H59] _paper_pnl=%.2f (from %s pnl=%.2f)",
                     float(getattr(engine, "_paper_pnl", 0) or 0), getattr(pos, "pair", "?"), _closed_pnl)
            risk.on_position_close(
                pos.pnl,
                pair=pos.pair,
                reason=pos.exit_reason,
                position_type=pos_type,
                peak_profit_pct=float(getattr(pos, "peak_profit_pct", 0) or 0),
                hold_minutes=float(getattr(pos, "hold_minutes", 0) or 0),
                pnl_pct=float(_compute_pnl_pct(pos) or 0),
            )
            _outcome: dict = {"counts_toward_strategy_learning": True}
            _is_full_ml = str(getattr(pos, "experiment_arm", "") or "").upper() == "FULL_ML" or str(
                getattr(pos, "strategy_name", "") or ""
            ).upper() == "FULL_ML"
            try:
                from core.execution.exit_failure_classifier import classify_position_close

                _outcome = classify_position_close(pos)
                if _outcome.get("counts_toward_strategy_learning") and not _is_full_ml:
                    record_trade_learning_outcome(pos)
                elif _is_full_ml:
                    log.info(
                        "[FULL_ML] standard ML learning skipped | pair=%s (lane-isolated)",
                        pos.pair,
                    )
                else:
                    log.info(
                        "[TRADE_OUTCOME] ML learning skipped | pair=%s class=%s reason=%s",
                        pos.pair,
                        _outcome.get("trade_outcome_class"),
                        _outcome.get("system_failure_reason"),
                    )
            except Exception:
                log.debug("[ML] trade learning outcome skipped", exc_info=True)
            try:
                pnl = float(getattr(pos, "pnl", 0) or 0)
                reason = str(getattr(pos, "exit_reason", "") or "").lower()
                if _outcome.get("counts_toward_strategy_learning"):
                    from core.exchange.trade_result_accounting import (
                        classify_trade_result,
                        position_notional_quote,
                    )

                    _won = classify_trade_result(
                        pnl, notional_quote=position_notional_quote(pos)
                    ) == "win"
                    record_trade_outcome(
                        pos.pair,
                        won=_won,
                        slippage_pct=abs(float(getattr(pos, "slippage_pct", 0) or 0)),
                        tp_reached="tp" in reason or "take" in reason,
                        stopped="sl" in reason or "stop" in reason,
                        exec_quality=0.7 if pnl > 0 else 0.35,
                    )
            except Exception:
                log.debug("[INTEL] pair outcome skipped", exc_info=True)
            # NEW — pair affinity EWMA outcome memory
            try:
                if _outcome.get("counts_toward_strategy_learning"):
                    from pair_affinity_engine import get_affinity_engine

                    ep = float(getattr(pos, "entry_price", 0) or 0)
                    qty = float(getattr(pos, "qty", 0) or 0)
                    pnl = float(getattr(pos, "pnl", 0) or 0)
                    notional = ep * qty
                    pnl_pct = (pnl / notional) if notional > 0 else 0.0
                    reason_l = str(getattr(pos, "exit_reason", "") or "").lower()
                    was_sl = "stop" in reason_l or "sl" in reason_l
                    strat = str(getattr(pos, "strategy_name", "") or "UNKNOWN").upper()
                    if strat.endswith("_EQUITY"):
                        strat = strat.replace("_EQUITY", "")
                    get_affinity_engine().record_outcome(
                        pos.pair, strat, pnl_pct, was_sl
                    )
            except Exception:
                log.debug("[AFFINITY] record_outcome skipped", exc_info=True)
            # MEMORY: catat hasil trade untuk pembelajaran LLM
            try:
                from core.brain.llm_memory import record_outcome as _mem_out
                _m_ep = float(getattr(pos, "entry_price", 0) or 0)
                _m_xp = float(getattr(pos, "exit_price", 0) or 0)
                _m_pnl = float(_compute_pnl_pct(pos) or 0)
                _m_pq = float(getattr(pos, "pnl", 0) or 0)
                _m_hs = int(getattr(pos, "hold_seconds", 0) or 0)
                _m_er = str(getattr(pos, "exit_reason", "") or "")
                _m_ot = float(getattr(pos, "opened_at", 0) or 0)
                if _m_ep > 0:
                    _mem_out(pos.pair, _m_ep, _m_xp, _m_pnl, _m_pq, _m_hs, _m_er, _m_ot)
            except Exception:
                log.debug("[MEMORY] record_outcome skipped", exc_info=True)

            try:
                from core.events.pattern_memory import record_outcome as record_event_pattern_outcome

                _meta = getattr(pos, "metadata", None) or {}
                if isinstance(_meta, dict):
                    et = str(_meta.get("event_type") or _meta.get("primary_event_type") or "")
                    if et:
                        _pnl = float(getattr(pos, "pnl", 0) or 0)
                        _ep = float(getattr(pos, "entry_price", 0) or 0)
                        _q = float(getattr(pos, "qty", 0) or 0)
                        _notional = _ep * _q
                        _pnl_pct = (_pnl / _notional * 100.0) if _notional > 0 else 0.0
                        record_event_pattern_outcome(
                            et,
                            session=str(_meta.get("session") or ""),
                            regime=str(getattr(pos, "regime", "") or ""),
                            won=_pnl > 0,
                            capture_pct=max(0.0, _pnl_pct),
                        )
            except Exception:
                log.debug("[EVENT_PATTERN_MEMORY] record skipped", exc_info=True)
            try:
                from core.strategy.asym_guard import on_trade_closed

                on_trade_closed(pos, float(getattr(pos, "pnl", 0) or 0))
            except Exception:
                log.debug("[ASYM_GUARD] close hook skipped", exc_info=True)
            try:
                from core.strategy.asym_guard import maybe_emit_daily_summary

                maybe_emit_daily_summary()
            except Exception:
                pass
            try:
                record_trade(
                    pos,
                    strategy_name=pos.strategy_name or "UNKNOWN",
                    signal_score=pos.signal_score,
                    regime=pos.regime or "UNKNOWN",
                )
            except TradePersistenceError as e:
                log.critical(
                    "[TRADE_PERSISTED] FATAL — trade history not saved: %s",
                    e,
                    exc_info=True,
                )
                raise
            except Exception as e:
                log.error(
                    "[MEMORY] record_trade failed for %s: %s",
                    pos.pair,
                    e,
                    exc_info=True,
                )
            try:
                from core.ml.full_ml_experiment import record_full_ml_close

                record_full_ml_close(pos)
            except Exception:
                log.debug("[FULL_ML] close record skipped", exc_info=True)
            try:
                from core.ml.full_ml_exit_model import record_full_ml_exit_close

                record_full_ml_exit_close(pos)
            except Exception:
                log.debug("[FULL_ML_EXIT] close record skipped", exc_info=True)
            try:
                from core.experiments import on_position_closed

                on_position_closed(pos, outcome=_outcome)
            except Exception:
                log.debug("[EXPERIMENT] close record skipped", exc_info=True)
            if pos_type == "live":
                remove_position_on_close(pos.pair, position_id=pos.id, mode="live")
            if live_learning_active(pos_type):
                try:
                    pnl_v = float(getattr(pos, "pnl", 0) or 0)
                    if pnl_v <= 0:
                        from core.execution.live_min_notional_gate import record_live_pair_loss

                        record_live_pair_loss(engine, str(pos.pair or ""))
                except Exception:
                    log.debug("[LIVE] pair loss streak record skipped", exc_info=True)
                try:
                    from core.exchange.trade_result_accounting import classify_trade_result, position_notional_quote
                    from core.ops.phase1_validation import record_closed_live_trade

                    pnl_v = float(getattr(pos, "pnl", 0) or 0)
                    ep = float(getattr(pos, "entry_price", 0) or 0)
                    qty = float(getattr(pos, "qty", 0) or 0)
                    notional = ep * qty
                    pnl_pct = float(_compute_pnl_pct(pos) or getattr(pos, "realized_pnl_pct", 0) or 0)
                    if not pnl_pct and notional > 0:
                        pnl_pct = (pnl_v / notional) * 100.0
                    won = classify_trade_result(
                        pnl_v, notional_quote=position_notional_quote(pos)
                    ) == "win"
                    record_closed_live_trade(
                        pair=str(pos.pair or ""),
                        pnl=pnl_v,
                        won=won,
                        exit_reason=str(getattr(pos, "exit_reason", "") or ""),
                        pnl_pct=pnl_pct,
                    )
                except Exception:
                    log.debug("[PHASE1] closed trade counter skipped", exc_info=True)
                # Telegram notify moved to BEFORE finalization gate (top of loop)
        except AttributeError as ae:
            log.error(
                "[MONITOR] AttributeError on closed position: %s | type=%s",
                ae,
                type(pos).__name__,
            )


# ══════════════════════════════════════════════
# POSITION MONITORING
# ══════════════════════════════════════════════
def _should_defer_shadow_after_live_screen(screened_pairs: int) -> bool:
    """Avoid shadow REST feeds overlapping a heavy live screening batch."""
    try:
        from core.ml.shadow_market_data import shadow_bypass_live_defer

        if shadow_bypass_live_defer():
            return False
    except Exception:
        pass
    if not bool(getattr(config, "SHADOW_DEFER_WHEN_LIVE_SCREEN_ACTIVE", True)):
        return False
    try:
        threshold = int(getattr(config, "SHADOW_DEFER_MIN_SCREENED_PAIRS", 12) or 12)
    except (TypeError, ValueError):
        threshold = 12
    return int(screened_pairs or 0) >= max(1, threshold)


def _make_position_monitor_heartbeat(
    engine,
    risk,
    health,
    btc_bias_getter: Callable[[], str],
) -> Callable[[], None] | None:
    """Tick monitor + WS triggers while the main thread waits on parallel screening."""
    interval = float(getattr(config, "POSITION_MONITOR_HEARTBEAT_SEC", 0) or 0)
    plane_interval = float(getattr(config, "POSITION_PLANE_INTERVAL_S", 0) or 0)
    if interval <= 0 and plane_interval <= 0:
        return None
    last_ts = [0.0]
    last_plane_ts = [0.0]

    def _tick() -> None:
        now = time.time()
        if interval > 0 and now - last_ts[0] >= interval * 0.9:
            last_ts[0] = now
            try:
                _monitor_positions(engine, risk, health, btc_bias_getter())
                _publish_realtime_exit_triggers(engine)
            except Exception:
                log.debug("[SCREEN_HEARTBEAT] monitor tick failed", exc_info=True)
        if (
            plane_interval > 0
            and bool(getattr(config, "POSITION_PLANE_ENABLED", True))
            and now - last_plane_ts[0] >= plane_interval * 0.9
        ):
            last_plane_ts[0] = now
            _run_position_plane(
                engine,
                risk,
                int(getattr(engine, "_runtime_cycle", 0) or 0),
                label="heartbeat",
            )

    return _tick


def _run_position_plane(engine, risk, cycle: int, *, label: str = "cycle") -> None:
    """Wallet truth + forced orphan adopt (fast plane, independent of screening)."""
    if not bool(getattr(config, "POSITION_PLANE_ENABLED", True)):
        return
    try:
        from core.recovery.position_recovery import run_position_plane_tick

        st = run_position_plane_tick(engine, risk, int(cycle), persist=True)
        if st.get("untracked_remaining", 0) > 0 and label == "pre_screen":
            log.warning(
                "[POSITION_PLANE] %s cycle=%s untracked_remaining=%s",
                label,
                cycle,
                st.get("untracked_remaining"),
            )
    except Exception:
        log.warning("[POSITION_PLANE] %s tick failed cycle=%s", label, cycle, exc_info=True)



def _compute_pnl_pct(pos) -> float:
    """Compute pnl_pct from pnl/notional if pos.pnl_pct is 0."""
    # Dulu baris ini memanggil _compute_pnl_pct(pos) (dirinya sendiri) ->
    # RecursionError yang ditelan `except: pass` di semua pemanggil, sehingga
    # pnl_pct memori/exit review selalu 0 atau tidak tercatat.
    _pp = float(getattr(pos, "pnl_pct", 0) or 0)
    if _pp != 0:
        return _pp
    _pnl = float(getattr(pos, "pnl", 0) or 0)
    _entry = float(getattr(pos, "entry_price", 0) or 0)
    _qty = float(getattr(pos, "qty", 0) or 0)
    _notional = _entry * _qty
    if _notional > 0:
        return (_pnl / _notional) * 100.0
    return 0.0

def _persist_paper_snapshot(engine, tag: str = "[PAPER PERSISTENCE]") -> None:
    """Simpan posisi + dompet paper SEKARANG, bersama-sama.

    Blok persistensi di akhir siklus tidak dijalankan pada siklus yang keluar
    dini (risk gate "Hard exposure ceiling 8/8", cooldown, API degraded).
    Saat slot penuh — kondisi normal bot ini — itu berarti posisi, floor,
    trailing, dan puncak profit tidak tersimpan berjam-jam, dan posisi yang
    baru dibuka (ZRO 3 Okt 10:11) hilang dari paper_positions.json padahal kas
    sudah terpotong. Rumus kas sama dengan blok H58 di akhir siklus supaya
    kedua berkas selalu konsisten.
    """
    try:
        if config.TRADING_MODE != "paper":
            return
        from core.persistence.live_positions_persistence import (
            persist_paper_positions_from_engine,
        )
        from core.persistence.paper_wallet_state import (
            persist_paper_engine_balance,
            save_paper_wallet_state,
        )

        _positions = getattr(engine, "open_positions", []) or []
        persist_paper_positions_from_engine(_positions, log_tag=tag)
        try:
            from core.persistence.paper_wallet_state import modal_awal_paper
            _starting = modal_awal_paper()
            _realized = float(getattr(engine, "_paper_pnl", 0) or 0)
            _total_cost = sum(
                float(getattr(pp, "entry_price", 0) or 0) * float(getattr(pp, "qty", 0) or 0)
                for pp in _positions
            )
            _correct_cash = _starting - _total_cost + _realized
            save_paper_wallet_state(cash_quote=_correct_cash, realized_pnl=_realized)
            engine._balance = _correct_cash
            engine.cash = _correct_cash
        except Exception:
            persist_paper_engine_balance(engine)
    except Exception:
        log.warning("[PERSIST] snapshot paper gagal (%s)", tag, exc_info=True)


def _monitor_positions(engine, risk, health, btc_bias="neutral") -> None:
    """
    PATCHED:
      - Tuple guard: check_positions() may return (Position, meta) tuples.
        We unwrap them before any .pnl / .pair / .exit_reason access.
      - Periodic PQS (Position Quality Score) logging for open positions.
      - Detailed error logging: include position pair and type on exception.
    """
    # Impor lokal di bawah membuat nama ini lokal untuk seluruh fungsi; ikat sejak awal agar tidak NameError
    # saat siklus mulai dari 0 posisi lalu membuka posisi (hitung slot long/short).
    from execution import _unwrap_position
    # H59: recalculate _paper_pnl from trades.jsonl (one-time per boot)
    if not getattr(engine, "_h59_recalculated", False):
        try:
            import json as _json
            import os as _os
            _trades_path = _os.path.join(_os.getcwd(), "data", "trades.jsonl")
            if _os.path.isfile(_trades_path):
                from core.ops.paper_baseline import ts as _bl_ts
                _bl_t0 = _bl_ts()          # 8 Okt 2026: PnL dihitung dari baseline reset (riwayat trade tetap utuh)
                with open(_trades_path) as _f:
                    _total_pnl = 0.0
                    for _l in _f:
                        if not _l.strip():
                            continue
                        _tr_h59 = _json.loads(_l)
                        if _bl_t0 > 0 and float(_tr_h59.get("closed_at", 0) or 0) < _bl_t0:
                            continue
                        _total_pnl += float(_tr_h59.get("pnl_quote", 0) or 0)
                engine._paper_pnl = _total_pnl
                engine._h59_recalculated = True
                log.info("[H59] boot recalc: _paper_pnl = %.2f (from trades.jsonl)", _total_pnl)
            else:
                log.info("[H59] trades.jsonl not found at %s", _trades_path)
        except Exception as _h59e:
            log.warning("[H59] recalc error: %s", _h59e)

    # H62: fix posisi R:R < 1 (satu kali per boot)
    # DIMATIKAN 19 Okt 2026: rumusnya selalu LONG (SL = entry x 0,97) -> posisi SHORT mendapat stop di BAWAH harga dan langsung ditutup saat bot
    # restart; posisi long dipaksa SL 3% (di bawah pagar SL minimum 4%). TP < SL kini sah (trade belajar, eksplorasi,
    # target support/resistance dari gerbang biaya) dan untung dikelola tangga keluar + lantai trailing. H62_RR_FIX=on menyalakan kembali (tidak disarankan).
    if os.environ.get("H62_RR_FIX", "off").strip().lower() != "on":
        engine._h62_rr_fixed = True
    if not getattr(engine, "_h62_rr_fixed", False):
        for _pos in (getattr(engine, "open_positions", []) or []):
            _ep = float(getattr(_pos, "entry_price", 0) or getattr(_pos, "entry", 0) or 0)
            _sl = float(getattr(_pos, "stop_loss", 0) or 0)
            _tp = float(getattr(_pos, "take_profit", 0) or 0)
            if _ep > 0 and _sl > 0 and _tp > 0:
                _sl_pct = abs(_ep - _sl) / _ep
                _tp_pct = abs(_tp - _ep) / _ep
                if _tp_pct < _sl_pct:
                    _pos.stop_loss = _ep * 0.97
                    _pos.take_profit = _ep * 1.06
                    _pos.hard_stop_loss = _ep * 0.97
                    log.info("[H62] Fixed %s: SL %.1f%%->3.0%% TP %.1f%%->6.0%%",
                             getattr(_pos, "pair", "?"), _sl_pct*100, _tp_pct*100)
        engine._h62_rr_fixed = True

    # SHORT LANE (2026-08-18): kelola posisi short simulasi tiap siklus monitor.
    # Sengaja SEBELUM check_positions dan dibungkus try/except sendiri supaya
    # kegagalan di sini tidak pernah mengganggu manajemen posisi sungguhan.
    try:
        from core.exchange import realtime_exit_signal as _res
        from core.experiments import short_lane

        if short_lane.enabled():
            short_lane.manage(lambda p: _res.get_last_price(p))
    except Exception:
        log.debug("[SHORT_LANE] manage hook dilewati", exc_info=True)

    # HERMES_BRAIN (opsi B): kelola posisi buku Hermes tiap siklus monitor.
    # Meniru pola SHORT_LANE di atas: dibungkus try/except sendiri supaya
    # kegagalan di sini tidak pernah mengganggu manajemen posisi sungguhan.
    # ORCHESTRATOR POLL: baca keputusan dari orchestrator (data/brain/orchestrator_state.json).
    # Orchestrator adalah satu-satunya otak bot — LLM di dalamnya memutuskan
    # entry, exit, dan hold. Bot hanya mengeksekusi keputusan orchestrator.
    # Dihapus bersih untuk menghindari kebingungan.

    # ── H56: Grid+DCA Layer Management ─────────────────────────────────
    # Cek apakah ada posisi grid yang perlu di-fill layer-nya
    try:
        _grid_positions = [p for p in (engine.open_positions or []) if getattr(p, "grid_dca", False)]
        for _gp in _grid_positions:
            _remaining = getattr(_gp, "grid_levels", [])
            if not _remaining:
                continue

            _pair = _gp.pair
            _filled = getattr(_gp, "grid_filled", [])
            _total_cost = getattr(_gp, "grid_total_cost", 0)
            _total_qty = getattr(_gp, "grid_total_qty", 0)

            # Get current price
            _cur_price = 0.0
            try:
                from data import fetch_ticker as _ft2
                _tick2 = _ft2(_pair) or {}
                _cur_price = float(_tick2.get("last") or 0)
            except Exception:
                pass

            if _cur_price <= 0:
                continue

            # Check if any grid level is triggered
            _new_remaining = []
            for _lv in _remaining:
                _trigger = float(_lv.get("trigger_price", 0) or 0)
                _lv_size = float(_lv.get("size_pct", 0) or 0)

                if _cur_price <= _trigger and _trigger > 0:
                    # Fill this layer
                    _eq = float(getattr(engine, "equity", 0) or 10000)
                    _lv_cost = _eq * _lv_size
                    _lv_qty = _lv_cost / _cur_price if _cur_price > 0 else 0

                    _total_cost += _lv_cost
                    _total_qty += _lv_qty
                    _avg_entry = _total_cost / _total_qty if _total_qty > 0 else _cur_price

                    _filled.append({
                        "layer": _lv.get("layer", len(_filled)),
                        "price": _cur_price,
                        "qty": _lv_qty,
                        "cost": _lv_cost,
                    })

                    # Update position
                    _gp.grid_filled = _filled
                    _gp.grid_total_cost = _total_cost
                    _gp.grid_total_qty = _total_qty
                    _gp.grid_avg_entry = _avg_entry
                    _gp.entry_price = _avg_entry
                    _gp.qty = _total_qty
                    _gp.real_qty = _total_qty

                    # Update SL/TP berdasarkan average
                    _gp.stop_loss = _avg_entry * 0.95
                    _gp.take_profit = _avg_entry * 1.03
                    _gp.hard_stop_loss = _avg_entry * 0.95

                    # Kurangi cash
                    try:
                        _cash = float(getattr(engine, "cash", 0) or 0)
                        _bal = float(getattr(engine, "_balance", 0) or 0)
                        engine.cash = _cash - _lv_cost
                        engine._balance = _bal - _lv_cost
                    except Exception:
                        pass

                    log.info(
                        "[GRID_DCA] FILL L%d %s price=%.6f qty=%.6f avg=%.6f layers=%d",
                        _lv.get("layer", 0), _pair, _cur_price, _lv_qty, _avg_entry, len(_filled)
                    )
                else:
                    _new_remaining.append(_lv)

            _gp.grid_levels = _new_remaining

            if not _new_remaining:
                log.info("[GRID_DCA] %s ALL LAYERS FILLED avg=%.6f TP=%.6f SL=%.6f",
                         _pair, _avg_entry, _gp.take_profit, _gp.stop_loss)
    except Exception:
        log.debug("[GRID_DCA] manage dilewati", exc_info=True)

    # T3: Reset mass exit counter each cycle
    engine._non_sl_exit_count = 0
    # ORCHESTRATOR DECISIONS - diterima dari orchestrator via poll
    _local_llm_dec = {}
    _llm_async = False      # True bila master dikirim ke orchestrator_worker (memori dicatat worker)
    # Diisi di blok master hanya bila LLM tersedia; tanpa nilai awal, BRAIN_APPLY gagal
    # UnboundLocalError tiap siklus selama LLM mati (3 Nov 06:36-08:44, /health 403).
    _llm_was_called = False
    _entry_started = False
    _hold_started = False
    _slots_full = False
    _cash_low = False
    try:
        from core.brain.trading_style import PAIR_STYLE_DEFAULTS
    except Exception:
        PAIR_STYLE_DEFAULTS = {}
    try:
        # 5 Okt 2026 (opsi 1): pemanggilan Master DIKEMBALIKAN inline.
        # Patch 20:57 menghapus _llm_decide dengan asumsi ada proses lain yang menulis
        # orchestrator_state.json — ternyata TIDAK ada producer sama sekali (state beku di
        # 20:51:44, fresh=False sejak 21:06, entry/exit LLM berhenti). Hasil decide() ditulis
        # run_orchestrator ke orchestrator_state.json, lalu dibaca orchestrator_poll di bawah.
        from core.brain.orchestrator import decide as _llm_decide, is_available as _llm_avail
        if _llm_avail():
            _llm_ctx = {
                "equity": float(getattr(engine, "equity", 0) or getattr(engine, "_balance", 0) or 0),   # live: ekuitas akun nyata
                "positions": [],
                "candidates": [],
                "news_summary": "",
                "fng": {},
                "recent_trades_summary": "",
            }
            for _p in (getattr(engine, 'open_positions', []) or []):
                try:
                    from execution import _unwrap_position
                    _pos = _unwrap_position(_p) or _p
                except Exception:
                    _pos = _p
                _entry = float(getattr(_pos, 'entry_price', 0) or 0)
                _cur = float(getattr(_pos, 'current_price', 0) or 0)
                if _cur <= 0:
                    try:
                        from data import fetch_ticker as _ft2
                        _tick2 = _ft2(str(getattr(_pos, 'pair', ''))) or {}
                        _cur = float(_tick2.get('last', 0) or 0)
                    except Exception:
                        pass
                try:
                    from execution import _signed_profit_pct as _spp
                    _pnl = _spp(_pos, _cur) * 100 if _cur > 0 else 0
                except Exception:
                    _pnl = ((_cur - _entry) / _entry * 100) if _entry > 0 and _cur > 0 else 0
                _hold = (time.time() - float(getattr(_pos, 'opened_at', 0) or 0)) / 60
                log.info('[BRAIN_POS] %s pnl=%.2f%% cur=%.6f', str(getattr(_pos, 'pair', '?')), _pnl, _cur)
                # Velocity watch (MODE BAYANGAN, 5 Okt 2026): hanya mencatat penurunan cepat ke
                # data/brain/velocity_shadow.jsonl untuk dinilai ke depan; tidak memengaruhi exit.
                try:
                    from core.brain import velocity_watch as _vw
                    _vw.observe(str(getattr(_pos, 'pair', '')), _cur, _pnl, hold_min=_hold)
                except Exception:
                    pass
                # Trailing stop check (non-LLM safety net)
                _trail_info = {}
                try:
                    from core.brain.trailing_stop import update_trail
                    _sl_pct = abs(float(getattr(_pos, 'stop_loss', 0) or 0) - float(getattr(_pos, 'entry_price', 0) or 0)) / float(getattr(_pos, 'entry_price', 1) or 1) * 100 if getattr(_pos, 'entry_price', 0) else 0
                    _atr_pct = float(getattr(_pos, 'atr_pct', 0) or 0)
                    _trail_info = update_trail(str(getattr(_pos, 'pair', '')), _pnl, _hold * 60, sl_pct=_sl_pct, atr_pct=_atr_pct)
                    if _trail_info.get('should_exit'):
                        if not hasattr(engine, '_hermes_exits'):
                            engine._hermes_exits = set()
                        engine._hermes_exits.add(str(getattr(_pos, 'pair', '')))
                        log.info('[TRAIL_EXIT] %s: %s', str(getattr(_pos, 'pair', '')), _trail_info.get('reason', ''))
                except Exception:
                    pass

                # Peak profit awareness
                _peak_raw = float(getattr(_pos, 'peak_profit_pct', 0) or 0)
                _peak_pct = _peak_raw * 100 if _peak_raw < 1 else _peak_raw
                # A2: retrace absolut (bukan relatif) + A3: threshold peak 2%
                _retrace_abs = max(0, _peak_pct - _pnl)  # absolut: peak 0.7% -> pnl 0% = 0.7%
                _retrace = (_retrace_abs / _peak_pct * 100) if _peak_pct > 2.0 else 0  # A3: peak < 2% = noise

                _llm_ctx['positions'].append({
                    'pair': str(getattr(_pos, 'pair', '')),
                    'direction': str(getattr(_pos, 'direction', 'long') or 'long'),
                    'gaya': (getattr(_pos, 'gaya', None) or __import__('core.brain.gaya_adaptif', fromlist=['x']).gaya_pair(str(getattr(_pos, 'pair', '')))),
                    'pnl_pct': round(_pnl, 2),
                    'hold_min': int(_hold),
                    'entry_price': _entry,
                    'current_price': _cur,
                    'stop_loss': float(getattr(_pos, 'stop_loss', 0) or 0),
                    'take_profit': float(getattr(_pos, 'take_profit', 0) or 0),
                    'peak_pct': round(_peak_pct, 2),
                    'retrace_from_peak': round(_retrace, 1),
                    'trailing_armed': _trail_info.get('armed', False),
                    'trailing_lock_pct': round(_trail_info.get('lock_pct', 0), 2),
                    'profit_floor': float(getattr(_pos, 'profit_floor', 0) or 0),
                    'why_holding': str(getattr(_pos, 'why_holding', '') or ''),
                    'entry_reason': str(getattr(_pos, 'entry_reason', '') or ''),
                    'trading_style': str(PAIR_STYLE_DEFAULTS.get(str(getattr(_pos, 'pair', '')), 'DAY_TRADE')),
                    'pqs': float(getattr(_pos, 'last_pqs_score', -1.0) or -1.0),                 # kesehatan tesis (Python): 11 Okt 2026, dipakai keputusan berjenjang
                    'pqs_state': str(getattr(_pos, 'last_pqs_state', '') or ''),
                    'confidence': float(getattr(_pos, 'confidence', 0) or 0),
                    'strategy_name': str(getattr(_pos, 'strategy_name', '') or ''),
                    'mfe_pct': float(getattr(_pos, 'mfe_pct', 0) or 0),
                    'regime': str(getattr(_pos, 'regime', '') or ''),
                })
            # Hitung slot penuh SEBELUM market_data fetch
            _max_pos_fix4 = int(getattr(config, "MAX_OPEN_POSITIONS", 8) or 8)
            _n_pos_fix4 = len(getattr(engine, "open_positions", []) or [])
            _cash_fix4 = float(getattr(engine, "_cash_quote", 0) or 0)
            if _cash_fix4 <= 0:
                _cash_fix4 = float(getattr(engine, "_balance", 0) or 0)
            _slots_full = _n_pos_fix4 >= _max_pos_fix4
            try:
                from core.brain import portfolio_sizer as _psz1
                _kap1 = _psz1.keadaan(float(getattr(engine, "equity", 0) or 10000), getattr(engine, "open_positions", []) or [])
                _slots_full = _slots_full or bool(_kap1["penuh"])
                _llm_ctx["kapasitas"] = {k: v for k, v in _kap1.items() if k != "pol"}
            except Exception:
                pass
            _cash_low = _cash_fix4 < 50
            log.info("[BRAIN_SLOTS] pos=%d/%d cash=%.0f slots_full=%s", _n_pos_fix4, _max_pos_fix4, _cash_fix4, _slots_full)

            # Market data: skip kalau slot penuh (hemat API call 79 pair)
            _llm_ctx['market'] = []
            if _slots_full:
                log.debug("[BRAIN] slots full, skip market_data fetch (79 pairs)")
                _top_pairs = []
            else:
                try:
                    from core.analysis.market_scanner import get_tradeable_pairs
                    _top_pairs = get_tradeable_pairs()
                except Exception:
                    _top_pairs = ['BTC/USDT','ETH/USDT','SOL/USDT']
            for _mp in _top_pairs:
                try:
                    from data import fetch_ticker as _ft
                    _tick = _ft(_mp) or {}
                    _last = float(_tick.get('last', 0) or 0)
                    if _last > 0:
                        _llm_ctx['market'].append({
                            'pair': _mp,
                            'price': _last,
                            'change_24h': float(_tick.get('percentage', 0) or 0),
                            'volume': float(_tick.get('volume', 0) or 0),
                            'rsi': 50.0,
                            'atr_pct': 3.0,
                        })
                except Exception:
                    pass
            log.info("[BRAIN_DEBUG2] top_pairs=%d market=%d", len(_top_pairs) if '_top_pairs' in dir() else -1, len(_llm_ctx.get('market', [])))

            # Tambah RSI dari OHLCV untuk 5 pair teratas
            for _m in _llm_ctx['market'][:5]:
                try:
                    from data import fetch_ohlcv as _fo
                    from strategy import calc_rsi
                    _df = _fo(_m['pair'], timeframe='1h', limit=50)
                    if _df is not None and len(_df) > 14:
                        _closes = list(_df['close'])
                        _rsi_vals = calc_rsi(_closes, period=14)
                        _m['rsi'] = round(float(_rsi_vals[-1]), 1) if _rsi_vals else 50.0
                except Exception:
                    pass

            # FNG
            try:
                from core.experiments.fear_bounce_gate import fear_bounce_context
                _fbc = fear_bounce_context() or {}; _llm_ctx["fng"] = {"fng_value": _fbc.get("fng_current"), "fng_label": _fbc.get("reason", "?")}
            except Exception:
                pass
            # News
            try:
                import json as _json
                _np = os.path.join(os.getcwd(), 'data', 'ops', 'news_intelligence_state.json')
                if os.path.exists(_np):
                    _nd = _json.loads(open(_np).read())
                    _llm_ctx['news_summary'] = '; '.join(str(_it.get('title', ''))[:60] for _it in _nd.get('items', [])[-5:])
            except Exception:
                pass
            
            _sample_pos = (getattr(engine, "open_positions", []) or [])[:1]
            if _sample_pos:
                _sp = _unwrap_position(_sample_pos[0]) or _sample_pos[0]
                _attrs = [a for a in dir(_sp) if not a.startswith("_") and "pnl" in a.lower()]
                log.info("[BRAIN_DEBUG] pnl_attrs=%s vals=%s", _attrs, {a: round(float(getattr(_sp, a, 0) or 0), 4) for a in _attrs})

            # Orchestrator: tambahkan data yang dibutuhkan pipeline
            try:
                # Open pairs set
                _open_pairs = set()
                for _op in (getattr(engine, 'open_positions', []) or []):
                    _op_pair = getattr(_op, 'pair', '') or ''
                    if _op_pair:
                        _open_pairs.add(_op_pair)
                _llm_ctx['open_pairs'] = _open_pairs

                # Regime dari engine
                _llm_ctx['regime'] = str(getattr(engine, 'current_regime', None) or getattr(engine, 'current_regime_name', None) or 'UNKNOWN')
                # Fallback: hitung dari btc_bias
                if _llm_ctx['regime'] == 'UNKNOWN':
                    _bias = str(getattr(engine, 'current_btc_bias', 'neutral') or 'neutral')
                    if _bias == 'bullish':
                        _llm_ctx['regime'] = 'TRENDING'
                    elif _bias == 'bearish':
                        _llm_ctx['regime'] = 'BEAR'
                    else:
                        _llm_ctx['regime'] = 'SIDEWAYS'

                # Risk state
                _rs = {}
                try:
                    import json as _rsj
                    _rs_path = os.path.join(os.getcwd(), 'data', 'risk_state.json')
                    if os.path.exists(_rs_path):
                        _rs = _rsj.loads(open(_rs_path).read())
                except Exception:
                    pass
                # Normalize risk_state keys
                _rs_norm = {
                    'consec_losses': _rs.get('consec_losses', 0) or 0,
                    'in_cooldown': _rs.get('in_cooldown', False) or False,
                    'daily_dd_pct': 0.0,
                }
                # Parse pair_consecutive_losses
                _pcl = _rs.get('pair_consecutive_losses', {})
                if _pcl:
                    _rs_norm['consec_losses'] = max(_pcl.values()) if _pcl else 0
                # Parse pair_cooldowns
                # 10 Okt 2026 (disetujui Pemilik): cooldown PER PAIR hanya memblokir pair itu (ditegakkan RiskManager.can_trade(pair));
                # sebelumnya satu pair yang baru ditutup membuat SELURUH siklus entry diblokir "COOLDOWN aktif" selama 30 menit.
                # in_cooldown di sini hanya untuk cooldown GLOBAL (cooldown_until, mis. akibat rugi beruntun).
                _rs_norm['in_cooldown'] = bool(_rs.get('in_cooldown', False)) or float(_rs.get('cooldown_until', 0) or 0) > time.time()
                _llm_ctx['risk_state'] = _rs_norm

                # Memory scores
                _ms_path = os.path.join(os.getcwd(), 'data', 'brain', 'memory_scores.json')
                if os.path.exists(_ms_path):
                    import json as _msj
                    _llm_ctx['memory_scores'] = _msj.loads(open(_ms_path).read())
                else:
                    _llm_ctx['memory_scores'] = {}

                # Enrich market data dengan RSI dari cache (jika ada)
                for _m in _llm_ctx.get('market', []):
                    if 'rsi' not in _m:
                        _m['rsi'] = 50.0  # default
                    if 'vol_ratio' not in _m:
                        _m['vol_ratio'] = 1.0
                    if 'atr_pct' not in _m:
                        _m['atr_pct'] = 3.0
                _md = _llm_ctx.get('market', [])
                _llm_ctx['market_data'] = _md
                log.info("[BRAIN_DEBUG3] market_data assigned=%d", len(_md))

                # News items
                if 'news_summary' in _llm_ctx and 'news_items' not in _llm_ctx:
                    _llm_ctx['news_items'] = [{'title': _llm_ctx['news_summary'], 'sentiment': 'NEUTRAL'}]
            except Exception as _ctx_e:
                log.warning("[ORCH] context enrich FAILED: %s", _ctx_e, exc_info=True)

            # ENTRY-1: Event-driven — only call LLM if:
            # 1. There are open positions (need hold/exit decisions), OR
            # 2. There are new candidates since last call, OR
            # 3. Cooldown has expired (call at least every N minutes anyway)
            _should_call_llm = False
            _llm_last_ts = getattr(engine, '_llm_last_decision_ts', 0) or 0
            _llm_cooldown_s = int(os.environ.get("LLM_EVENT_COOLDOWN_S", "300") or 300)  # 5 min max
            _has_positions = bool(getattr(engine, 'open_positions', []) or [])

            # S1: Load persistent eval schedule from disk
            import json as _json_sched
            _eval_schedule_path = os.path.join(os.getcwd(), "data", "brain", "eval_schedule.json")
            os.makedirs(os.path.dirname(_eval_schedule_path), exist_ok=True)
            _eval_schedule = {"last_exit_eval_ts": 0, "last_entry_eval_ts": 0}
            try:
                if os.path.exists(_eval_schedule_path):
                    _eval_schedule = _json_sched.load(open(_eval_schedule_path))
            except Exception:
                pass

            # S2: Separate entry and exit intervals
            _exit_cooldown_s = int(os.environ.get("LLM_EXIT_COOLDOWN_S", "7200") or 7200)  # 2 jam
            _entry_cooldown_s = int(os.environ.get("LLM_ENTRY_COOLDOWN_S", "900") or 900)  # 15 menit
            _last_exit_eval = float(_eval_schedule.get("last_exit_eval_ts", 0) or 0)
            _last_entry_eval = float(_eval_schedule.get("last_entry_eval_ts", 0) or 0)
            _entry_due = time.time() - _last_entry_eval > _entry_cooldown_s

            # Slot penuh = tidak ada gunanya mencari entry baru.
            _slots_full_pre = len(getattr(engine, "open_positions", []) or []) >= int(
                getattr(config, "MAX_OPEN_POSITIONS", 8) or 8
            )
            try:
                # 7 Okt 2026: entry juga ditutup bila modal terpakai >= batas penggunaan (90%) walau posisi < 8
                from core.brain import portfolio_sizer as _psz0
                _kap0 = _psz0.keadaan(float(getattr(engine, "equity", 0) or 10000), getattr(engine, "open_positions", []) or [])
                if _kap0["penuh"]:
                    _slots_full_pre = True
            except Exception:
                pass

            # 6 Okt 2026: TIGA KECEPATAN. Jalur ENTRY (pipeline penuh, tiap 15 mnt) dan jalur HOLD (tinjau
            # posisi terbuka, ringan, tiap ~2 mnt + pemicu kejadian) berjalan di worker terpisah, sehingga
            # tinjauan posisi tidak menunggu siklus entry. Exit darurat tetap lapisan deterministik (tiap detik).
            _hold_interval_s = int(os.environ.get("LLM_HOLD_INTERVAL_S", "120") or 120)
            _hold_event_gap_s = int(os.environ.get("LLM_HOLD_EVENT_GAP_S", "45") or 45)
            _hold_pnl_jump = float(os.environ.get("LLM_HOLD_PNL_JUMP_PCT", "1.0") or 1.0)
            _last_hold_eval = float(_eval_schedule.get("last_hold_eval_ts", 0) or 0)
            _since_hold = time.time() - _last_hold_eval
            _hold_due = False
            _hold_why = ""
            if _has_positions:
                if _since_hold > _hold_interval_s:
                    _hold_due, _hold_why = True, "jadwal"
                elif _since_hold > _hold_event_gap_s:
                    _snap = getattr(engine, "_hold_pnl_snapshot", {}) or {}
                    for _op in (getattr(engine, "open_positions", []) or []):
                        _op_pair = str(getattr(_op, "pair", "") or getattr(_op, "symbol", "") or "")
                        _op_sl = float(getattr(_op, "stop_loss", 0) or 0)
                        _op_cur = float(getattr(_op, "current_price", 0) or 0)
                        _op_pnl = float(getattr(_op, "pnl_pct", 0) or 0)
                        if _op_sl > 0 and _op_cur > 0 and abs(_op_cur - _op_sl) / _op_sl < 0.02:
                            _hold_due, _hold_why = True, "dekat SL " + _op_pair
                            break
                        if _op_pair in _snap and abs(_op_pnl - _snap[_op_pair]) >= _hold_pnl_jump:
                            _hold_due, _hold_why = True, "PnL %s bergeser %+.1f poin" % (_op_pair, _op_pnl - _snap[_op_pair])
                            break
            _entry_go = _entry_due and not _slots_full_pre
            _should_call_llm = _entry_go or _hold_due

            _max_pos_fix4 = int(getattr(config, "MAX_OPEN_POSITIONS", 8) or 8)
            _n_pos_fix4 = len(getattr(engine, "open_positions", []) or [])
            _cash_fix4 = float(getattr(engine, "_cash_quote", 0) or 0)
            if _cash_fix4 <= 0:
                _cash_fix4 = float(getattr(engine, "_balance", 0) or 0)
            _slots_full = _n_pos_fix4 >= _max_pos_fix4
            _cash_low = _cash_fix4 < 50

            _llm_was_called = False
            _llm_async = False
            _entry_started = False
            _hold_started = False
            if not _should_call_llm:
                if not _has_positions:
                    _reason = f"no positions, entry cooldown {int(time.time() - _last_entry_eval)}s/{_entry_cooldown_s}s"
                else:
                    _reason = (f"hold {int(_since_hold)}s/{_hold_interval_s}s, entry "
                               f"{'slot penuh' if _slots_full_pre else str(int(time.time() - _last_entry_eval)) + 's/' + str(_entry_cooldown_s) + 's'}")
                _local_llm_dec = {"entries": [], "exits": [], "holds": [], "analysis": f"LLM standby: {_reason}"}
            else:
                log.info("[BRAIN_DEBUG] market_data=%d positions=%d slots=%d/%d cash=%.0f entry_go=%s hold_due=%s(%s)",
                         len(_llm_ctx.get("market_data", [])), _n_pos_fix4, _n_pos_fix4, _max_pos_fix4, _cash_fix4,
                         _entry_go, _hold_due, _hold_why)
                _llm_ctx["_slots_full"] = _slots_full
                _llm_ctx["_cash_low"] = _cash_low
                # Panggilan master (Orchestrator V2, cadangan V1) berjalan di THREAD LATAR
                # (core/brain/orchestrator_worker.py), satu worker per jalur. Loop utama hanya mengirim konteks;
                # hasil ditulis ke berkas state dan dibaca blok poll di bawah.
                _llm_async = True
                try:
                    from core.brain.orchestrator_worker import submit as _orch_submit
                except Exception as _se:
                    _orch_submit = None
                    log.warning("[ORCH_WORKER] impor gagal: %s", _se)
                if _orch_submit and _hold_due:
                    try:
                        _hold_started = _orch_submit(_llm_ctx, "hold") == "started"
                    except Exception as _se:
                        log.warning("[ORCH_WORKER/hold] submit gagal: %s", _se)
                    if _hold_started:
                        log.info("[ORCH_WORKER/hold] dikirim (%s)", _hold_why)
                        engine._hold_pnl_snapshot = {
                            str(getattr(_op, "pair", "") or getattr(_op, "symbol", "") or ""): float(getattr(_op, "pnl_pct", 0) or 0)
                            for _op in (getattr(engine, "open_positions", []) or [])}
                if _orch_submit and _entry_go:
                    try:
                        _entry_started = _orch_submit(_llm_ctx, "entry") == "started"
                    except Exception as _se:
                        log.warning("[ORCH_WORKER/entry] submit gagal: %s", _se)
                    if not _entry_started:
                        log.info("[ORCH_WORKER/entry] belum dikirim (worker sibuk/gagal)")
                _llm_was_called = _entry_started or _hold_started
                if not _llm_was_called:
                    _local_llm_dec = {"entries": [], "exits": [], "holds": [], "analysis": "LLM worker sibuk"}
            if _local_llm_dec:
                log.info("[BRAIN] entries=%d exits=%d holds=%d",
                         len(_local_llm_dec.get('entries', [])),
                         len(_local_llm_dec.get('exits', [])),
                         len(_local_llm_dec.get('holds', [])))
    except Exception as _llm_e:
        log.info("[BRAIN] LLM unavailable: %s — positions protected by hard SL/trailing", str(_llm_e)[:80])

    # ── HERMES BRAIN POLL (H43+H44) ──────────────────────────────────────
    # Baca keputusan dari Hermes AI (file ditulis oleh VPS tiap 5 menit).
    # Keputusan: entry, exit, hold — diproses di sini, bukan di jalur entry.
    try:
        from core.experiments.orchestrator_poll import (
            log_decision_summary, get_exit_decision, get_hold_decision, get_all_decisions
        )
        
        # Runner V2 lama (orchestrator_v2_runner) DIMATIKAN 6 Okt 2026: ia membangun konteks dari
        # berkas (market_data kosong) sehingga veto/skor tidak bermakna, dan menggandakan panggilan.
        # Orchestrator V2 kini dipanggil lewat orchestrator_worker dengan data bot yang nyata.
        log_decision_summary()

        _hermes_dec = get_all_decisions()
        _local_llm_dec = _hermes_dec  # Orchestrator = satu-satunya sumber
        log.info("[ORCHESTRATOR] decisions: fresh=%s entries=%d exits=%d holds=%d", _hermes_dec.get("fresh"), len(_hermes_dec.get("entries",[])), len(_hermes_dec.get("exits",[])), len(_hermes_dec.get("holds",[])))
        # ── LLM ENTRY MERGE: always run, not gated by fresh ──
        try:
            _llm_entry_file_early = os.path.join(os.getcwd(), "data", "brain", "llm_entries.json")
            if os.path.exists(_llm_entry_file_early):
                import json as _json_e
                _llm_fdata_e = _json_e.loads(open(_llm_entry_file_early).read())
                _llm_file_entries_e = _llm_fdata_e.get("entries", [])
                _llm_file_age_e = time.time() - float(_llm_fdata_e.get("ts", 0))
                if _llm_file_entries_e and _llm_file_age_e < 300 and os.environ.get("AI_MODE", "on").strip().lower() != "off":
                    if "_hermes_dec" not in dir() or not isinstance(_hermes_dec, dict):
                        _hermes_dec = {"entries": [], "exits": [], "holds": [], "fresh": True}
                    _sudah_e = {str(x.get("pair")) for x in (_hermes_dec.get("entries") or [])}
                    _uniq_e = []
                    for _le in _llm_file_entries_e:
                        if str(_le.get("pair")) in _sudah_e:     # dedupe per pair (berkas bisa menumpuk duplikat)
                            continue
                        _sudah_e.add(str(_le.get("pair")))
                        _uniq_e.append(_le)
                    _llm_file_entries_e = _uniq_e
                    for _le in _llm_file_entries_e:
                        _le["_dari_file"] = True                  # jangan ditulis balik ke berkas (cap waktu baru membuatnya abadi)
                        _le.setdefault("action", "enter")
                        _le.setdefault("aksi", "enter")
                        if not _le.get("candidate_id"):
                            _le["candidate_id"] = f"llm_{_le.get('pair','').replace('/','_')}_{int(time.time())}"
                        if not _le.get("decided_at"):
                            _le["decided_at"] = time.time()
                        _sl = _le.get("sl_pct") or _le.get("stop_pct") or 0
                        _tp = _le.get("tp_pct") or _le.get("target_pct") or 0
                        if _sl > 1: _sl = _sl / 100.0
                        if _tp > 1: _tp = _tp / 100.0
                        _le["stop_pct"] = _sl
                        _le["target_pct"] = _tp
                        if not _le.get("size_pct"):
                            _le["size_pct"] = 0.125
                    _hermes_dec["entries"] = list(_hermes_dec.get("entries", [])) + _llm_file_entries_e
                    _hermes_dec["fresh"] = True
                    log.info("[LLM_ENTRY_MERGE] merged %d entries (age=%.0fs)", len(_llm_file_entries_e), _llm_file_age_e)
        except Exception as _e_e:
            log.info("[LLM_ENTRY_MERGE] skip: %s", _e_e)

        if _hermes_dec.get("fresh"):
            # H44: Tandai posisi yang Hermes suruh HOLD
            # Kalau Hermes bilang HOLD, posisi TIDAK boleh exit
            # (kecuali hard stop loss = safety net)
            # Subskrip langsung h["pair"] akan melempar KeyError kalau satu
            # item saja tidak punya field itu — dan yang jatuh bukan cuma
            # item itu, melainkan SELURUH pemrosesan keputusan Hermes siklus
            # ini. .get + filter: item rusak dilewati, sisanya tetap jalan.
            _hermes_holds = {str(h.get("pair") or "") for h in _hermes_dec.get("holds", [])
                             if isinstance(h, dict) and h.get("pair")}
            _hermes_exits = {str(x.get("pair") or "") for x in _hermes_dec.get("exits", [])
                             if isinstance(x, dict) and x.get("pair")}
            # PARTIAL EXIT: LLM jual sebagian posisi
            _hermes_partial = {}
            for _px in _hermes_dec.get("partial_exits", []):
                if isinstance(_px, dict) and _px.get("pair"):
                    _pct = float(_px.get("pct", 50) or 50)
                    _hermes_partial[str(_px["pair"])] = min(max(_pct, 10), 90)  # 10-90%

            # QUARANTINE: LLM requests pair quarantine
            for _q in _hermes_dec.get("quarantine", []):
                if isinstance(_q, dict) and _q.get("pair"):
                    try:
                        from core.brain.pair_management import quarantine_pair
                        _qr = quarantine_pair(str(_q["pair"]), str(_q.get("reason", "LLM request")))
                        log.info("[BRAIN_QUARANTINE] %s: %s", _q["pair"], _qr.get("message", ""))
                    except Exception as _qe:
                        log.warning("[BRAIN_QUARANTINE] error: %s", _qe)

            # RELEASE: LLM releases pair from quarantine
            for _rl in _hermes_dec.get("release", []):
                if isinstance(_rl, dict) and _rl.get("pair"):
                    try:
                        from core.brain.pair_management import release_pair
                        _rr = release_pair(str(_rl["pair"]))
                        log.info("[BRAIN_RELEASE] %s: %s", _rl["pair"], _rr.get("message", ""))
                    except Exception as _re:
                        log.warning("[BRAIN_RELEASE] error: %s", _re)

            # SUGGEST_PAIR: LLM suggests new pair
            for _sp in _hermes_dec.get("suggest_pair", []):
                if isinstance(_sp, dict) and _sp.get("pair"):
                    log.info("[BRAIN_SUGGEST] %s: %s", _sp["pair"], _sp.get("reason", ""))

            # Simpan ke engine supaya exit logic bisa baca
            if not hasattr(engine, "_hermes_holds"):
                engine._hermes_holds = set()
            engine._hermes_holds = _hermes_holds
            engine._hermes_exits = _hermes_exits
            engine._hermes_partial = _hermes_partial

            # PERINTAH PEMILIK (9 Okt 2026): data/owner_close.json = ["PAIR/USDT", ...] -> tutup posisi itu siklus ini (bypass penjaga LLM/hold-duration)
            try:
                _oc_path = os.path.join(os.getcwd(), "data", "owner_close.json")
                if os.path.exists(_oc_path):
                    import json as _ocj
                    _oc_list = _ocj.loads(open(_oc_path).read())
                    _oc_list = [str(x) for x in (_oc_list if isinstance(_oc_list, list) else [])]
                    if not hasattr(engine, "_owner_close"):
                        engine._owner_close = set()
                    _open_pairs = {str(getattr(_p, "pair", "")) for _p in (getattr(engine, "open_positions", []) or [])}
                    for _op in _oc_list:
                        if _op in _open_pairs:
                            engine._owner_close.add(_op)
                            log.info("[OWNER_CLOSE] perintah Pemilik diterima: %s", _op)
                        else:
                            log.info("[OWNER_CLOSE] %s bukan posisi terbuka — diabaikan", _op)
                    os.replace(_oc_path, _oc_path + ".diproses")
            except Exception as _oce:
                log.warning("[OWNER_CLOSE] gagal membaca perintah: %s", _oce)

            # 9 Okt 2026 (disetujui Pemilik, U3): aturan kebuntuan — >=90 mnt tak pernah >+1% dan kini rugi >2% -> keluar (potong rugi cepat)
            if os.environ.get("STAGNATION_EXIT_ENABLED", "1") == "1":
                try:
                    _st_min = float(os.environ.get("STAGNATION_MIN_S", "5400"))
                    _st_n = 0
                    for _sp in (getattr(engine, "open_positions", []) or []):
                        _st_pair = str(getattr(_sp, "pair", "") or "")
                        _st_open = float(getattr(_sp, "opened_at", 0) or 0)
                        if not _st_pair or _st_open <= 0 or time.time() - _st_open < _st_min or _st_pair in _hermes_exits:
                            continue
                        _st_pnl = float(getattr(_sp, "pnl_pct", 0) or 0)
                        _st_mfe = max(float(getattr(_sp, "mfe_pct", 0) or 0), float(getattr(_sp, "peak_profit_pct", 0) or 0))
                        if _st_pnl < -2.0 and _st_mfe < 1.0 and _st_n < 2:
                            engine._hermes_exits.add(_st_pair); _st_n += 1
                            log.info("[STAGNASI] EXIT %s: %.0f mnt, pnl=%.2f%%, mfe=%.2f%% (<+1%%) — potong rugi", _st_pair, (time.time() - _st_open) / 60, _st_pnl, _st_mfe)
                except Exception as _ste:
                    log.warning("[STAGNASI] error: %s", _ste)

            # LOCAL LLM MERGE: sudah tidak diperlukan karena
            # _local_llm_dec = _hermes_dec (sumber sama dari orchestrator).
            # Dulunya diperlukan karena _llm_decide() dan orchestrator_poll
            # adalah dua sumber terpisah yang perlu di-merge.

            # Proses exit dari Hermes
            for _hx in _hermes_dec.get("exits", []):
                _hx_pair = _hx.get("pair", "")
                if _hx_pair and _hx_pair in engine.open_positions:
                    log.info(
                        "[HERMES_BRAIN] EXIT override: %s — %s",
                        _hx_pair, _hx.get("reason", "no reason")
                    )
                    # H81: MIN_HOLD guard — fail-closed kalau opened_at tidak valid
                    _hx_hold_s = 0.0
                    _hx_opened_ok = False
                    try:
                        for _hp in (getattr(engine, "open_positions", []) or []):
                            if getattr(_hp, "pair", "") == _hx_pair:
                                _hx_opened_at = float(getattr(_hp, "opened_at", 0) or 0)
                                if _hx_opened_at > 0:
                                    _hx_hold_s = time.time() - _hx_opened_at
                                    _hx_opened_ok = True
                                break
                    except Exception:
                        pass
                    _hx_min_s = float(getattr(config, "MIN_HOLD_BEFORE_EXIT_S", 60) or 60)
                    if not _hx_opened_ok:
                        log.info("[H81] HOLD %s: opened_at tidak valid, skip HERMES_EXIT (fail-closed)", _hx_pair)
                        continue
                    if _hx_hold_s < _hx_min_s:
                        log.info("[H81] HOLD %s: %.0fs < %ds min_hold, skip HERMES_EXIT", _hx_pair, _hx_hold_s, _hx_min_s)
                        continue

                    # A1: Guard — tolak exit kalau hold<4j DAN pnl<3% DAN bukan hard SL
                    _hx_pnl = 0.0
                    for _hp2 in (getattr(engine, "open_positions", []) or []):
                        if str(getattr(_hp2, "pair", "")) == _hx_pair:
                            _hx_pnl = float(getattr(_hp2, "pnl_pct", 0) or 0)
                            if _hx_pnl == 0:
                                _ep = float(getattr(_hp2, "entry_price", 0) or 0)
                                _cp = float(getattr(_hp2, "current_price", 0) or 0)
                                if _ep > 0 and _cp > 0:
                                    _hx_pnl = (_cp - _ep) / _ep * 100
                            break
                    _hx_hold_h = _hx_hold_s / 3600
                    _hx_reason = str(_hx.get("reason", "") or "").lower()
                    # U3: Numeric SL detection — check price distance to SL, not text
                    _hx_sl_px = 0.0
                    _hx_cur_px = 0.0
                    _hx_entry_px = 0.0
                    for _hp3 in (getattr(engine, 'open_positions', []) or []):
                        if str(getattr(_hp3, 'pair', '')) == _hx_pair:
                            _hx_sl_px = float(getattr(_hp3, 'stop_loss', 0) or 0)
                            _hx_cur_px = float(getattr(_hp3, 'current_price', 0) or 0)
                            _hx_entry_px = float(getattr(_hp3, 'entry_price', 0) or 0)
                            break
                    _hx_dist_to_sl = 999.0
                    if _hx_sl_px > 0 and _hx_cur_px > 0:
                        _hx_dist_to_sl = abs(_hx_cur_px - _hx_sl_px) / _hx_sl_px * 100
                    _hx_is_sl = _hx_dist_to_sl < 2.0  # within 2% of SL = SL exit
                    # 9 Okt 2026 (disetujui Pemilik, U2): rugi nyata (<= -2%) boleh dipotong kapan saja — jangan dikunci penjaga 4 jam
                    _hx_rugi_nyata = _hx_pnl <= -float(os.environ.get("CUT_LOSS_BYPASS_PCT", "2.0") or 2.0)
                    if _hx_hold_h < 4 and abs(_hx_pnl) < 3.0 and not _hx_is_sl and not _hx_rugi_nyata:
                        log.info("[A1] HOLD %s: hold=%.1fh<4h pnl=%.2f%%<3%% dist_to_sl=%.1f%% — tolak exit",
                                 _hx_pair, _hx_hold_h, _hx_pnl, _hx_dist_to_sl)
                        continue

                            # T3: Mass exit guard — max 3 non-SL exits per cycle
                    # U3: Mass exit guard — max 3 non-SL exits per cycle
                    if not _hx_is_sl:
                        _non_sl_exits = getattr(engine, '_non_sl_exit_count', 0)
                        if _non_sl_exits >= 3:
                            log.warning("[MASS_EXIT_GUARD] SKIP %s: sudah %d non-SL exit siklus ini (dist_to_sl=%.1f%%)",
                                        _hx_pair, _non_sl_exits, _hx_dist_to_sl)
                            continue
                        engine._non_sl_exit_count = _non_sl_exits + 1

                    # X1 FIX: close_position() tidak ada di ExecutionEngine.
                    # Tandai di _hermes_exits supaya _check_exit_core menutupnya.
                    if not hasattr(engine, "_hermes_exits"):
                        engine._hermes_exits = set()
                    engine._hermes_exits.add(_hx_pair)
                    log.info("[HERMES_BRAIN] EXIT marked: %s — %s", _hx_pair, _hx.get("reason", "")[:80])

            # Log holds
            for _hh in _hermes_dec.get("holds", []):
                _hh_pair = _hh.get("pair", "")
                if _hh_pair in engine.open_positions:
                    log.debug("[HERMES_BRAIN] HOLD: %s — %s", _hh_pair, _hh.get("reason", ""))



            # H46: ENTRY execution langsung dari keputusan Hermes
            # Bot hanya alat eksekusi — Hermes yang memutuskan beli apa
            _hermes_entries = _hermes_dec.get("entries", [])
            if _hermes_entries:
                # H46c: open_positions adalah LIST of Position objects, bukan dict
                _cur_pos = set()
                if hasattr(engine, "open_positions"):
                    for _op in (engine.open_positions or []):
                        _op_pair = getattr(_op, "pair", None) or getattr(_op, "symbol", None) or (str(_op).split("|")[0] if "|" in str(_op) else "")
                        if _op_pair:
                            _cur_pos.add(_op_pair)
                _max_pos = int(getattr(config, "MAX_OPEN_POSITIONS", 8) or 8)

                # FIX-2: Rate limit entry — max 1 per 5 menit
                _last_entry_ts = float(getattr(engine, "_last_entry_ts", 0) or 0)
                _entry_rate_s = int(os.environ.get("ENTRY_RATE_LIMIT_S", "300") or 300)
                _entries_this_cycle = 0

                # 8 Okt 2026: baca trades.jsonl SEKALI per siklus (dulu per-entri: 1.380 entri duplikat x baca berkas = CPU 50% + 267 rb baris log/3 jam)
                _cd_s = int(getattr(config, 'RECENT_EXIT_COOLDOWN_S', 3600) or 3600)
                _cd_last_close: dict = {}
                if _cd_s > 0:
                    try:
                        _trades_f = os.path.join(os.getcwd(), 'data', 'trades.jsonl')
                        if os.path.exists(_trades_f):
                            import json as _json_cd   # `json` bukan global main.py: NameError tertelan membuat cooldown ini tidak pernah aktif (churn MOVR/INJ 30 mnt)
                            for _tl in open(_trades_f, encoding='utf-8'):
                                try:
                                    _tr = _json_cd.loads(_tl)
                                except Exception:
                                    continue
                                _tp_ = _tr.get('pair')
                                _cl_ = float(_tr.get('closed_at', 0) or 0)
                                if _tp_ and _cl_ > _cd_last_close.get(_tp_, 0):
                                    _cd_last_close[_tp_] = _cl_
                    except Exception as _e_cd:
                        log.warning('[BRAIN] cooldown exit gagal dicek: %r', _e_cd)
                _cd_logged: set = set()
                _entries_seen: set = set()
                for _entry in _hermes_entries:
                    _e_pair = _entry.get("pair", "")
                    if not _e_pair or _e_pair in _cur_pos:
                        continue
                    if _e_pair in _entries_seen:        # satu pair cukup dinilai sekali per siklus (daftar entri bisa berisi duplikat)
                        continue
                    _entries_seen.add(_e_pair)
                    try:                                # TABRAKAN SIMBOL (19 Okt 2026): LIT di Binance (Litentry ~0,74) != LIT di Bybit (~3,16).
                        from core.exchange.hybrid_pair_collision import entry_blocked_by_collision as _ebc   # jalur entry otak dulu tidak memeriksa ini
                        _hit_c, _why_c = _ebc(_e_pair)
                        if _hit_c:
                            log.warning("[BRAIN] TOLAK %s: tabrakan simbol antar-bursa (%s)", _e_pair, _why_c)
                            continue
                    except Exception:
                        log.debug("[BRAIN] cek tabrakan simbol gagal", exc_info=True)

                    # Recent exit cooldown — jangan masuk pair baru di-exit
                    _cl = _cd_last_close.get(_e_pair, 0)
                    if _cd_s > 0 and _cl > 0 and (time.time() - _cl) < _cd_s:
                        if _e_pair not in _cd_logged:
                            _cd_logged.add(_e_pair)
                            log.info('[BRAIN] COOLDOWN: %s baru di-exit %ds lalu', _e_pair, int(time.time() - _cl))
                        _e_pair = ''
                    if not _e_pair:
                        continue

                    # Batas risiko akun (rugi harian, cooldown, rugi beruntun, jumlah posisi) berlaku juga untuk entry AI.
                    try:
                        _ok_risk, _why_risk = risk.can_trade(_e_pair)
                    except Exception as _re_ai:
                        _ok_risk, _why_risk = False, f"pemeriksaan risiko gagal: {type(_re_ai).__name__}"
                    if not _ok_risk:
                        log.info("[BRAIN] TOLAK %s: %s", _e_pair, _why_risk)
                        continue

                    # Batas rugi harian TIDAK dicek di sini. Blok lama (U2)
                    # membandingkan kas (_balance, bukan ekuitas) dengan nilai
                    # awal yang diambil sebelum dompet dipulihkan (10.000) dan
                    # tidak pernah di-reset, sehingga rugi kumulatif >2%
                    # memblokir semua entry selamanya. Batas harian yang benar
                    # sudah ada di risk.can_trade() (MAX_DAILY_DRAWDOWN_PCT,
                    # berbasis ekuitas, reset harian via check_daily_reset).

                    # H75f: skip jurnal kalau slot penuh (hemat I/O)
                    if _slots_full:
                        continue
                    # H75f: tulis SEMUA kandidat ke jurnal via get_ai_journal()
                    _observe_only = len(_cur_pos) >= _max_pos or _entry.get("observe_only")
                    try:
                        from core.brain import portfolio_sizer as _psz2
                        if _psz2.keadaan(float(getattr(engine, "equity", 0) or 10000), getattr(engine, "open_positions", []) or [])["penuh"]:
                            _observe_only = True
                    except Exception:
                        pass
                    try:
                        from core.ai_journal import get_ai_journal
                        import uuid as _uuid
                        _aj = get_ai_journal()
                        if _aj.enabled:
                            _cid = _entry.get("candidate_id") or str(_uuid.uuid4())[:16]
                            # HARGA ACUAN WAJIB (28 Sep 2026).
                            #
                            # Panggilan ini dulu tidak mengirim `entry=`, jadi
                            # entry_price kosong. Pelabel kontrafaktual dan
                            # sapu pita keduanya menyaring `ref > 0`, sehingga
                            # SELURUH 16.535 rekaman dari jalur ini tidak bisa
                            # dilabeli — 32,5% isi jurnal jadi volume tanpa
                            # informasi.
                            #
                            # Akibat nyatanya terasa 28 Sep: pasar berbalik
                            # bearish, tapi sapu kunci-profit tetap memakai 846
                            # kandidat lama dari jendela NAIK, karena kandidat
                            # jendela turun semuanya tanpa harga acuan. Uji
                            # rezim turun — satu-satunya yang belum pernah kita
                            # punya — jadi mustahil dijalankan.
                            #
                            # price_hint diisi hermes_brain_helpers saat
                            # keputusan dibuat; itu harga pasar pada momen
                            # penilaian, yang justru acuan yang benar.
                            _px = 0.0
                            for _k in ("price_hint", "price", "entry", "last"):
                                try:
                                    _v = float(_entry.get(_k) or 0.0)
                                except Exception:
                                    _v = 0.0
                                if _v > 0:
                                    _px = _v
                                    break
                            _aj.on_candidate(
                                candidate_id=_cid,
                                pair=_e_pair,
                                direction=("short" if str(_entry.get("direction") or _entry.get("arah") or "long").strip().lower() == "short" else "long"),
                                features={
                                    "confidence": _entry.get("confidence"),
                                    "sl_pct": _entry.get("sl_pct"),
                                    "tp_pct": _entry.get("tp_pct"),
                                    "reason": _entry.get("reason"),
                                    "source": "orchestrator",
                                    "observe_only": _observe_only,
                                },
                                # Tanpa ini kandidatnya tidak akan pernah
                                # punya hasil terukur.
                                entry=_px or None,
                                decision="observe" if _observe_only else "dievaluasi",
                            )
                            log.debug("[H75f] jurnal OK: %s observe=%s", _e_pair, _observe_only)
                    except Exception:
                        log.debug("[H75f] jurnal GAGAL: %s", _e_pair, exc_info=True)

                    if _observe_only:
                        log.info("[HERMES_BRAIN] OBSERVASI %s (slot penuh %d/%d)", _e_pair, len(_cur_pos), _max_pos)
                        continue
                    if len(_cur_pos) >= _max_pos:
                        break

                    _e_sl = float(_entry.get("sl_pct", 3.0) or 3.0) / 100
                    _e_tp = float(_entry.get("tp_pct", 6.0) or 6.0) / 100

                    # ── MODE SHORT (13 Okt 2026): arah ditetapkan Python dari setup kandidat; Ketua hanya menyetujui/menolak ──
                    _e_dir = str(_entry.get("direction") or _entry.get("arah") or "long").strip().lower()
                    if _e_dir != "short":
                        _e_dir = "long"
                    if _e_dir == "long":
                        try:
                            from core.short import shortlib as _shl
                            _n_long = sum(1 for _o in (getattr(engine, "open_positions", []) or [])
                                          if not _shl.is_short(_unwrap_position(_o) or _o))
                            if _n_long >= _shl.maks_posisi_long():
                                log.info("[LONG] SKIP %s: posisi long %d >= batas %d", _e_pair, _n_long, _shl.maks_posisi_long())
                                continue
                        except Exception:
                            log.warning("[LONG] pemeriksaan batas gagal untuk %s — lanjut", _e_pair, exc_info=True)
                    if _e_dir == "short":
                        try:
                            from core.short import shortlib as _shl
                            _n_short = sum(1 for _o in (getattr(engine, "open_positions", []) or [])
                                           if _shl.is_short(_unwrap_position(_o) or _o))
                            _tm = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
                            if not _shl.mode_aktif():
                                log.info("[SHORT] SKIP %s: SHORT_MODE mati", _e_pair)
                                continue
                            if _n_short >= _shl.maks_posisi():
                                log.info("[SHORT] SKIP %s: posisi short %d >= batas %d", _e_pair, _n_short, _shl.maks_posisi())
                                continue
                            if _tm == "live" and not _shl.live_diizinkan():
                                log.warning("[SHORT] SKIP %s: mode LIVE butuh SHORT_LIVE_ENABLED=1 dan BYBIT_LINEAR_CONFIRMED=1", _e_pair)
                                continue
                        except Exception:
                            log.warning("[SHORT] pemeriksaan gagal untuk %s — dilewati", _e_pair, exc_info=True)
                            continue


                    # H62: R:R guard — tolak kalau TP < SL
                    if _e_tp < _e_sl:
                        log.warning("[HERMES_BRAIN] REJECT %s: TP %.2f%% < SL %.2f%%", _e_pair, _e_tp*100, _e_sl*100)
                        continue
                    _e_conf = float(_entry.get("confidence", 0.5) or 0.5)

                    # FIX2: tolak confidence rendah
                    if _e_conf < 0.5:
                        log.info("[HERMES_BRAIN] REJECT %s: confidence %.2f < 0.50", _e_pair, _e_conf)
                        continue

                    # FIX2: validasi konsistensi — reason tidak boleh kosong atau kontradiktif
                    _e_reason = _entry.get("reason", "")
                    _e_action = _entry.get("approve", True)
                    if not _e_reason or len(str(_e_reason).strip()) < 5:
                        log.info("[HERMES_BRAIN] REJECT %s: reason kosong/terlalu pendek", _e_pair)
                        continue
                    if not _e_action:
                        log.info("[HERMES_BRAIN] REJECT %s: approve=false", _e_pair)
                        continue

                    # Rate limit entry (satu entry per ENTRY_RATE_LIMIT_S).
                    # Versi lama membaca _last_entry_ts SEKALI per siklus dan
                    # hanya memeriksa mulai entry kedua dalam siklus yang sama,
                    # jadi entry pertama tiap siklus selalu lolos dan 4 entry
                    # bisa terbuka dalam 3 menit. Sekarang: setiap entry
                    # dibandingkan dengan waktu entry terakhir yang SEKARANG,
                    # diambil juga dari opened_at posisi terbuka supaya tetap
                    # berlaku setelah restart (opened_at tersimpan di snapshot).
                    _last_open_ts = float(getattr(engine, "_last_entry_ts", 0) or 0)
                    for _op_rl in (getattr(engine, "open_positions", []) or []):
                        try:
                            _last_open_ts = max(_last_open_ts, float(getattr(_op_rl, "opened_at", 0) or 0))
                        except Exception:
                            pass
                    _since_last = time.time() - _last_open_ts
                    if _last_open_ts > 0 and _since_last < _entry_rate_s:
                        log.info("[RATE_LIMIT] SKIP %s: %ds sejak entry terakhir < %ds",
                                 _e_pair, int(_since_last), _entry_rate_s)
                        continue

                    # 7 Okt 2026: porsi per posisi = pilihan KETUA (size_pct) dengan pagar Python (core/brain/portfolio_sizer.py);
                    # dulu dipatok maks 9% untuk semua entry.
                    from core.brain import portfolio_sizer as _psz
                    _e_size_llm = _entry.get("size_pct")
                    _szp = _psz.tentukan(_e_size_llm, _e_sl, float(getattr(engine, "equity", 0) or 10000),
                                         getattr(engine, "open_positions", []) or [])
                    if not _szp["ok"]:
                        log.info("[SIZER] TOLAK %s: %s", _e_pair, _szp["alasan"])
                        continue
                    _e_size = _szp["size"]
                    _e_reason = _entry.get("reason", "hermes_decision")
                    _e_type = _entry.get("type", "single")  # H56: grid_dca or single

                    # H56: Grid+DCA parameters
                    _grid_levels = _entry.get("grid_levels", [])
                    _grid_step_pct = float(_entry.get("grid_step_pct", 0) or 0)
                    _expected_avg = float(_entry.get("expected_avg_entry", 0) or 0)
                    _max_hold_days = int(_entry.get("max_hold_days", 5) or 5)

                    # TRADE ANALYTICS: register entry timing
                    try:
                        from core.brain.trade_analytics import register_entry_timing
                        register_entry_timing(
                            pair=_e_pair,
                            entry_price=float(_px or 0),
                            entry_time=time.time(),
                            rsi=float(getattr(_sig, "rsi_at_entry", 0) or 0),
                            regime=str(getattr(engine, "current_btc_bias", "") or ""),
                            strategy="HERMES",
                        )
                    except Exception:
                        pass

                    # FIX1b: pair cooldown check (2 jam)
                    try:
                        _pcd = getattr(engine, "_pair_cooldowns", {}) or {}
                        _cd_until = _pcd.get(_e_pair, 0)
                        if _cd_until and time.time() < _cd_until:
                            log.info("[HERMES_BRAIN] COOLDOWN %s: sisa %ds", _e_pair, int(_cd_until - time.time()))
                            continue
                    except Exception:
                        pass

                    log.info(
                        "[HERMES_BRAIN] ENTRY%s: %s type=%s SL=%.2f%% TP=%.2f%% conf=%.2f size=%.2f%% reason=%s",
                        " SHORT" if _e_dir == "short" else "", _e_pair, _e_type, _e_sl*100, _e_tp*100, _e_conf, _e_size*100, _e_reason
                    )
                    if _e_type == "grid_dca" and _grid_levels:
                        log.info(
                            "[HERMES_BRAIN] GRID: %s step=%.1f%% levels=%d avg=%.4f max_hold=%dd",
                            _e_pair, _grid_step_pct, len(_grid_levels), _expected_avg, _max_hold_days
                        )

                    # Eksekusi via engine — pakai Signal object
                    try:
                        _eq = float(getattr(engine, "equity", 0) or 10000)

                        # FIX3: cash dari engine (satu sumber kebenaran)
                        _cash_avail = float(getattr(engine, "_cash_quote", 0) or 0)
                        if _cash_avail <= 0:
                            _cash_avail = float(getattr(engine, "_balance", 0) or 0)
                        if _cash_avail <= 0:
                            _cash_avail = _eq * 0.5

                        # H68: cek cash cukup sebelum beli
                        _notional = _eq * _e_size
                        if _notional > _cash_avail * 0.95:
                            log.warning("[H68] SKIP %s: notional %.2f > cash %.2f", _e_pair, _notional, _cash_avail)
                            continue
                        if _cash_avail < 10:
                            log.warning("[H68] SKIP %s: cash terlalu rendah %.2f", _e_pair, _cash_avail)
                            continue

                        # Ambil harga saat ini
                        _price = 0.0
                        try:
                            from data import fetch_ticker as _ft
                            _tick = _ft(_e_pair) or {}
                            _price = float(_tick.get("last") or 0)
                        except Exception:
                            pass

                        if _price <= 0:
                            log.warning("[HERMES_BRAIN] harga 0 untuk %s, skip", _e_pair)
                            continue

                        # VALIDASI HARGA: bandingkan dengan harga pasar aktual
                        # untuk mendeteksi cache salah atau race condition
                        try:
                            _tick2 = _ft(_e_pair) or {}
                            _price2 = float(_tick2.get("last") or 0)
                            if _price2 > 0:
                                _price_diff = abs(_price - _price2) / _price2
                                if _price_diff > 0.10:  # >10% berbeda
                                    log.warning(
                                        "[HERMES_BRAIN] HARGA MENCURIGAKAN %s: fetch1=%.4f fetch2=%.4f diff=%.1f%% — skip",
                                        _e_pair, _price, _price2, _price_diff*100
                                    )
                                    continue
                                _price = _price2  # pakai harga terbaru
                        except Exception:
                            pass

                        _qty = _notional / _price
                        # H64: adaptive SL/TP per pair (rentang harian)
                        _adaptive_sl_src = "hermes"
                        _hermes_sl_pct = _e_sl
                        try:
                            from core.analysis.adaptive_sltp_by_range import get_sltp as _adaptive_sltp
                            _a_sl, _a_tp, _a_src = _adaptive_sltp(_e_pair)
                            if _a_src == "cache" and _a_sl > 0 and _a_tp > 0:
                                _e_sl = _a_sl
                                _e_tp = _a_tp
                                _adaptive_sl_src = "adaptive"
                                log.info("[H64] Adaptive SL/TP %s: SL=%.2f%% TP=%.2f%% (hermes=%.2f%%)",
                                         _e_pair, _e_sl*100, _e_tp*100, _hermes_sl_pct*100)
                        except Exception:
                            pass  # fallback ke SL/TP dari decision

                        # v3.1-cost-aware (hanya ENTRY BARU; posisi terbuka lama tidak disentuh): SL minimal, SL maksimal, TP = target struktural
                        try:
                            from core.risk import cost_profile as _cpf, cost_gate as _cgt
                            if _cpf.aktif():
                                _cc = _cpf.cfg()
                                _sl_min, _sl_max = _cc["hard_sl_min_pct"] / 100.0, _cc["hard_sl_max_pct"] / 100.0
                                # 17 Okt 2026: kalibrasi dari gerbang biaya DIDAHULUKAN — dulu SL usulan (mis. H64 16,85%) ditolak > 12% sebelum
                                # angka gerbang (SL k x ATR4H yang sudah dinilai lolos) sempat dipakai, sehingga kandidat yang lolos gerbang tidak pernah masuk.
                                _cpi0 = _cgt.info_terakhir(_e_pair)
                                if _cpi0 and _cpi0.get("lolos") and _cpi0.get("sl_pct") and _cpi0.get("target_pct"):
                                    _e_sl = float(_cpi0["sl_pct"]) / 100.0
                                    _e_tp = float(_cpi0["target_pct"]) / 100.0
                                if _cpf.sudah_ditolak(_e_pair):
                                    continue
                                _sl_j, _sl_st = _cpf.jepit_sl(_e_sl * 100.0, _cc)
                                if _sl_st == "tolak":
                                    log.info("[COST_PROFILE] TOLAK %s: SL %.2f%% > batas tolak %.1f%% (terlalu volatil; dilewati 5 menit)", _e_pair, _e_sl * 100, _cc["hard_sl_reject_pct"])
                                    _cpf.catat_tolak(_e_pair)
                                    continue
                                if _sl_st == "dijepit":
                                    log.info("[COST_PROFILE] %s: SL %.2f%% DIJEPIT ke %.1f%% (ukuran otomatis mengecil lewat sizer)", _e_pair, _e_sl * 100, _sl_max * 100)
                                    _e_tp = _e_tp * _sl_max / _e_sl if _e_sl > 0 else _e_tp
                                    _e_sl = _sl_max
                                if _e_sl < _sl_min:
                                    log.info("[COST_PROFILE] %s: SL %.2f%% dilebarkan ke %.1f%% (ukuran otomatis mengecil lewat sizer)", _e_pair, _e_sl * 100, _sl_min * 100)
                                    _e_sl = _sl_min
                                _cpi = _cgt.info_terakhir(_e_pair)
                                if _cpi and _cpi.get("sl_atr4_pct") and _cpi.get("sl_pct") and _cpi.get("target_pct"):
                                    # KALIBRASI 17 Okt 2026: SL & TP = angka yang dinilai gerbang biaya (SL k x ATR4H, target dalam horizon gaya)
                                    _e_sl = max(float(_cpi["sl_pct"]) / 100.0, _sl_min)
                                    _e_tp = float(_cpi["target_pct"]) / 100.0
                                    log.info("[COST_PROFILE] %s: KALIBRASI SL %.2f%% (ATR4H) TP %.2f%% (%s, net_rr=%s)", _e_pair, _e_sl * 100, _e_tp * 100, _cpi.get("target_source"), _cpi.get("net_rr"))
                                elif _cpi and _cpi.get("target_pct"):
                                    _e_tp = max(float(_cpi["target_pct"]) / 100.0, _e_sl * 1.5)
                                    log.info("[COST_PROFILE] %s: TP = target %s %.2f%% (net_rr=%s)", _e_pair, _cpi.get("target_source"), _e_tp * 100, _cpi.get("net_rr"))
                        except Exception:
                            log.debug("[COST_PROFILE] penyesuaian SL/TP gagal", exc_info=True)

                        # Ukuran dihitung ulang dengan jarak SL FINAL (SL adaptif bisa berbeda dari usulan) — batas rugi per trade
                        _szf = _psz.tentukan(_e_size_llm, _e_sl, _eq, getattr(engine, "open_positions", []) or [])
                        if not _szf["ok"]:
                            log.info("[SIZER] TOLAK %s (SL final %.2f%%): %s", _e_pair, _e_sl * 100, _szf["alasan"])
                            continue
                        _e_size = _szf["size"]
                        if _e_dir == "short":
                            try:
                                from core.short import shortlib as _shl2
                                _e_size = _e_size * _shl2.pengali_ukuran()           # short lebih kecil (bawaan 0,7x)
                            except Exception:
                                pass
                        try:                                                       # 22 Okt 2026 (Pemilik): 10 slot dibagi dua — 5 long + 5 short ukuran
                            _n_searah = 0
                            for _op_ar in (getattr(engine, "open_positions", []) or []):
                                _po_ar = _unwrap_position(_op_ar) or _op_ar
                                if (str(getattr(_po_ar, "direction", "long") or "long").lower() == "short") == (_e_dir == "short"):
                                    _n_searah += 1
                            _batas_ar = int(float(os.environ.get("ARAH_SLOT_NORMAL", "5") or 5))
                            if _batas_ar > 0 and _n_searah >= _batas_ar:
                                _mult_ar = float(os.environ.get("ARAH_LEBIH_SIZE_MULT", "0.5") or 0.5)
                                _e_size = _e_size * _mult_ar
                                log.info("[SLOT_ARAH] %s %s: sudah %d posisi %s (batas normal %d) -> ukuran x%.2f",
                                         _e_pair, (_e_dir or "long").upper(), _n_searah, (_e_dir or "long"), _batas_ar, _mult_ar)
                        except Exception:
                            log.debug("[SLOT_ARAH] gagal", exc_info=True)
                        if _e_dir != "short":                                      # 29 Okt 2026 (Pemilik, review mingguan #1): long negatif nyata
                            _mult_long = float(os.environ.get("LONG_SIZE_MULT", "1") or 1)
                            if 0 < _mult_long < 1:
                                _e_size = _e_size * _mult_long
                                log.info("[LONG_SIZE] %s: ukuran long x%.2f (LONG_SIZE_MULT)", _e_pair, _mult_long)
                        _eksplor_e = False
                        try:                                                       # entry EKSPLORASI: ukuran kecil, kuota harian, hanya paper
                            from core.risk import eksplorasi as _exp, cost_gate as _cgx
                            _gix = _cgx.info_terakhir(_e_pair) or {}
                            if _gix.get("eksplorasi") and os.environ.get("KETUA_PENUH", "off").strip().lower() not in ("on", "1", "true"):   # Ketua penuh: kuota & ukuran eksplorasi tidak menimpa putusan Ketua
                                _n_ex = sum(1 for _o in (getattr(engine, "open_positions", []) or []) if getattr(_unwrap_position(_o) or _o, "eksplorasi", False))
                                _ok_ex, _why_ex = _exp.boleh(n_aktif=_n_ex)
                                if not _ok_ex:
                                    log.info("[EKSPLORASI] SKIP %s: %s", _e_pair, _why_ex)
                                    continue
                                _eksplor_e = True
                                _e_size = _e_size * _exp.ukuran_mult()
                                log.info("[EKSPLORASI] %s: entry kecil %.2f%% (net_rr %s di bawah ambang) untuk belajar", _e_pair, _e_size * 100, _gix.get("net_rr"))
                        except Exception:
                            log.debug("[EKSPLORASI] pemeriksaan gagal", exc_info=True)
                        _notional = _eq * _e_size
                        if _notional > _cash_avail * 0.95:
                            log.warning("[H68] SKIP %s: notional %.2f > cash %.2f (ukuran final)", _e_pair, _notional, _cash_avail)
                            continue
                        _qty = _notional / _price
                        log.info("[SIZER] %s: Ketua=%s -> %.2f%% ($%.0f) | %s | terpakai %.0f%% -> %.0f%%", _e_pair,
                                 ("%.1f%%" % (_psz.normalisasi(_e_size_llm) * 100)) if _psz.normalisasi(_e_size_llm) else "-", _e_size * 100,
                                 _notional, _szf["alasan"], _szf["status"]["used_pct"] * 100, (_szf["status"]["used_pct"] + _e_size) * 100)
                        if _e_dir == "short":
                            _sl_px = _price * (1 + _e_sl)                 # short: stop di ATAS, target di BAWAH
                            _tp_px = _price * (1 - _e_tp)
                        else:
                            _sl_px = _price * (1 - _e_sl)
                            _tp_px = _price * (1 + _e_tp)

                        # Buat Signal object (format yang dipakai bot)
                        from strategy import Signal as _Signal
                        _sig = _Signal(
                            pair=_e_pair,
                            direction=_e_dir,
                            entry=_price,
                            stop_loss=_sl_px,
                            take_profit=_tp_px,
                            atr=_price * _e_sl,  # estimasi ATR dari SL
                            reason=f"HERMES:{_e_reason}",
                        )
                        _sig.strategy_name = "HERMES"
                        _sig.signal_score = int(_e_conf * 10)
                        _sig.final_score = _e_conf
                        _sig.ml_confidence = _e_conf

                        # 19 Okt 2026 (akun DEMO live): mode LIVE -> order NYATA lewat mesin live (long = spot, short = perpetual linear).
                        # Sebelumnya jalur ini selalu membuat posisi 'paper' di memori -> di mode live tidak ada order ke bursa dan posisi tak pernah ditutup.
                        _live_e = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower() == "live"
                        if _live_e:
                            _sig.alloc_usdt_override = _notional
                            _sig.regime = "HERMES"
                            _pos_obj = engine.open_position(_sig)
                            if _pos_obj is None:
                                log.warning("[HERMES_BRAIN] LIVE ENTRY GAGAL %s %s: %s", _e_dir.upper(), _e_pair,
                                            getattr(engine, "_last_open_position_detail", "") or "?")
                                continue
                            _pos_obj.signal_source = "HERMES_BRAIN"
                            _pos_obj.ml_confidence = _e_conf
                            _pos_obj.regime = "HERMES"
                            _price, _qty = float(_pos_obj.entry_price), float(_pos_obj.qty)
                            _notional = _price * _qty
                        if not _live_e:
                            # H46e: Bypass semua gate — langsung buat Position
                            from execution import Position as _Pos
                            import uuid as _uuid
                            _pos_obj = _Pos(
                                id=str(_uuid.uuid4())[:12],
                                pair=_e_pair,
                                direction=_e_dir,
                                entry_price=_price,
                                qty=_qty,
                                real_qty=_qty,
                                stop_loss=_sl_px,
                                take_profit=_tp_px,
                                atr=_price * _e_sl,
                                opened_at=time.time(),
                                registered=False,
                                position_type="paper",
                                strategy_name="HERMES",
                                signal_source="HERMES_BRAIN",
                                signal_score=int(_e_conf * 10),
                                final_score=_e_conf,
                                ml_confidence=_e_conf,
                                regime="HERMES",
                                btc_bias=str(getattr(engine, "current_btc_bias", "neutral") or "neutral"),
                            )
                        # Rate limit sudah diperiksa lebih awal (sebelum analitik
                        # dan jurnal); di sini hanya mencatat waktu entry.
                        _entries_this_cycle += 1
                        engine._last_entry_ts = time.time()

                        # FIX: entry_reason, confidence, profit_floor on Position
                        _pos_obj.entry_reason = _e_reason[:100]
                        _pos_obj.size_pct = _e_size  # porsi modal yang dipilih Ketua (setelah pagar)
                        _pos_obj.confidence = _e_conf
                        _pos_obj.profit_floor = 0.0
                        _pos_obj.why_holding = ""
                        _pos_obj.mfe_pct = 0.0
                        _pos_obj.peak_profit_pct = 0.0
                        # Set hard stop
                        _pos_obj.hard_stop_loss = _sl_px
                        if _eksplor_e:
                            _pos_obj.eksplorasi = True
                            try:
                                from core.risk import eksplorasi as _exp2
                                _exp2.catat_entry(_e_pair, _e_dir, (_gix or {}).get("net_rr"))
                            except Exception:
                                pass
                        # GAYA ADAPTIF (13 Okt 2026): gaya trading pair ini dari fitur 4H (dihitung gerbang biaya); dicatat di posisi + registri
                        try:
                            from core.brain import gaya_adaptif as _ga
                            from core.risk import cost_gate as _cgg
                            _gi = _cgg.info_terakhir(_e_pair) or {}
                            _gaya = _gi.get("gaya") or _ga.BAWAAN
                            _pos_obj.gaya = _gaya
                            _ga.catat_gaya(_e_pair, _gaya, _e_dir, str(_gi.get("gaya_alasan") or ""))
                            log.info("[GAYA] %s %s: %s (%s)", _e_pair, _e_dir.upper(), _gaya, _gi.get("gaya_alasan") or "gaya bawaan")
                        except Exception:
                            log.debug("[GAYA] catat gagal", exc_info=True)

                        # H56: Grid+DCA tracking
                        if _e_type == "grid_dca" and _grid_levels:
                            _pos_obj.grid_dca = True
                            _pos_obj.grid_levels = _grid_levels  # remaining levels to fill
                            _pos_obj.grid_filled = [{"layer": 0, "price": _price, "qty": _qty, "cost": _notional}]
                            _pos_obj.grid_avg_entry = _price  # will update as layers fill
                            _pos_obj.grid_total_cost = _notional
                            _pos_obj.grid_total_qty = _qty
                            _pos_obj.grid_max_hold_days = _max_hold_days
                            _pos_obj.grid_opened_at = time.time()
                        else:
                            _pos_obj.grid_dca = False

                        # Tambahkan ke engine
                        if not hasattr(engine, "open_positions"):
                            engine.open_positions = []
                        try:                                                                   # v3.1-cost-aware: tandai posisi BARU (pajak paper berlaku untuknya)
                            from core.risk import cost_profile as _cpf2, cost_gate as _cgt2
                            _cpf2.tandai_entry(_e_pair, info=_cgt2.info_terakhir(_e_pair))
                        except Exception:
                            pass
                        if not _live_e:                                         # live: mesin live sudah menambah posisi; kas = saldo bursa
                            engine.open_positions.append(_pos_obj)

                            # Kurangi cash (kedua atribut — dual persistence)
                            try:
                                _cash = float(getattr(engine, "cash", 0) or 0)
                                _bal = float(getattr(engine, "_balance", 0) or 0)
                                _cost = _price * _qty
                                engine.cash = _cash - _cost
                                engine._balance = _bal - _cost
                                # Persist langsung
                                try:
                                    from core.persistence.paper_wallet_state import save_paper_wallet_state
                                    save_paper_wallet_state(
                                        cash_quote=float(getattr(engine, "_balance", 0) or 0),
                                        realized_pnl=float(getattr(engine, "_paper_pnl", 0) or 0.0),
                                    )
                                except Exception:
                                    pass
                                # Posisi juga disimpan SEKARANG. Dulu hanya dompet yang
                                # ditulis di sini, jadi posisi baru menunggu blok akhir
                                # siklus (yang tidak jalan saat slot penuh).
                                try:
                                    from core.persistence.live_positions_persistence import (
                                        persist_paper_positions_from_engine as _ppfe,
                                    )
                                    _ppfe(
                                        getattr(engine, "open_positions", []) or [],
                                        log_tag="[PAPER PERSIST-ENTRY]",
                                    )
                                except Exception:
                                    log.debug("[PERSIST-ENTRY] gagal", exc_info=True)
                            except Exception:
                                pass

                        # Set registered
                        _pos_obj.registered = True
                        _cur_pos.add(_e_pair)

                        # H67: collect news context for this entry
                        try:
                            from execution import collect_entry_context as _cec
                            _ctx = _cec(_e_pair, engine=engine)
                            for _nf in ("news_macro_level", "news_macro_score",
                                        "news_adjustment_pct", "news_sector_score",
                                        "news_institutional", "news_narrative",
                                        "flow_bias_at_entry", "rotation_strength",
                                        "news_source_ok",
                                        "entry_gate", "entry_tf",
                                        "vol_ratio_at_entry",
                                        "funding_at_entry", "crowding_label"):
                                if _nf in _ctx:
                                    setattr(_pos_obj, _nf, _ctx[_nf])
                        except Exception:
                            pass

                        # H82: hitung rsi/adx/vol_ratio dari data pasar saat entry
                        try:
                            from strategy import calc_rsi, calc_adx
                            from data import fetch_ohlcv as _fo
                            _df = _fo(_e_pair, timeframe="1h", limit=50)
                            if _df is not None and len(_df) > 14:
                                _closes = list(_df["close"])
                                _highs = list(_df["high"])
                                _lows = list(_df["low"])
                                _vols = list(_df["volume"])
                                _rsi_vals = calc_rsi(_closes, period=14)
                                _pos_obj.rsi_at_entry = float(_rsi_vals[-1]) if _rsi_vals else 0.0
                                _adx_vals = calc_adx(_highs, _lows, _closes, period=14)
                                _pos_obj.adx_at_entry = float(_adx_vals[-1]) if _adx_vals else 0.0
                                _avg_vol = sum(_vols[-20:]) / 20 if len(_vols) >= 20 else (sum(_vols) / len(_vols) if _vols else 1.0)
                                _pos_obj.vol_ratio_at_entry = float(_vols[-1] / _avg_vol) if _avg_vol > 0 else 0.0
                        except Exception:
                            pass

                        # H67c: set entry_gate/entry_tf/vol_ratio langsung
                        _pos_obj.entry_gate = _e_type if _e_type else "hermes"
                        _pos_obj.entry_tf = str(getattr(config, "STOCH_GATE_TIMEFRAME", "1d") or "1d")
                        if not getattr(_pos_obj, "vol_ratio_at_entry", 0):
                            _pos_obj.vol_ratio_at_entry = float(_entry.get("vol_ratio", 0) or 0)
                        _pos_obj.strategy_name = "HERMES"

                        log.info(
                            "[HERMES_BRAIN] ✅ ENTRY %s: %s qty=%.6f price=%.6f SL=%.6f TP=%.6f",
                            _e_dir.upper(), _e_pair, _qty, _price, _sl_px, _tp_px
                        )
                        if _live_e:                                              # simpan atribut otak (alasan, gaya, ukuran) ke berkas posisi live
                            try:
                                from core.persistence.live_positions_persistence import persist_open_positions_from_engine as _pope
                                _pope(getattr(engine, "open_positions", []) or [], log_tag="[LIVE PERSIST-ENTRY]")
                            except Exception:
                                log.debug("[LIVE PERSIST-ENTRY] gagal", exc_info=True)
                        # H77b: Telegram notification untuk entry
                        try:
                            from core.ops.telegram_notifier import notify_trade_entry
                            notify_trade_entry(
                                pair=_e_pair,
                                entry_price=_price,
                                alloc_usdt=_notional,
                                score=_e_conf,
                                strategy="HERMES",
                                direction=_e_dir,
                                trading_style=str(getattr(_pos_obj, "gaya", "") or ""),
                                sl_pct=_e_sl * 100,
                                tp_pct=_e_tp * 100,
                                entry_reason=str(_e_reason or ""),
                                confidence=float(_e_conf or 0),
                            )
                        except Exception:
                            log.debug("[H77b] telegram entry notify gagal", exc_info=True)
                    except Exception as _e:
                        log.warning("[HERMES_BRAIN] entry gagal: %s — %s", _e_pair, _e)
    except Exception:
        log.debug("[HERMES_BRAIN_POLL] dilewati", exc_info=True)

    # ── LLM BRAIN STATUS CHECK ──────────────────────────────────────
    # _llm_brain_active = True kalau LLM memberi keputusan apapun
    # _llm_brain_fallback = True kalau LLM mati/timeout/error
    _llm_brain_fallback = False
    try:
        from core.brain.orchestrator import is_available as _llm_avail_check
        if not _llm_avail_check():
            _llm_brain_fallback = True
            if os.environ.get("AI_MODE", "on").strip().lower() != "off":
                log.warning("[LLM_CONTROL] AI tidak menjawab — tidak ada posisi baru dari AI; stop loss tetap berjalan")
    except Exception:
        _llm_brain_fallback = True

    # ── LLM BRAIN v2: APPLY DECISIONS (independent dari file-based) ────
    # LLM decisions harus jalan TANPA bergantung pada fresh status file VPS.
    try:
        if _local_llm_dec:
            # Ensure engine attributes exist
            if not hasattr(engine, "_hermes_holds"):
                engine._hermes_holds = set()
            if not hasattr(engine, "_hermes_exits"):
                engine._hermes_exits = set()

            for _llm_x in _local_llm_dec.get("exits", []):
                # LLM bisa mengembalikan bentuk tak terduga (string, angka).
                # Satu item aneh tidak boleh menjatuhkan SELURUH blok ini —
                # kalau iya, exit lain di daftar yang sama ikut hilang.
                if not isinstance(_llm_x, dict):
                    log.warning("[BRAIN] item exit bukan objek, dilewati: %r",
                                str(_llm_x)[:60])
                    continue
                _llm_pair = str(_llm_x.get("pair", "") or "").strip()
                if not _llm_pair:
                    continue
                _aksi = str(_llm_x.get("action", "") or "").strip().upper()
                if _aksi and _aksi != "EXIT":
                    log.warning("[BRAIN] exit %s diabaikan: action=%r bukan EXIT",
                                _llm_pair, _aksi)
                    continue
                if not _aksi:
                    log.info("[BRAIN] exit %s tanpa field action — tetap "
                             "dijalankan (keberadaannya di daftar exits "
                             "sudah jadi perintah)", _llm_pair)
                # GUARD EXIT (jalur orchestrator) — berbasis HARGA, bukan teks.
                #
                # Versi lama (A1) memakai pos.pnl_pct / pos.current_price yang
                # tidak pernah diisi (selalu 0) dan menilai "exit karena SL"
                # dari substring "sl"/"stop"/"invalidasi" di teks alasan LLM
                # (14 dari 76 alasan nyata lolos hanya karena kata biasa).
                # Akibatnya guard tidak menahan exit massal 3 Okt dini hari
                #
                # Aturan sekarang:
                #   1. Exit SAH (selalu lolos): rugi >= EXIT_JUSTIFIED_LOSS_FRAC
                #      dari jarak SL, atau harga sudah di/bawah profit_floor /
                #      trailing_stop yang aktif.
                #   2. Selain itu (diskresioner): tolak kalau hold < EXIT_MIN_HOLD_H
                #      jam dan gerak < EXIT_MIN_MOVE_PCT %.
                #   3. Selain itu: maksimal EXIT_DISCRETIONARY_MAX_PER_HOUR exit
                #      diskresioner per jam (mencegah pembuangan massal); sisanya
                #      ditunda ke evaluasi berikutnya.
                _bx_ctx = {}
                try:
                    for _cx in (_llm_ctx.get("positions") or []):
                        if str(_cx.get("pair", "")) == _llm_pair:
                            _bx_ctx = _cx
                            break
                except Exception:
                    _bx_ctx = {}
                _bx_opened_at = 0.0
                _bx_entry = 0.0
                _bx_sl_px = 0.0
                _bx_protect = 0.0
                for _bp in (getattr(engine, "open_positions", []) or []):
                    if str(getattr(_bp, "pair", "")) == _llm_pair:
                        _bx_opened_at = float(getattr(_bp, "opened_at", 0) or 0)
                        _bx_entry = float(getattr(_bp, "entry_price", 0) or 0)
                        _bx_sl_px = float(getattr(_bp, "stop_loss", 0) or 0)
                        # level pelindung aktif tertinggi (long)
                        _bx_protect = max(
                            float(getattr(_bp, "profit_floor", 0) or 0),
                            float(getattr(_bp, "trailing_stop", 0) or 0),
                        )
                        break
                _bx_cur = float(_bx_ctx.get("current_price", 0) or 0)
                _bx_pnl = float(_bx_ctx.get("pnl_pct", 0) or 0)  # persen
                _bx_known = _bx_cur > 0 and _bx_entry > 0
                _bx_hold_h = (time.time() - _bx_opened_at) / 3600 if _bx_opened_at > 0 else 999
                _bx_loss_frac = float(os.environ.get("EXIT_JUSTIFIED_LOSS_FRAC", "0.7") or 0.7)
                _bx_min_hold_h = float(os.environ.get("EXIT_MIN_HOLD_H", "4") or 4)
                _bx_min_move = float(os.environ.get("EXIT_MIN_MOVE_PCT", "3.0") or 3.0)
                _bx_max_hr = int(os.environ.get("EXIT_DISCRETIONARY_MAX_PER_HOUR", "2") or 2)

                _bx_sl_dist_pct = ((_bx_entry - _bx_sl_px) / _bx_entry * 100) if (_bx_entry > 0 and _bx_sl_px > 0) else 0.0
                _bx_justified = False
                _bx_why = ""
                if _bx_known:
                    if _bx_sl_dist_pct > 0 and _bx_pnl <= -_bx_loss_frac * _bx_sl_dist_pct:
                        _bx_justified = True
                        _bx_why = "rugi %.2f%% >= %.0f%% jarak SL (%.2f%%)" % (
                            _bx_pnl, _bx_loss_frac * 100, _bx_sl_dist_pct)
                    elif _bx_protect > 0 and _bx_cur <= _bx_protect:
                        _bx_justified = True
                        _bx_why = "harga %.6g <= level pelindung %.6g" % (_bx_cur, _bx_protect)

                _bx_block = ""
                if not _bx_justified:
                    if _bx_hold_h < _bx_min_hold_h and (not _bx_known or abs(_bx_pnl) < _bx_min_move):
                        _bx_block = "hold %.1fh < %.0fh dan gerak %s" % (
                            _bx_hold_h, _bx_min_hold_h,
                            ("%.2f%% < %.1f%%" % (abs(_bx_pnl), _bx_min_move)) if _bx_known else "tidak diketahui")
                    elif _llm_pair not in engine._hermes_exits:
                        _bx_now = time.time()
                        _bx_hist = [t for t in (getattr(engine, "_disc_exit_ts", []) or []) if _bx_now - t < 3600]
                        engine._disc_exit_ts = _bx_hist
                        if len(_bx_hist) >= _bx_max_hr:
                            _bx_block = "batas %d exit diskresioner/jam tercapai" % _bx_max_hr

                if _bx_block:
                    log.info("[EXIT_GUARD] HOLD %s: %s — exit ditunda (pnl=%.2f%% hold=%.1fh)",
                             _llm_pair, _bx_block, _bx_pnl, _bx_hold_h)
                else:
                    if not _bx_justified and _llm_pair not in engine._hermes_exits:
                        engine._disc_exit_ts = list(getattr(engine, "_disc_exit_ts", []) or []) + [time.time()]
                    engine._hermes_exits.add(_llm_pair)
                    log.info("[BRAIN] EXIT: %s - %s%s", _llm_pair,
                             str(_llm_x.get("reason", "") or "")[:80],
                             (" [sah: %s]" % _bx_why) if _bx_justified else "")

            # HOLDS: LLM bisa cegah exit
            # NOTE: _hermes_holds TIDAK dibaca di _check_exit_core (H48).
            # Hold dicapai secara IMPLISIT: tidak ada exit reason = hold.
            # _hermes_holds dipakai untuk logging dan dashboard saja.
            for _llm_h in _local_llm_dec.get("holds", []):
                _llm_pair = _llm_h.get("pair", "")
                if _llm_pair:
                    engine._hermes_holds.add(_llm_pair)

            # ENTRIES: LLM bisa sarankan entry
            _llm_entries = _local_llm_dec.get("entries", [])
            # 8 Okt 2026: entri hasil merge dari berkas ini TIDAK ditulis balik. Dulu ditulis ulang dengan cap waktu baru sehingga TTL 300 dtk
            # tak pernah habis: usulan lama hidup selamanya (1.380 entri untuk 5 pair) dan memicu masuk-ulang tiap siklus.
            _llm_entries_baru = [e for e in (_llm_entries or []) if not (isinstance(e, dict) and e.get("_dari_file"))]
            if _llm_entries_baru:
                _llm_entry_path = os.path.join(os.getcwd(), "data", "brain", "llm_entries.json")
                try:
                    import json as _json2
                    with open(_llm_entry_path, "w") as _f:
                        _json2.dump({"entries": _llm_entries_baru, "ts": time.time()}, _f)
                    log.info("[BRAIN] %d entries proposed", len(_llm_entries_baru))
                except Exception:
                    pass

            # POST-EXIT REVIEW: check pending and generate lessons
            try:
                from core.brain.exit_review import check_pending
                _completed = check_pending()
                if _completed:
                    log.info("[EXIT_REVIEW] %d reviews completed", len(_completed))
            except Exception:
                pass

            # P1-5: Record random baseline shadow for LLM entries
            try:
                from core.brain.random_baseline import record_shadow
                for _se in (_llm_entries or []):
                    _ep = float(_se.get("entry_price", 0) or _se.get("price", 0) or 0)
                    _sl = float(_se.get("sl_pct", 3.0) or 3.0)
                    _tp = float(_se.get("tp_pct", 6.0) or 6.0)
                    if _ep > 0:
                        record_shadow(str(_se.get("pair", "")), _ep, _sl, _tp,
                                      str(_se.get("reason", ""))[:100])
            except Exception:
                pass

            # S1: Save eval timestamps ONLY when LLM was actually called
            if _llm_was_called:
                try:
                    import json as _json_s1
                    _now_ts = time.time()
                    # Satu panggilan master mengevaluasi exit DAN entry, jadi
                    # kedua cap waktu diperbarui. Dulu entry hanya diperbarui
                    # saat tidak ada posisi, sehingga entry_due macet True.
                    if _hold_started:
                        _eval_schedule["last_hold_eval_ts"] = _now_ts
                        _eval_schedule["last_hold_eval_str"] = time.strftime("%Y-%m-%d %H:%M:%S")
                        _eval_schedule["last_exit_eval_ts"] = _now_ts      # kompatibilitas pembaca lama
                        _eval_schedule["last_exit_eval_str"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    if _entry_started:
                        _eval_schedule["last_entry_eval_ts"] = _now_ts
                        _eval_schedule["last_entry_eval_str"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    with open(_eval_schedule_path, "w") as _f:
                        _json_s1.dump(_eval_schedule, _f, indent=2)
                except Exception as _e_s1:
                    log.warning("[S1] save eval_schedule failed: %s", _e_s1)
            engine._last_exit_eval_ts = time.time()
            # S3: Log every evaluation to dedicated file
            try:
                import json as _json_s3
                _eval_log_path = os.path.join(os.getcwd(), "data", "brain", "eval_log.jsonl")
                _eval_entry = {
                    "ts": time.time(),
                    "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "exits": len(_local_llm_dec.get("exits", [])),
                    "holds": len(_local_llm_dec.get("holds", [])),
                    "entries": len(_local_llm_dec.get("entries", [])),
                    "positions": len(getattr(engine, "open_positions", []) or []),
                    "equity": float(getattr(engine, "equity", 0) or getattr(engine, "_balance", 0) or 0),   # live: ekuitas akun nyata
                    "hold_due": _hold_due if '_hold_due' in dir() else None,
                    "entry_due": _entry_due if '_entry_due' in dir() else None,
                }
                # Add per-position snapshot
                _pos_snapshot = []
                for _op in (getattr(engine, "open_positions", []) or []):
                    _op_pair = str(getattr(_op, "pair", ""))
                    _op_entry = float(getattr(_op, "entry_price", 0) or 0)
                    _op_cur = float(getattr(_op, "current_price", 0) or 0)
                    _op_pnl = ((_op_cur - _op_entry) / _op_entry * 100) if _op_entry > 0 and _op_cur > 0 else 0
                    _op_peak = float(getattr(_op, "peak_profit_pct", 0) or 0)
                    _op_hold = (time.time() - float(getattr(_op, "opened_at", 0) or 0)) / 60
                    _pos_snapshot.append({
                        "pair": _op_pair,
                        "pnl_pct": round(_op_pnl, 2),
                        "peak_pct": round(_op_peak * 100 if _op_peak < 1 else _op_peak, 2),
                        "hold_min": round(_op_hold, 0),
                    })
                _eval_entry["positions_detail"] = _pos_snapshot
                os.makedirs(os.path.dirname(_eval_log_path), exist_ok=True)
                with open(_eval_log_path, "a") as _f:
                    _f.write(_json_s3.dumps(_eval_entry) + "\n")
            except Exception as _e_s3:
                log.warning("[S3] eval_log write failed: %s", _e_s3)

            if _llm_was_called:
                log.info("[BRAIN_APPLIED] exits=%d holds=%d entries=%d",
                         len(engine._hermes_exits), len(engine._hermes_holds), len(_llm_entries))
            else:
                log.debug("[BRAIN_SKIP] no trigger, cooldown active")
                # DON'T write to decisions log when LLM wasn't called
                # This prevents "LLM standby" spam from cluttering the dashboard
                _local_llm_dec = {}

            # Penanda "otak benar-benar memutuskan sesuatu" (30 Sep 2026).
            # Dipakai core/strategy/kunci_profit_darurat.py untuk tahu
            # kapan LLM tidak ada di sana. Sengaja hanya diperbarui kalau
            # ADA keputusan nyata — bukan sekadar pipeline yang jalan —
            # supaya LLM yang hidup tapi bisu tetap terdeteksi sebagai diam.
            try:
                if _llm_entries or engine._hermes_exits or engine._hermes_holds:
                    engine._llm_last_decision_ts = time.time()
            except Exception:
                pass

            # Self-review: jalankan setiap N outcome baru
            try:
                from core.brain.llm_self_review import should_review, run_self_review
                if should_review():
                    _review = run_self_review()
                    if _review.get("ok"):
                        _n = len(_review.get("lessons", []))
                        log.info("[SELF_REVIEW] %d pelajaran baru dari %d outcomes",
                                 _n, _review.get("review", {}).get("outcomes_analyzed", 0))
            except Exception as _sr_e:
                log.debug("[SELF_REVIEW] skip: %s", _sr_e)

            # Record decision ke memory supaya dashboard dan learning loop update
            # ONLY when LLM was actually called (not standby)
            if _llm_was_called and _local_llm_dec and not _llm_async:
                try:
                    from core.brain.llm_memory import record_decision as _mem_dec
                    _mem_dec(_local_llm_dec, {
                        "equity": float(getattr(engine, "current_equity", 0) or 0),
                        "positions": _llm_ctx.get("positions", []),
                        "fng": _llm_ctx.get("fng", {}),
                    })
                except Exception as _mem_e:
                    log.info("[MEMORY_DEC] error: %s", _mem_e)
    except Exception as _llm_apply_e:
        log.info("[BRAIN_APPLY] ERROR: %s", _llm_apply_e, exc_info=True)

    # ── LLM FULL CONTROL: merge LLM entries ke H46 execution ────────
    # Kalau LLM punya entries, tambahkan ke _hermes_dec supaya H46 block
    # mengeksekusi mereka. Bot logic hanya fallback kalau LLM mati.
    _llm_brain_active = bool(_local_llm_dec and (
        _local_llm_dec.get("entries") or _local_llm_dec.get("holds") or _local_llm_dec.get("exits")
    ))
    try:
        _llm_entry_file = os.path.join(os.getcwd(), "data", "brain", "llm_entries.json")
        if os.path.exists(_llm_entry_file):
            import json as _json3
            _llm_fdata = json.loads(open(_llm_entry_file).read())
            _llm_file_entries = _llm_fdata.get("entries", [])
            _llm_file_age = time.time() - float(_llm_fdata.get("ts", 0))
            if _llm_file_entries and _llm_file_age < 300:  # 5 menit TTL
                if "_hermes_dec" not in dir() or not isinstance(_hermes_dec, dict):
                    _hermes_dec = {"entries": [], "exits": [], "holds": [], "fresh": True}
                # E3 FIX: Validate LLM entries via contract.py before H46
                _validated_entries = []
                try:
                    from core.brain.contract import parse as _contract_parse
                    for _le in _llm_file_entries:
                        try:
                            # FIX: LLM entries tidak punya field yang dibutuhkan contract
                            # Map sl_pct->stop_pct, tp_pct->target_pct
                            _le.setdefault("action", "enter")
                            _le.setdefault("aksi", "enter")
                            if not _le.get("candidate_id"):
                                _le["candidate_id"] = f"llm_{_le.get('pair','').replace('/','_')}_{int(time.time())}"
                            if not _le.get("decided_at"):
                                _le["decided_at"] = time.time()
                            # stop_pct/target_pct = fraction (0.04 = 4%), bukan percentage
                            _sl = _le.get("sl_pct") or _le.get("stop_pct") or 0
                            _tp = _le.get("tp_pct") or _le.get("target_pct") or 0
                            if _sl > 1:
                                _sl = _sl / 100.0  # convert percentage to fraction
                            if _tp > 1:
                                _tp = _tp / 100.0
                            _le["stop_pct"] = _sl
                            _le["target_pct"] = _tp
                            if not _le.get("size_pct"):
                                _le["size_pct"] = 0.125  # MAX_POSITION_PCT default
                            _parsed = _contract_parse(_le)
                            if _parsed:
                                _validated_entries.append(_parsed)
                            else:
                                log.warning("[LLM_ENTRY] rejected by contract: %s", _le.get("pair", "?"))
                        except Exception as _ce:
                            log.warning("[LLM_ENTRY] contract error: %s — %s", _le.get("pair", "?"), _ce)
                except ImportError:
                    _validated_entries = _llm_file_entries  # fallback: no validation
                    log.debug("[LLM_ENTRY] contract.py not available, skipping validation")
                _hermes_dec["entries"] = list(_hermes_dec.get("entries", [])) + _validated_entries
                _hermes_dec["fresh"] = True
                log.info("[LLM_ENTRY] merged %d entries from llm_entries.json (age=%.0fs)",
                         len(_llm_file_entries), _llm_file_age)
    except Exception as _llm_merge_e:
        log.debug("[LLM_ENTRY] merge skip: %s", _llm_merge_e)

    # H46 marker
    pass  # H46 (25 Sep 2026)

    try:
        engine.current_btc_bias = btc_bias
        raw_closed = engine.check_positions()

        # ── TUPLE GUARD: unwrap all closed positions ──────────────────
        # Root cause: some code paths return (Position, metadata) tuples.
        # _unwrap_position() handles both plain Position and tuple transparently.
        try:
            from execution import check_positions_safe
            closed = check_positions_safe(raw_closed or [])
        except ImportError:
            # Fallback inline guard if execution module not updated yet
            closed = []
            for raw in (raw_closed or []):
                if isinstance(raw, tuple):
                    pos_candidate = raw[0] if raw else None
                    if pos_candidate is not None and hasattr(pos_candidate, "pnl"):
                        closed.append(pos_candidate)
                        log.debug(f"[TUPLE UNPACK] Position unwrapped from tuple")
                    else:
                        log.error(
                            f"[TUPLE ERROR] Cannot unpack position from tuple: "
                            f"type={type(raw)} repr={repr(raw)[:80]}"
                        )
                elif hasattr(raw, "pnl"):
                    closed.append(raw)
                else:
                    log.error(
                        f"[TYPE ERROR] Expected Position, got {type(raw).__name__}: "
                        f"{repr(raw)[:80]}"
                    )

        _finalize_closed_positions(engine, risk, health, closed)

        try:                                                      # 19 Okt 2026: riwayat trade live = angka resmi Bybit (dibatasi 60 dtk)
            from core.exchange.bybit_riwayat import sinkron as _bybit_sinkron

            _bybit_sinkron(getattr(engine, "_exchange", None))
        except Exception:
            log.warning("[BYBIT_SINKRON] gagal", exc_info=True)
        try:                                                      # 21 Okt 2026: setoran/penarikan (Log Transaksi Bybit) dipisahkan dari PnL (dibatasi 5 mnt)
            from core.exchange.bybit_aliran import sinkron as _aliran_sinkron

            _al = _aliran_sinkron(getattr(engine, "_exchange", None))
            if abs(float(_al.get("baru_usd") or 0)) > 0.01 and hasattr(risk, "sesuaikan_aliran"):
                risk.sesuaikan_aliran(float(_al["baru_usd"]))
        except Exception:
            log.warning("[ALIRAN] gagal", exc_info=True)
        try:                                                      # 20 Okt 2026: audit harian catatan bot vs Log Transaksi Bybit (07:00, thread latar)
            from core.exchange.bybit_audit import mungkin_jalankan as _audit_bybit

            _audit_bybit(getattr(engine, "_exchange", None))
        except Exception:
            log.debug("[AUDIT_BYBIT] dilewati", exc_info=True)

        try:
            from core.recovery.position_recovery import sync_risk_exposure_counter

            sync_risk_exposure_counter(engine, risk)
        except Exception:
            log.debug("[MONITOR] risk exposure sync skipped", exc_info=True)

        # ── PQS logging for open positions (swing quality, not time-decay) ──
        for raw_pos in engine.open_positions:
            if isinstance(raw_pos, tuple):
                pos = raw_pos[0] if raw_pos and hasattr(raw_pos[0], "pair") else None
                if pos is None:
                    continue
                log.warning(f"[TUPLE OPEN] open_positions contains tuple — pair={getattr(pos, 'pair', '?')}")
            else:
                pos = raw_pos

            if not pos.registered:
                pos_type = getattr(pos, "position_type", "live")
                log.info(
                    f"[ORDER FILLED] Position {pos.id} confirmed | {pos.pair} | "
                    f"type={pos_type.upper()}"
                )
                risk.on_position_open(position_type=pos_type)
                if pos_type == "live":
                    save_position_on_open(
                        pos.pair,
                        pos.entry_price,
                        pos.qty,
                        position_id=pos.id,
                        opened_at=pos.opened_at,
                        stop_loss=pos.stop_loss,
                        take_profit=pos.take_profit,
                        atr=getattr(pos, "atr", 0.0),
                        strategy_name=getattr(pos, "strategy_name", ""),
                        regime=getattr(pos, "regime", ""),
                        order_id=getattr(pos, "order_id", ""),
                        mode="live",
                        position=pos,
                    )
                pos.registered = True
            else:
                if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
                    continue                                           # PQS mengasumsikan long: short tidak dinilai (pqs tetap -1 = tidak diketahui)
                # Position Quality Score (PQS) — periodic rich log for held positions
                try:
                    from core.risk.position_quality_score import (
                        compute_position_quality,
                        format_pqs_log_line,
                    )
                    from core.risk.hold_quality_intel import rotation_eval as hq_rotation
                    import data as d

                    if pos.hold_minutes >= 15 and int(pos.hold_minutes) % 30 < 2:
                        btc_pair = str(config.BTC_PAIR or "BTC/USDT")
                        btc_t = d.fetch_ticker(btc_pair)
                        coin_t = d.fetch_ticker(pos.pair)
                        cur = float(coin_t.get("last") or 0) or float(
                            coin_t.get("bid") or 0
                        )
                        if cur > 0:
                            pr = compute_position_quality(
                                pos,
                                cur,
                                btc_ticker=btc_t,
                                coin_ticker=coin_t,
                                btc_bias=getattr(
                                    engine, "current_btc_bias", "neutral"
                                ),
                            )
                            if (
                                pr.state != getattr(pos, "last_pqs_state", "")
                                or abs(pr.pqs - float(pos.last_pqs_score or -1.0)) > 0.08
                            ):
                                pos.last_pqs_state = pr.state
                                pos.last_pqs_score = pr.pqs
                                # ── PATCH 36: jejak PQS terendah + jumlah sampel
                                try:
                                    _pm = float(
                                        getattr(pos, "pqs_min_seen", -1.0) or -1.0
                                    )
                                    if _pm < 0 or float(pr.pqs) < _pm:
                                        pos.pqs_min_seen = float(pr.pqs)
                                        pos.pqs_min_state = str(pr.state or "")
                                    pos.pqs_n_samples = int(
                                        getattr(pos, "pqs_n_samples", 0) or 0
                                    ) + 1
                                except Exception:
                                    pass
                                log.info(format_pqs_log_line(pos.pair, pr))
                                iq = pr.intel or {}
                                log.info(
                                    "[HOLD_DECAY] pair=%s hold_minutes=%.0f base_score=%.4f "
                                    "decay_penalty=%.4f final_score=%.4f",
                                    pos.pair,
                                    float(pos.hold_minutes),
                                    float(pr.pqs_pre_intel),
                                    float(iq.get("hold_decay_penalty") or 0.0),
                                    float(pr.pqs),
                                )
                                log.info(
                                    "[MARKET_MODE] pair=%s mode=%s confidence=%.2f reason=%s",
                                    pos.pair,
                                    iq.get("market_mode", "?"),
                                    float(iq.get("market_mode_confidence") or 0.0),
                                    str(iq.get("market_mode_reason") or "")[:120],
                                )
                                log.info(
                                    "[REGIME_EXIT_MODE] pair=%s mode=%s effect=%s",
                                    pos.pair,
                                    iq.get("regime_exit_mode", "?"),
                                    str(iq.get("regime_exit_effect") or "")[:120],
                                )
                                st = float(iq.get("stale_score") or 0.0)
                                if st >= 0.35:
                                    log.info(
                                        "[STALE_POSITION] pair=%s stale_score=%.3f action=%s",
                                        pos.pair,
                                        st,
                                        str(iq.get("stale_action") or "none")[:80],
                                    )
                                n_open = len(getattr(engine, "open_positions", []) or [])
                                try:
                                    smax = int(soft_limit_open_positions())
                                except Exception:
                                    smax = int(effective_max_open_positions())
                                if n_open >= smax >= 1:
                                    from execution import _unwrap_position as _uw

                                    wpair, wsc = "", -1.0
                                    for rp in getattr(engine, "open_positions", []) or []:
                                        uu = _uw(rp) or rp
                                        if uu is None:
                                            continue
                                        sc2 = float(
                                            getattr(uu, "last_pqs_score", -1.0) or -1.0
                                        )
                                        if sc2 < 0:
                                            continue
                                        if wsc < 0 or sc2 < wsc:
                                            wsc = sc2
                                            wpair = str(getattr(uu, "pair", "") or "")
                                    if wsc >= 0.0 and wpair:
                                        rot = hq_rotation(
                                            slots_used=n_open,
                                            slots_max=smax,
                                            weakest_pair=wpair,
                                            weakest_pqs=wsc,
                                            market_mode=str(
                                                iq.get("market_mode") or "TREND"
                                            ),
                                            chop_conf=float(
                                                iq.get("market_mode_confidence")
                                                or 0.0
                                            ),
                                        )
                                        log.info(
                                            "[ROTATION_EVAL] weakest_pair=%s weakness_score=%.3f "
                                            "replacement_candidate=%s rotation_allowed=%s note=%s",
                                            rot.get("rotation_weakest_pair"),
                                            float(rot.get("weakness_score") or 0.0),
                                            rot.get("replacement_candidate"),
                                            rot.get("rotation_allowed"),
                                            str(rot.get("rotation_note") or "")[:80],
                                        )
                                try:
                                    iv = float(
                                        getattr(
                                            config,
                                            "ML_HQ_SHADOW_INTERVAL_SEC",
                                            5400.0,
                                        )
                                        or 5400.0
                                    )
                                    now_ts = time.time()
                                    if now_ts - _HQ_ML_LAST.get(
                                        str(pos.pair), 0.0
                                    ) >= max(300.0, iv):
                                        _HQ_ML_LAST[str(pos.pair)] = now_ts
                                        from core.ml import learning_store as _mls

                                        cap = iq.get("capital_efficiency") or {}
                                        _mls.append_shadow_event(
                                            {
                                                "event": "hold_quality_obs",
                                                "pair": str(pos.pair),
                                                "pqs": float(pr.pqs),
                                                "pqs_pre_intel": float(
                                                    pr.pqs_pre_intel
                                                ),
                                                "state": str(pr.state),
                                                "hold_minutes": float(
                                                    pos.hold_minutes
                                                ),
                                                "regime": str(
                                                    getattr(pos, "regime", "") or ""
                                                ),
                                                "realized_efficiency": str(
                                                    cap.get(
                                                        "capital_efficiency_grade",
                                                        "",
                                                    )
                                                ),
                                                "pnl_per_hour_frac": float(
                                                    cap.get("pnl_per_hour_frac") or 0.0
                                                ),
                                                "hold_efficiency": float(
                                                    cap.get("hold_efficiency") or 0.0
                                                ),
                                                "market_mode": str(
                                                    iq.get("market_mode") or ""
                                                ),
                                                "stale_score": float(
                                                    iq.get("stale_score") or 0.0
                                                ),
                                                "rotation_result": "n/a",
                                                "stale_exit_result": "n/a",
                                            }
                                        )
                                except Exception:
                                    log.debug(
                                        "[ML] hold_quality shadow skip",
                                        exc_info=True,
                                    )
                except ImportError:
                    pass
                except Exception:
                    log.debug("[PQS] logging skip", exc_info=True)

        if config.TRADING_MODE == "live":
            t_stale = time.time()
            try:
                engine.cleanup_stale_orders()
            except AttributeError:
                pass
            log.warning(
                "[STALE_CLEANUP_TIMING] duration=%.2fs",
                time.time() - t_stale,
            )
        health.record_success()

    except Exception as e:
        # Detailed error: include which position type caused the crash
        log.error(
            f"check_positions error: {type(e).__name__}: {e} | "
            f"open_positions_types={[type(p).__name__ for p in getattr(engine, 'open_positions', [])]}",
            exc_info=True
        )
        health.record_error("check_positions", category="internal_logic")


# ══════════════════════════════════════════════
# STABLECOIN FX (early path — no crypto regime / predictive contamination)
# ══════════════════════════════════════════════
def _evaluate_stablecoin_fx_pair(
    pair: str,
    engine,
    risk,
    health,
    btc_bias: str,
    df_primary,
    df_trend,
    equity_quote: float,
) -> None:
    """USDT/IDR etc. — bypass regime + crypto predictive pre-layers."""
    import config as _cfg

    try:
        ticker = d.fetch_ticker(_cpair(pair))
        current_price_quote = float(
            ticker.get("last") or ticker.get("bid") or ticker.get("ask") or 0.0
        )
    except Exception as _te:
        log.warning("[%s] STABLECOIN_FX ticker error: %s", pair, _te)
        return
    if current_price_quote <= 0:
        return

    ob_met = get_orderbook_metrics(pair, depth=10)
    max_sc_spread = float(getattr(_cfg, "STABLECOIN_MAX_SPREAD_PCT", 0.004) or 0.004) * 100.0
    if ob_met.valid and float(ob_met.spread_pct) > max_sc_spread:
        log.info(
            "[%s] STABLECOIN_FX SKIP spread=%.3f%% > %.3f%%",
            pair,
            float(ob_met.spread_pct),
            max_sc_spread,
        )
        return

    pre_pred = assess_predictive_market_behavior(
        pair,
        df_primary,
        df_trend,
        None,
        ob_met,
        ticker if isinstance(ticker, dict) else dict(ticker),
        btc_bias,
        signal=None,
        phase="pre_signal",
        equity_quote=equity_quote,
    )
    setattr(
        engine,
        "_predictive_dashboard",
        {
            "last_pair": pair,
            "pre": pre_pred,
            "full": {},
            "mode": "STABLECOIN_FX",
        },
    )

    streak = float(getattr(risk.state, "consecutive_losses", 0) or 0)
    signal = generate_signal(
        pair,
        df_primary,
        df_trend,
        btc_bias,
        current_price_quote=current_price_quote,
        loss_streak_for_floor=streak,
        predictive_pre=pre_pred,
        ob_metrics=ob_met,
    )
    if signal is None:
        return

    post_pred = assess_predictive_market_behavior(
        pair,
        df_primary,
        df_trend,
        None,
        ob_met,
        ticker if isinstance(ticker, dict) else dict(ticker),
        btc_bias,
        signal=signal,
        phase="full",
        equity_quote=equity_quote,
    )
    setattr(
        engine,
        "_predictive_dashboard",
        {"last_pair": pair, "pre": pre_pred, "full": post_pred, "mode": "STABLECOIN_FX"},
    )
    if not post_pred.get("allow_entry", True):
        log.info("[%s] STABLECOIN_FX predictive reject: %s", pair, post_pred.get("hard_veto_reason"))
        return

    eff = effective_exposure_count(risk=risk, engine=engine)
    fs = float(getattr(signal, "final_score", 0.0) or 0.0)
    tq_floor = float(getattr(_cfg, "STABLECOIN_MIN_FINAL_SCORE", 0.50) or 0.50)
    if fs + 1e-9 < tq_floor:
        log.info("[%s] STABLECOIN_FX quality reject score=%.3f < %.3f", pair, fs, tq_floor)
        return

    try:
        signal.risk_compression_mult = position_size_compression_multiplier(risk)
    except Exception:
        signal.risk_compression_mult = 0.55
    signal.trap_at_entry = float(post_pred.get("trap_probability", 0) or 0)
    signal.exec_quality_at_entry = float(post_pred.get("execution_quality_prediction", 0) or 0)
    signal.spread_at_entry = float(ob_met.spread_pct) if ob_met.valid else 0.0
    signal.direction_bias = "fx_neutral"
    signal.asset_class = "stablecoin_fx"
    signal.strategy_type = "stablecoin_mean_reversion"

    log.info("[%s] STABLECOIN_FX execute path | %s", pair, getattr(signal, "reason", ""))
    _execute_approved_signal(pair, engine, risk, health, signal, ob_met, post_pred, pre_regime="STABLECOIN_FX")


def _execute_approved_signal(
    pair, engine, risk, health, signal, ob_met, post_pred, *, pre_regime: str = ""
) -> None:
    """Shared execution tail after gates pass (crypto + stablecoin)."""
    try:
        signal.risk_compression_mult = position_size_compression_multiplier(risk)
    except Exception:
        pass
    signal.trap_at_entry = float(post_pred.get("trap_probability", 0) or 0)
    signal.exec_quality_at_entry = float(
        post_pred.get("execution_quality_prediction", 0) or 0
    )
    signal.spread_at_entry = float(ob_met.spread_pct) if ob_met.valid else 0.0
    signal.direction_bias = str(post_pred.get("direction_bias", "") or "")
    try:
        from core.prediction.continuation_exhaustion import assess_continuation_exhaustion

        df_primary = _get_candles(pair, config.TIMEFRAME_PRIMARY)
        _cex = assess_continuation_exhaustion(df_primary) if df_primary is not None else {}
        signal.continuation_exhausted = bool(_cex.get("blocked") or float(_cex.get("penalty", 0) or 0) > 0)
    except Exception:
        signal.continuation_exhausted = False

    balance = engine.get_balance()
    if strategy_gates_active(engine):
        ask_price = float(signal.entry or 0)
        try:
            from core.execution.live_sizing import estimate_live_entry_qty

            qty = estimate_live_entry_qty(
                signal=signal,
                balance_quote=balance,
                risk=risk,
                ask_price=ask_price,
            )
        except Exception:
            qty = 0.0
    else:
        try:
            ob = d.fetch_orderbook(pair, depth=1)
            ask_price = ob["asks"][0][0] if ob.get("asks") else 0.0
        except Exception as e:
            log.warning(f"[{pair}] SKIP PAPER — orderbook error: {e}")
            return
        if ask_price <= 0:
            return
        qty = risk.position_size(ask_price, signal.stop_loss, balance)
        if qty <= 0:
            return

    log.info(
        f"[{pair}] 🚀 EXECUTE {signal.direction.upper()} | "
        f"entry={signal.entry:,.0f} strategy={getattr(signal, 'strategy_name', '')} "
        f"score={signal.final_score:.3f}"
    )
    try:
        if executes_on_exchange(engine):
            from core.execution.live_commit import commit_live_entry

            pos = commit_live_entry(
                pair=pair,
                decision_trace={"pair": pair, "live_allow": True, "execution_allowed": True},
                open_fn=engine.open_position,
                signal=signal,
                qty=qty,
                engine=engine,
            )
        else:
            pos = engine.open_position(signal, qty)
        if pos:
            _attach_mce_metadata_to_position(engine, pair, pos)
            # FIX-RACE: heart-beat monitor (_monitor_positions, dijalankan di
            # thread pekerja oleh _make_position_monitor_heartbeat) bisa
            # mendaftarkan posisi ini LEBIH DULU daripada baris ini.
            # Assert telanjang sebelumnya melempar AssertionError berpesan
            # kosong -> false alarm 'open_position exception' + health error
            # palsu (cat=exchange) padahal BUKAN error bursa.
            # Guard idempoten: pendaftaran sudah selesai -> keluar dengan benar.
            if getattr(pos, "registered", False):
                log.warning(
                    "[REGISTER_RACE] %s sudah didaftarkan oleh monitor "
                    "(id=%s, type=%s) — pendaftaran dilewati (bukan error)",
                    pair,
                    getattr(pos, "id", "?"),
                    getattr(pos, "position_type", "?"),
                )
                return
            pos_type = getattr(pos, "position_type", "live")
            risk.on_position_open(position_type=pos_type)
            health.record_success()
            if pos_type == "live":
                from core.recovery.position_recovery import save_position_on_open

                save_position_on_open(
                    pair=pos.pair,
                    entry_price=pos.entry_price,
                    qty=pos.qty,
                    position_id=pos.id,
                    opened_at=pos.opened_at,
                    stop_loss=pos.stop_loss,
                    take_profit=pos.take_profit,
                    atr=pos.atr,
                    strategy_name=pos.strategy_name,
                    regime=pos.regime,
                    mode="live",
                    position=pos,
                )
    except Exception as e:
        # FIX-2: bedakan cacat LOGIKA INTERNAL dari gangguan BURSA.
        # Kesalahan internal tidak boleh men-degrade circuit breaker API
        # (pernah terjadi: AssertionError dilaporkan cat=exchange).
        _is_internal = isinstance(
            e, (AssertionError, TypeError, AttributeError, KeyError, ValueError)
        )
        log.error(
            f"[{pair}] open_position exception: {type(e).__name__}: {e}",
            exc_info=True,
        )
        health.record_error(
            f"open_position:{pair}",
            category="internal_logic" if _is_internal else "exchange",
        )


# ══════════════════════════════════════════════
# PAIR EVALUATION
# ══════════════════════════════════════════════
# Awalan pesan dari core/risk/risk.py:398. Dipakai untuk membedakan
# "buku penuh" (boleh tetap mengamati) dari penolakan risiko lain (harus
# berhenti total). Kopling lewat teks memang rapuh — karena itu ada tes
# yang menjaga pesan di risk.py tidak berubah tanpa tes ikut gagal.
_ALASAN_BUKU_PENUH = "Hard exposure ceiling"


def _evaluate_pair(pair, engine, risk, health, btc_bias, *, defer_commit: bool = False):
    """
    Full evaluation pipeline for one pair.
    BTC bias is passed to generate_signal() as a score component — NOT a gate.

    When defer_commit=True (consensus ranking mode), returns an entry candidate dict
    after execution gate passes instead of opening a position.
    """
    from core.analysis.asset_classifier import STABLECOIN_FX, classify_pair
    from core.analysis.pair_validation import validate_pair_for_trading
    from core.risk.equity_spread_filter import spread_exceeds_limit

    try:
        from core.ops.screening_perf import begin_pair_perf, current_trace_mark, end_pair_perf

        _perf_trace = begin_pair_perf(pair)
    except Exception:
        _perf_trace = None

    _pm_prof = {"last": time.perf_counter(), "stages": []}

    def _pm(stage: str) -> None:
        # Lightweight stage profiler (gated): records ms spent in the block that
        # just finished, attributed to the stage we are now entering.
        try:
            now = time.perf_counter()
            _pm_prof["stages"].append((stage, (now - _pm_prof["last"]) * 1000.0))
            _pm_prof["last"] = now
        except Exception:
            pass
        if _perf_trace is not None:
            try:
                current_trace_mark(stage)
            except Exception:
                pass

    try:
        return _evaluate_pair_body(
            pair,
            engine,
            risk,
            health,
            btc_bias,
            defer_commit=defer_commit,
            _pm=_pm,
        )
    finally:
        if bool(getattr(config, "PAIR_STAGE_PROFILE_ENABLED", False)) and _pm_prof["stages"]:
            try:
                _brk = " ".join(f"{s}={d:.0f}ms" for s, d in _pm_prof["stages"])
                log.info("[PAIR_STAGE_PROFILE] pair=%s total=%.0fms | %s",
                         pair, sum(d for _, d in _pm_prof["stages"]), _brk)
            except Exception:
                pass
        if _perf_trace is not None:
            try:
                end_pair_perf(_perf_trace, outcome="done")
            except Exception:
                pass


def _evaluate_pair_body(
    pair,
    engine,
    risk,
    health,
    btc_bias,
    *,
    defer_commit: bool = False,
    _pm=None,
):
    # BOT_ENTRY_DISABLED: LLM full control — bot tidak boleh buka posisi sendiri.
    # CATATAN: JANGAN return None di sini — kandidat harus tetap tercatat di jurnal
    # supaya otak (Hermes Brain) bisa melihat peluang. defer_commit=True mengembalikan
    # kandidat tanpa mengeksekusi entry.
    if getattr(config, "BOT_ENTRY_DISABLED", False):
        defer_commit = True

    if _pm is None:
        _pm = lambda _s: None

    # ── INSTRUMENTASI-N2 (19 Sep 2026): catat tahap dalam _evaluate_pair ──
    # Tujuan: menjawab dari DATA NYATA kenapa batch_wall_ms=25.000 di produksi
    # padahal profil di luar proses hanya 0,38 s/pair.
    _staget = {"t0": time.monotonic(), "mark": time.monotonic(), "stages": {}}

    def _stage(name: str) -> None:
        try:
            now = time.monotonic()
            _staget["stages"][name] = round((now - _staget["mark"]) * 1000.0, 1)
            _staget["mark"] = now
        except Exception:
            pass

    from core.analysis.asset_classifier import STABLECOIN_FX, classify_pair
    from core.analysis.pair_validation import validate_pair_for_trading
    from core.risk.equity_spread_filter import spread_exceeds_limit

    pair = config.normalize_pair(pair)
    ok_pair, pair_reason = validate_pair_for_trading(pair)
    if not ok_pair:
        log.debug("[%s] SKIP — pair validation: %s", pair, pair_reason)
        return

    try:
        from core.risk.tokenized_equity_gate import tokenized_equity_entry_blocked

        te_blocked, te_reason = tokenized_equity_entry_blocked(engine, pair)
        if te_blocked:
            log.info("[%s] SKIP — %s", pair, te_reason)
            return
    except Exception:
        log.debug("[%s] tokenized equity gate skipped", pair, exc_info=True)

    aci_eval = classify_pair(pair)
    is_stablecoin_fx = aci_eval.asset_class == STABLECOIN_FX
    equity_quote = float(getattr(getattr(risk, "state", None), "current_capital", 0) or 0)

    # ── 0. Disabled pair ──────────────────────
    disabled = getattr(config, "DISABLED_PAIRS", set())
    if pair in disabled:
        log.debug(f"[{pair}] SKIP — disabled")
        return

    try:
        from core.risk.low_liq_session_gate import low_liq_session_blocks_entry

        ll_blocked, ll_reason = low_liq_session_blocks_entry()
        if ll_blocked:
            log.info("[%s] SKIP — %s", pair, ll_reason)
            return
    except Exception:
        log.debug("[%s] low_liq session gate skipped", pair, exc_info=True)

    # ── 1. Position lock ──────────────────────
    if any(p.pair == pair for p in engine.open_positions):
        log.debug(f"[{pair}] already holding — skip")
        return

    if wallet_gates_active():
        try:
            from core.execution.wallet_entry_guard import (
                live_entry_orphan_prevention_blocked,
                live_pair_entry_inflight_blocked,
            )

            w_blocked, w_reason = live_entry_orphan_prevention_blocked(engine, pair)
            if w_blocked:
                log.warning("[%s] SKIP — %s", pair, w_reason)
                return
            inflight, i_reason = live_pair_entry_inflight_blocked(engine, pair)
            if inflight:
                log.warning("[%s] SKIP — %s", pair, i_reason)
                return
        except Exception:
            log.debug("[%s] wallet entry guard skipped", pair, exc_info=True)

    # ── 1.35. Breadth/regime gate: don't open longs into a dead tape ──
    # A long-only trend bot can't win when most pairs are falling. Halt new entries
    # when breadth is below the floor; existing positions & exits run normally.
    if bool(getattr(config, "BREADTH_ENTRY_GATE_ENABLED", False)):
        try:
            _ms = getattr(engine, "_market_sentiment", {}) or {}
            _breadth = float(_ms.get("breadth_ratio", 1.0) or 1.0)
            _floor = float(getattr(config, "BREADTH_ENTRY_MIN", 0.15) or 0.15)
            if _breadth < _floor:
                log.warning(
                    "[BREADTH GATE] %s SKIP — breadth %.3f < %.3f (weak tape)",
                    pair, _breadth, _floor,
                )
                return
        except Exception:
            log.debug("[BREADTH GATE] skipped", exc_info=True)

    # ── 1.4. Black-swan guard: halt ALL new entries during a crash ──
    try:
        from core.protection import black_swan_guard

        if black_swan_guard.is_active():
            st = black_swan_guard.state()
            log.warning(
                "[BLACK_SWAN] %s SKIP — crash guard active %s",
                pair, st.get("reasons") or "",
            )
            return
    except Exception:
        log.debug("[BLACK_SWAN] gate skipped", exc_info=True)

    # ── 1.36. SL/TP adaptif: pastikan cache SEGAR (refresh otomatis) ──
    # Sebelumnya refresh() nol pemanggil produksi -> cache TTL 24 jam habis
    # -> semua pair jatuh ke fallback 8,33%/16,65% (BTC 3,40x rentang = terlalu
    # lebar; UNI 1,16x = terlalu tipis). FAIL-OPEN: gagal -> pakai cache lama.
    if bool(getattr(config, "ADAPTIVE_SLTP_AUTO_REFRESH", True)):
        try:
            from core.analysis.adaptive_sltp_by_range import ensure_fresh

            ensure_fresh(logger=log)
        except Exception:
            log.debug("[ADAPTIVE_SLTP] auto-refresh skipped", exc_info=True)

    _mkt_vol_extreme = False
    _mkt_vol_reason = ""
    if bool(getattr(config, "MARKET_VOLATILITY_GATE_ENABLED", False)):
        try:
            from core.analysis.market_volatility_gate import (
                volatilitas_pasar_ekstrem,
            )

            _mkt_vol_extreme, _mkt_vol_reason = volatilitas_pasar_ekstrem()
            if _mkt_vol_extreme:
                log.info(
                    "[MKT_VOL GATE] %s — volatilitas ekstrem (%s) "
                    "→ evaluasi tetap jalan, commit diblokir",
                    pair, _mkt_vol_reason,
                )
        except Exception:
            log.debug("[MKT_VOL GATE] gate skipped (fail-open)", exc_info=True)

    # ── 1.44. Fear & Greed gate (H36, 24 Sep 2026) ──
    _fng_ctx = None
    if bool(getattr(config, "FEAR_BOUNCE_GATE_ENABLED", False)):
        try:
            from core.experiments.fear_bounce_gate import fear_bounce_context
            _fng_ctx = fear_bounce_context()
            if _fng_ctx and _fng_ctx.get("should_avoid"):
                log.info(
                    "[FNG GATE] %s — extreme greed (%d %s, trend=%s) "
                    "→ entry diblokir, tunggu fear/bounce",
                    pair, _fng_ctx.get("fng_current", 0),
                    _fng_ctx.get("fng_label", "?"),
                    _fng_ctx.get("fng_trend", "?"),
                )
        except Exception:
            log.debug("[FNG GATE] gate skipped (fail-open)", exc_info=True)

    # ── 1.45. Fed / FOMC macro calendar — optional entry halt ──
    try:
        from core.ops.fed_macro_calendar import entries_blocked, log_active_once_per_event

        log_active_once_per_event()
        fed_block, fed_reason = entries_blocked()
        if fed_block:
            log.warning("[%s] SKIP — %s", pair, fed_reason)
            return
    except Exception:
        log.debug("[FED_MACRO] gate skipped", exc_info=True)

    # ── 1.46. Post-loss quarantine (persisted — survives restart) ──
    if strategy_gates_active(engine):
        try:
            from core.execution.live_min_notional_gate import live_pair_quarantined

            q_blocked, q_reason = live_pair_quarantined(engine, pair)
            if q_blocked:
                log.warning("[%s] SKIP — quarantine %s", pair, q_reason)
                return
        except Exception:
            log.debug("[%s] live quarantine gate skipped", pair, exc_info=True)

    # ── 1.465. Sector Commander — sector-first early filter (skip weak sectors) ──
    if strategy_gates_active(engine) and bool(getattr(config, "SECTOR_COMMANDER_EARLY_FILTER_ENABLED", True)):
        try:
            from core.intelligence.sector_commander import sector_context_for_pair
            from core.intelligence.adaptive_pair_entry_profile import sector_thresholds_for_pair

            _sc_ctx = sector_context_for_pair(pair, engine)
            _sc_thresh = sector_thresholds_for_pair(pair)
            _sc_floor = float(_sc_thresh.get("early_filter_floor") or 35)
            _sc_score = float(_sc_ctx.get("sector_health_score") or 50)
            # ── PATCH-16 (17 Sep 2026): jangan blokir karena sektor TIDAK DIKENALI ──
            # Banyak penolakan gate ini karena sector='Unknown'.
            # Itu penolakan karena DATA, bukan karena pasar -> pair baru
            # (VVV, PUMP, listing baru) tidak akan pernah bisa masuk.
            # Sektor yang DIKENAL tetap difilter seperti sebelumnya.
            _sc_name = str(_sc_ctx.get("sector") or "").strip()
            _sc_unknown = _sc_name.lower() in ("", "unknown", "none", "n/a", "-")
            if _sc_unknown:
                if cycle % 20 == 1:
                    log.info(
                        "[%s] sector_commander: sektor TIDAK DIKENALI (%r) "
                        "-> dilewatkan (tidak diblokir)",
                        pair,
                        _sc_name or "kosong",
                    )
            # ── PATCH 46: gate DIMATIKAN (ambang 32 di atas nilai maks
            # nyata 30 = menolak 100%). TAPI nasib harga tetap dicatat
            # supaya gate ini bisa DIVONIS dari data (PATCH 42 hanya
            # mencatat saat SKIP, jadi kalau gate mati bukti hilang).
            _sc_log = bool(getattr(config, "SECTOR_COMMANDER_LOG_ALWAYS", True))
            if _sc_log and not _sc_unknown:
                try:
                    _maybe_record_missed(
                        pair=pair,
                        reason=(
                            f"sector_commander_observe:"
                            f"{str(_sc_ctx.get('sector') or 'unknown')}:"
                            f"health={_sc_score:.0f}"
                        ),
                    )
                except Exception:
                    pass
            elif _sc_score < _sc_floor:
                log.info(
                    "[%s] SKIP — sector_commander early filter sector=%s health=%.0f < %.0f",
                    pair,
                    _sc_ctx.get("sector"),
                    _sc_score,
                    _sc_floor,
                )
                # ── PATCH 42: catat nasib harga (sebelumnya TIDAK dicatat).
                # Tanpa ini, 247 penolakan gate ini tidak bisa divonis:
                # apakah menolak peluang atau melindungi. Bandingkan dgn
                # orderbook (3206) & predictive yang sudah mencatat.
                # NOL perubahan keputusan -- hanya instrumentasi.
                try:
                    _maybe_record_missed(
                        pair=pair,
                        reason=(
                            f"sector_commander:"
                            f"{str(_sc_ctx.get('sector') or 'unknown')}:"
                            f"{_sc_score:.0f}<{_sc_floor:.0f}"
                        ),
                        price_quote=current_price_quote,
                        predictive_pre=(
                            dict(pre_pred) if isinstance(pre_pred, dict) else None
                        ),
                        btc_ctx=str(btc_bias or ""),
                        spread_pct=(
                            float(ob_met.spread_pct)
                            if ob_met is not None and getattr(ob_met, "valid", False)
                            else 0.0
                        ),
                        regime=str(pre_regime or ""),
                    )
                except Exception:
                    log.debug("[SECTOR_CMD] record missed failed", exc_info=True)
                return
        except Exception:
            log.debug("[%s] sector commander early filter skipped", pair, exc_info=True)

    # ── 1.47. Pair loss attention — skip screening when tape cannot qualify ──
    if strategy_gates_active(engine):
        try:
            from core.risk.pair_loss_attention import pair_loss_attention_skip_screening

            _breadth = None
            try:
                _ms = getattr(engine, "_market_sentiment", {}) or {}
                _breadth = (
                    float(_ms.get("breadth_ratio"))
                    if _ms.get("breadth_ratio") is not None
                    else None
                )
            except (TypeError, ValueError):
                _breadth = None
            pa_skip, pa_reason = pair_loss_attention_skip_screening(
                pair,
                btc_bias=str(btc_bias or "neutral"),
                regime=str(getattr(engine, "_last_regime", None) or ""),
                breadth_ratio=_breadth,
            )
            if pa_skip:
                log.info("[%s] SKIP — %s", pair, pa_reason)
                return
        except Exception:
            log.debug("[%s] pair_loss_attention screening skipped", pair, exc_info=True)

    # ── 1.5. Correlation exposure ──────────────
    high_grp = getattr(config, "CORR_GROUP_HIGH",  set())
    med_grp  = getattr(config, "CORR_GROUP_MEDIUM", set())
    max_high = getattr(config, "MAX_HIGH_CORR_POSITIONS",  4)
    max_med  = getattr(config, "MAX_MEDIUM_CORR_POSITIONS", 3)
    open_pairs = {p.pair for p in engine.open_positions}
    if pair in high_grp and len(open_pairs & high_grp) >= max_high:
        log.debug(f"[CORR LIMIT] {pair} — {max_high} HIGH-corr positions open")
        return
    elif pair in med_grp and len(open_pairs & med_grp) >= max_med:
        log.debug(f"[CORR LIMIT] {pair} — {max_med} MED-corr positions open")
        return

    # ── Audit fix #1: BTC-beta bucket cap (config-gated, default OFF) ──
    # Treats every non-stable pair as one correlated bucket and caps how many
    # can be open at once — closes the gap where unlisted alts (CRV, ARB, INJ,
    # ZEC, AAVE, …) were counted as uncorrelated and stacked into a hidden
    # leveraged BTC-beta basket.
    if getattr(config, "CORRELATION_BUCKET_CAP_ENABLED", False):
        _bucket_excl = getattr(config, "CORRELATION_BUCKET_EXCLUDE", set())
        _max_corr = int(getattr(config, "MAX_CORRELATED_LONGS", 4) or 4)

        def _corr_base(p):
            return str(p).split("/")[0].strip().upper()

        if _corr_base(pair) not in _bucket_excl:
            _open_corr = sum(
                1 for p in open_pairs if _corr_base(p) not in _bucket_excl
            )
            if _open_corr >= _max_corr:
                log.info(
                    f"[CORR BUCKET] {pair} SKIP — {_open_corr} correlated longs "
                    f"open (cap {_max_corr})"
                )
                return

    # ── 2. Warm-up / startup trading gate ─────────────────────
    try:
        from core.ops.live_monitoring import bump

        bump(engine, "pairs_evaluated")
    except Exception:
        pass
    uptime = time.time() - _BOT_START_TIME
    if uptime < _WARMUP_SECONDS:
        remaining = int(_WARMUP_SECONDS - uptime)
        log.debug(f"[{pair}] Warm-up {remaining}s remaining")
        try:
            from core.ops.live_monitoring import bump

            bump(engine, "warmup_skip")
        except Exception:
            pass
        return
    try:
        from core.ops.startup_lifecycle import trading_active

        if not trading_active(engine):
            log.debug("[%s] trading inactive (warmup/health/safe_mode)", pair)
            try:
                from core.ops.live_monitoring import bump

                bump(engine, "trading_inactive_skip")
            except Exception:
                pass
            return
    except Exception:
        pass

    # ── 3. Risk gate ─────────────────────────
    #
    # PEMISAHAN "TIDAK BOLEH TRADING" vs "TIDAK BOLEH MELIHAT" (27 Sep 2026)
    #
    # Gerbang ini dulu menghentikan SELURUH evaluasi. Akibatnya, begitu buku
    # penuh 8/8, setiap pair berhenti di baris ini — tidak ada skor, tidak ada
    # fitur, tidak ada catatan. Jurnal membeku 40 jam sementara bot tampak
    # sibuk bekerja.
    #
    # Padahal batas eksposur adalah batas MEMBUKA POSISI, bukan batas
    # mengamati pasar. Mengamati tidak memakai modal dan tidak menambah
    # risiko sedikit pun; ia hanya memakai kuota API — dan saat buku penuh,
    # daftar pair yang dievaluasi memang sudah menyempit sendiri.
    #
    # Jadi: kalau SATU-SATUNYA halangan adalah langit-langit eksposur,
    # evaluasi diteruskan dalam mode OBSERVASI SAJA. Kandidatnya dinilai
    # penuh dan dicatat, lalu commit-nya dihentikan secara eksplisit di
    # ujung fungsi ini. Alasan penolakan lain (kesehatan API, hard stop
    # rugi harian, kunci pair) tetap menghentikan evaluasi seperti semula.
    _observasi_saja = False
    ok, reason = risk.can_trade(pair)
    if not ok:
        if str(reason or "").startswith(_ALASAN_BUKU_PENUH):
            _observasi_saja = True
        else:
            if _should_log_skip(pair):
                log.info(f"[{pair}] Risk gate: {reason}")
            return

    _pm("fetch_candles")
    # ── 4. Candle data ────────────────────────
    df_primary = _get_candles(pair, config.TIMEFRAME_PRIMARY)
    df_trend   = _get_candles(pair, config.TIMEFRAME_TREND)
    df_daily   = _get_candles(pair, config.TIMEFRAME_DAILY)
    if df_primary is None or df_trend is None:
        log.debug(f"[{pair}] SKIP — missing candle data")
        return

    if is_stablecoin_fx:
        _evaluate_stablecoin_fx_pair(
            pair, engine, risk, health, btc_bias, df_primary, df_trend, equity_quote
        )
        return

    _pm("regime")
    # ── 4.5. Regime pre-filter (detail aligns with strategy.generate_signal) ──
    rd_detail = None
    try:
        rd_detail = detect_regime_detail(df_trend)
        pre_regime = rd_detail.regime
    except Exception:
        try:
            pre_regime = detect_regime(df_trend)
        except Exception:
            pre_regime = "UNKNOWN"

    if pre_regime == LOW_PARTICIPATION and not is_stablecoin_fx:
        if _should_log_skip(pair):
            log.info(f"[{pair}] LOW_PARTICIPATION — no entry")
        return

    # NOTE: BTC bearish is now handled as a SCORE COMPONENT inside generate_signal().
    # We no longer hard-block altcoin longs here. This was the primary cause of
    # near-zero trade pass rate. generate_signal() will penalize bearish BTC in scoring.

    _pm("fetch_market_data")
    # ── 5. Live quote price ─────────────────────
    try:
        ticker = d.fetch_ticker(_cpair(pair))
        current_price_quote = float(
            ticker.get("last") or ticker.get("bid") or ticker.get("ask") or 0.0
        )
    except Exception as _te:
        log.warning("[%s] ticker error this cycle — skip evaluation: %s", pair, _te)
        return
    if current_price_quote <= 0:
        log.warning(
            "[%s] SKIP — ticker unavailable this cycle (timeout/network)",
            pair,
        )
        return

    tick_dict = ticker if isinstance(ticker, dict) else dict(ticker)

    try:
        from core.behavior.bot_hooks import on_pair_price_observed

        on_pair_price_observed(pair, current_price_quote)
    except Exception:
        pass

    # ── 5.5 Orderbook → predictive PRE (for adaptive liquidity/trap context) ──
    _pm("fetch_orderbook")
    ob_met = get_orderbook_metrics(pair, depth=10)

    # ── Pre-buy imbalance caution gate (config-gated, default OFF) ──
    # Don't buy into clear sell pressure: if the book is offer-heavy
    # (bid/ask volume ratio < BLOCK_RATIO), skip this entry.
    if getattr(config, "ORDERBOOK_IMBALANCE_GATE_ENABLED", False):
        try:
            if ob_met is not None and bool(getattr(ob_met, "valid", False)):
                _imb = float(getattr(ob_met, "imbalance_ratio", 1.0) or 1.0)
                _blk = float(getattr(config, "ORDERBOOK_IMBALANCE_BLOCK_RATIO", 0.80) or 0.80)
                if _imb < _blk:
                    log.info(
                        "[OB_IMBALANCE] %s SKIP — offer-heavy book imbalance=%.2f < %.2f "
                        "(sell pressure)",
                        pair, _imb, _blk,
                    )
                    return
        except Exception:
            log.debug("[OB_IMBALANCE] gate skipped", exc_info=True)

    _pm("scoring_pre")
    _pred_core = None
    if bool(getattr(config, "PREDICTIVE_SINGLE_PASS_ENABLED", True)):
        _pred_bundle = predictive_evaluate(
            pair,
            df_primary,
            df_trend,
            rd_detail,
            ob_met,
            tick_dict,
            btc_bias,
            equity_quote=equity_quote,
        )
        pre_pred = _pred_bundle.get("pre") or {}
        _pred_core = _pred_bundle.get("core")
    else:
        pre_pred = assess_predictive_market_behavior(
            pair,
            df_primary,
            df_trend,
            rd_detail,
            ob_met,
            tick_dict,
            btc_bias,
            signal=None,
            phase="pre_signal",
            equity_quote=equity_quote,
        )

    setattr(
        engine,
        "_predictive_dashboard",
        {"last_pair": pair, "pre": pre_pred, "full": {}},
    )

    try:
        from core.ml.shadow_enqueue import cache_shadow_candidate, shadow_exploratory_enqueue

        pre_d = dict(pre_pred) if isinstance(pre_pred, dict) else {}
        cache_shadow_candidate(
            engine,
            pair=pair,
            price=float(current_price_quote or 0),
            regime=str(pre_regime or ""),
            btc_bias=str(btc_bias or "neutral"),
            predictive_pre=pre_d,
            ob_met=ob_met,
            scanner_status="evaluated",
        )
        live_allow_bridge = False
        try:
            from core.ml.pipeline_context import attach_finalized_context

            bridge_snap = {
                "pair": pair,
                "regime": str(pre_regime or ""),
                "btc_bias": str(btc_bias or "neutral"),
                "predictive_pre": pre_d,
                "spread_pct": float(ob_met.spread_pct) if ob_met.valid else 0.0,
                # H10 (22 Sep 2026): final_allow tidak di-set oleh modul manapun
                # pada tahap ini -> attach_finalized_context selalu membaca None
                # -> live_allow=False -> commit diblokir untuk SEMUA kandidat.
                # Paper mode: speculative gate sudah approve, set final_allow=True.
                "final_allow": True,
                "shadow_eligible": True,
            }
            attach_finalized_context(bridge_snap, policy_pass=True)
            live_allow_bridge = bool(bridge_snap.get("live_allow"))
        except Exception:
            pass
        shadow_exploratory_enqueue(
            engine,
            pair=pair,
            price=float(current_price_quote or 0),
            regime=str(pre_regime or ""),
            btc_bias=str(btc_bias or "neutral"),
            predictive_pre=pre_d,
            ob_met=ob_met,
            live_reject_reason="",
            live_allow=live_allow_bridge,
            stage="predictive",
            force_greenlight=float(pre_d.get("predictive_confidence") or 0) >= 0.48
            and float(pre_d.get("trap_probability") or 1) < 0.45,
        )
    except Exception:
        log.debug("[%s] shadow enqueue failed", pair, exc_info=True)

    if pre_pred.get("hard_veto"):
        log.info(
            "[PREDICTIVE_PRE_VETO] pair=%s reason=%s trap=%.3f exec_q=%.3f",
            pair,
            pre_pred.get("hard_veto_reason"),
            float(pre_pred.get("trap_probability", 0) or 0),
            float(pre_pred.get("execution_quality_prediction", 0) or 0),
        )
        append_prediction_event(
            {
                "pair": pair,
                "regime": pre_regime,
                "decision": "pre_veto",
                "predictive_confidence": pre_pred.get("predictive_confidence"),
                "combined_confidence": pre_pred.get("combined_entry_confidence"),
                "tag": str(pre_pred.get("hard_veto_reason") or ""),
            }
        )
        try:
            observe_pair_session(
                pair,
                spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                atr_pct=float(rd_detail.atr_pct) if rd_detail else 0.02,
                trap_score=float(pre_pred.get("trap_probability", 0) or 0),
            )
        except Exception:
            pass
        try:
            from core.behavior.pair_personality import record_predictive_veto

            record_predictive_veto(pair, True)
        except Exception:
            pass
        _maybe_record_missed(
            pair=pair,
            reason=f"predictive_pre_veto:{pre_pred.get('hard_veto_reason') or ''}",
            price_quote=current_price_quote,
            predictive_pre=dict(pre_pred),
            btc_ctx=str(btc_bias or ""),
            spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
            regime=str(pre_regime or ""),
        )
        # enqueue_shadow_exploration dihapus: shadow_lab sudah dihapus di H72 (selalu ImportError yang ditelan).
        return

    if ob_met.valid and not is_stablecoin_fx:
        liq_pass = bool(pre_pred.get("liquidity_pass")) or float(
            pre_pred.get("liquidity_score", 0) or 0
        ) >= 0.55
        spread_bad, lim_pct, _ = spread_exceeds_limit(
            float(ob_met.spread_pct),
            pair,
            equity_quote=equity_quote,
            predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else None,
            liquidity_pass=liq_pass,
        )
        try:
            from core.ops.overnight_safety import overnight_spread_mult_for_pair

            lim_pct = lim_pct * overnight_spread_mult_for_pair(pair)
            spread_bad = float(ob_met.spread_pct) > lim_pct
        except Exception:
            pass
        if spread_bad:
            log.info(
                "[%s] SKIP — adaptive spread %.3f%% > limit %.3f%%",
                pair,
                float(ob_met.spread_pct),
                lim_pct,
            )
            try:
                from core.execution.governance_trace import record_execution_decision

                record_execution_decision(
                    engine,
                    pair,
                    status="BLOCKED",
                    reason="spread_limit",
                    dominant_penalty="spread",
                    spread_pct=float(ob_met.spread_pct),
                    spread_limit_pct=float(lim_pct),
                )
            except Exception:
                pass
            _maybe_record_missed(
                pair=pair,
                reason="spread_limit",
                price_quote=current_price_quote,
                predictive_pre=dict(pre_pred),
                btc_ctx=str(btc_bias or ""),
                spread_pct=float(ob_met.spread_pct),
                regime=str(pre_regime or ""),
            )
            return

    bh_snap: dict = {}
    try:
        from core.behavior import tick_behavior_cycle
        from core.behavior.pair_personality import record_predictive_veto

        bh_snap = dict(
            tick_behavior_cycle(
                pair=pair,
                ob_met=ob_met,
                predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else {},
                rd_detail=rd_detail,
            )
            or {}
        )
        pers_map = dict(getattr(engine, "_behavior_personality_by_pair", {}) or {})
        tag = bh_snap.get("personality_tag")
        if tag:
            pers_map[pair] = str(tag)
        setattr(engine, "_behavior_personality_by_pair", pers_map)
        setattr(engine, "_behavior_last_tick", bh_snap)
        record_predictive_veto(pair, bool((pre_pred or {}).get("hard_veto")))
    except Exception:
        log.debug("[%s] behavior telemetry tick skipped", pair, exc_info=True)

    personality_for_liq = str(bh_snap.get("personality_tag") or "")

    ob_ok_infra, ob_reason_infra = check_entry_conditions(
        pair,
        metrics=ob_met,
        predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else None,
        equity_quote=float(equity_quote or 0),
        personality_tag=personality_for_liq,
    )
    if not ob_ok_infra:
        log.info(f"[{pair}] SKIP — orderbook (pre-signal): {ob_reason_infra}")
        _maybe_record_missed(
            pair=pair,
            reason=f"orderbook:{ob_reason_infra}",
            price_quote=current_price_quote,
            predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else None,
            btc_ctx=str(btc_bias or ""),
            spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
            regime=str(pre_regime or ""),
        )
        return

    # ── 5.75 Unified decision pipeline (MCE once, fusion, early reject) ──
    eff = effective_exposure_count(risk=risk, engine=engine)

    # ── Early volume spike detection — BEFORE decision pipeline ───────
    _vol_spike_override = False
    try:
        from strategy import _detect_early_momentum
        _em = _detect_early_momentum(df_primary)
        if _em.get("detected"):
            _vol_spike_override = True
            log.info(
                "[%s] ⚡ pre-pipeline spike: vol=%.1fx strength=%.2f rsi=%.1f → edge gate relaxed",
                pair, _em.get("vol_ratio", 0), _em.get("strength", 0), _em.get("rsi", 0),
            )
    except Exception:
        pass

    decision_trace: dict = {}
    try:
        from core.intelligence.decision_pipeline import run_decision_pipeline

        _pm("scoring")
        _sg_t0 = time.time()
        decision_trace = run_decision_pipeline(
            pair=pair,
            df_primary=df_primary,
            df_trend=df_trend,
            ob_met=ob_met,
            predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else {},
            regime=str(pre_regime or ""),
            btc_bias=str(btc_bias or "neutral"),
            risk=risk,
            engine=engine,
            rd_detail=rd_detail,
            effective_open=eff,
            volume_spike_override=_vol_spike_override,
        )
        dt_cache = getattr(engine, "_decision_by_pair", None)
        if not isinstance(dt_cache, dict):
            dt_cache = {}
            setattr(engine, "_decision_by_pair", dt_cache)
        dt_cache[pair] = decision_trace
        setattr(engine, "_last_decision_trace", decision_trace)
        _sg_pipe_ms = (time.time() - _sg_t0) * 1000.0
    except Exception:
        log.exception("[%s] decision pipeline failed", pair)
        return

    _sg_live_ms = (time.time() - _sg_t0) * 1000.0 - _sg_pipe_ms
    _snap_t0 = time.time()
    # Blok 'enqueue_pipeline_snapshot' dihapus (3 Okt 2026). core/ml/shadow_lab.py
    # sudah dihapus di H72 (27 Sep), sehingga impor di awal blok lama SELALU gagal dan
    # seluruh isinya tidak pernah jalan: enrich_decision_trace_for_live,
    # audit_live_entry_score, authorize_live_execution, enqueue_pipeline_snapshot, dan
    # hook core.experiments.on_candidate_evaluated. Satu-satunya efek yang tersisa
    # hanyalah WARNING 'enqueue_pipeline_snapshot failed' tiap pair. Perilaku sengaja
    # DIPERTAHANKAN sama (blok mati dibuang, bukan dihidupkan).

    # Blok snapshot sudah dibuang, jadi kedua durasi selalu 0. Baris SNAPCUT
    # dipertahankan supaya format log lama tetap ada.
    _onc_ms = 0.0
    log.info("[SNAPCUT] pair=%s enqueue_ms=%.0f on_candidate_ms=%.0f",
             pair, 0.0, _onc_ms)
    _sg_snap_ms = (time.time() - _sg_t0) * 1000.0 - _sg_pipe_ms - _sg_live_ms
    if not decision_trace.get("proceed_to_signal"):
        if strategy_gates_active(engine):
            try:
                from core.ml.full_ml_experiment import try_full_ml_unrestricted_probe

                decision_trace = try_full_ml_unrestricted_probe(
                    decision_trace,
                    engine=engine,
                    risk=risk,
                    predictive_pre=dict(pre_pred) if isinstance(pre_pred, dict) else {},
                )
                if isinstance(dt_cache, dict):
                    dt_cache[pair] = decision_trace
                if decision_trace.get("full_ml_unrestricted_salvage"):
                    log.warning(
                        "[%s] FULL_ML unrestricted salvage layer=%s reason=%s prob=%.3f",
                        pair,
                        decision_trace.get("salvaged_from_layer"),
                        decision_trace.get("salvaged_from_reason"),
                        float(decision_trace.get("full_ml_probability") or 0),
                    )
            except Exception:
                log.debug("[%s] full_ml unrestricted probe skipped", pair, exc_info=True)

        _sg_probe_ms = (
            (time.time() - _sg_t0) * 1000.0 - _sg_pipe_ms - _sg_live_ms - _sg_snap_ms
        )
        if not decision_trace.get("proceed_to_signal"):
            reason = str(decision_trace.get("reject_reason") or "pipeline_reject")
            try:
                from core.ops.live_monitoring import bump

                bump(engine, "pipeline_reject")
                layer = str(decision_trace.get("reject_layer") or "").lower()
                if "governance" in layer or "exposure" in layer or "risk" in layer:
                    bump(engine, "governance_reject")
            except Exception:
                pass
            try:
                from core.execution.governance_trace import record_execution_decision

                record_execution_decision(
                    engine,
                    pair,
                    status="BLOCKED",
                    reason=reason,
                    dominant_penalty=str(decision_trace.get("reject_layer") or ""),
                    mce_state=str(decision_trace.get("structure_state") or ""),
                    continuation_score=float(decision_trace.get("structure_score") or 0),
                )
            except Exception:
                pass
            _maybe_record_missed(
                pair=pair,
                reason=f"decision_pipeline:{reason}",
                price_quote=current_price_quote,
                predictive_pre=dict(pre_pred),
                btc_ctx=str(btc_bias or ""),
                ml_score=float(decision_trace.get("final_edge_score") or 0) or None,
                spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                regime=str(pre_regime or ""),
            )
            try:
                from core.analytics.missed_edge_tracker import record_defensive_veto

                if current_price_quote and current_price_quote > 0:
                    record_defensive_veto(
                        pair=pair,
                        veto_reason=reason,
                        price=float(current_price_quote),
                        final_edge=float(decision_trace.get("final_edge_score") or 0),
                        predictive_confidence=float(
                            decision_trace.get("predictive_confidence")
                            or pre_pred.get("predictive_confidence")
                            or 0
                        ),
                        structure_penalty=float(decision_trace.get("structure_penalty") or 0),
                        expansion_state=str(decision_trace.get("expansion_state") or ""),
                    )
            except Exception:
                pass
            return

    if isinstance(pre_pred, dict):
        pre_pred["final_edge_score"] = decision_trace.get("final_edge_score")
        pre_pred["calibrated_confidence"] = decision_trace.get("calibrated_confidence")
        pre_pred["trade_grade"] = decision_trace.get("trade_grade")

    # ── 6. Strategy signal construction (edge pre-validated by pipeline) ──
    streak = float(getattr(risk.state, "consecutive_losses", 0) or 0)
    try:
        log.info(
            "[SIGGEN_BREAKDOWN] pair=%s pipe_ms=%.0f live_ms=%.0f snap_ms=%.0f "
            "probe_ms=%.0f other_ms=%.0f",
            pair,
            _sg_pipe_ms,
            _sg_live_ms,
            _sg_snap_ms,
            locals().get("_sg_probe_ms", 0.0),
            max(0.0, (time.time() - _sg_t0) * 1000.0
                - _sg_pipe_ms - _sg_live_ms - _sg_snap_ms
                - locals().get("_sg_probe_ms", 0.0)),
        )
    except Exception:
        pass
    _pm("signal_generation")
    signal = generate_signal(
        pair,
        df_primary,
        df_trend,
        btc_bias,
        current_price_quote=current_price_quote,
        df_daily=df_daily,
        loss_streak_for_floor=streak,
        predictive_pre=pre_pred,
        ob_metrics=ob_met,
        decision_context=decision_trace,
    )

    # ── 6.1 Audit snapshot: simpan skor keputusan ke Signal ─────────────
    # (RUSAK-1 dari paket Hermes, 2026-09-16 — diterima)
    # Skor ini dihitung lalu hilang saat trade ditutup, sehingga mustahil
    # menguji apakah skor tinggi benar-benar memprediksi trade bagus.
    # Disalin ke Signal -> Position -> TradeRecord agar riwayat bisa
    # disegmentasi berdasarkan kualitas keputusan, bukan cuma hasil.
    # Murni menulis data — tidak mengubah satu pun keputusan.
    if signal is not None and isinstance(decision_trace, dict):
        try:
            _dt = decision_trace

            def _num(key: str, default: float = 0.0) -> float:
                v = _dt.get(key)
                try:
                    return float(v) if v is not None else default
                except (TypeError, ValueError):
                    return default

            signal.final_edge_score = _num("final_edge_score")
            signal.calibrated_confidence = _num("calibrated_confidence")
            signal.trap_probability = _num(
                "trap_probability",
                float(getattr(ob_met, "trap_probability", 0) or 0)
                if ob_met is not None
                else 0.0,
            )
            signal.structure_score = _num("structure_score")
            signal.memory_adjustment = _num("memory_adjustment")
            if not signal.continuation_quality:
                signal.continuation_quality = _num("continuation_quality")
            if not signal.regime_strength:
                signal.regime_strength = int(_num("regime_strength"))
            log.debug(
                "[%s] audit snapshot edge=%.4f cal=%.4f structure=%.4f",
                pair,
                signal.final_edge_score,
                signal.calibrated_confidence,
                signal.structure_score,
            )
        except Exception:
            log.debug("[%s] audit snapshot skipped", pair, exc_info=True)

    # ══ JURNAL: DI DEPAN GERBANG (28 Sep 2026) ═════════════════════════
    #
    # Titik ini adalah saat kandidat sudah DINILAI PENUH — final_edge_score,
    # kalibrasi, struktur, trap semuanya terisi — tapi BELUM dihadapkan ke
    # satu pun gerbang penolak.
    #
    # KENAPA PINDAH KE SINI. Pencatatan sebelumnya ada di ujung fungsi,
    # sesudah semua gerbang. Jadi hanya kandidat yang LOLOS SEGALANYA yang
    # tercatat. Saat pasar bearish gerbang menolak semuanya, dan jurnal
    # berhenti bertambah walau bot punya slot dan kas.
    #
    # Artinya kita buta persis ketika pertanyaannya paling berharga:
    # "apakah menolak semua kandidat itu keputusan yang benar?"
    # Tanpa catatan, kandidat yang ditolak tidak pernah dilabeli, jadi
    # tidak pernah diukur, jadi gerbang tidak pernah bisa dinilai benar
    # atau salah. Ia hanya bisa dipercaya.
    #
    # Sekarang SETIAP kandidat yang dinilai akan dicatat, lalu pelabel
    # kontrafaktual memberinya hasil nyata — diambil atau tidak.
    #
    # Blok pencatatan di ujung fungsi otomatis jadi no-op setelah ini,
    # karena penjaganya memeriksa signal.candidate_id yang kita isi di sini.
    # Murni pencatatan: tidak ada return, tidak ada objek yang diubah selain
    # penanda ID. Volume tulis dijaga dedup_key.
    try:
        from core.ai_journal import get_ai_journal

        _aj0 = get_ai_journal()
        if _aj0.enabled and not getattr(signal, "candidate_id", ""):
            from core.ai_journal.score_source import (
                build_pre_entry_features,
                collect_bot_scores,
            )

            _cid0 = uuid.uuid4().hex[:16]
            _sc0, _sr0 = collect_bot_scores(signal, decision_trace, post_pred)
            _aj0.on_candidate(
                candidate_id=_cid0,
                pair=pair,
                direction=str(getattr(signal, "direction", "") or ""),
                features=build_pre_entry_features(decision_trace, post_pred, signal),
                bot_scores=_sc0,
                score_source=_sr0,
                # 'dinilai' — lebih awal dari 'dievaluasi'. Di titik ini kita
                # belum tahu apakah ia akan lolos gerbang, apalagi jadi posisi.
                decision="dinilai",
                entry=getattr(signal, "entry", None),
                sl=getattr(signal, "sl", None),
                tp=getattr(signal, "tp", None),
                strategy_name=str(getattr(signal, "strategy_name", "") or ""),
                regime=pre_regime,
                gate_rejected_at=str(getattr(signal, "entry_gate", "") or ""),
            )
            try:
                signal.candidate_id = _cid0
            except Exception:
                pass
    except Exception:
        log.debug("[%s] ai_journal pra-gerbang dilewati", pair, exc_info=True)

    if signal is None:
        ea = get_last_entry_analysis()
        _maybe_record_missed(
            pair=pair,
            reason=str((ea or {}).get("reason") or "generate_signal_none"),
            price_quote=current_price_quote,
            predictive_pre=dict(pre_pred),
            btc_ctx=str(
                (
                    (get_last_btc_context() or {}).get("context_mode")
                    or btc_bias
                    or ""
                )
            ),
            ml_score=float((ea or {}).get("final_score") or 0) or None,
            conviction=float((ea or {}).get("conviction_score") or 0) or None,
            spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
            regime=str(pre_regime or ""),
        )
        # Grid fallback in SIDEWAYS
        if getattr(config, "GRID_ENABLED", True):
            from core.analysis.regime_detector import detect_regime as _dr

            if _dr(df_trend) == "SIDEWAYS":
                _try_grid(pair, df_primary, engine, risk, health)
        return

    # ── 6.5 Predictive full assessment (execution + exit quality BEFORE sizing) ──
    if bool(getattr(config, "PREDICTIVE_SINGLE_PASS_ENABLED", True)) and _pred_core is not None:
        post_pred = predictive_finalize_full(
            _pred_core,
            pair=pair,
            df_primary=df_primary,
            rd=rd_detail,
            ob=ob_met,
            signal=signal,
        )
    else:
        post_pred = assess_predictive_market_behavior(
            pair,
            df_primary,
            df_trend,
            rd_detail,
            ob_met,
            tick_dict,
            btc_bias,
            signal=signal,
            phase="full",
            equity_quote=equity_quote,
        )
    setattr(
        engine,
        "_predictive_dashboard",
        {"last_pair": pair, "pre": pre_pred, "full": post_pred},
    )
    if not post_pred.get("allow_entry", True):
        _consensus_post_allow = False
        try:
            from core.intelligence.consensus_engine import consensus_mode_enabled

            if consensus_mode_enabled() and bool(decision_trace.get("consensus_pass")):
                _consensus_post_allow = True
                log.info(
                    "[%s] predictive allow_entry=false overridden by consensus=%.1f",
                    pair,
                    float(decision_trace.get("consensus_score") or 0),
                )
        except Exception:
            pass
        if not _consensus_post_allow:
            if decision_trace.get("full_ml_unrestricted_salvage") or decision_trace.get("full_ml_lane"):
                log.info(
                    "[%s] predictive post bypass for FULL_ML lane prob=%.3f",
                    pair,
                    float(decision_trace.get("full_ml_probability") or 0),
                )
            else:
                log.info(
                    "[PREDICTIVE_REJECT] pair=%s combined=%.3f pred=%.3f sig=%.3f reason=%s",
                    pair,
                    float(post_pred.get("combined_entry_confidence", 0) or 0),
                    float(post_pred.get("predictive_confidence", 0) or 0),
                    float(getattr(signal, "final_score", 0) or 0),
                    str(post_pred.get("hard_veto_reason") or "predictive_gate"),
                )
                append_prediction_event(
                    {
                        "pair": pair,
                        "regime": pre_regime,
                        "strategy": str(getattr(signal, "strategy_name", "") or ""),
                        "decision": "reject_post_signal",
                        "predictive_confidence": post_pred.get("predictive_confidence"),
                        "combined_confidence": post_pred.get("combined_entry_confidence"),
                        "signal_final_score": getattr(signal, "final_score", None),
                        "tag": str(post_pred.get("hard_veto_reason") or ""),
                    }
                )
                try:
                    observe_pair_session(
                        pair,
                        spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                        atr_pct=float(rd_detail.atr_pct) if rd_detail else 0.02,
                        trap_score=float(post_pred.get("trap_probability", 0) or 0),
                    )
                except Exception:
                    pass
                _maybe_record_missed(
                    pair=pair,
                    reason=f"predictive_post_reject:{post_pred.get('hard_veto_reason') or 'predictive_gate'}",
                    price_quote=current_price_quote,
                    predictive_pre=dict(post_pred),
                    btc_ctx=str(btc_bias or ""),
                    ml_score=float(getattr(signal, "final_score", 0) or 0),
                    spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                    regime=str(pre_regime or ""),
                )
                return

    # ── 6.75 Execution gate (sole qualification for live entry) ──
    try:
        from core.intelligence.decision_pipeline import evaluate_execution_gate

        decision_trace = evaluate_execution_gate(
            decision_trace,
            signal=signal,
            risk=risk,
            engine=engine,
            post_pred=dict(post_pred) if isinstance(post_pred, dict) else {},
            effective_open=eff,
        )
        dt_cache = getattr(engine, "_decision_by_pair", None)
        if isinstance(dt_cache, dict):
            dt_cache[pair] = decision_trace
        setattr(engine, "_last_decision_trace", decision_trace)
        if strategy_gates_active(engine):
            from core.ml.live_bridge import authorize_live_execution

            decision_trace = authorize_live_execution(
                decision_trace,
                engine=engine,
                post_pred=dict(post_pred) if isinstance(post_pred, dict) else {},
                risk=risk,
            )
            if isinstance(dt_cache, dict):
                dt_cache[pair] = decision_trace
    except Exception:
        log.exception("[%s] execution gate failed", pair)
        return

    live_approved = bool(decision_trace.get("live_allow")) if strategy_gates_active(engine) else False
    exec_ok = bool(decision_trace.get("execution_allowed")) or live_approved
    if not exec_ok:
        reason = str(decision_trace.get("reject_reason") or "execution_gate")
        if live_approved is False and strategy_gates_active(engine):
            reason = str(
                decision_trace.get("live_bridge_reason")
                or decision_trace.get("live_score_block_detail")
                or reason
            )
        try:
            from core.intelligence.execution_gate_forensic import attach_execution_gate_forensic

            decision_trace = attach_execution_gate_forensic(decision_trace)
            if isinstance(dt_cache, dict):
                dt_cache[pair] = decision_trace
        except Exception:
            pass
        log.info(
            "[%s] execution_blocked reason=%s final_edge=%.3f required=%.3f grade=%s "
            "live_allow=%s live_score=%.2f",
            pair,
            reason,
            float(decision_trace.get("final_edge_score") or 0),
            float(decision_trace.get("required_edge") or 0),
            decision_trace.get("trade_grade"),
            decision_trace.get("live_allow"),
            float(decision_trace.get("final_live_score") or 0),
        )
        if strategy_gates_active(engine):
            try:
                from core.ops.live_monitoring import log_execution_blocked

                log_execution_blocked(
                    engine,
                    pair=pair,
                    reason=reason,
                    live_allow=bool(decision_trace.get("live_allow")),
                    live_score=float(decision_trace.get("final_live_score") or 0),
                )
            except Exception:
                pass
        _maybe_record_missed(
            pair=pair,
            reason=f"execution_gate:{reason}",
            price_quote=current_price_quote,
            predictive_pre=dict(post_pred),
            btc_ctx=str(btc_bias or ""),
            ml_score=float(decision_trace.get("final_edge_score") or 0),
            spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
            regime=str(pre_regime or ""),
        )
        return

    # Forensic experiment entry gate (consensus+volatile block, trend-only A/B arm).
    if strategy_gates_active(engine) and not decision_trace.get("full_ml_lane"):
        try:
            from core.ops.forensic_experiment import check_live_entry_allowed

            _strat = str(getattr(signal, "strategy_name", "") or "")
            _reg = str(pre_regime or decision_trace.get("regime") or getattr(signal, "regime", "") or "")
            _ok_exp, _exp_reason, _exp_arm = check_live_entry_allowed(_strat, _reg, path="live_execute")
            if not _ok_exp:
                log.info("[%s] forensic_experiment_block reason=%s arm=%s", pair, _exp_reason, _exp_arm)
                _maybe_record_missed(
                    pair=pair,
                    reason=_exp_reason,
                    price_quote=current_price_quote,
                    predictive_pre=dict(post_pred),
                    btc_ctx=str(btc_bias or ""),
                    ml_score=float(decision_trace.get("final_edge_score") or 0),
                    spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                    regime=_reg,
                )
                return
            setattr(signal, "_experiment_arm", _exp_arm)
        except Exception:
            log.debug("[%s] forensic_experiment gate skipped", pair, exc_info=True)

    fs = float(decision_trace.get("final_edge_score") or getattr(signal, "final_score", 0) or 0)
    signal.final_score = fs
    edge_mult = float(decision_trace.get("edge_size_multiplier") or 1.0)
    signal.trade_grade = str(decision_trace.get("trade_grade") or getattr(signal, "trade_grade", "") or "")

    # Carry ONLY drawdown/streak compression into the live allocator.
    # edge_mult (adaptive tier/BTC sizing) is intentionally excluded here because
    # confidence_weighted_allocation() already applies BTC-bias and score multipliers
    # independently. Stacking edge_mult on top causes double-compression (e.g. 0.55×0.12
    # = 6.6% of base → dust positions as small as small USDT dust on equity equity).
    # edge_mult is preserved on signal for paper path (risk.position_size) which does NOT
    # call confidence_weighted_allocation.
    signal._edge_size_mult = edge_mult  # preserve for paper/debug without double-applying
    try:
        signal.risk_compression_mult = position_size_compression_multiplier(risk)
    except Exception:
        signal.risk_compression_mult = 1.0

    signal.trap_at_entry = float(post_pred.get("trap_probability", 0) or 0)
    signal.exec_quality_at_entry = float(
        post_pred.get("execution_quality_prediction", 0) or 0
    )
    signal.spread_at_entry = float(ob_met.spread_pct) if ob_met.valid else 0.0
    signal.direction_bias = str(post_pred.get("direction_bias", "") or "")
    snap = decision_trace.get("structure_snapshot") or {}
    cex_snap = snap.get("cex") or {}
    signal.continuation_exhausted = bool(
        cex_snap.get("blocked") or float(cex_snap.get("penalty", 0) or 0) > 0
    )
    try:
        if float(getattr(signal, "adx_at_entry", 0) or 0) <= 0 and rd_detail is not None:
            signal.adx_at_entry = float(getattr(rd_detail, "adx", 0) or 0)
        if float(getattr(signal, "rsi_at_entry", 0) or 0) <= 0 and _vol_spike_override:
            signal.rsi_at_entry = float(_em.get("rsi", 0) or 0)
        # ── Volatilitas ke jurnal (27 Sep 2026) ───────────────────────
        # Hermes punya cabang stop adaptif yang sudah jadi, tapi MATI:
        # ia membaca rentang14h_pct/atr_pct dari jurnal, dan kedua kunci
        # itu muncul NOL kali dari 30.635 kandidat. Akibatnya setiap
        # keputusan jatuh ke fallback 3% yang di-hardcode — dan sapu pita
        # mengukur 3% sebagai stop TERBURUK (di dalam derau normal kripto;
        # posisi terbunuh sebelum tren sempat berkembang).
        #
        # NAMA SENGAJA 'atr_frac', BUKAN 'atr_pct'.
        # rd_detail.atr_pct adalah PECAHAN (entry_conviction membandingkannya
        # dengan 0.025), sementara asym_guard menghitung atr_pct sebagai
        # PERSEN (atr/entry*100). Dua konvensi hidup berdampingan di repo ini,
        # dan hard_stop_classifier bahkan menebak satuannya lewat
        # 'if atr_pct > 0.5'. Nama yang eksplisit memutus rantai tebakan itu:
        # kalau ini diperlakukan sebagai persen, stop jadi 0,5% dan itu jauh
        # lebih merusak daripada 3%.
        if float(getattr(signal, "atr_frac", 0) or 0) <= 0 and rd_detail is not None:
            _atr_f = float(getattr(rd_detail, "atr_pct", 0) or 0)
            if 0.0 < _atr_f < 1.0:          # sanity: pecahan, bukan persen
                signal.atr_frac = _atr_f
    except Exception:
        pass

    log.info(
        "[%s] execution_qualified=true grade=%s final_edge=%.3f conf=%.3f tier=%s size_mult=%.2f",
        pair,
        decision_trace.get("trade_grade"),
        fs,
        float(decision_trace.get("execution_confidence") or 0),
        decision_trace.get("execution_tier") or "?",
        edge_mult,
    )
    try:
        from core.ops.live_monitoring import log_paper_qualified, log_signal_qualified

        if strategy_gates_active(engine):
            log_signal_qualified(
                engine,
                pair=pair,
                grade=str(decision_trace.get("trade_grade") or ""),
                final_edge=fs,
                tier=str(decision_trace.get("execution_tier") or "?"),
                live_allow=bool(decision_trace.get("live_allow")),
                live_score=float(decision_trace.get("final_live_score") or 0),
            )
        else:
            log_paper_qualified(
                engine,
                pair=pair,
                confidence=float(decision_trace.get("execution_confidence") or 0),
                edge=fs,
                policy=str(
                    decision_trace.get("policy_id")
                    or decision_trace.get("strategy")
                    or getattr(signal, "strategy", "")
                    or "-"
                ),
            )
    except Exception:
        pass

    # H7 (22 Sep 2026): cek flag volatilitas ekstrem SEBELUM gate.
    # Kalau volatilitas ekstrem, pair sudah dievaluasi (visibilitas penuh)
    # tapi entry tidak di-commit (risiko dilindungi).
    if _mkt_vol_extreme:
        log.info(
            "[MKT_VOL GATE] %s — entry diblokir (volatilitas ekstrem: %s)",
            pair, _mkt_vol_reason,
        )
        try:
            from core.analytics.gate_veto_ledger import record as _gv_record
            _gv_record(gate="MKT_VOL_EXTREME", pair=str(pair),
                       reason=str(_mkt_vol_reason))
        except Exception:
            pass
        return None

    # H36b (24 Sep 2026): Fear & Greed gate — blokir saat extreme greed
    if _fng_ctx and _fng_ctx.get("should_avoid"):
        log.info(
            "[FNG GATE] %s — extreme greed (%d %s) → entry diblokir",
            pair, _fng_ctx.get("fng_current", 0), _fng_ctx.get("fng_label", "?"),
        )
        try:
            from core.analytics.gate_veto_ledger import record as _gv_record
            _gv_record(gate="FNG_EXTREME_GREED", pair=str(pair),
                       reason="fng=%d %s" % (_fng_ctx.get("fng_current", 0), _fng_ctx.get("fng_label", "?")))
        except Exception:
            pass
        return None

    _stoch_detail = None
    try:
        from core.experiments.stoch_entry_gate import should_allow_entry as _sae
        # PERBAIKAN-J2 (19 Sep 2026): gate stoch pakai candle HARIAN.
        # Pemilik: "gunakan time ytd, hitungannya hari" -> konsisten
        # dgn time exit yang sudah dimatikan. Di 1h %K selalu 75-94
        # (overbought) shg gate tak pernah lolos; di 1d %K turun ke
        # 43-63 dan SOL memberi sinyal nyata (breakout 10d + vol 2,1x).
        _stoch_tf = str(getattr(config, "STOCH_GATE_TIMEFRAME", "1d") or "1d")
        _stoch_ok, _stoch_detail = _sae(str(pair), _stoch_tf)
        if not _stoch_ok:
            try:
                from core.ops.live_monitoring import bump as _bump2
                _bump2(engine, "stoch_gate_reject")
            except Exception:
                pass
            try:
                from core.analytics.missed_edge_tracker import _maybe_record_missed as _rec
            except Exception:
                _rec = None
            try:
                log.info(
                    "[%s] SKIP — STOCHASTIC GATE: %s (%%K=%s %%D=%s mode=%s)",
                    pair,
                    (_stoch_detail or {}).get("reason", "tanpa titik merah"),
                    (_stoch_detail or {}).get("k"),
                    (_stoch_detail or {}).get("d"),
                    (_stoch_detail or {}).get("mode"),
                )
            except Exception:
                pass

            _breakout_ok = False
            _breakout_detail = None
            try:
                from core.experiments.breakout_gate import check_breakout as _cbo
                _breakout_tf = str(getattr(config, "STOCH_GATE_TIMEFRAME", "1d") or "1d")
                # Ambil df_primary yang sudah di-fetch
                _df_for_breakout = None
                try:
                    _df_for_breakout = df_primary  # sudah ada dari blok candle data
                except Exception:
                    pass
                if _df_for_breakout is not None and len(_df_for_breakout) > 25:
                    _breakout_ok, _breakout_detail = _cbo(str(pair), _df_for_breakout, _breakout_tf)
            except Exception as _bo_exc:
                log.debug("[%s] breakout gate error (fail-open): %s", pair, _bo_exc)

            if _breakout_ok:
                log.info(
                    "[%s] BREAKOUT GATE lolos: %s",
                    pair,
                    (_breakout_detail or {}).get("reason", ""),
                )
                try:
                    if isinstance(_breakout_detail, dict):
                        decision_trace["breakout_gate"] = _breakout_detail
                    setattr(signal, "entry_gate", "breakout")
                except Exception:
                    pass
                # JANGAN return None — lanjut ke gate berikutnya
            else:
                if _breakout_detail:
                    log.info(
                        "[%s] BREAKOUT GATE tolak: %s",
                        pair,
                        (_breakout_detail or {}).get("reason", ""),
                    )
                return None

        if isinstance(_stoch_detail, dict):
            try:
                decision_trace["stoch_gate"] = _stoch_detail
            except Exception:
                pass
            # ── PATCH 44: simpan gate yang MENGIZINKAN ke signal.
            # Nilai dari should_allow_entry(): "stoch" | "oversold_reversal"
            # | "both" | "stoch+breakout_bypass". Supaya alpha masing-masing
            # gate bisa diukur dari trade history.
            try:
                _gname = str((_stoch_detail or {}).get("gate") or "")
                # H8 (22 Sep 2026): "disabled" dihapus dari filter.
                # Sebelumnya entry_gate kosong saat STOCH_GATE_ENABLED=0
                # karena "disabled" difilter bersama "observe_only".
                # "disabled" adalah informasi berharga — menandakan trade
                # masuk tanpa gate stoch (mode momentum).
                if _gname and _gname not in ("observe_only",):
                    setattr(signal, "entry_gate", _gname)
                    # H13 (22 Sep 2026): log permanen — satu baris per pair
                    log.info("[ENTRY_GATE] pair=%s gate=%s", pair, _gname)
            except Exception:
                pass
    except ImportError:
        pass
    except Exception as _stoch_exc:
        # FAIL-OPEN: gate bermasalah -> jangan halangi bot
        try:
            log.debug("[%s] stoch gate error, lanjut (fail-open): %s", pair, _stoch_exc)
        except Exception:
            pass
    # ══ akhir STOCHASTIC ENTRY GATE ═══════════════════════════════════

    # ══ GERBANG TESIS — Marcus #3 (2026-09-21) ════════════════════════
    # "Fundamental memberi TESIS. Chart hanya KONFIRMASI dan timing."
    #
    # Semua gerbang di atas titik ini adalah alat KONFIRMASI — chart yang
    # terlihat benar. Yang tidak pernah ada: alasan kenapa harga HARUS
    # bergerak. Gerbang ini menyediakannya dari funding rate, yaitu
    # ketidakseimbangan supply-demand yang nyata dan bukan turunan harga.
    #
    # Long padat (funding tinggi) = semua sudah long dan membayar mahal
    # untuk bertahan = tesis long buruk, berapa pun bagusnya chart.
    #
    # Ditempatkan SETELAH gerbang teknikal supaya urutan Marcus terjaga:
    # kandidat harus lolos konfirmasi dulu, lalu ditanya "apa tesisnya?".
    # FAIL-OPEN, default MATI, dan SETIAP penolakan dicatat ke
    # data/analytics/thesis_gate.jsonl — pelajaran dari gerbang stochastic
    # yang menolak 43x/24 jam tanpa meninggalkan satu jejak pun.
    try:
        from core.analysis.thesis_gate import should_allow_entry as _thesis_gate

        _th_ok, _th_detail = _thesis_gate(str(pair), "long")
        if isinstance(_th_detail, dict):
            try:
                decision_trace["thesis_gate"] = _th_detail
            except Exception:
                pass
        if not _th_ok:
            try:
                from core.ops.live_monitoring import bump as _bump3

                _bump3(engine, "thesis_gate_reject")
            except Exception:
                pass
            log.info(
                "[%s] SKIP — GERBANG TESIS: %s (funding=%s%%/8j)",
                pair,
                (_th_detail or {}).get("reason", "tesis tidak ada"),
                (_th_detail or {}).get("funding_pct_8h"),
            )
            return None
    except ImportError:
        pass
    except Exception as _th_exc:
        try:
            log.debug("[%s] gerbang tesis error, lanjut (fail-open): %s", pair, _th_exc)
        except Exception:
            pass
    # ══ akhir GERBANG TESIS ════════════════════════════════════════════

    # ══ PEREKAM TESIS — ketidakseimbangan orderbook (2026-09-22) ══════
    # BUKAN gerbang. Tidak menolak apa pun. Hanya merekam.
    #
    # Funding sudah divonis TIDAK LAYAK sebagai tesis: dari 1.016
    # keputusan nyata, 84,8% duduk persis di baseline bursa, hanya 19
    # nilai unik, dan cuma 4 pair yang pernah negatif. Gerbang di atas
    # angka itu akan mengunci bot ke empat pair.
    #
    # Yang belum pernah diuji: imbalance orderbook (volume bid / volume
    # ask). Bot SUDAH mengambil orderbook tiap kandidat (~8ms) dan
    # `orderbook_analyzer` SUDAH menghitung rasionya — tapi angka itu
    # tidak pernah disimpan, jadi tidak pernah bisa divonis.
    #
    # Ini satu-satunya sinyal supply-demand non-turunan-harga yang
    # tersisa, dan ruang fitur turunan harga sudah habis (banyak hipotesis
    # diuji, NOL lolos). Kumpulkan dulu datanya; putuskan belakangan.
    #
    # Disiplin yang dipegang: TIDAK memasang gerbang sebelum diukur.
    # Dua gerbang terakhir dipasang tanpa pengukuran — stochastic RSI<40
    # membungkam bot 29 jam, gerbang tesis funding nol penolakan dari
    # 1.016 keputusan. Kali ini urutannya dibalik.
    try:
        from core.analysis.thesis_recorder import record as _thesis_record

        _ob_feat = _thesis_record(
            str(pair),
            funding=(_th_detail or {}).get("funding")
            if isinstance(locals().get("_th_detail"), dict)
            else None,
            extra={
                "grade": str(decision_trace.get("trade_grade") or ""),
                "entry_gate": str(getattr(signal, "entry_gate", "") or ""),
                "regime": str(decision_trace.get("regime") or ""),
            },
        )
        if _ob_feat:
            try:
                decision_trace["orderbook_thesis"] = _ob_feat
                # ditempel ke signal juga supaya ikut terbawa kalau
                # jalur commit menyalin atribut signal
                setattr(signal, "ob_imbalance", _ob_feat.get("ob_imbalance"))
            except Exception:
                pass
    except ImportError:
        pass
    except Exception as _obr_exc:
        try:
            log.debug("[%s] perekam tesis error, lanjut: %s", pair, _obr_exc)
        except Exception:
            pass
    # ══ akhir PEREKAM TESIS ════════════════════════════════════════════

    # ══ JURNAL DI TITIK EVALUASI (27 Sep 2026) ═════════════════════════
    #
    # Sebelumnya kandidat hanya tercatat kalau ia sampai ke commit. Itu
    # membuat bot BUTA tepat saat ia sedang sibuk: begitu buku penuh 8/8,
    # `adaptive_cycle_focus` menyetel skip_pair_screening=True, tidak ada
    # kandidat baru yang commit, dan jurnal menulis NOL baris. Terbukti:
    # proses yang sudah hidup 1,38 jam menulis nol kandidat, sementara
    # 30.635 baris lama berhenti di 25 Sep 18:46.
    #
    # Padahal justru saat buku penuh, pertanyaan "peluang apa yang saya
    # lewatkan?" paling berharga — dan hanya label kontrafaktual yang bisa
    # menjawabnya. Mencatat di sini membuat SETIAP kandidat yang dinilai
    # punya hasil terukur, entah ia jadi posisi atau tidak.
    #
    # candidate_id dibangkitkan DI SINI supaya satu kandidat = satu ID di
    # seluruh rantai: jurnal -> entry_funnel_aborts -> posisi -> outcome.
    # Pembungkus _commit_qualified_entry memakai ID ini kalau sudah ada.
    #
    # Murni pencatatan: tidak ada return, tidak ada objek yang diubah
    # selain penanda ID pada signal. Volume tulis dijaga oleh dedup_key.
    try:
        from core.ai_journal import get_ai_journal

        _aj = get_ai_journal()
        if _aj.enabled and not getattr(signal, "candidate_id", ""):
            from core.ai_journal.score_source import (
                build_pre_entry_features,
                collect_bot_scores,
            )

            _cid = uuid.uuid4().hex[:16]
            _scores, _srcs = collect_bot_scores(signal, decision_trace, post_pred)
            _aj.on_candidate(
                candidate_id=_cid,
                pair=pair,
                direction=str(getattr(signal, "direction", "") or ""),
                features=build_pre_entry_features(decision_trace, post_pred, signal),
                bot_scores=_scores,
                score_source=_srcs,
                # 'dievaluasi' — BUKAN 'commit_path'. Di titik ini kita belum
                # tahu apakah ia akan jadi posisi, dan menebaknya akan
                # mencemari setiap analisis yang memakai field ini.
                decision="dievaluasi",
                entry=getattr(signal, "entry", None),
                sl=getattr(signal, "sl", None),
                tp=getattr(signal, "tp", None),
                strategy_name=str(getattr(signal, "strategy_name", "") or ""),
                regime=pre_regime,
                gate_rejected_at=str(getattr(signal, "entry_gate", "") or ""),
            )
            try:
                signal.candidate_id = _cid
            except Exception:
                pass
    except Exception:
        log.debug("[%s] ai_journal evaluasi dilewati", pair, exc_info=True)

    # ── OBSERVASI SAJA: dinilai dan dicatat, TIDAK dieksekusi ─────────
    # Kandidatnya sudah masuk jurnal di atas, jadi pelabel kontrafaktual
    # tetap bisa menjawab "seandainya diambil, apa yang terjadi?" — itulah
    # yang membuat bot terus belajar meski bukunya penuh.
    #
    # Titik henti ini WAJIB berada sesudah pencatatan dan sebelum kedua
    # jalur commit. Tanpanya, melonggarkan gerbang risiko di langkah 3
    # berubah dari "boleh melihat" menjadi "boleh menembus batas eksposur".
    if _observasi_saja:
        if _should_log_skip(pair):
            log.info("[%s] OBSERVASI — dinilai & dicatat, entry ditahan "
                     "(buku penuh)", pair)
        return None

    if defer_commit:
        _pm("ranking")
        try:
            from core.intelligence.live_ranking_selector import build_entry_candidate

            return build_entry_candidate(
                pair=pair,
                signal=signal,
                decision_trace=decision_trace,
                post_pred=dict(post_pred) if isinstance(post_pred, dict) else {},
                pre_pred=dict(pre_pred) if isinstance(pre_pred, dict) else {},
                current_price_quote=float(current_price_quote or 0),
                pre_regime=str(pre_regime or ""),
                ob_met=ob_met,
                eff=eff,
                btc_bias=str(btc_bias or "neutral"),
            )
        except Exception:
            log.exception("[%s] build_entry_candidate failed", pair)
            return None

    _commit_qualified_entry(
        pair=pair,
        engine=engine,
        risk=risk,
        health=health,
        signal=signal,
        decision_trace=decision_trace,
        post_pred=post_pred,
        pre_regime=pre_regime,
        current_price_quote=current_price_quote,
        ob_met=ob_met,
        eff=eff,
    )


def _commit_qualified_entry(**kwargs) -> None:
    """
    Pembungkus instrumentasi (2026-08-08).

    Masalah yang dipecahkan: kandidat bisa lolos SEMUA gate tapi tidak ada
    posisi terbuka — penyempitan terjadi di tahap eksekusi
    dan tidak ada catatannya (jalur ini punya 13 titik `return` diam-diam).

    Cara kerja: hitung posisi sebelum/sesudah; kalau tidak bertambah, tulis
    alasannya (pesan log yang sempat terbit selama panggilan) ke
    data/analytics/entry_funnel_aborts.jsonl. Tanpa mengubah logika entry.

    KOREKSI 2026-09-16: catatan lama di sini berbunyi "penangkap log bersifat
    global — akurat karena jalur entry berjalan satu per satu". Asumsi itu
    TERNYATA SUDAH SALAH saat ditulis: screening berjalan paralel
    (PAIR_SCREEN_BATCH workers=3), sehingga 13,3% record abort memuat baris log
    pair lain. _EntryAbortCapture sekarang menyaring per thread ident.

    candidate_id dibangkitkan DI SINI, satu kali, lalu dialirkan ke dua arah:
    ke _impl (untuk jurnal AI) dan ke log_entry_abort (untuk catatan abort).
    Itu yang membuat kedua jalur bisa di-join. Kalau masing-masing membangkitkan
    sendiri, ID-nya berbeda dan join mustahil.
    """
    pair = str(kwargs.get("pair") or "")
    engine = kwargs.get("engine")
    # ID sudah dibangkitkan di titik EVALUASI (lihat _evaluate_pair_body).
    # Memakainya kembali di sini menjaga satu kandidat = satu ID di seluruh
    # rantai: jurnal -> entry_funnel_aborts -> posisi -> outcome. Kalau kita
    # membangkitkan ID baru, catatan abort dan jurnalnya jadi dua kandidat
    # berbeda, dan join di antara keduanya mustahil.
    _sig = kwargs.get("signal")
    candidate_id = str(getattr(_sig, "candidate_id", "") or "") or uuid.uuid4().hex[:16]
    kwargs.setdefault("candidate_id", candidate_id)
    candidate_id = str(kwargs.get("candidate_id") or candidate_id)

    def _n_pos() -> int:
        try:
            return len(getattr(engine, "open_positions", []) or [])
        except Exception:
            return -1

    before = _n_pos()
    capture = _EntryAbortCapture()
    log.addHandler(capture)
    try:
        return _commit_qualified_entry_impl(**kwargs)
    finally:
        log.removeHandler(capture)
        try:
            after = _n_pos()
            if before >= 0 and after <= before:
                from core.execution.entry_guards import log_entry_abort

                log_entry_abort(
                    pair,
                    candidate_id=candidate_id,
                    messages=capture.messages,
                    decision_trace=kwargs.get("decision_trace"),
                    price=kwargs.get("current_price_quote"),
                    regime=kwargs.get("pre_regime"),
                    eff=kwargs.get("eff"),
                )
        except Exception:
            log.debug("[%s] entry abort logging skipped", pair, exc_info=True)


class _EntryAbortCapture(logging.Handler):
    """
    Tangkap pesan log selama satu panggilan commit-entry (ringan, in-memory).

    DISARING PER-THREAD (perbaikan 2026-09-16). Handler ini dipasang ke logger
    bersama, sementara screening berjalan paralel (PAIR_SCREEN_BATCH workers=3).
    Versi lama menangkap SEMUA record dari thread mana pun, sehingga 13,3% dari
    24.441 record abort memuat baris log pair lain — mis. record pair=TRUMP/USDT
    berisi pesan [AR/USDT]. Analisis apa pun atas `messages` karena itu tercemar.

    Ditemukan Hermes, diverifikasi terhadap data. Saringan thread ident menutup
    ini tanpa mengubah perilaku trading sama sekali (ini murni instrumentasi).
    """

    def __init__(self) -> None:
        super().__init__(level=logging.DEBUG)
        self.messages: list[str] = []
        self._tid = threading.get_ident()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if getattr(record, "thread", None) != self._tid:
                return
            if len(self.messages) < 25:
                self.messages.append(f"{record.levelname}:{record.getMessage()}"[:300])
        except Exception:
            pass


def _commit_qualified_entry_impl(
    *,
    pair: str,
    engine,
    risk,
    health,
    signal,
    decision_trace: dict,
    post_pred,
    pre_regime: str,
    current_price_quote: float,
    ob_met,
    eff: int,
    candidate_id: str = "",
) -> None:
    """
    Open a position after full qualification (direct or ranked path).

    `candidate_id` dibangkitkan oleh pembungkus `_commit_qualified_entry` dan
    dialirkan ke sini semata sebagai kunci join ke catatan abort / jurnal AI.
    Tidak dipakai untuk keputusan apa pun. Default '' agar pemanggil lama aman.
    """

    # ── Jurnal AI (ADVISORY ONLY) — HARUS SEBELUM GERBANG OTAK ──
    #
    # KENAPA URUTANNYA BEGINI (27 Sep 2026, perbaikan kebuntuan melingkar):
    # Jurnal ini ditulis SESUDAH gerbang otak sejak 25 Sep. Akibatnya:
    #
    #   Hermes hanya melihat kandidat dari data/ai_journal/candidates.jsonl
    #     -> file itu hanya ditulis kalau kandidat lolos gerbang otak
    #       -> lolos gerbang otak butuh Hermes bilang "ya"
    #         -> Hermes hanya bilang "ya" untuk pair yang ia lihat di jurnal
    #
    # Lingkaran tertutup. Jurnal membeku 25 Sep 18:46 dengan 2 pair
    # (LINK, FET), edge-nya ikut beku, dan selama 38 jam Hermes mengusulkan
    # dua pair yang sama dengan angka yang sama persis, ~96 kali sehari.
    # Mata otak dibuat bergantung pada persetujuan otak itu sendiri.
    #
    # Jurnal ini murni pencatatan: tidak ada return, tidak ada variabel yang
    # dibaca kode sesudahnya, tidak ada objek yang diubah. Semua yang
    # dipakainya adalah parameter fungsi. Jadi memindahkannya ke sini aman,
    # dan membuat Hermes melihat SETIAP kandidat yang lolos rule engine —
    # bukan hanya yang sudah pernah ia setujui.
    #
    # JANGAN pindahkan blok ini ke bawah gerbang otak lagi.
    #
    # NOL jaringan, NOL LLM selama AI_JOURNAL_LLM_ENABLED=0.
    #
    # PENCATATAN PINDAH KE TITIK EVALUASI (27 Sep 2026).
    # Blok on_candidate yang dulu ada di sini sudah dipindah ke
    # _evaluate_pair_body, sebelum percabangan defer_commit. Alasannya
    # ada di komentar panjang di sana: mencatat di commit membuat bot buta
    # persis saat buku penuh, karena tidak ada yang commit.
    #
    # JANGAN kembalikan pencatatan ke sini — itu akan menulis kandidat yang
    # sama DUA KALI (sekali di evaluasi, sekali di commit), menggelembungkan
    # n, dan setiap kalibrasi yang memakainya jadi terlalu percaya diri.
    # Yang tersisa di sini hanya pemakaian ID-nya, bukan penulisannya.
    if not candidate_id:
        candidate_id = str(getattr(signal, "candidate_id", "") or "")

    # ══ GERBANG OTAK (25 Sep 2026) ════════════════════════════════════
    #
    # Titik tunggal tempat wewenang keputusan ditegakkan. Ditaruh PALING
    # AWAL di commit supaya tidak ada jalur yang melewatinya — kecuali
    # jurnal advisory di atas, yang sengaja mendahuluinya (lihat alasannya).
    #
    # BRAIN_AUTHORITY="rule"   -> lewat tanpa campur tangan (perilaku lama)
    # BRAIN_AUTHORITY="hermes" -> Hermes yang memutuskan; pagar membatasi
    # BRAIN_AUTHORITY="off"    -> tidak ada yang membuka posisi
    #
    # Urutan pemeriksaan (kendali -> otak hidup? -> kata Hermes -> pagar)
    # sengaja dikurung di core/brain/gate.py, bukan disebar di sini.
    # Urutan itu ADALAH logika keselamatannya; kalau tersebar di berkas
    # 5.000 baris ini, ia akan tergeser patch lain cepat atau lambat dan
    # tidak ada tes yang bisa menangkapnya.
    #
    # FAIL-CLOSED: kegagalan apa pun di lapisan otak -> tidak masuk.
    _brain_izin = None
    # Pagar konfigurasi: bila .env mewajibkan Hermes tapi proses ini terbaca bukan "hermes"
    # (konfigurasi gagal terbaca saat boot), jangan buka posisi baru. 14 Okt 2026: proses
    # berwewenang "rule" membuka AVA/BAT/OP lewat jalur sinyal lama tanpa persetujuan Ketua.
    if os.getenv("BRAIN_REQUIRE_HERMES", "0") == "1" and str(getattr(config, "BRAIN_AUTHORITY", "rule")).lower() != "hermes":
        log.warning("[%s] SKIP — wewenang otak bukan hermes padahal BRAIN_REQUIRE_HERMES=1", pair)
        return
    try:
        from core.brain import gate as _brain_gate
        from core.brain import router as _brain_router

        if _brain_router.hermes_memegang_kendali() or _brain_router.wewenang() == "off":
            _eq_now = 0.0
            _expo_now = 0.0
            try:
                _eq_now = float(engine.get_balance() or 0)
                for _p in (getattr(engine, "open_positions", None) or []):
                    _expo_now += float(getattr(_p, "qty", 0) or 0) * float(
                        getattr(_p, "entry_price", 0) or 0
                    )
            except Exception:
                pass
            _held = any(
                str(getattr(_p, "pair", "")) == str(pair)
                for _p in (getattr(engine, "open_positions", None) or [])
            )
            _brain_izin = _brain_gate.periksa(
                pair=str(pair),
                ekuitas=_eq_now,
                eksposur_terpakai=_expo_now,
                jumlah_posisi=len(getattr(engine, "open_positions", None) or []),
                pair_sudah_dipegang=_held,
                rule_akan="enter",
            )
            if not _brain_izin.boleh:
                log.info("[%s] SKIP — GERBANG OTAK: %s", pair, _brain_izin.alasan)
                return
            if _brain_izin.dijepit:
                log.info("[%s] otak: ukuran dijepit — %s",
                         pair, "; ".join(_brain_izin.dijepit))
    except Exception:
        # Lapisan otak rusak saat wewenangnya aktif = tidak boleh masuk.
        # Tapi saat wewenang masih "rule", kerusakan di sini tidak boleh
        # menghentikan bot — karena itu penolakan hanya terjadi di cabang
        # di atas, yang sudah memeriksa wewenang lebih dulu.
        log.debug("[%s] lapisan otak error", pair, exc_info=True)
    # ══ akhir GERBANG OTAK ═════════════════════════════════════════════

    # H40 (25 Sep 2026): pair_loss_attention check di commit level
    # Screening check di _evaluate_pair_body bisa gagal diam-diam (exception ditelan).
    # Check di sini sebagai safety net sebelum commit.
    try:
        from core.risk.pair_loss_attention import pair_loss_attention_entry_blocked
        _pla_blocked, _pla_reason = pair_loss_attention_entry_blocked(pair, score=0.5)
        if _pla_blocked:
            log.info("[%s] H40 COMMIT_BLOCK — %s", pair, _pla_reason)
            return
    except Exception:
        pass

    # ── Entry guards 2026-07-15: kuota slot majors + konfirmasi candle 15m ──
    # (lihat core/execution/entry_guards.py; blokir dicatat ke
    #  data/analytics/entry_guard_blocks.jsonl untuk validasi belakangan)
    if not decision_trace.get("full_ml_lane"):
        try:
            from core.execution.entry_guards import (
                candle_confirmation_guard,
                majors_slot_guard,
            )

            _guard_ok, _guard_reason = majors_slot_guard(pair, engine)
            if _guard_ok:
                _df_guard = _get_candles(pair, config.TIMEFRAME_PRIMARY)
                _guard_ok, _guard_reason = candle_confirmation_guard(pair, _df_guard)
                if _guard_ok:
                    # pasif: catat status GC/EMA + snapshot fitur keputusan
                    from core.execution.entry_guards import (
                        attach_feature_snapshot,
                        log_entry_context,
                    )

                    # 2026-08-01: fitur keputusan (trap/predictive/exec_q) selama
                    # ini hilang saat trade ditutup -> pola winner tak bisa
                    # ditambang. Sisipkan ke signal agar ikut ke catatan trade.
                    attach_feature_snapshot(signal, decision_trace, post_pred)
                    _mkt = dict(getattr(engine, "_market_sentiment", {}) or {})
                    _mkt.setdefault("regime", pre_regime)
                    log_entry_context(pair, _df_guard, decision_trace, post_pred,
                                      market=_mkt)

                    # SHORT LANE (2026-08-18): kandidat yang sama di-short di buku
                    # modal terpisah 10.000. Simulasi murni — tidak menyentuh
                    # ekuitas engine, tidak ada order, tidak ada leverage.
                    try:
                        from core.experiments import short_lane

                        short_lane.consider_entry(
                            pair,
                            float(current_price_quote or 0),
                            context={
                                "regime": pre_regime,
                                **{k: v for k, v in (decision_trace or {}).items()
                                   if k in ("final_edge_score", "trap_probability",
                                            "predictive_confidence")},
                            },
                        )
                    except Exception:
                        log.debug("[SHORT_LANE] entry hook dilewati", exc_info=True)

                    # HERMES_BRAIN: consider_entry() DIPINDAH ke siklus monitor
                    # (lihat hook manage di atas). Di sini ia hanya jalan saat
                    # ada kandidat baru lolos gerbang, sehingga keputusan Hermes
                    # bisa menggantung. Dihapus supaya tidak dobel.
            if not _guard_ok:
                log.info("[%s] ENTRY_GUARD_SKIP %s", pair, _guard_reason)
                try:
                    from core.ops.live_monitoring import bump

                    bump(engine, "entry_guard_skip")
                except Exception:
                    pass
                return
        except Exception:
            log.debug("[%s] entry guards fail-open", pair, exc_info=True)

    if strategy_gates_active(engine):
        if not decision_trace.get("full_ml_lane"):
            eff_live = effective_exposure_count(risk=risk, engine=engine)
            btc_for_cap = str(
                decision_trace.get("_btc_bias")
                or getattr(engine, "current_btc_bias", None)
                or "neutral"
            )
            blocked, cap_reason = should_block_standard_entry_for_compression(
                risk, eff_live, btc_bias=btc_for_cap
            )
            if blocked:
                log.info("[%s] LIVE_SKIP compression (shadow unaffected) code=%s", pair, cap_reason)
                try:
                    from core.ops.live_monitoring import bump

                    bump(engine, "live_compression_skip")
                except Exception:
                    pass
                # enqueue_shadow_exploration dihapus: shadow_lab sudah dihapus di H72 (selalu ImportError yang ditelan).
                return

        eff_live = effective_exposure_count(risk=risk, engine=engine)
        btc_for_cap = str(
            decision_trace.get("_btc_bias")
            or getattr(engine, "current_btc_bias", None)
            or "neutral"
        )
        try:
            from core.risk.exposure_governance import using_bullish_reserve_band

            if using_bullish_reserve_band(
                eff=eff_live, risk=risk, btc_bias=btc_for_cap
            ):
                reserve_mult = float(
                    getattr(config, "BULLISH_RESERVE_SIZE_MULT", 0.85) or 0.85
                )
                base_mult = float(getattr(signal, "risk_compression_mult", 1.0) or 1.0)
                signal.risk_compression_mult = max(0.1, base_mult * reserve_mult)
                log.info(
                    "[%s] BULLISH_RESERVE sizing mult=%.2f eff=%s",
                    pair,
                    signal.risk_compression_mult,
                    eff_live,
                )
        except Exception:
            log.debug("[%s] bullish reserve sizing skipped", pair, exc_info=True)

    # ── 7. Jurnal AI — DIPINDAHKAN ──
    # Blok ini sekarang berjalan di AWAL _commit_qualified_entry_impl, sebelum
    # gerbang otak. Alasannya panjang dan penting; ada di komentar di sana.
    # Kandidat yang gugur di dua gerbang sebelum commit (baris 3918/3958) tetap
    # tercatat oleh pembungkus _commit_qualified_entry ke
    # entry_funnel_aborts.jsonl dengan candidate_id yang SAMA — itu yang
    # membuat kedua jalur bisa di-join.

    log.debug(f"[{pair}] AI validator disabled — direct execute")

    if strategy_gates_active(engine):
        try:
            from core.intelligence.market_conviction_engine import conviction_position_size_mult

            _conv_mult = conviction_position_size_mult(engine)
            if _conv_mult > 0 and _conv_mult < 1.0:
                base_mult = float(getattr(signal, "risk_compression_mult", 1.0) or 1.0)
                signal.risk_compression_mult = max(0.1, base_mult * _conv_mult)
                if isinstance(decision_trace, dict):
                    decision_trace["market_conviction_size_mult"] = _conv_mult
        except Exception:
            log.debug("[%s] market conviction sizing skipped", pair, exc_info=True)

    # ── 8. Execution ──────────────────────────
    balance = engine.get_balance()
    if strategy_gates_active(engine):
        liq_factor = liquidity_size_factor(pair)
        if liq_factor < 1.0:
            log.info(f"[{pair}] Liquidity factor={liq_factor}")
        ask_price = float(current_price_quote or signal.entry or 0)
        try:
            from core.execution.live_sizing import estimate_live_entry_qty

            qty = estimate_live_entry_qty(
                signal=signal,
                balance_quote=balance,
                risk=risk,
                ask_price=ask_price,
            )
        except Exception:
            qty = 0.0
        decision_trace["_balance_quote"] = balance
        if qty <= 0 and ask_price > 0:
            log.info(
                "[%s] LIVE sizing estimate qty=0 ask=%.0f balance=%.0f "
                "(engine will size by quote pool)",
                pair,
                ask_price,
                balance,
            )
        else:
            log.info(
                f"[{pair}] LIVE | ask={ask_price:,.0f} est_qty={qty:.8f} "
                f"(commit uses engine quote sizing)"
            )
    else:
        try:
            ob        = d.fetch_orderbook(pair, depth=1)
            ask_price = ob["asks"][0][0] if ob.get("asks") else 0.0
        except Exception as e:
            log.warning(f"[{pair}] SKIP PAPER — orderbook error: {e}")
            return
        if ask_price <= 0:
            log.warning(f"[{pair}] SKIP PAPER — ask=0")
            return
        qty = risk.position_size(ask_price, signal.stop_loss, balance)
        if qty <= 0:
            log.info(f"[{pair}] SKIP — qty=0")
            return
        log.info(f"[{pair}] PAPER | ask={ask_price:,.0f} qty={qty:.8f}")

    # ── UKURAN DARI OTAK (25 Sep 2026) ────────────────────────────────
    #
    # Otak boleh MENGECILKAN posisi; tidak bisa MEMBESARKANNYA melebihi
    # batas lokal. qty = min(qty_lokal, qty_otak).
    #
    # Yang dijaga: posisi rugi yang lebih besar dari posisi menang bisa
    # membuat total uang negatif walau total persennya positif.
    #
    # Dua lapis yang saling bebas: pagar di guardrails.py menjepit usulan
    # Hermes, dan min() di sini menahan sisanya bahkan seandainya pagar
    # punya celah.
    if _brain_izin is not None and _brain_izin.boleh and _brain_izin.size_pct > 0:
        try:
            from core.brain import sizing as _brain_sizing

            _hb = _brain_sizing.terapkan(
                qty_lokal=float(qty or 0),
                size_pct=_brain_izin.size_pct,
                ekuitas=float(balance or 0),
                harga=float(ask_price or 0),
            )
            if _hb.dibatalkan:
                log.info("[%s] SKIP — ukuran otak: %s", pair, _hb.alasan)
                return
            if _hb.diubah:
                log.info("[%s] otak: %s", pair, _hb.alasan)
            qty = _hb.qty
        except Exception:
            log.debug("[%s] penerapan ukuran otak gagal", pair, exc_info=True)

    # ── EXIT DARI OTAK (25 Sep 2026) ──────────────────────────────────
    #
    # Hermes menetapkan target & stop SAAT ENTRY, lalu mesin lokal yang
    # menegakkannya.
    #
    # Bukan "Hermes menutup posisi secara live" — LLM terlalu lambat untuk
    # itu, dan exit tidak boleh bergantung pada VPS yang bisa mati.
    # Penegakannya tetap lokal; yang datang dari Hermes hanya angkanya.
    #
    # Pagar sudah menjepit stop ke plafon dan menolak R:R di bawah
    # minimum sebelum sampai ke sini.
    if (_brain_izin is not None and _brain_izin.boleh
            and _brain_izin.stop_pct and _brain_izin.target_pct):
        try:
            _entry_px = float(getattr(signal, "entry", 0) or ask_price or 0)
            if _entry_px > 0:
                _sl_baru = _entry_px * (1.0 - float(_brain_izin.stop_pct))
                _tp_baru = _entry_px * (1.0 + float(_brain_izin.target_pct))
                signal.stop_loss = _sl_baru
                signal.take_profit = _tp_baru
                log.info(
                    "[%s] otak: SL -%.2f%% TP +%.2f%% (R:R %.2f)",
                    pair,
                    float(_brain_izin.stop_pct) * 100,
                    float(_brain_izin.target_pct) * 100,
                    float(_brain_izin.target_pct) / float(_brain_izin.stop_pct),
                )
        except Exception:
            log.debug("[%s] penerapan exit otak gagal", pair, exc_info=True)

    _exp_phase = "OFF"
    try:
        from pair_affinity_engine import get_affinity_engine

        _exp_phase = get_affinity_engine().effective_phase()
    except Exception:
        pass
    _exp_tag = f"[EXPERIMENT_{_exp_phase}] " if _exp_phase in ("A", "B") else ""

    log.info(
        f"{_exp_tag}[{pair}] 🚀 EXECUTE {signal.direction.upper()} | "
        f"entry={signal.entry:,.0f} sl={signal.stop_loss:,.0f} tp={signal.take_profit:,.0f} "
        f"score={signal.final_score:.3f} strategy={getattr(signal, 'strategy_name', '')}"
    )

    if isinstance(decision_trace, dict):
        _alpha_ctx = decision_trace.get("cross_sectional_alpha")
        if isinstance(_alpha_ctx, dict) and _alpha_ctx:
            setattr(signal, "alpha_context", _alpha_ctx)

    try:
        from core.portfolio.pil_shadow import evaluate_entry_shadow

        _pil_row = evaluate_entry_shadow(
            pair,
            engine,
            decision_trace=decision_trace,
            signal_grade=str(decision_trace.get("trade_grade") or getattr(signal, "trade_grade", "") or ""),
            cycle=int(getattr(engine, "_runtime_cycle", 0) or 0),
        )
        if isinstance(decision_trace, dict) and isinstance(_pil_row, dict):
            decision_trace["portfolio_shadow"] = _pil_row
    except Exception:
        log.debug("[%s] PIL shadow recommendation skipped", pair, exc_info=True)

    try:
        from core.sector_rotation_entry import (
            apply_sector_entry_context,
            sector_crowd_blocks_entry,
        )

        _cycle_n = int(getattr(engine, "_runtime_cycle", 0) or 0)
        apply_sector_entry_context(
            pair=pair,
            engine=engine,
            decision_trace=decision_trace if isinstance(decision_trace, dict) else None,
            signal=signal,
            cycle=_cycle_n,
        )
        blocked, crowd_reason = sector_crowd_blocks_entry(engine, pair)
        if blocked and strategy_gates_active(engine):
            log.info("[%s] sector_crowd_block reason=%s", pair, crowd_reason)
            _maybe_record_missed(
                pair=pair,
                reason=crowd_reason,
                price_quote=current_price_quote,
                predictive_pre=dict(post_pred) if isinstance(post_pred, dict) else {},
                btc_ctx=str(btc_bias or ""),
                ml_score=float(decision_trace.get("final_edge_score") or 0) if isinstance(decision_trace, dict) else None,
                spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                regime=str(pre_regime or ""),
            )
            return

        if strategy_gates_active(engine) and bool(getattr(config, "SECTOR_COMMANDER_ENABLED", True)):
            from core.intelligence.sector_commander import (
                allocation_priority_multiplier,
                sector_commander_veto,
            )
            from core.intelligence.adaptive_pair_entry_profile import get_pair_entry_profile

            _eq = 0.0
            if isinstance(decision_trace, dict):
                _eq = float(
                    decision_trace.get("consensus_score")
                    or decision_trace.get("final_live_score")
                    or (float(decision_trace.get("final_edge_score") or 0) * 100)
                    or 0
                )
            _pair_prof = get_pair_entry_profile(pair)
            _sc_thresh = None
            try:
                from core.intelligence.adaptive_pair_entry_profile import sector_thresholds_for_pair

                _sc_thresh = sector_thresholds_for_pair(pair)
            except Exception:
                pass
            _sc_veto, _sc_reason, _sc_ctx = sector_commander_veto(
                pair, engine, entry_quality=_eq, profile=_sc_thresh
            )
            if isinstance(decision_trace, dict):
                decision_trace["sector_commander"] = _sc_ctx
                decision_trace["adaptive_pair_entry_profile"] = _pair_prof
            if _sc_veto:
                log.info("[%s] sector_commander_veto reason=%s ctx=%s", pair, _sc_reason, _sc_ctx)
                _maybe_record_missed(
                    pair=pair,
                    reason=_sc_reason,
                    price_quote=current_price_quote,
                    predictive_pre=dict(post_pred) if isinstance(post_pred, dict) else {},
                    btc_ctx=str(btc_bias or ""),
                    ml_score=_eq / 100.0 if _eq > 1 else _eq,
                    spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                    regime=str(pre_regime or ""),
                )
                return
            _sc_alloc = allocation_priority_multiplier(_sc_ctx)
            if signal is not None:
                base_w = float(getattr(signal, "sector_allocation_weight", 1.0) or 1.0)
                setattr(signal, "sector_allocation_weight", round(base_w * _sc_alloc, 4))
            if isinstance(decision_trace, dict):
                decision_trace["sector_commander_alloc_mult"] = _sc_alloc
    except Exception:
        log.debug("[%s] sector entry context skipped", pair, exc_info=True)

    if strategy_gates_active(engine) and bool(getattr(config, "CROSS_SECTIONAL_ALPHA_ENABLED", True)):
        try:
            from core.intelligence.cross_sectional_alpha import (
                alpha_context_for_pair,
                attach_alpha_to_decision_trace,
                cross_sectional_entry_veto,
            )
            from core.intelligence.market_conviction_engine import get_market_conviction

            decision_trace = attach_alpha_to_decision_trace(
                decision_trace if isinstance(decision_trace, dict) else {},
                pair,
                engine,
            )
            _mc = get_market_conviction(engine) or {}
            _eq = 0.0
            if isinstance(decision_trace, dict):
                _eq = float(
                    decision_trace.get("consensus_score")
                    or decision_trace.get("entry_quality_score")
                    or (float(decision_trace.get("final_edge_score") or 0) * 100)
                    or 0
                )
            _conv_raw = float(_mc.get("conviction_score") or 0)
            _conv_score = _conv_raw * 100 if 0 < _conv_raw <= 1 else _conv_raw
            _alpha_veto, _alpha_reason, _alpha_ctx = cross_sectional_entry_veto(
                pair,
                engine,
                entry_quality=_eq,
                conviction_score=_conv_score,
            )
            if _alpha_veto:
                log.info("[%s] cross_sectional_veto reason=%s", pair, _alpha_reason)
                _maybe_record_missed(
                    pair=pair,
                    reason=_alpha_reason,
                    price_quote=current_price_quote,
                    predictive_pre=dict(post_pred) if isinstance(post_pred, dict) else {},
                    btc_ctx=str(btc_bias or ""),
                    ml_score=_eq / 100.0 if _eq > 1 else _eq,
                    spread_pct=float(ob_met.spread_pct) if ob_met.valid else 0.0,
                    regime=str(pre_regime or ""),
                )
                return
        except Exception:
            log.debug("[%s] cross-sectional alpha veto skipped", pair, exc_info=True)

    try:
        from core.portfolio.sector_rotation_shadow import evaluate_sector_shadow

        _sector_row = evaluate_sector_shadow(
            pair,
            engine,
            decision_trace=decision_trace,
            cycle=int(getattr(engine, "_runtime_cycle", 0) or 0),
        )
        if isinstance(decision_trace, dict) and isinstance(_sector_row, dict):
            decision_trace["sector_shadow"] = _sector_row
    except Exception:
        log.debug("[%s] sector shadow recommendation skipped", pair, exc_info=True)

    try:
        if executes_on_exchange(engine):
            from core.execution.live_commit import commit_live_entry

            pos = commit_live_entry(
                pair=pair,
                decision_trace=decision_trace,
                open_fn=engine.open_position,
                signal=signal,
                qty=qty,
                risk=risk,
                balance_quote=balance,
                engine=engine,
            )
        else:
            pos = engine.open_position(signal, qty)
        if pos:
            # ── Kunci join kandidat -> hasil (27 Sep 2026) ────────────
            # Tanpa baris ini tidak ada cara menyambungkan trade yang sudah
            # tutup kembali ke kandidat yang melahirkannya, dan tidak ada
            # yang bisa belajar apa pun: jurnal menyimpan 30.000+ kandidat
            # dengan outcome=null selamanya.
            # Murni metadata — tidak dibaca oleh logika entry/exit mana pun.
            try:
                setattr(pos, "candidate_id", str(candidate_id or ""))
            except Exception:
                log.debug("[%s] gagal menempelkan candidate_id", pair, exc_info=True)

            # ── Tandai keputusan otak sebagai TERPAKAI ────────────────
            # Sengaja di sini, bukan saat keputusan dibaca: kalau pagar
            # menolak, keputusan itu belum hangus dan masih bisa dipakai
            # siklus berikutnya saat kondisinya berubah.
            #
            # Tanpa penanda ini, satu keputusan Hermes akan dieksekusi
            # berulang tiap siklus — pair yang sama dibuka lagi dan lagi
            # sampai kuota habis.
            try:
                if _brain_izin is not None:
                    from core.brain import gate as _bg

                    _bg.tandai_dipakai(_brain_izin)
            except Exception:
                log.debug("[%s] gagal menandai keputusan otak", pair, exc_info=True)

            # NEW — increment experiment phase trade counter on successful open
            try:
                from pair_affinity_engine import get_affinity_engine

                _opened_phase = get_affinity_engine().record_phase_trade()
                if _opened_phase in ("A", "B"):
                    log.info(
                        "[EXPERIMENT_%s] trade opened %s strategy=%s",
                        _opened_phase,
                        pos.pair,
                        getattr(pos, "strategy_name", ""),
                    )
            except Exception:
                log.debug("[EXPERIMENT] phase trade counter skipped", exc_info=True)
            _attach_mce_metadata_to_position(engine, pair, pos)
            # FIX-RACE: heart-beat monitor (_monitor_positions, dijalankan di
            # thread pekerja oleh _make_position_monitor_heartbeat) bisa
            # mendaftarkan posisi ini LEBIH DULU daripada baris ini.
            # Assert telanjang sebelumnya melempar AssertionError berpesan
            # kosong -> false alarm 'open_position exception' + health error
            # palsu (cat=exchange) padahal BUKAN error bursa.
            # Guard idempoten: pendaftaran sudah selesai -> keluar dengan benar.
            if getattr(pos, "registered", False):
                log.warning(
                    "[REGISTER_RACE] %s sudah didaftarkan oleh monitor "
                    "(id=%s, type=%s) — pendaftaran dilewati (bukan error)",
                    pair,
                    getattr(pos, "id", "?"),
                    getattr(pos, "position_type", "?"),
                )
                return
            pos_type = getattr(pos, "position_type", "live")
            risk.on_position_open(position_type=pos_type)
            health.record_success()
            if live_learning_active(pos_type):
                if pos_type == "live":
                    save_position_on_open(
                        pos.pair,
                        pos.entry_price,
                        pos.qty,
                        position_id=pos.id,
                        opened_at=pos.opened_at,
                        stop_loss=pos.stop_loss,
                        take_profit=pos.take_profit,
                        atr=getattr(pos, "atr", 0.0),
                        strategy_name=getattr(pos, "strategy_name", ""),
                        regime=getattr(pos, "regime", ""),
                        order_id=getattr(pos, "order_id", ""),
                        mode="live",
                        position=pos,
                    )
                try:
                    from core.ops.phase1_validation import note_cycle_funnel

                    note_cycle_funnel(committed=1)
                except Exception:
                    pass
                _tag = "LIVE-SIM" if pos_type == "paper" else "LIVE"
                log.info(
                    f"[{_tag} POSITION] opened {pos.pair} | "
                    f"entry={pos.entry_price:,.0f} qty={pos.qty:.6f} | "
                    f"open_count={risk.state.open_positions}/{effective_max_open_positions()}"
                )
            else:
                log.info(
                    f"[PAPER POSITION] opened {pos.pair} | "
                    f"entry={pos.entry_price:,.0f} | "
                    f"[ISOLATED — live_count unchanged at {risk.state.open_positions}]"
                )
            pos.registered = True
        elif engine.pending_orders:
            log.info(f"[{pair}] ORDER PENDING — awaiting fill")
            health.record_success()
        else:
            detail = getattr(engine, "_last_open_position_detail", "") or ""
            if is_benign_open_position_skip(detail):
                log.info(
                    "[ENTRY_SKIP] open_position skipped (expected gate) | pair=%s detail=%s",
                    pair,
                    detail,
                )
            else:
                log.error(f"[{pair}] ❌ open_position returned None | detail={detail!r}")
                health.record_error(f"open_position:{pair}")
    except Exception as e:
        # FIX-2: bedakan cacat LOGIKA INTERNAL dari gangguan BURSA.
        # Kesalahan internal tidak boleh men-degrade circuit breaker API
        # (pernah terjadi: AssertionError dilaporkan cat=exchange).
        _is_internal = isinstance(
            e, (AssertionError, TypeError, AttributeError, KeyError, ValueError)
        )
        log.error(
            f"[{pair}] open_position exception: {type(e).__name__}: {e}",
            exc_info=True,
        )
        health.record_error(
            f"open_position:{pair}",
            category="internal_logic" if _is_internal else "exchange",
        )


def _try_grid(pair, df_primary, engine, risk, health) -> None:
    """Grid trading fallback for SIDEWAYS regime."""
    if strategy_gates_active(engine):
        from execution import effective_entry_quote_pool

        try:
            fr = float(engine.get_balance())
        except Exception:
            fr = 0.0
        blocked, msg = treasury_entry_blocked(fr)
        if blocked:
            log.debug("[CAPITAL_GATE] grid skipped — %s", msg)
            return
        deployable = effective_entry_quote_pool(fr)
    else:
        deployable = engine.get_balance()

    try:
        ob        = d.fetch_orderbook(pair, depth=1)
        bid_price = float(ob["bids"][0][0]) if ob.get("bids") else 0.0
    except Exception:
        bid_price = 0.0
    if bid_price <= 0:
        return

    try:
        prev_c = df_primary["close"].shift(1)
        tr     = pd.concat([
            df_primary["high"] - df_primary["low"],
            (df_primary["high"] - prev_c).abs(),
            (df_primary["low"]  - prev_c).abs(),
        ], axis=1).max(axis=1)
        atr_val = float(tr.ewm(span=14, adjust=False).mean().iloc[-1])
    except Exception:
        atr_val = 0.0

    open_slots = max(0, grid_slots_remaining(risk))
    plan       = build_grid_plan(pair, bid_price, atr_val, deployable, open_slots)
    if plan is None:
        return

    ob_ok, ob_reason = check_entry_conditions(pair)
    if not ob_ok:
        log.info(f"[GRID] {pair} SKIP — orderbook: {ob_reason}")
        return

    log.info(f"[GRID] {pair} deploying {len(plan.levels)} levels | {plan.reason}")
    for level in plan.levels:
        grid_sig = grid_to_signal(level)
        ok2, reason2 = risk.can_trade(pair)
        if not ok2:
            break
        try:
            gpos = engine.open_position(grid_sig, 0.0)
            if gpos:
                risk.on_position_open()
                save_position_on_open(
                    gpos.pair,
                    gpos.entry_price,
                    gpos.qty,
                    position_id=gpos.id,
                    opened_at=gpos.opened_at,
                    stop_loss=gpos.stop_loss,
                    take_profit=gpos.take_profit,
                    atr=getattr(gpos, "atr", 0.0),
                    strategy_name=getattr(gpos, "strategy_name", ""),
                    regime=getattr(gpos, "regime", ""),
                    order_id=getattr(gpos, "order_id", ""),
                    mode="live" if strategy_gates_active(engine) else "paper",
                    position=gpos,
                )
                gpos.registered = True
        except Exception as e:
            log.error(f"[GRID] Level placement failed: {e}")
            break


# ══════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════
def main() -> None:
    """
    PATCHED STARTUP SEQUENCE:
      1. Build ExecutionEngine (exchange init happens inside for live mode)
      2. Validate API connectivity (smoke test ticker fetch)
      3. Initialize RiskManager
      4. Ghost cleanup: reconcile live_positions.json vs exchange
      5. Run recovery (LIVE only — paper skipped)
      6. Initialize CapitalTracker with real exchange balance
      7. Startup lifecycle (directories, health, warmup gate)
      8. Start main loop

    PAPER mode: steps 2, 4, 5 are skipped. Paper engine runs fully isolated.
    """
    import config as _cfg

    try:
        from core.ops.exchange_bootstrap import run_exchange_startup_audit

        run_exchange_startup_audit()
    except SystemExit:
        raise
    except Exception:
        log.critical("[EXCHANGE_BOOT] startup audit failed", exc_info=True)
        sys.exit(1)

    # ── SIAPA YANG MEMEGANG KENDALI (25 Sep 2026) ─────────────────────
    #
    # Dicetak keras saat startup supaya tidak pernah ada keraguan tentang
    # siapa yang memutuskan. Kegagalan yang berulang di repo ini selalu
    # berbentuk sama: sistem mencatat status, bukan kenyataan — sebuah
    # flag bilang "aktif" sementara komponennya tidak memegang apa pun.
    #
    # Dengan blok ini, satu pandangan ke log startup sudah menjawabnya.
    try:
        from core.brain import guardrails as _bg
        from core.brain import router as _br

        _st = _br.status()
        _w = _st.get("wewenang")
        log.warning("=" * 62)
        if _w == "hermes":
            _b = _bg.ringkas_batas()
            log.warning("  OTAK: HERMES memegang kendali penuh")
            log.warning("        entry, exit, dan ukuran posisi")
            log.warning("  otak hidup : %s (keputusan terakhir %.0f detik lalu)",
                        _st.get("otak_hidup"), _st.get("umur_keputusan_s") or -1)
            log.warning("  pagar      : maks %.0f%%/posisi, %d posisi, eksposur %.0f%%",
                        _b["maks_size_pct"] * 100, _b["maks_posisi"],
                        _b["maks_eksposur"] * 100)
            log.warning("  stop maks  : %.0f%%   R:R min: %.2f",
                        _bg.maks_stop_pct() * 100, _bg.min_rr())
            log.warning("  LLM mati   : berhenti masuk; exit TETAP dikelola lokal")
        elif _w == "off":
            log.warning("  OTAK: OFF — tidak ada yang membuka posisi")
        else:
            log.warning("  OTAK: RULE ENGINE memegang kendali (perilaku lama)")
            log.warning("        keputusan Hermes dicatat sebagai bayangan, "
                        "tidak dieksekusi")
        log.warning("=" * 62)
    except Exception:
        log.warning("[OTAK] status tidak dapat dibaca saat startup", exc_info=True)

    try:
        from core.ops.paths_layout import ensure_directories
        from core.ops.structured_logging import setup_structured_logging

        ensure_directories()
        setup_structured_logging()
    except Exception:
        log.debug("[BOOT] structured logging / dirs skipped", exc_info=True)

    try:
        from core.ops.runtime_authority import (
            acquire_runtime_lock,
            enforce_single_runtime_startup_or_exit,
            init_runtime_identity,
            is_dev_safe_mode,
            is_observer_mode,
        )

        init_runtime_identity()
        if is_dev_safe_mode() or is_observer_mode():
            log.critical(
                "[RUNTIME_BOOT] DEV_SAFE_MODE / observer — trading runtime blocked "
                "(read-only). Set DEV_SAFE_MODE=0 to run main.py."
            )
            sys.exit(2)
        enforce_single_runtime_startup_or_exit()
        _boot_mode = str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower()
        if not acquire_runtime_lock(mode=_boot_mode, runtime_type=_boot_mode):
            log.critical(
                "[FATAL_RUNTIME_OWNER_EXISTS] owner_pid=unknown owner_boot_uuid=unknown "
                "requested_pid=%s reason=lock_acquire_failed",
                os.getpid(),
            )
            sys.exit(4)
    except SystemExit:
        raise
    except Exception as _lock_err:
        log.critical("[RUNTIME_BOOT] authority init failed: %s", _lock_err, exc_info=True)
        sys.exit(3)

    if bool(getattr(_cfg, "DEVELOPMENT_MODE", False)):
        log.warning(
            "[BOOT] DEVELOPMENT_MODE=1 capital_mult=%.2f warmup_min=%.0f",
            float(getattr(_cfg, "DEVELOPMENT_CAPITAL_MULT", 0.25) or 0.25),
            float(getattr(_cfg, "DEVELOPMENT_WARMUP_MINUTES", 3) or 3),
        )

    # ── Step 1: Build engine (exchange init inside LiveExecutionEngine) ──
    # For LIVE mode, this calls _init_exchange() which validates credentials
    # and fetches balance. Bot will NOT start if exchange is unreachable.
    try:
        engine = ExecutionEngine()
    except RuntimeError as e:
        log.critical(f"❌ STARTUP FAILED: {e}")
        sys.exit(1)
    except ValueError as e:
        log.critical(f"❌ CONFIG ERROR: {e}")
        sys.exit(1)
    setattr(engine, "_bot_started_at", float(_BOT_START_TIME))
    engine._mce_by_pair = {}
    engine._decision_by_pair = {}
    engine._scanner_dashboard = {}

    # ── Step 2: Risk manager ────────────────────────────────────────────
    risk   = RiskManager()
    try:
        if (
            str(getattr(config, "EXCHANGE", "")).lower() == "bybit"
            and bool(getattr(config, "LIVE_PNL_AUTO_ARCHIVE_ON_BOOT", True))
        ):
            from core.persistence.trade_history_json import ensure_bybit_pnl_archive

            ensure_bybit_pnl_archive()
            from core.persistence.trade_history_json import ensure_trading_history_clean

            ensure_trading_history_clean()
            from core.persistence.trade_history_json import repair_exit_reasons_from_jsonl

            repair_exit_reasons_from_jsonl()
    except Exception as e:
        log.warning("[PNL_ARCHIVE] boot migration skipped: %s", e)
    # risk.sync_streak_from_trade_history()  # DISABLED: resets consec_losses from old trades
    health = ApiHealthMonitor()

    # U5: Track daily start equity for daily loss calculation
    engine._daily_start_equity = float(engine.get_balance() or 10000)
    engine._daily_start_date = time.strftime("%Y-%m-%d")
    initial_balance = engine.get_balance()

    interval = getattr(config, "LOOP_INTERVAL_SEC", 90)
    mode     = getattr(config, "TRADING_MODE", "paper").strip().lower()

    try:
        from core.exchange.exchange_ws_facade import maybe_start_private_ws

        maybe_start_private_ws(mode=mode)
    except Exception as e:
        log.warning("[EXCHANGE_WS] private startup skipped (non-fatal): %s", e)

    try:
        from core.exchange.exchange_ws_facade import maybe_start_public_ws

        maybe_start_public_ws()
    except Exception as e:
        log.warning("[EXCHANGE_WS] public startup skipped (non-fatal): %s", e)

    try:
        from core.events.engine import get_event_discovery_engine

        _ede_boot = get_event_discovery_engine()
        _ede_boot.start()
    except Exception as e:
        log.warning("[EVENT_ENGINE] startup skipped (non-fatal): %s", e)

    try:
        from core.exchange.tradable_universe import (
            hybrid_market_data_enabled,
            refresh_universe_cache,
        )

        if hybrid_market_data_enabled():
            u = refresh_universe_cache(force=True)
            log.warning(
                "[HYBRID_BOOT] screen=%s execute=%s | intersection=%d pairs "
                "(exec_listed=%d) | entry_gate=%s split_budget=%s "
                "max_price_dev=%.2f%% max_spread=%.2f%%",
                str(getattr(_cfg, "OHLCV_SOURCE", "")).upper(),
                str(getattr(_cfg, "EXCHANGE", "")).upper(),
                int(u.get("intersection") or 0),
                int(u.get("execution") or 0),
                bool(getattr(_cfg, "HYBRID_ENTRY_GATE_ENABLED", True)),
                bool(getattr(_cfg, "HYBRID_SPLIT_API_BUDGET", True)),
                float(getattr(_cfg, "HYBRID_MAX_SIGNAL_VS_EXEC_PRICE_PCT", 0.40) or 0.40),
                float(getattr(_cfg, "HYBRID_MAX_EXEC_SPREAD_PCT", 0.25) or 0.25),
            )
    except Exception as e:
        log.warning("[HYBRID_BOOT] universe refresh failed (non-fatal): %s", e)

    try:
        from core.ops.phase1_validation import bootstrap_phase1

        boot = bootstrap_phase1()
        if boot.get("active"):
            log.warning(
                "[PHASE1] PHASE_1_BASELINE_VALIDATION — entry frozen, exit evolution allowed"
            )
    except Exception as e:
        log.warning("[PHASE1] bootstrap skipped (non-fatal): %s", e)

    try:
        from core.ops.global_executor import get_global_executor

        get_global_executor()
        log.info("[GLOBAL_EXECUTOR] initialized")
    except Exception as e:
        log.warning("[GLOBAL_EXECUTOR] startup skipped (non-fatal): %s", e)

    # ML shadow dihapus di H72; refresh_ml_shadow_boot_status() tidak ada lagi (dulu: WARNING tiap boot).
    # H77: sisa pemanggil log_shadow_module_boot dihapus — modul
    # core/ops/shadow_orchestration.py sudah dihapus oleh H76 tetapi pemanggilnya
    # tertinggal -> NameError tiap boot. Tidak ada kode lain yang bergantung.

    log.warning("═" * 60)
    log.warning("[BOOT] Starting bot — SWING MODE")
    log.warning(f"[BOOT] Mode     : {engine.mode.upper()}")
    _exchange_mode = str(getattr(config, "EXCHANGE", "binance") or "binance").lower()
    if engine.mode != "live":
        if strategy_gates_active(engine):
            log.warning(
                "[BOOT] TRADING_MODE=paper PAPER_SIMULATE_LIVE=1 — live strategy gates, "
                "paper execution (balance=%.0f %s). Set TRADING_MODE=live for real orders.",
                initial_balance,
                getattr(config, "QUOTE_ASSET", "USDT"),
            )
        else:
            log.warning(
                "[BOOT] TRADING_MODE=paper — no real orders. Exchange=%s. "
                "Set TRADING_MODE=live when ready to trade live.",
                _exchange_mode.upper(),
            )
    elif _exchange_mode == "binance":
        if not (getattr(config, "BINANCE_API_KEY", "") and getattr(config, "BINANCE_SECRET_KEY", "")):
            log.warning(
                "[BOOT] TRADING_MODE=live EXCHANGE=binance but BINANCE_API_KEY/BINANCE_SECRET_KEY missing — "
                "LiveExecutionEngine will fail to start."
            )
        else:
            log.warning("[BOOT] EXCHANGE=binance credentials: OK")
    elif _exchange_mode == "bybit":
        if not (getattr(config, "BYBIT_API_KEY", "") and getattr(config, "BYBIT_SECRET_KEY", "")):
            log.warning(
                "[BOOT] TRADING_MODE=live EXCHANGE=bybit but BYBIT_API_KEY/BYBIT_SECRET_KEY missing — "
                "LiveExecutionEngine will fail to start."
            )
        else:
            log.warning("[BOOT] EXCHANGE=bybit credentials: OK")
        if getattr(config, "BYBIT_DEMO", False):
            log.warning("[BOOT] AKUN DEMO BYBIT aktif — order & saldo di api-demo.bybit.com (dana demo, bukan uang asli)")
        elif config.BYBIT_WILAYAH != "global":
            log.warning("[BOOT] AKUN BYBIT %s — order, saldo & data pasar lewat %s", config.BYBIT_WILAYAH.upper(), config._wilayah.rest())
        if not getattr(config, "BYBIT_DEMO", False) and str(getattr(config, "TRADING_MODE", "paper")).lower() == "live" and not getattr(config, "LIVE_UANG_ASLI", False):
            log.error("[BOOT] TRADING_MODE=live tanpa BYBIT_DEMO=1 dan tanpa LIVE_UANG_ASLI=1 — DITOLAK (pengaman uang asli)")
            raise SystemExit("live uang asli butuh LIVE_UANG_ASLI=1")
    log.warning(f"[BOOT] Exchange : {_exchange_mode.upper()}")
    log.warning(f"[BOOT] Cycle    : every {interval}s")
    log.warning(f"[BOOT] Capital  : {initial_balance:,.2f} {getattr(config, 'QUOTE_ASSET', 'USDT')}")
    log.warning(f"[BOOT] Warm-up  : {config.WARMUP_MINUTES} min")
    log.warning(f"[BOOT] BTC bias : SCORE COMPONENT (not hard gate)")
    log.warning(f"[BOOT] LIVE/PAPER: {'FULLY ISOLATED' if mode == 'live' else 'PAPER MODE — live state unaffected'}")
    if getattr(config, "SAFE_MODE", False):
        log.warning(
            "[BOOT] SAFE_MODE=1 — max LIVE open positions=%s (stabilization)",
            effective_max_open_positions(),
        )
    log.info("═" * 60)

    try:
        from core.ops.calibration_boot import run_calibration_boot_checks

        run_calibration_boot_checks()
    except Exception as e:
        log.warning("[CHECK] calibration boot checks failed: %s", e)

    # ── Step 3: Connectivity smoke test (LIVE only) ─────────────────────
    if mode == "live":
        log.warning("[BOOT] Testing exchange connectivity...")
        try:
            btc = d.fetch_ticker(config.BTC_PAIR)
            if btc["last"] <= 0:
                from core.data import market_cache

                stale = market_cache.get_ticker_stale(config.BTC_PAIR)
                if stale and float(stale.get("last") or 0) > 0:
                    btc = stale
                    log.warning(
                        "[BOOT] Using stale %s ticker (rate-limit fallback) last=%.2f",
                        config.BTC_PAIR,
                        float(btc["last"]),
                    )
                else:
                    raise ValueError("zero price")
            _quote = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
            _px = float(btc["last"])
            _px_fmt = f"{_px:,.2f}" if _quote == "USDT" else f"{_px:,.0f}"
            log.warning(f"[BOOT] Exchange OK | {config.BTC_PAIR} = {_px_fmt} {_quote}")
            try:
                from ui.utils.runtime_state import write_runtime_state

                write_runtime_state(
                    mode="LIVE",
                    exchange_ready=bool(getattr(engine, "_exchange_ready", True)),
                    api_healthy=True,
                    cycle=0,
                    boot_phase="exchange_ok",
                    equity_quote=float(initial_balance or 0),
                    current_equity=float(initial_balance or 0),
                )
            except Exception:
                log.debug("[BOOT] runtime heartbeat skipped", exc_info=True)
        except Exception as e:
            log.critical(f"❌ Cannot reach exchange: {e}")
            sys.exit(1)
    else:
        log.info("[BOOT] PAPER mode — skipping live connectivity test")

    # ── Step 4: Ghost cleanup (LIVE only) ──────────────────────────────
    # Fetch exchange balances and reconcile live_positions.json BEFORE recovery.
    # This deletes ghost positions that no longer have real exchange assets.
    if mode == "live":
        log.warning("[BOOT] Running ghost position cleanup...")
        try:
            from core.execution.position_manager import get_live_registry
            from core.persistence.live_positions_persistence import (
                load_live_positions_json_with_fallback,
            )
            from core.recovery.position_recovery import fetch_material_wallet_balances

            registry = get_live_registry()
            exchange_balances = {}
            current_prices = {}
            persisted_bases: set[str] = set()
            try:
                _rows, _ = load_live_positions_json_with_fallback(
                    registry._file if hasattr(registry, "_file") else "data/live_positions.json"
                )
                for _r in _rows or []:
                    _p = str(_r.get("pair") or "").strip()
                    if "/" in _p:
                        persisted_bases.add(_p.split("/")[0].upper())
            except Exception:
                log.debug("[BOOT] ghost cleanup persisted bases load skipped", exc_info=True)

            if hasattr(engine, "fetch_all_balances"):
                try:
                    exchange_balances = fetch_material_wallet_balances(
                        engine,
                        extra_held_bases=persisted_bases,
                        apply_dust_filter=True,
                    )
                except Exception:
                    exchange_balances = engine.fetch_all_balances()
            ghost_count = registry.flush_ghost(exchange_balances, current_prices)
            log.warning(
                f"[BOOT] Ghost cleanup complete | "
                f"removed={ghost_count} ghost(s) from live_positions.json"
            )
        except Exception as e:
            log.error(f"[BOOT] Ghost cleanup failed (non-fatal): {e}")

    # ── Step 4.5: Post-loss quarantine hydrate (BEFORE recovery / new entries) ──
    if mode == "live":
        try:
            from core.execution.live_min_notional_gate import (
                hydrate_live_reentry_cooldown,
                purge_quarantined_live_positions_file,
            )

            _cd_n = hydrate_live_reentry_cooldown(engine)
            _purged_file = purge_quarantined_live_positions_file(engine)
            if _cd_n or _purged_file:
                log.warning(
                    "[BOOT] quarantine active cooldowns=%s purged_from_disk=%s",
                    _cd_n,
                    _purged_file,
                )
        except Exception:
            log.warning("[BOOT] quarantine hydrate failed (non-fatal)", exc_info=True)

    # ── Step 5: Position recovery (LIVE only) ───────────────────────────
    if getattr(config, "STABILIZATION_SKIP_BOOT_RECOVERY", False):
        log.warning(
            "[BOOT] STABILIZATION_SKIP_BOOT_RECOVERY=1 — skipping run_recovery() "
            "(live_positions.json may be stale)"
        )
    else:
        log.warning("[BOOT] Running position recovery...")
        setattr(engine, "_recovery_boot_cycle", 0)
        run_recovery(engine, risk=risk)
        try:
            from core.execution.live_min_notional_gate import purge_quarantined_pairs_from_engine

            _purged_eng = purge_quarantined_pairs_from_engine(engine)
            if _purged_eng:
                log.warning("[BOOT] quarantine dropped recovered pairs=%s", _purged_eng)
        except Exception:
            log.debug("[BOOT] post-recovery quarantine purge skipped", exc_info=True)
    if mode == "paper":
        try:
            _paper_restored = run_paper_recovery(engine, risk=risk)
            if _paper_restored:
                log.warning("[BOOT] paper recovery restored %s position(s)", _paper_restored)
        except Exception:
            log.warning("[BOOT] paper recovery failed (non-fatal)", exc_info=True)
    if wallet_gates_active() and not bool(getattr(config, "EXCHANGE_RECOVERY_LIVE_ENABLED", False)):
        log.warning(
            "[BOOT] EXCHANGE_RECOVERY_LIVE_ENABLED=0 — wallet orphan adoption disabled "
            "(no new EXCHANGE_RECOVERY positions)"
        )
    log.warning(
        f"[BOOT] Recovery phase complete | "
        f"live_positions={len(engine.open_positions)} | "
        f"risk.open_positions={risk.state.open_positions}"
    )
    try:
        from core.strategy.asym_guard import ensure_experiment_initialized

        ensure_experiment_initialized(engine)
    except Exception:
        log.warning("[BOOT] ASYM_GUARD experiment init failed (non-fatal)", exc_info=True)
    try:
        from ui.utils.runtime_state import write_runtime_state

        write_runtime_state(
            mode="PAPER" if mode == "paper" else "LIVE",
            exchange_ready=bool(getattr(engine, "_exchange_ready", True)),
            api_healthy=True,
            cycle=0,
            boot_phase="recovery_done",
        )
    except Exception:
        log.debug("[BOOT] post-recovery runtime heartbeat skipped", exc_info=True)

    if mode == "live" and bool(getattr(config, "LIVE_EXCHANGE_RECONCILIATION_ENABLED", True)):
        try:
            from core.execution.live_exchange_reconciliation import (
                startup_live_reconciliation,
            )

            startup_live_reconciliation(engine, risk)
        except Exception:
            log.warning("[BOOT] startup_live_reconciliation failed (non-fatal)", exc_info=True)

    try:
        from core.execution.live_min_notional_gate import hydrate_live_reentry_cooldown

        _cd_n = hydrate_live_reentry_cooldown(engine)
        if _cd_n:
            log.info("[BOOT] live re-entry cooldowns active for %s pair(s)", _cd_n)
    except Exception:
        log.warning("[BOOT] live reentry cooldown hydrate failed (non-fatal)", exc_info=True)

    # ── Step 6: Capital tracker (mark-to-market total equity at startup) ─
    if mode == "paper":
        _quote_cash0 = float(engine.get_balance() or 0.0)
        _crypto0 = 0.0
        try:
            _open_val, _ = engine.paper_open_mtm()
            _crypto0 = float(_open_val or 0.0)
        except Exception:
            _crypto0 = 0.0
        _initial_equity = _quote_cash0 + _crypto0
    else:
        _bal0 = d.fetch_balance()
        _quote_cash0, _crypto0, _initial_equity = d.total_equity_from_balances(_bal0)
        if _initial_equity <= 0:
            _initial_equity = float(engine.get_balance() or 0.0)
    capital = CapitalTracker(_initial_equity)
    capital.boot_reset_if_corrupt(
        float(engine.get_balance() or 0.0),
        live_total_equity=_initial_equity,
    )
    risk.initialize(_initial_equity)
    try:
        from core.risk.adaptive_compression import log_compression_engine_status

        log_compression_engine_status(risk, startup=True, engine=engine)
    except Exception:
        log.debug("[COMPRESSION] startup log skipped", exc_info=True)
    _boot_quote = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    if _boot_quote == "USDT":
        log.warning(
            f"[BOOT] Equity MTM : {_initial_equity:,.2f} {_boot_quote} total "
            f"(cash {_quote_cash0:,.2f} + crypto {_crypto0:,.2f})"
        )
    else:
        log.warning(
            f"[BOOT] Equity MTM : {_initial_equity:,.0f} {_boot_quote} total "
            f"(cash {_quote_cash0:,.0f} + crypto {_crypto0:,.0f})"
        )

    setattr(engine, "_dashboard_equity", float(_initial_equity or 0))
    try:
        from core.risk.equity_snapshot import assess_equity_snapshot

        _boot_eq_ctx = assess_equity_snapshot(
            engine,
            quote_cash=_quote_cash0,
            crypto_mtm=_crypto0,
            total_equity=_initial_equity,
        )
        _initial_equity = float(_boot_eq_ctx.get("total_equity") or _initial_equity)
        setattr(engine, "_dashboard_equity", _initial_equity)
    except Exception:
        log.debug("[BOOT] equity snapshot assess skipped", exc_info=True)

    try:
        from core.ops.startup_lifecycle import run_startup_lifecycle

        _startup_ctx = run_startup_lifecycle(engine, risk=risk, health=health)
        log.warning(
            "[BOOT] Startup lifecycle trading_enabled=%s phases=%s",
            _startup_ctx.trading_enabled,
            len(_startup_ctx.phases_completed),
        )
    except Exception:
        log.warning("[BOOT] startup lifecycle failed (non-fatal)", exc_info=True)
        setattr(engine, "_trading_enabled", True)

    try:
        from core.ops.paths_layout import DIR_HEALTH
        from core.ops.safe_mode import SafeModeReason, get_safe_mode

        _legacy_lock = DIR_HEALTH / "equity_floor_lock.json"
        if _legacy_lock.is_file():
            _legacy_lock.unlink()
            log.warning("[BOOT] removed legacy equity_floor_lock.json")
        _sm = get_safe_mode()
        _sm.clear(SafeModeReason.EQUITY_FLOOR)
        setattr(engine, "_equity_floor_locked", False)
    except Exception:
        log.debug("[BOOT] legacy equity floor cleanup skipped", exc_info=True)

    if (
        wallet_gates_active()
        and bool(getattr(config, "EXCHANGE_RECOVERY_LIVE_ENABLED", False))
        and bool(getattr(config, "WALLET_STARTUP_ADOPT_ALL_ORPHANS", True))
    ):
        try:
            from core.recovery.position_recovery import adopt_all_untracked_wallet_positions

            _orphan_adopt = adopt_all_untracked_wallet_positions(
                engine,
                risk,
                persist=True,
                recovery_source="startup_wallet_orphan_adoption",
            )
            log.warning(
                "[BOOT] wallet orphan adoption synthetic=%s adopted=%s lessons=%s open=%s",
                _orphan_adopt.get("synthetic_restored"),
                _orphan_adopt.get("adopted_pairs"),
                _orphan_adopt.get("lessons_recorded"),
                _orphan_adopt.get("engine_open_after"),
            )
            setattr(engine, "_startup_orphan_adoption", dict(_orphan_adopt))
        except Exception:
            log.warning("[BOOT] wallet orphan adoption failed (non-fatal)", exc_info=True)

    try:
        # from core.ml.startup_reconcile import reconcile_runtime_state_from_shadow_store  # H72: shadow removed
        pass  # H72: shadow reconcile removed

        # reconcile_runtime_state_from_shadow_store(engine, risk=risk)  # H72: shadow removed
    except Exception:
        log.warning("[BOOT] shadow startup reconcile failed (non-fatal)", exc_info=True)

    cycle = 0
    quote_cash = 0.0
    total_equity = float(_initial_equity or engine.get_balance() or 0.0)
    btc_bias_last = "neutral"
    last_pairs_tracked = 0

    try:
        from core.exchange.bybit_exchange_sltp import maybe_disarm_exchange_sltp_on_startup

        maybe_disarm_exchange_sltp_on_startup()
    except Exception:
        log.debug("[BOOT] exchange sltp startup disarm skipped", exc_info=True)

    # ══════════════════════════════════════════
    # MAIN LOOP
    # ══════════════════════════════════════════
    _consecutive_crash = 0
    while _running:
        cycle += 1
        cycle_start = time.time()
        setattr(engine, "_runtime_cycle", int(cycle))
        # H80b: definisikan _slots_full di awal loop (sebelum semua penggunaan)
        _n_pos_loop = len(getattr(engine, "open_positions", []) or [])
        _max_pos_loop = int(getattr(config, "MAX_OPEN_POSITIONS", 8) or 8)
        _slots_full = _n_pos_loop >= _max_pos_loop
        # NEW — invalidate pair-character cache once per bot cycle
        try:
            from pair_affinity_engine import get_affinity_engine

            get_affinity_engine().begin_cycle(int(cycle))
        except Exception:
            log.debug("[AFFINITY] begin_cycle skipped", exc_info=True)
        log.info(
            f"[SWING] Cycle #{cycle} | {time.strftime('%Y-%m-%d %H:%M:%S')} | {engine.mode}"
        )
        if (
            cycle == int(getattr(config, "HISTORICAL_MEMORY_SANITIZER_DEFER_CYCLE", 5) or 5)
            and getattr(engine, "_historical_sanitizer_deferred", False)
            and not getattr(engine, "_historical_sanitizer_deferred_ran", False)
        ):
            try:
                from core.ml import shadow_portfolio_engine as spe
                from core.ml.historical_memory_sanitizer import run_historical_memory_sanitizer

                _san_store = spe.load_store(force=True)
                _san_report = run_historical_memory_sanitizer(_san_store, persist=True)
                setattr(engine, "_historical_sanitizer_deferred_ran", True)
                setattr(engine, "_historical_sanitizer_deferred", False)
                log.info(
                    "[HISTORICAL_SANITIZER] deferred_startup_run removed=%s rebuilt=%s",
                    _san_report.get("corrupted_trades_removed"),
                    _san_report.get("policies_rebuilt"),
                )
            except Exception:
                log.warning("[HISTORICAL_SANITIZER] deferred_startup_run failed", exc_info=True)
        try:
            from core.ops.runtime_pipeline_trace import reset_cycle_trace
            from core.execution.live_exchange_reconciliation import reset_cycle_exchange_cache

            reset_cycle_exchange_cache(cycle)
            reset_cycle_trace(cycle)
        except Exception:
            pass

        if cycle == 1 or cycle % 500 == 0:
            try:
                from core.ops.walk_forward_scheduler import maybe_run_scheduled_reopt

                maybe_run_scheduled_reopt(cycle=cycle)
            except Exception:
                log.debug("[WALK_FORWARD] scheduler check skipped", exc_info=True)

        _run_position_plane(engine, risk, cycle, label="pre_screen")

        # ── Step 1: API health ─────────────────
        api_ok = health.is_healthy()
        if not api_ok:
            cb_info = health.status()
            log.warning(f"[API-HEALTH] Degraded | rate={cb_info['error_rate']} — monitoring only")
            _monitor_positions(engine, risk, health)
            _persist_paper_snapshot(engine)
            log.warning(
                "[CYCLE_TIMING] cycle=%s duration=%.2fs",
                cycle,
                time.time() - cycle_start,
            )
            _foundation_cycle_hooks(
                engine,
                risk=risk,
                cycle=cycle,
                cycle_duration_s=time.time() - cycle_start,
            )
            _try_emit_runtime_dashboard_state(
                cycle=cycle,
                cycle_start=cycle_start,
                engine=engine,
                risk=risk,
                health=health,
                capital=capital,
                quote_cash=quote_cash,
                total_equity=total_equity,
                btc_bias_last=btc_bias_last,
                pairs_tracked=last_pairs_tracked,
                alerts=["API health degraded — pair scan skipped"],
                trading_paused=False,
                trading_pause_reason="",
            )
            _emit_wallet_consistency(
                engine, risk, cycle=cycle, total_equity=total_equity
            )
            _sleep(interval)
            continue

        # ── Step 2: Equity update ──────────────
        try:
            quote_cash, total_equity = _update_equity(risk, engine, health, cycle, capital)
            risk.check_daily_reset(total_equity)
        except Exception as _eq_err:
            log.error("[EQUITY_UPDATE] failed (continuing): %s", _eq_err, exc_info=True)

        # ── Step 2b: Sync wallet qty before monitoring (prevents stale sell qty) ──
        try:
            if getattr(engine, "open_positions", None):
                from core.execution.live_exchange_reconciliation import (
                    fetch_exchange_live_assets,
                    sync_tracked_position_qty_from_exchange,
                    sync_tracked_qty_from_flat_balances,
                )

                _ex = fetch_exchange_live_assets(engine)
                sync_tracked_position_qty_from_exchange(
                    engine,
                    _ex.get("material_assets"),
                    persist=True,
                )
                sync_tracked_qty_from_flat_balances(
                    engine,
                    _ex.get("balances"),
                    persist=True,
                )
        except Exception:
            log.debug("[PRE_MONITOR_QTY_SYNC] skipped", exc_info=True)

        # ── Tier-3 REST fallback when public WS realtime is down ──
        try:
            from core.exchange.realtime_tier3_fallback import run_tier3_pre_monitor_refresh

            _tier3_st = run_tier3_pre_monitor_refresh(
                engine=engine,
                watchlist=list(_active_pairs or []),
                cycle=int(cycle),
            )
            setattr(engine, "_tier3_fallback", dict(_tier3_st))
        except Exception:
            log.debug("[TIER3_FALLBACK] pre-monitor skipped", exc_info=True)

        # ── Public WS: subscribe held pairs before position monitor ──
        try:
            from core.exchange.exchange_ws_facade import (
                public_ws_sync_every_n_cycles,
                sync_public_ws_subscriptions,
            )

            _pub_sync_every = int(public_ws_sync_every_n_cycles())
            if _pub_sync_every > 0 and int(cycle) % _pub_sync_every == 0:
                _pub_sync = sync_public_ws_subscriptions(
                    engine=engine,
                    watchlist=_ws_sync_watchlist(engine),
                    cycle=int(cycle),
                )
                setattr(engine, "_last_public_ws_sync", _pub_sync)
        except Exception:
            log.debug("[PUBLIC_WS_SYNC] pre-monitor skipped", exc_info=True)

        # ── Step 3: Monitor open positions ─────
        # Use cached btc_bias here — no refetch on every cycle
        try:
            btc_bias = _get_btc_bias_cached(health)
        except Exception:
            btc_bias = btc_bias_last
        btc_bias_last = btc_bias
        try:
            _monitor_positions(engine, risk, health, btc_bias)
        except Exception as _mon_err:
            log.error("[MONITOR_POSITIONS] failed (continuing): %s", _mon_err, exc_info=True)
        try:
            run_light_live_reconciliation(engine, risk, cycle)
        except Exception:
            log.debug("[FAST_RECONCILE] skipped (non-fatal)", exc_info=True)
        try:
            periodic_live_reconciliation(engine, risk, cycle)
        except Exception:
            log.debug("[PERIODIC_RECONCILE] skipped (non-fatal)", exc_info=True)
        try:
            from core.execution.live_exchange_reconciliation import (
                maybe_periodic_live_exchange_reconcile,
            )

            maybe_periodic_live_exchange_reconcile(engine, risk, cycle)
        except Exception:
            log.debug("[LIVE_EXCHANGE_RECONCILE] periodic skipped", exc_info=True)

        # ── Deadlock protection ────────────────
        if (risk.state.open_positions >= soft_limit_open_positions()
                and engine.open_positions):
            max_hold_min = getattr(config, "MAX_HOLD_MINUTES", 360)
            now          = time.time()
            from execution import _unwrap_position as _uw_age

            def _opened(p) -> float:
                pp = _uw_age(p) or p
                return float(getattr(pp, "opened_at", 0) or 0)

            oldest_raw = max(engine.open_positions, key=lambda p: now - _opened(p))
            oldest = _uw_age(oldest_raw) or oldest_raw
            hold_min = (now - oldest.opened_at) / 60.0
            # PATCH DEADLOCK (21 Sep 2026): MAX_HOLD_MINUTES=0 berarti NONAKTIF
            # (lihat config.py: "MAX_HOLD_MINUTES=0 = nonaktif"), tetapi baris ini
            # memakai max_hold_min*2 sehingga ambangnya jadi 0 menit -> SEMUA posisi
            # dipaksa keluar tiap siklus saat book penuh. 0 harus dimaknai nonaktif.
            _deadlock_aktif = bool(max_hold_min) and max_hold_min > 0
            if _deadlock_aktif and hold_min >= max_hold_min * 2:
                log.warning(
                    f"[DEADLOCK] {oldest.pair} held={hold_min:.0f}min >= "
                    f"{max_hold_min*2}min — forcing time exit"
                )
                forced: list = []
                if str(getattr(config, "TRADING_MODE", "paper") or "paper").lower() == "live":
                    try:
                        from execution import _unwrap_position as _uw_dead

                        ol = _uw_dead(oldest) or oldest
                        fn = getattr(engine, "force_deadlock_exit", None)
                        if callable(fn):
                            c = fn(ol)
                            if c is not None:
                                forced.append(c)
                                log.warning(
                                    "[DEADLOCK_EXIT_FILLED] pair=%s id=%s",
                                    getattr(c, "pair", "?"),
                                    getattr(c, "id", "?"),
                                )
                            else:
                                log.error(
                                    "[DEADLOCK_EXIT_FAILED] pair=%s — sell did not confirm",
                                    getattr(ol, "pair", "?"),
                                )
                        else:
                            log.error(
                                "[DEADLOCK_EXIT_FAILED] engine has no force_deadlock_exit"
                            )
                    except Exception as de_err:
                        log.error(
                            "[DEADLOCK_EXIT_FAILED] %s",
                            de_err,
                            exc_info=True,
                        )
                try:
                    _finalize_closed_positions(engine, risk, health, forced)
                except Exception as fin_err:
                    log.error(
                        "[DEADLOCK_EXIT] finalize closed failed: %s",
                        fin_err,
                        exc_info=True,
                    )
                _monitor_positions(engine, risk, health, btc_bias)

        # ── Step 4: Risk gate ──────────────────
        ok, reason = risk.can_trade()
        if not ok:
            if cycle % 10 == 0:   # throttle log
                log.info(f"⛔ Trading paused: {reason}")
            _persist_paper_snapshot(engine)
            log.warning(
                "[CYCLE_TIMING] cycle=%s duration=%.2fs",
                cycle,
                time.time() - cycle_start,
            )
            _foundation_cycle_hooks(
                engine,
                risk=risk,
                cycle=cycle,
                cycle_duration_s=time.time() - cycle_start,
            )
            _try_emit_runtime_dashboard_state(
                cycle=cycle,
                cycle_start=cycle_start,
                engine=engine,
                risk=risk,
                health=health,
                capital=capital,
                quote_cash=quote_cash,
                total_equity=total_equity,
                btc_bias_last=btc_bias_last,
                pairs_tracked=last_pairs_tracked,
                alerts=[f"Trading paused: {reason}"],
                trading_paused=True,
                trading_pause_reason=str(reason),
            )
            _emit_wallet_consistency(
                engine, risk, cycle=cycle, total_equity=total_equity
            )
            _sleep(interval)
            continue

        # ── Step 5: Evaluate pairs (adaptive focus when book is full) ──
        cycle_focus: dict[str, Any] = {}
        cycle_sleep = float(interval)
        skip_new_entries = False
        treasury_block_msg = ""
        tripwire_block_msg = ""
        tripwire_snapshot: dict[str, Any] = {}
        if strategy_gates_active(engine):
            if wallet_gates_active():
                # Use cycle equity cash (data.fetch_balance) — get_balance() can read WS cache 0.
                free_quote = float(quote_cash or 0.0)
                if free_quote <= 0:
                    try:
                        free_quote = float(engine.get_balance())
                    except Exception:
                        free_quote = 0.0
            else:
                free_quote = float(engine.get_balance())
            skip_new_entries, treasury_block_msg = treasury_entry_blocked(free_quote)
            if skip_new_entries and cycle % 5 == 1:
                log.info(
                    "[CAPITAL] Free quote cash too low — skipping new entries | %s",
                    treasury_block_msg,
                )
                log.info(
                    "[CAPITAL_GATE] Portfolio management mode — monitoring positions only "
                    "(new entries suspended)"
                )

            try:
                from core.ops.tripwire_monitor import evaluate_tripwire

                _net_cap = float(getattr(capital, "baseline", 0) or 0) if capital else 0.0
                tripwire_snapshot = evaluate_tripwire(
                    total_equity=float(total_equity or 0),
                    open_position_count=len(getattr(engine, "open_positions", None) or []),
                    net_capital=_net_cap,
                    cycle=cycle,
                )
                if tripwire_snapshot.get("entries_paused"):
                    skip_new_entries = True
                    tripwire_block_msg = str(
                        tripwire_snapshot.get("entries_pause_reason") or "tripwire"
                    )
                    if cycle % 5 == 1:
                        log.warning(
                            "[TRIPWIRE] New entries paused — %s (open positions exit naturally)",
                            tripwire_block_msg,
                        )
                if tripwire_snapshot.get("run_deep_evaluation"):
                    try:
                        from core.ops.tripwire_evaluation import run_deep_evaluation

                        run_deep_evaluation(tripwire=tripwire_snapshot)
                    except Exception:
                        log.error("[TRIPWIRE] deep evaluation failed", exc_info=True)
                elif tripwire_snapshot.get("run_light_evaluation") and cycle % 30 == 1:
                    try:
                        from core.ops.tripwire_evaluation import run_light_evaluation

                        run_light_evaluation(tripwire=tripwire_snapshot)
                    except Exception:
                        log.debug("[TRIPWIRE] light evaluation skipped", exc_info=True)
            except Exception:
                log.debug("[TRIPWIRE] evaluate skipped", exc_info=True)

        try:
            from core.ops.overnight_safety import entries_paused_by_circuit, is_overnight_safe_mode

            _circuit_pause, _circuit_reason = entries_paused_by_circuit()
            if _circuit_pause and cycle % 5 == 1:
                log.warning("[CIRCUIT] New entries paused — %s", _circuit_reason)
            if is_overnight_safe_mode() and cycle % 20 == 1:
                log.info("[OVERNIGHT] Safe mode active — stricter gates, reduced exposure")
        except Exception:
            _circuit_pause, _circuit_reason = False, ""

        try:
            from core.ops.adaptive_cycle_focus import (
                log_cycle_focus,
                resolve_adaptive_cycle_focus,
            )

            cycle_focus = resolve_adaptive_cycle_focus(
                engine=engine,
                risk=risk,
                btc_bias=btc_bias,
                cycle=cycle,
                skip_new_entries=skip_new_entries,
                circuit_pause=_circuit_pause,
            )
            cycle_sleep = float(cycle_focus.get("loop_sleep_sec") or interval)
            setattr(engine, "_cycle_focus", dict(cycle_focus))
            log_cycle_focus(cycle_focus, cycle=cycle)
        except Exception:
            cycle_focus = {"mode": "scan", "loop_sleep_sec": interval}
            cycle_sleep = float(interval)
            setattr(engine, "_cycle_focus", dict(cycle_focus))

        pairs: list = []
        if cycle_focus.get("skip_pair_screening"):
            if cycle_focus.get("probe_watchlist"):
                try:
                    pairs = _get_active_pairs(
                        cycle,
                        health,
                        risk=risk,
                        engine=engine,
                        btc_bias=btc_bias,
                    )
                except Exception as _pair_err:
                    log.error("[GET_ACTIVE_PAIRS] probe failed: %s", _pair_err, exc_info=True)
                    pairs = list(cycle_focus.get("held_pairs") or [])
            else:
                try:
                    from core.intelligence.bybit_radar_pairs import merge_radar_for_monitor_eval

                    pairs = merge_radar_for_monitor_eval(
                        list(cycle_focus.get("held_pairs") or [])
                    )
                except Exception:
                    pairs = list(cycle_focus.get("held_pairs") or [])
            last_pairs_tracked = len(pairs)
            if cycle % 5 == 1:
                held_n = len(cycle_focus.get("held_pairs") or [])
                radar_n = max(0, len(pairs) - held_n)
                log.info(
                    "[ADAPTIVE_FOCUS] Portfolio monitor — %d held + %d radar eval, screening skipped%s",
                    held_n,
                    radar_n,
                    " (watchlist probe)" if cycle_focus.get("probe_watchlist") else "",
                )
        else:
            try:
                pairs = _get_active_pairs(
                    cycle,
                    health,
                    risk=risk,
                    engine=engine,
                    btc_bias=btc_bias,
                )
            except Exception as _pair_err:
                log.error("[GET_ACTIVE_PAIRS] failed (continuing): %s", _pair_err, exc_info=True)
                pairs = []
            last_pairs_tracked = len(pairs)

        try:
            from core.events.engine import get_event_discovery_engine

            _ede = get_event_discovery_engine()
            _event_candidates = _ede.tick(
                list(pairs or []),
                btc_bias=str(btc_bias_last or "neutral"),
                cycle=int(cycle),
            )
            setattr(engine, "_event_radar", _ede.dashboard_snapshot())
            setattr(engine, "_event_candidates", _event_candidates)
            try:
                from core.events.phase_config import full_event_discovery

                if full_event_discovery():
                    adds = _ede.watchlist_additions()
                    if adds:
                        _merge_active_pairs(adds)
                        pairs = list(dict.fromkeys(list(pairs or []) + adds))
                    need_deep = _ede.pairs_needing_on_demand_deep()
                    if need_deep:
                        from core.analysis.on_demand_scanner import deep_analyze_pairs

                        deep_analyze_pairs(
                            need_deep,
                            btc_bias=str(btc_bias_last or "neutral"),
                            risk=risk,
                        )
            except Exception:
                log.debug("[EVENT_PHASE4] watchlist merge skipped", exc_info=True)
        except Exception:
            log.debug("[EVENT_ENGINE] tick skipped", exc_info=True)

        try:
            import config as _cfg_pub2

            from core.exchange.exchange_ws_facade import (
                public_ws_sync_every_n_cycles,
                sync_public_ws_subscriptions,
            )

            if int(public_ws_sync_every_n_cycles()) > 0:
                _pub_sync2 = sync_public_ws_subscriptions(
                    engine=engine,
                    watchlist=list(pairs or []),
                    cycle=int(cycle),
                )
                setattr(engine, "_last_public_ws_sync_watchlist", _pub_sync2)
        except Exception:
            log.debug("[PUBLIC_WS_SYNC] watchlist skipped", exc_info=True)

        # FIX H80 (27 Sep 2026): _slots_full dipakai di main() tapi hanya
        # didefinisikan di _get_active_pairs() -> NameError + crash-loop.
        # Semantik disamakan dengan _get_active_pairs baris 1372-1374.
        _slots_full = len(getattr(engine, "open_positions", []) or []) >= int(
            getattr(config, "MAX_OPEN_POSITIONS", 8) or 8
        )
        if not cycle_focus.get("skip_pair_screening"):
            try:
                from core.ml.shadow_live_recommendations import refresh_shadow_live_cache

                refresh_shadow_live_cache(engine)
            except Exception:
                log.debug("[SHADOW_LIVE_REC] cache refresh skipped", exc_info=True)

        live_scan_skipped = bool(
            skip_new_entries
            or _circuit_pause
            or cycle_focus.get("skip_pair_screening")
        )
        live_screened_count = 0

        market_conviction_ctx: dict = {}
        conviction_entry_blocked = False
        conviction_block_msg = ""
        low_liq_session_blocked = False
        low_liq_session_block_msg = ""
        try:
            from core.risk.low_liq_session_gate import low_liq_session_blocks_entry

            low_liq_session_blocked, low_liq_session_block_msg = low_liq_session_blocks_entry()
            if low_liq_session_blocked and cycle % 5 == 1:
                from core.risk.low_liq_session_gate import log_low_liq_session_block

                log_low_liq_session_block()
        except Exception:
            log.debug("[LOW_LIQ_SESSION] gate check skipped", exc_info=True)
        if strategy_gates_active(engine) and not cycle_focus.get("skip_pair_screening"):
            try:
                from core.intelligence.market_sentiment_engine import compute_sentiment_from_engine

                compute_sentiment_from_engine(
                    engine, btc_bias=btc_bias, cycle=cycle, emit_every_n=100
                )
            except Exception:
                pass
            try:
                from core.intelligence.sector_commander import tick_sector_commander

                tick_sector_commander(engine)
            except Exception:
                pass
            try:
                from core.intelligence.cross_sectional_alpha import tick_cross_sectional_alpha

                tick_cross_sectional_alpha(engine)
            except Exception:
                pass
            try:
                from core.intelligence.market_conviction_engine import (
                    entries_blocked_by_conviction,
                    evaluate_market_conviction,
                )

                market_conviction_ctx = evaluate_market_conviction(
                    engine, risk=risk, btc_bias=btc_bias, cycle=cycle
                )
                conviction_entry_blocked, conviction_block_msg = entries_blocked_by_conviction(
                    engine
                )
                if conviction_entry_blocked and cycle % 5 == 1:
                    log.warning(
                        "[MARKET_CONVICTION] New entries blocked — %s score=%.0f state=%s",
                        conviction_block_msg,
                        float(market_conviction_ctx.get("market_conviction_score") or 0),
                        market_conviction_ctx.get("market_state") or "?",
                    )
            except Exception:
                log.debug("[MARKET_CONVICTION] evaluate skipped", exc_info=True)

        orch_skip = ""
        if cycle_focus.get("skip_pair_screening"):
            orch_skip = f"adaptive_focus:{cycle_focus.get('reason', 'portfolio_monitor')}"
        elif skip_new_entries:
            orch_skip = f"treasury:{treasury_block_msg[:40]}"
        elif tripwire_block_msg:
            orch_skip = f"tripwire:{tripwire_block_msg[:40]}"
        elif _circuit_pause:
            orch_skip = f"circuit:{_circuit_reason}"
        elif conviction_entry_blocked:
            orch_skip = f"conviction:{conviction_block_msg[:40]}"
        elif low_liq_session_blocked:
            orch_skip = f"low_liq:{low_liq_session_block_msg[:40]}"

        if cycle % 5 == 1 and not cycle_focus.get("skip_pair_screening"):
            if skip_new_entries:
                log.info(
                    "[CAPITAL_GATE] Pair scan skipped (%d pairs idle) | btc_bias=%s",
                    len(pairs),
                    btc_bias,
                )
            else:
                log.info(f"Scanning {len(pairs)} pairs | btc_bias={btc_bias}")

        use_consensus_ranking = False
        try:
            from core.intelligence.live_ranking_selector import ranking_enabled_for_engine

            use_consensus_ranking = ranking_enabled_for_engine(engine)
        except Exception:
            pass

        def _handle_pair_eval_error(pair_name: str, e: Exception) -> None:
            err_str = str(e).lower()
            is_api_error = any(
                k in err_str
                for k in (
                    "timeout",
                    "connection",
                    "http",
                    "network",
                    "socket",
                    "ssl",
                    "reset",
                    "refused",
                    "unavailable",
                )
            )
            if is_api_error:
                log.error(f"[{pair_name}] Exchange error: {e}", exc_info=True)
                health.record_error(f"evaluate:{pair_name}", category="exchange")
            else:
                log.error(f"[{pair_name}] Internal error (not API): {e}", exc_info=True)
                try:
                    from core.ops.overnight_safety import record_runtime_error

                    record_runtime_error()
                except Exception:
                    pass

        if not cycle_focus.get("skip_pair_screening"):
            if use_consensus_ranking:
                entry_candidates: list = []
                ok, reason = risk.can_trade()
                scan_allowed = (
                    _running
                    and ok
                    and health.is_healthy()
                    and not skip_new_entries
                    and not _circuit_pause
                    and not conviction_entry_blocked
                    and not low_liq_session_blocked
                )
                if not ok:
                    log.info(f"⛔ Pair scan halted: {reason}")
                elif not health.is_healthy():
                    log.warning("⚠️  API degraded — stopping pair scan")
                elif conviction_entry_blocked:
                    if cycle % 5 == 1:
                        log.info(
                            "⛔ Pair scan halted: market conviction HOSTILE (%s)",
                            conviction_block_msg,
                        )
                elif low_liq_session_blocked:
                    if cycle % 5 == 1:
                        log.info(
                            "⛔ Pair scan halted: %s",
                            low_liq_session_block_msg,
                        )
                elif scan_allowed and not _slots_full:
                    from core.ops.scan_performance import screen_pairs_batch
                    from core.ops.screen_rotation import prepare_screen_watchlist
                    from core.ops.wallet_monitoring import apply_wallet_screen_tiers
                    log.info("[F1c] scan consensus path: slots_full=%s scan_allowed=%s", _slots_full, scan_allowed)

                    try:
                        from core.ops.phase1_validation import reset_cycle_funnel

                        reset_cycle_funnel()
                    except Exception:
                        pass

                    tiered_pairs = apply_wallet_screen_tiers(list(pairs), engine, cycle=cycle)
                    try:
                        from core.events.engine import get_event_discovery_engine
                        from core.ops.adaptive_cycle_focus import held_live_pairs

                        _ede_scr = get_event_discovery_engine()
                        screen_pairs = _ede_scr.resolve_screening(
                            tiered_pairs,
                            held_pairs=held_live_pairs(engine),
                            btc_bias=btc_bias,
                            cycle=cycle,
                        )
                        setattr(engine, "_event_radar", _ede_scr.dashboard_snapshot())
                    except Exception:
                        log.debug("[EVENT_ENGINE] resolve_screening skipped", exc_info=True)
                        screen_pairs = prepare_screen_watchlist(tiered_pairs, cycle=cycle)

                    # ── Pair Hermes melewati penyaring rule engine ────────
                    #
                    # INI titik yang menentukan, bukan penyisipan watchlist.
                    # Terukur di produksi sebelum perbaikan ini:
                    #
                    #   watchlist        61 pair (usulan Hermes ada semua)
                    #     wallet_screen_tiers() + resolve_screening()
                    #   SCREEN_BATCH      6 pair  <- 55 mati di sini
                    #
                    # Kedua penyaring itu mekanisme RULE ENGINE. Selama
                    # usulan Hermes harus melewatinya, yang sampai ke
                    # gerbang otak adalah pilihan rule engine — dan Hermes
                    # cuma boleh memveto, bukan memilih.
                    #
                    # Pair rule engine TIDAK dibuang: mereka tetap
                    # dievaluasi lalu ditolak gerbang, dan penolakan itu
                    # jadi bayangan pembanding.
                    try:
                        from core.brain import watchlist as _bwl2

                        screen_pairs, _sisip_scr = _bwl2.sisipkan_screening(
                            list(screen_pairs or []), normalisasi=config.normalize_pair
                        )
                        if _sisip_scr:
                            log.info(
                                "[OTAK] %d pair Hermes melewati penyaring: %s",
                                len(_sisip_scr), ", ".join(_sisip_scr[:8]),
                            )
                    except Exception:
                        log.debug("[OTAK] penyisipan screening dilewati", exc_info=True)

                    def _screen_for_ranking(pair: str):
                        return _evaluate_pair(
                            pair, engine, risk, health, btc_bias, defer_commit=True
                        )

                    _screen_hb = _make_position_monitor_heartbeat(
                        engine, risk, health, lambda: btc_bias
                    )
                    screen_rows = screen_pairs_batch(
                        screen_pairs,
                        _screen_for_ranking,
                        cycle_start=cycle_start,
                        cycle=cycle,
                        heartbeat_fn=_screen_hb,
                    )
                    live_screened_count = len(screen_rows or [])
                    for row in screen_rows:
                        pair = row.pair
                        if row.result:
                            entry_candidates.append(row.result)
                        try:
                            from core.intelligence.consensus_rejection_forensic import (
                                record_pair_forensic,
                            )

                            record_pair_forensic(
                                pair=pair,
                                engine=engine,
                                btc_bias=btc_bias,
                                qualified=bool(row.result),
                            )
                        except Exception:
                            pass
                        if row.outcome == "error" and row.error is not None:
                            if isinstance(row.error, TypeError):
                                log.error(
                                    f"[{pair}] Internal TypeError (not an API error): {row.error}",
                                    exc_info=True,
                                )
                            else:
                                _handle_pair_eval_error(pair, row.error)

                try:
                    from core.intelligence.live_ranking_selector import (
                        entry_slots_for_cycle,
                        log_consensus_ranking,
                        rank_and_select,
                        rank_entry_candidates,
                    )
                    from core.risk.exposure_governance import (
                        effective_exposure_count,
                        using_bullish_reserve_band,
                    )

                    slots = entry_slots_for_cycle(risk, engine, btc_bias=btc_bias)
                    eff_now = effective_exposure_count(risk=risk, engine=engine)
                    min_consensus = float(
                        getattr(config, "CONSENSUS_MIN_SCORE", 55.0) or 55.0
                    )
                    if slots > 0 and using_bullish_reserve_band(
                        eff=eff_now, risk=risk, btc_bias=btc_bias
                    ):
                        min_consensus = float(
                            getattr(config, "BULLISH_RESERVE_MIN_CONSENSUS_SCORE", 58.0) or 58.0
                        )
                    ranked_preview = []
                    if entry_candidates:
                        ranked_preview = rank_entry_candidates(
                            entry_candidates, engine=engine
                        )
                    if entry_candidates or cycle % 5 == 1:
                        log.info(
                            "[CONSENSUS_SCREEN] cycle=%s candidates=%s slots=%s min_consensus=%.1f",
                            cycle,
                            len(entry_candidates),
                            slots,
                            min_consensus,
                        )
                    if (
                        slots <= 0
                        and ranked_preview
                        and bool(getattr(config, "LIVE_ROTATION_ENABLED", True))
                    ):
                        best = ranked_preview[0]
                        if float(best.get("consensus_score") or 0) >= min_consensus:
                            try:
                                from core.execution.live_position_rotation import (
                                    try_free_slot_via_rotation,
                                )

                                rot_ok, rot_note, closed_rot = try_free_slot_via_rotation(
                                    engine,
                                    risk,
                                    best,
                                    btc_bias=btc_bias,
                                )
                                if rot_ok and closed_rot is not None:
                                    _finalize_closed_positions(
                                        engine, risk, health, [closed_rot]
                                    )
                                    slots = entry_slots_for_cycle(
                                        risk, engine, btc_bias=btc_bias
                                    )
                                    log.info(
                                        "[LIVE_ROTATION_SLOT] slots=%s note=%s",
                                        slots,
                                        rot_note,
                                    )
                            except Exception as rot_err:
                                log.debug(
                                    "[LIVE_ROTATION] skipped: %s", rot_err, exc_info=True
                                )
                    selected = rank_and_select(
                        entry_candidates,
                        max_n=slots,
                        min_consensus_score=min_consensus,
                        engine=engine,
                    )
                    if entry_candidates:
                        log_consensus_ranking(
                            selected, entry_candidates, engine=engine
                        )
                    for cand in selected:
                        if not _running:
                            break
                        cp = str(cand.get("pair") or "")
                        ok, reason = risk.can_trade(cp)
                        if not ok:
                            log.info("⛔ Ranking commit halted: %s", reason)
                            break
                        _commit_qualified_entry(
                            pair=cp,
                            engine=engine,
                            risk=risk,
                            health=health,
                            signal=cand["signal"],
                            decision_trace=cand["decision_trace"],
                            post_pred=cand.get("post_pred"),
                            pre_regime=str(cand.get("pre_regime") or ""),
                            current_price_quote=float(cand.get("current_price_quote") or 0),
                            ob_met=cand.get("ob_met"),
                            eff=int(cand.get("eff") or 0),
                        )
                    try:
                        from core.ops.phase1_validation import flush_cycle_funnel

                        flush_cycle_funnel(
                            candidates=int(live_screened_count or len(screen_rows or [])),
                            qualified=len(entry_candidates),
                            top_n=len(selected),
                            cycle=cycle,
                        )
                    except Exception:
                        pass
                except Exception as rank_err:
                    log.error("[CONSENSUS_RANKING] failed: %s", rank_err, exc_info=True)
            else:
                ok, reason = risk.can_trade()
                scan_allowed = (
                    _running
                    and ok
                    and health.is_healthy()
                    and not skip_new_entries
                    and not _circuit_pause
                    and not conviction_entry_blocked
                    and not low_liq_session_blocked
                )
                if not ok:
                    log.info(f"⛔ Pair scan halted: {reason}")
                elif not health.is_healthy():
                    log.warning("⚠️  API degraded — stopping pair scan")
                elif conviction_entry_blocked:
                    if cycle % 5 == 1:
                        log.info(
                            "⛔ Pair scan halted: market conviction HOSTILE (%s)",
                            conviction_block_msg,
                        )
                elif low_liq_session_blocked:
                    if cycle % 5 == 1:
                        log.info(
                            "⛔ Pair scan halted: %s",
                            low_liq_session_block_msg,
                        )
                elif scan_allowed and not _slots_full:
                    from core.ops.scan_performance import screen_pairs_batch
                    from core.ops.screen_rotation import prepare_screen_watchlist
                    from core.ops.wallet_monitoring import apply_wallet_screen_tiers

                    tiered_pairs = apply_wallet_screen_tiers(list(pairs), engine, cycle=cycle)
                    try:
                        from core.events.engine import get_event_discovery_engine
                        from core.ops.adaptive_cycle_focus import held_live_pairs

                        _ede_scr = get_event_discovery_engine()
                        screen_pairs = _ede_scr.resolve_screening(
                            tiered_pairs,
                            held_pairs=held_live_pairs(engine),
                            btc_bias=btc_bias,
                            cycle=cycle,
                        )
                        setattr(engine, "_event_radar", _ede_scr.dashboard_snapshot())
                    except Exception:
                        log.debug("[EVENT_ENGINE] resolve_screening skipped", exc_info=True)
                        screen_pairs = prepare_screen_watchlist(tiered_pairs, cycle=cycle)

                    # ── Pair Hermes melewati penyaring rule engine ────────
                    #
                    # INI titik yang menentukan, bukan penyisipan watchlist.
                    # Terukur di produksi sebelum perbaikan ini:
                    #
                    #   watchlist        61 pair (usulan Hermes ada semua)
                    #     wallet_screen_tiers() + resolve_screening()
                    #   SCREEN_BATCH      6 pair  <- 55 mati di sini
                    #
                    # Kedua penyaring itu mekanisme RULE ENGINE. Selama
                    # usulan Hermes harus melewatinya, yang sampai ke
                    # gerbang otak adalah pilihan rule engine — dan Hermes
                    # cuma boleh memveto, bukan memilih.
                    #
                    # Pair rule engine TIDAK dibuang: mereka tetap
                    # dievaluasi lalu ditolak gerbang, dan penolakan itu
                    # jadi bayangan pembanding.
                    try:
                        from core.brain import watchlist as _bwl2

                        screen_pairs, _sisip_scr = _bwl2.sisipkan_screening(
                            list(screen_pairs or []), normalisasi=config.normalize_pair
                        )
                        if _sisip_scr:
                            log.info(
                                "[OTAK] %d pair Hermes melewati penyaring: %s",
                                len(_sisip_scr), ", ".join(_sisip_scr[:8]),
                            )
                    except Exception:
                        log.debug("[OTAK] penyisipan screening dilewati", exc_info=True)

                    def _screen_direct(pair: str):
                        _evaluate_pair(pair, engine, risk, health, btc_bias)
                        return None

                    _screen_hb = _make_position_monitor_heartbeat(
                        engine, risk, health, lambda: btc_bias
                    )
                    screen_rows = screen_pairs_batch(
                        screen_pairs,
                        _screen_direct,
                        cycle_start=cycle_start,
                        cycle=cycle,
                        heartbeat_fn=_screen_hb,
                    )
                    live_screened_count = len(screen_rows or [])
                    for row in screen_rows:
                        if row.outcome == "error" and row.error is not None:
                            pair = row.pair
                            if isinstance(row.error, TypeError):
                                log.error(
                                    f"[{pair}] Internal TypeError (not an API error): {row.error}",
                                    exc_info=True,
                                )
                            else:
                                _handle_pair_eval_error(pair, row.error)

        global _cycles_since_signal
        _st = _get_skip_stats()
        if int(_st.get("signals_generated", 0) or 0) > 0:
            _cycles_since_signal = 0
        else:
            _cycles_since_signal += 1

        # ── Step 6: Periodic summary ───────────
        if cycle % 10 == 0:
            log.info(f"Risk   : {risk.summary()}")
            log.info(f"Perf   : {engine.performance()}")
            log_learning_summary()
            try:
                from core.behavior.trade_quality_memory import rebuild_memory
                from core.ml.confidence_calibrator import rebuild_calibration
                from core.analytics.post_trade_analytics import compute_analytics_snapshot

                rebuild_memory()
                rebuild_calibration()   # now rebuilds live + shadow independently
                compute_analytics_snapshot(persist=True, incremental=True)
            except Exception:
                log.debug("[INTELLIGENCE] periodic rebuild skipped", exc_info=True)
            try:
                from core.ops.hybrid_gate_forensics import backfill_future_returns

                backfill_future_returns(max_rows=8)
            except Exception:
                log.debug("[HYBRID_FORENSICS] backfill skipped", exc_info=True)
            # Calibration health telemetry every 500 cycles
            if cycle % 500 == 0:
                try:
                    from core.ml.confidence_calibrator import emit_calibration_health
                    emit_calibration_health(cycle)
                except Exception:
                    pass
            write_daily_summary()
            print_terminal_summary()
            pnl_quote, pnl_pct = capital.true_pnl(total_equity)
            sign = "+" if pnl_pct >= 0 else ""
            q = quote_asset()
            log.warning(
                "[STATS] pnl=%s (%s%.2f%%) | net_capital=%s",
                fmt_money(pnl_quote, quote=q),
                sign,
                abs(pnl_pct),
                fmt_money(capital.net_capital, quote=q),
            )
            log.info(f"Health : {health.status()}")
            log.info(f"Filters: {_get_skip_stats()}")
            _reset_skip_stats()   # reset counters every summary period
            log_portfolio_snapshot(
                engine=engine,
                risk=risk,
                capital=capital,
                quote_cash=quote_cash,
                total_equity=total_equity,
            )
            try:
                from core.ops.startup_lifecycle import trading_active
                from core.ops.telegram_notifier import maybe_send_status_report
                from execution import _unwrap_position

                notional = 0.0
                for raw in getattr(engine, "open_positions", []) or []:
                    p = _unwrap_position(raw) or raw
                    if p is None:
                        continue
                    ep = float(getattr(p, "entry_price", 0) or 0)
                    qty = abs(float(getattr(p, "qty", 0) or 0))
                    notional += ep * qty
                eq = max(float(total_equity or 0), 1.0)
                util_pct = (notional / eq) * 100.0
                pnl_q, pnl_p = capital.true_pnl(total_equity)
                maybe_send_status_report(
                    cycle=cycle,
                    equity=float(total_equity or 0),
                    cash=float(quote_cash or 0),
                    open_positions=len(getattr(engine, "open_positions", []) or []),
                    capital_util_pct=util_pct,
                    trading_active=trading_active(engine),
                    pnl_quote=float(pnl_q or 0),
                    pnl_pct=float(pnl_p or 0),
                )
                from core.ops.api_key_reminder import maybe_notify_telegram

                maybe_notify_telegram(cycle=int(cycle))
            except Exception:
                log.debug("[TELEGRAM] status report skipped", exc_info=True)

        try:
            if config.TRADING_MODE == "paper":
                from core.persistence.live_positions_persistence import (
                    persist_paper_positions_from_engine,
                )
                from core.persistence.paper_wallet_state import persist_paper_engine_balance

                persist_paper_positions_from_engine(
                    getattr(engine, "open_positions", []) or [],
                    log_tag="[PAPER PERSISTENCE]",
                )
                # H58: hitung cash dari posisi, bukan engine._balance
                # karena engine._balance bisa ditimpa oleh proses lain
                try:
                    from core.persistence.paper_wallet_state import modal_awal_paper
                    _starting = modal_awal_paper()
                    _realized = float(getattr(engine, "_paper_pnl", 0) or 0)
                    _positions = getattr(engine, "open_positions", []) or []
                    _total_cost = sum(
                        float(getattr(pp, "entry_price", 0) or 0) * float(getattr(pp, "qty", 0) or 0)
                        for pp in _positions
                    )
                    _correct_cash = _starting - _total_cost + _realized
                    from core.persistence.paper_wallet_state import save_paper_wallet_state
                    save_paper_wallet_state(
                        cash_quote=_correct_cash,
                        realized_pnl=_realized,
                    )
                    engine._balance = _correct_cash
                    engine.cash = _correct_cash
                except Exception:
                    persist_paper_engine_balance(engine)
            else:
                write_live_positions(engine.open_positions, engine=engine, risk=risk)
        except Exception as wlp_err:
            log.error(
                "[POSITIONS] cycle persist failed (continuing cycle): %s",
                wlp_err,
                exc_info=True,
            )
        log.warning(
            "[CYCLE_TIMING] cycle=%s duration=%.2fs",
            cycle,
            time.time() - cycle_start,
        )
        setattr(engine, "_telegram_equity", float(total_equity or 0))
        setattr(engine, "_telegram_cash", float(quote_cash or 0))
        setattr(engine, "_dashboard_capital", capital)
        _foundation_cycle_hooks(
            engine,
            risk=risk,
            cycle=cycle,
            cycle_duration_s=time.time() - cycle_start,
        )
        _ui_alerts = []
        if skip_new_entries and treasury_block_msg:
            _ui_alerts.append(f"Capital gate: {treasury_block_msg[:100]}")
        if skip_new_entries and tripwire_block_msg:
            _ui_alerts.append(f"Tripwire pause: {tripwire_block_msg[:100]}")
        _try_emit_runtime_dashboard_state(
            cycle=cycle,
            cycle_start=cycle_start,
            engine=engine,
            risk=risk,
            health=health,
            capital=capital,
            quote_cash=quote_cash,
            total_equity=total_equity,
            btc_bias_last=btc_bias_last,
            pairs_tracked=last_pairs_tracked,
            alerts=_ui_alerts,
            trading_paused=False,
            trading_pause_reason="",
        )
        _emit_wallet_consistency(
            engine, risk, cycle=cycle, total_equity=total_equity
        )
        # Realtime exit: publish each open position's stop/target so WS ticks can
        # wake us mid-sleep, then sleep interruptibly. On a price breach we run an
        # immediate exit check instead of waiting out the full inter-cycle sleep.
        _publish_realtime_exit_triggers(engine)
        if _interruptible_sleep(cycle_sleep):
            log.info("[REALTIME_EXIT] WS price breach — running immediate exit check")
            try:
                _monitor_positions(engine, risk, health, btc_bias)
                _publish_realtime_exit_triggers(engine)
            except Exception:
                log.error("[REALTIME_EXIT] immediate monitor failed", exc_info=True)

    log.info("Bot stopped.")
    try:
        from core.ops.runtime_authority import (
            release_analytics_rebuild_lease,
            release_runtime_lock,
        )

        release_analytics_rebuild_lease()
        release_runtime_lock()
    except Exception:
        log.debug("[SHUTDOWN] runtime authority cleanup skipped", exc_info=True)
    try:
        from core.execution.live_exchange_reconciliation import shutdown_live_reconciliation_guard
        shutdown_live_reconciliation_guard(engine, risk, open_positions=engine.open_positions)
    except Exception as _sg_err:
        log.debug("[SHUTDOWN] reconcile guard skipped: %s", _sg_err, exc_info=True)
    try:
        if config.TRADING_MODE == "paper":
            from core.persistence.live_positions_persistence import (
                persist_paper_positions_from_engine,
            )
            from core.persistence.paper_wallet_state import persist_paper_engine_balance

            persist_paper_positions_from_engine(
                getattr(engine, "open_positions", []) or [],
                log_tag="[SHUTDOWN PAPER]",
            )
            # H58: hitung cash dari posisi saat shutdown
            try:
                from core.persistence.paper_wallet_state import modal_awal_paper
                _starting = modal_awal_paper()
                _realized = float(getattr(engine, "_paper_pnl", 0) or 0)
                _positions = getattr(engine, "open_positions", []) or []
                _total_cost = sum(
                    float(getattr(pp, "entry_price", 0) or 0) * float(getattr(pp, "qty", 0) or 0)
                    for pp in _positions
                )
                _correct_cash = _starting - _total_cost + _realized
                from core.persistence.paper_wallet_state import save_paper_wallet_state
                save_paper_wallet_state(
                    cash_quote=_correct_cash,
                    realized_pnl=_realized,
                )
                engine._balance = _correct_cash
                engine.cash = _correct_cash
            except Exception:
                persist_paper_engine_balance(engine)
            log.info("[SHUTDOWN] clean_exit — paper_positions.json snapshot written")
        else:
            write_live_positions(engine.open_positions)
            log.info("[SHUTDOWN] clean_exit — live_positions.json snapshot written")
    except Exception as se:
        log.error("[SHUTDOWN] position snapshot failed: %s", se, exc_info=True)
    log.info(f"Performance : {engine.performance()}")
    log.info(f"Risk state  : {risk.summary()}")


def _sleep(seconds: int = None) -> None:
    """Sleep for seconds, waking immediately on SIGINT."""
    duration = seconds or getattr(config, "LOOP_INTERVAL_SEC", 90)
    end = time.time() + duration
    while _running and time.time() < end:
        time.sleep(min(1, end - time.time()))


def _interruptible_sleep(seconds: float = None) -> bool:
    """Sleep like ``_sleep`` but return True early if a WS price breach wakes us.

    All order execution still happens in this (main) thread — the websocket only
    sets a wake event. Falls back to a plain sleep if the realtime bridge is
    unavailable for any reason.
    """
    duration = float(seconds if seconds is not None else getattr(config, "LOOP_INTERVAL_SEC", 90) or 90)
    try:
        from core.exchange.realtime_exit_signal import wait as _wait_exit
    except Exception:
        _sleep(duration)
        return False
    end = time.time() + duration
    while _running and time.time() < end:
        remaining = end - time.time()
        if _wait_exit(min(1.0, remaining)):
            return _running
    return False


def _publish_realtime_exit_triggers(engine) -> None:
    """Publish each open long's protective stop and take-profit to the WS bridge.

    ``sync_published_profit_floor_to_stop`` keeps ``pos.stop_loss`` aligned with the
    published profit floor so WS wake events execute the same level in
    ``check_positions``.
    """
    try:
        from core.exchange.realtime_exit_signal import (
            publish_triggers,
            sync_active_pairs,
        )
        from execution import _unwrap_position
    except Exception:
        return
    active: list[str] = []
    try:
        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            pair = str(getattr(pos, "pair", "") or "").strip()
            if not pair:
                continue
            try:
                from execution import sync_published_profit_floor_to_stop

                stop = sync_published_profit_floor_to_stop(pos)
            except Exception:
                stop = float(getattr(pos, "stop_loss", 0.0) or 0.0)
                log.debug(
                    "[REALTIME_EXIT] profit floor sync skipped pair=%s",
                    pair,
                    exc_info=True,
                )
            target = float(getattr(pos, "take_profit", 0.0) or 0.0)
            publish_triggers(pair, stop=stop, target=target, short=str(getattr(pos, "direction", "long") or "long").strip().lower() == "short")
            active.append(pair)
        sync_active_pairs(active)
    except Exception:
        log.debug("[REALTIME_EXIT] publish triggers skipped", exc_info=True)
    # F2: write_state dipindah ke sini supaya selalu jalan walau import gagal
    try:
        from core.exchange.realtime_exit_signal import write_state as _write_exit_state
        _repo_dir = os.path.dirname(os.path.abspath(__file__))
        _write_exit_state(os.path.join(_repo_dir, "data", "realtime_exit_state.json"))
    except Exception:
        log.debug("[REALTIME_EXIT] write_state failed", exc_info=True)


if __name__ == "__main__":
    try:
        main()
    except SystemExit as _exit:
        if _exit.code not in (None, 0):
            log.critical("[MAIN_EXIT] code=%s", _exit.code)
        raise
    except Exception:
        log.critical("[FATAL_MAIN_EXIT] unhandled exception", exc_info=True)
        raise