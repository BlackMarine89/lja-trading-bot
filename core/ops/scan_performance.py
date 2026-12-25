"""
Scanner / pair-analysis performance guards and timing instrumentation.
"""

from __future__ import annotations

import logging
import time
from concurrent.futures import (
    FIRST_COMPLETED,
    TimeoutError as FuturesTimeout,
    as_completed,
    wait,
)
from dataclasses import dataclass
from typing import Any, Callable, TypeVar

import config

log = logging.getLogger(__name__)

T = TypeVar("T")


class StageTimer:
    """Context manager for [SCAN_STAGE_TIMING] / [PERSISTENCE_TIMING] logs."""

    def __init__(self, stage: str, *, pair_count: int = 0, extra: str = "") -> None:
        self.stage = stage
        self.pair_count = pair_count
        self.extra = extra
        self.t0 = 0.0
        self.elapsed_ms = 0.0

    def __enter__(self) -> "StageTimer":
        self.t0 = time.monotonic()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.elapsed_ms = (time.monotonic() - self.t0) * 1000.0
        tag = self.stage.upper()
        if tag.startswith("SCAN"):
            log.info(
                "[SCAN_STAGE_TIMING] stage=%s duration_ms=%.0f pairs=%s %s",
                self.stage,
                self.elapsed_ms,
                self.pair_count,
                self.extra or "-",
            )
        elif tag.startswith("PERSIST") or tag.startswith("ORCH"):
            log.info(
                "[PERSISTENCE_TIMING] stage=%s duration_ms=%.0f %s",
                self.stage,
                self.elapsed_ms,
                self.extra or "-",
            )
        elif tag.startswith("QUEUE"):
            log.info(
                "[QUEUE_FLUSH_TIMING] stage=%s duration_ms=%.0f pairs=%s %s",
                self.stage,
                self.elapsed_ms,
                self.pair_count,
                self.extra or "-",
            )
        else:
            log.info(
                "[SCAN_STAGE_TIMING] stage=%s duration_ms=%.0f pairs=%s %s",
                self.stage,
                self.elapsed_ms,
                self.pair_count,
                self.extra or "-",
            )
        return False


def log_pair_analysis_timing(
    pair: str,
    duration_ms: float,
    *,
    outcome: str = "ok",
    stage: str = "evaluate_pair",
) -> None:
    if duration_ms < 500 and outcome == "ok":
        return
    log.info(
        "[PAIR_ANALYSIS_TIMING] pair=%s stage=%s duration_ms=%.0f outcome=%s",
        pair,
        stage,
        duration_ms,
        outcome,
    )


class PairAnalysisTimeout(Exception):
    pass


def pair_analysis_timeout_s() -> float:
    return float(getattr(config, "PAIR_ANALYSIS_TIMEOUT_S", 2.5) or 2.5)


def scanner_max_duration_s() -> float:
    return float(getattr(config, "SCANNER_STAGE_MAX_S", 25.0) or 25.0)


def cycle_max_duration_s() -> float:
    return float(getattr(config, "CYCLE_MAX_DURATION_S", 60.0) or 60.0)


def run_with_timeout(
    fn: Callable[..., T],
    timeout_s: float,
    *args: Any,
    **kwargs: Any,
) -> T:
    """Run callable in a worker thread; abort on timeout without waiting on hung work."""
    from core.ops.global_executor import (
        get_global_executor,
        in_global_executor_thread,
        mark_global_executor_active,
    )

    if in_global_executor_thread():
        return fn(*args, **kwargs)

    pool = get_global_executor()

    def _wrapped() -> T:
        mark_global_executor_active(True)
        try:
            return fn(*args, **kwargs)
        finally:
            mark_global_executor_active(False)

    fut = pool.submit(_wrapped)
    try:
        return fut.result(timeout=max(0.1, float(timeout_s)))
    except FuturesTimeout as e:
        try:
            fut.cancel()
        except Exception:
            pass
        raise PairAnalysisTimeout(f"timeout_{timeout_s:.1f}s") from e


def run_scan_with_timeout(
    fn: Callable[[], T],
    *,
    max_s: float | None = None,
    label: str = "market_scan",
) -> T | None:
    """Run scanner; abort and return None if exceeds budget."""
    budget = max_s if max_s is not None else scanner_max_duration_s()
    t0 = time.monotonic()
    try:
        with StageTimer(label, extra=f"budget_s={budget:.0f}"):
            out = run_with_timeout(fn, budget)
        return out
    except PairAnalysisTimeout:
        elapsed = time.monotonic() - t0
        log.warning(
            "[SCANNER_TIMEOUT_ABORT] stage=%s elapsed=%.1fs budget=%.1fs",
            label,
            elapsed,
            budget,
        )
        return None
    except Exception:
        raise


def post_scan_universe_budget_s() -> float:
    return float(getattr(config, "POST_SCAN_UNIVERSE_BUDGET_S", 8.0) or 8.0)


def run_post_scan_with_timeout(
    fn: Callable[[], None],
    *,
    cycle: int = 0,
    max_s: float | None = None,
    label: str = "post_scan_universe",
) -> bool:
    """
    Time-bounded shadow universe work after market scan.
    Returns True when work finished; False when deferred by timeout.
    """
    budget = max_s if max_s is not None else post_scan_universe_budget_s()
    t0 = time.monotonic()
    try:
        with StageTimer(label, extra=f"budget_s={budget:.0f} cycle={cycle}"):
            run_with_timeout(fn, budget)
        return True
    except PairAnalysisTimeout:
        elapsed = time.monotonic() - t0
        log.warning(
            "[POST_SCAN_BUDGET] stage=%s cycle=%s elapsed=%.1fs budget=%.1fs — "
            "deferred (live watchlist already applied)",
            label,
            cycle,
            elapsed,
            budget,
        )
        return False
    except Exception:
        raise


def should_abort_pair_scan(cycle_start: float) -> bool:
    """True when cycle budget exhausted — skip remaining pair evaluations."""
    return (time.time() - cycle_start) > cycle_max_duration_s()


@dataclass
class PairScreenOutcome:
    pair: str
    outcome: str
    result: Any = None
    error: BaseException | None = None


def parallel_screening_enabled() -> bool:
    return bool(getattr(config, "PAIR_SCREEN_PARALLEL_ENABLED", True))


def parallel_screen_workers() -> int:
    try:
        n = int(getattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 3) or 3)
    except (TypeError, ValueError):
        n = 3
    try:
        cap = int(getattr(config, "PAIR_SCREEN_PARALLEL_MAX_WORKERS", 4) or 4)
    except (TypeError, ValueError):
        cap = 4
    cap = max(1, min(16, cap))
    return max(1, min(cap, n))


def parallel_screen_stagger_s() -> float:
    try:
        ms = float(getattr(config, "PAIR_SCREEN_PARALLEL_STAGGER_MS", 0) or 0)
    except (TypeError, ValueError):
        ms = 0.0
    return max(0.0, ms / 1000.0)


def parallel_screen_max_wall_s() -> float:
    return float(getattr(config, "PAIR_SCREEN_PARALLEL_MAX_WALL_S", 45) or 45)


def screen_early_abort_threshold() -> int:
    try:
        return max(0, int(getattr(config, "SCREEN_EARLY_ABORT_QUALIFIED", 0) or 0))
    except (TypeError, ValueError):
        return 0


def _qualified_screen_count(results: list[PairScreenOutcome]) -> int:
    n = 0
    for row in results:
        if row.outcome != "ok":
            continue
        res = row.result
        if res is None:
            continue
        if isinstance(res, dict):
            if res.get("pair"):
                n += 1
        else:
            n += 1
    return n


def _append_early_abort_rows(clean: list[str], results: list[PairScreenOutcome]) -> None:
    seen = {r.pair for r in results}
    for pair in clean:
        if pair not in seen:
            results.append(PairScreenOutcome(pair, "early_abort"))


def _prewarm_screening_ohlcv(pairs: list[str]) -> None:
    """Parallel REST bootstrap for screening timeframes (M4 — before pair workers)."""
    if not pairs:
        return
    if not bool(getattr(config, "SCREENING_OHLCV_PREWARM", True)):
        return
    # PERBAIKAN-L (19 Sep 2026): jangan blokir prewarm hanya karena
    # EXCHANGE=bybit. Prewarm mengisi cache OHLCV milik SUMBER DATA
    # (OHLCV_SOURCE), jadi yang relevan adalah OHLCV_SOURCE, bukan EXCHANGE.
    # Sebelumnya: bot Bybit -> prewarm SELALU dilewati -> tiap pair
    # mengambil OHLCV sendiri -> tambah ratusan ms per pair.
    _ohlcv_src = str(
        getattr(config, "OHLCV_SOURCE", "") or getattr(config, "EXCHANGE", "") or ""
    ).strip().lower()
    if _ohlcv_src != "binance":
        return
    try:
        from core.exchange.binance_kline_ws_hybrid import bootstrap_ohlcv_rest_if_needed, kline_ws_enabled

        if not kline_ws_enabled():
            return
    except Exception:
        return

    primary = str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h")
    trend = str(getattr(config, "TIMEFRAME_TREND", "4h") or "4h")
    limit = int(getattr(config, "OHLCV_LIMIT", 100) or 100)
    tasks = [(p, tf) for p in pairs for tf in (primary, trend)]
    if not tasks:
        return

    from core.ops.global_executor import get_global_executor

    pool = get_global_executor()
    batch = max(1, int(getattr(config, "SCREENING_PREWARM_MAX_INFLIGHT", 6) or 6))
    warmed = 0
    t0 = time.monotonic()
    for i in range(0, len(tasks), batch):
        chunk = tasks[i : i + batch]
        futs = [
            pool.submit(bootstrap_ohlcv_rest_if_needed, p, tf, limit) for p, tf in chunk
        ]
        for fut in futs:
            try:
                row = fut.result(timeout=25)
                if row is not None:
                    try:
                        empty = bool(row.empty)
                    except AttributeError:
                        empty = not row
                    if not empty:
                        warmed += 1
            except Exception:
                pass
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if elapsed_ms >= 300:
        log.info(
            "[SCREEN_OHLCV_PREWARM] pairs=%s tasks=%s warmed=%s ms=%.0f",
            len(pairs),
            len(tasks),
            warmed,
            elapsed_ms,
        )


def _emit_screen_batch_summary(
    *,
    mode: str,
    workers: int,
    input_pairs: int,
    results: list[PairScreenOutcome],
    pre_skip: int,
    elapsed: float,
    max_wall: float,
    cycle: int,
) -> None:
    ok = sum(1 for r in results if r.outcome == "ok")
    timeout_n = sum(1 for r in results if r.outcome == "timeout")
    early_n = sum(1 for r in results if r.outcome == "early_abort")
    log.info(
        "[PAIR_SCREEN_BATCH] mode=%s workers=%s pairs=%s ok=%s timeout=%s "
        "abort=%s early_abort=%s pre_skip=%s wall=%.2fs budget=%.0fs",
        mode,
        workers,
        input_pairs,
        ok,
        timeout_n,
        sum(1 for r in results if r.outcome in ("cycle_abort", "wall_budget")),
        early_n,
        pre_skip,
        elapsed,
        max_wall,
    )
    try:
        from core.ops.screening_perf import (
            CyclePerfSummary,
            emit_cpu_top_n,
            emit_exchange_comparison_note,
            emit_vps_estimates,
            perf_enabled,
        )

        if perf_enabled():
            summary = CyclePerfSummary(
                cycle=cycle,
                pairs_screened=input_pairs,
                pairs_deep=ok,
                pre_screen_skipped=pre_skip,
                batch_wall_ms=elapsed * 1000.0,
            )
            summary.emit()
            every = int(getattr(config, "SCREENING_PERF_SUMMARY_EVERY_N", 5) or 5)
            if cycle > 0 and every > 0 and cycle % every == 0:
                emit_exchange_comparison_note()
                emit_cpu_top_n()
                emit_vps_estimates()
    except Exception:
        pass


def _evaluate_pair_guarded_result(
    pair: str,
    evaluate_fn: Callable[[], T],
    *,
    cycle_start: float = 0.0,
) -> PairScreenOutcome:
    if cycle_start > 0 and should_abort_pair_scan(cycle_start):
        log.warning("[PAIR_TIMEOUT_SKIP] pair=%s reason=cycle_budget", pair)
        return PairScreenOutcome(pair, "cycle_abort")

    t0 = time.monotonic()
    timeout = pair_analysis_timeout_s()
    outcome = "error"
    result: Any = None
    err: BaseException | None = None
    try:
        # Parallel batch workers already run on the global executor; a nested
        # run_with_timeout would double-schedule and falsely timeout (~15s) while
        # the inner evaluation still completes (qualified signals lost for ranking).
        from core.ops.global_executor import in_global_executor_thread

        if in_global_executor_thread():
            result = evaluate_fn()
        else:
            result = run_with_timeout(evaluate_fn, timeout)
        outcome = "ok"
    except PairAnalysisTimeout:
        log.warning(
            "[PAIR_TIMEOUT_SKIP] pair=%s reason=analysis_timeout timeout_s=%.1f",
            pair,
            timeout,
        )
        outcome = "timeout"
    except Exception as exc:
        outcome = "error"
        err = exc
    finally:
        log_pair_analysis_timing(
            pair,
            (time.monotonic() - t0) * 1000.0,
            outcome=outcome,
        )
    return PairScreenOutcome(pair, outcome, result=result, error=err)


def evaluate_pair_guarded(
    pair: str,
    evaluate_fn: Callable[[], None],
    *,
    cycle_start: float = 0.0,
) -> str:
    """
    Time-bounded pair evaluation.
    Returns outcome: ok | timeout | cycle_abort | error
    """
    row = _evaluate_pair_guarded_result(pair, evaluate_fn, cycle_start=cycle_start)
    if row.outcome == "error" and row.error is not None:
        raise row.error
    return row.outcome


def _run_screen_heartbeat(
    heartbeat_fn: Callable[[], None] | None,
    *,
    last_hb: list[float],
    interval_s: float,
) -> None:
    if heartbeat_fn is None or interval_s <= 0:
        return
    now = time.monotonic()
    if now - last_hb[0] < interval_s:
        return
    try:
        heartbeat_fn()
    except Exception:
        log.debug("[SCREEN_HEARTBEAT] callback failed", exc_info=True)
    last_hb[0] = now


def screen_pairs_batch(
    pairs: list[str],
    evaluate_fn: Callable[[str], T],
    *,
    cycle_start: float = 0.0,
    cycle: int = 0,
    heartbeat_fn: Callable[[], None] | None = None,
    heartbeat_interval_s: float | None = None,
) -> list[PairScreenOutcome]:
    """
    Screen watchlist pairs with optional parallelism.

  Monitor (check_positions) should run before calling this. Each pair keeps the
  per-pair timeout; parallel mode caps total worker count.
  Optional hierarchical Stage-1 pre-screen removes illiquid pairs before REST.
    """
    clean = [str(p).strip() for p in (pairs or []) if str(p).strip()]
    if not clean:
        return []

    pre_skip = 0
    try:
        from core.ops.hierarchical_screen import apply_hierarchical_pre_screen

        clean, hier_stats = apply_hierarchical_pre_screen(clean)
        pre_skip = int(hier_stats.skipped)
    except Exception:
        log.debug("[HIER_STAGE1] pre-screen skipped", exc_info=True)

    if not clean:
        return []

    _prewarm_screening_ohlcv(clean)

    hb_interval = float(
        heartbeat_interval_s
        if heartbeat_interval_s is not None
        else getattr(config, "POSITION_MONITOR_HEARTBEAT_SEC", 0) or 0
    )
    last_hb = [time.monotonic()]

    if not parallel_screening_enabled() or len(clean) <= 1:
        out: list[PairScreenOutcome] = []
        t0 = time.monotonic()
        for pair in clean:
            _run_screen_heartbeat(heartbeat_fn, last_hb=last_hb, interval_s=hb_interval)
            if cycle_start > 0 and should_abort_pair_scan(cycle_start):
                out.append(PairScreenOutcome(pair, "cycle_abort"))
                continue
            try:
                row = _evaluate_pair_guarded_result(
                    pair,
                    lambda p=pair: evaluate_fn(p),
                    cycle_start=cycle_start,
                )
            except Exception as exc:
                row = PairScreenOutcome(pair, "error", error=exc)
            out.append(row)
            if row.outcome == "error" and row.error is not None:
                raise row.error
        _emit_screen_batch_summary(
            mode="serial",
            workers=1,
            input_pairs=len(clean) + pre_skip,
            results=out,
            pre_skip=pre_skip,
            elapsed=time.monotonic() - t0,
            max_wall=0.0,
            cycle=cycle,
        )
        return out

    if not clean:
        _emit_screen_batch_summary(
            mode="parallel",
            workers=0,
            input_pairs=pre_skip,
            results=[],
            pre_skip=pre_skip,
            elapsed=0.0,
            max_wall=parallel_screen_max_wall_s(),
            cycle=cycle,
        )
        return []

    workers = min(parallel_screen_workers(), len(clean))
    max_wall = parallel_screen_max_wall_s()
    stagger_s = parallel_screen_stagger_s()
    deadline = time.time() + max_wall if max_wall > 0 else None
    t0 = time.monotonic()
    results: list[PairScreenOutcome] = []
    pending: dict[Any, str] = {}
    early_cap = screen_early_abort_threshold()
    stopped_early = False

    def _early_abort_reached() -> bool:
        return early_cap > 0 and _qualified_screen_count(results) >= early_cap

    def _finish_early_abort() -> None:
        nonlocal stopped_early
        if stopped_early:
            return
        stopped_early = True
        for fut in list(pending.keys()):
            fut.cancel()
        pending.clear()
        _append_early_abort_rows(clean, results)

    try:
        from core.data import api_budget as _api_budget
        from core.data.api_budget import PRIORITY_MEDIUM as _PRIO_MED
    except Exception:
        _api_budget = None  # type: ignore[assignment]
        _PRIO_MED = 1

    from core.ops.screen_executor import (
        get_screen_executor,
        mark_screen_executor_active,
    )

    pool = get_screen_executor()

    def _parallel_screen_one(pair: str) -> PairScreenOutcome:
        if cycle_start > 0 and should_abort_pair_scan(cycle_start):
            return PairScreenOutcome(pair, "cycle_abort")
        mark_screen_executor_active(True)
        try:
            return _evaluate_pair_guarded_result(
                pair,
                lambda p=pair: evaluate_fn(p),
                cycle_start=cycle_start,
            )
        finally:
            mark_screen_executor_active(False)

    for idx, pair in enumerate(clean):
        if stopped_early:
            break
        if _early_abort_reached():
            _finish_early_abort()
            break
        if cycle_start > 0 and should_abort_pair_scan(cycle_start):
            results.append(PairScreenOutcome(pair, "cycle_abort"))
            continue
        if deadline is not None and time.time() >= deadline:
            results.append(PairScreenOutcome(pair, "wall_budget"))
            continue
        if stagger_s > 0 and idx > 0 and idx % workers == 0:
            _run_screen_heartbeat(heartbeat_fn, last_hb=last_hb, interval_s=hb_interval)
            time.sleep(stagger_s)
        skip_pair = False
        if _api_budget is not None:
            waited = 0.0
            while not _api_budget.can_request(_PRIO_MED, "pair_screen"):
                if deadline is not None and time.time() >= deadline:
                    results.append(PairScreenOutcome(pair, "api_budget"))
                    skip_pair = True
                    break
                if waited >= 2.0:
                    results.append(PairScreenOutcome(pair, "api_budget"))
                    skip_pair = True
                    break
                time.sleep(0.05)
                waited += 0.05
        if skip_pair:
            continue
        fut = pool.submit(_parallel_screen_one, pair)
        pending[fut] = pair

    pending_futs = set(pending.keys())
    while pending_futs and not stopped_early:
        if hb_interval > 0 and heartbeat_fn is not None:
            _run_screen_heartbeat(heartbeat_fn, last_hb=last_hb, interval_s=hb_interval)
            done, pending_futs = wait(
                pending_futs,
                timeout=hb_interval,
                return_when=FIRST_COMPLETED,
            )
        else:
            done, pending_futs = wait(pending_futs, return_when=FIRST_COMPLETED)
        if not done:
            continue
        for fut in done:
            pair = pending.pop(fut, "")
            try:
                row = fut.result()
            except Exception as exc:
                row = PairScreenOutcome(pair, "error", error=exc)
            results.append(row)
            if _early_abort_reached():
                _finish_early_abort()
                break

    elapsed = time.monotonic() - t0
    _emit_screen_batch_summary(
        mode="parallel",
        workers=workers,
        input_pairs=len(clean) + pre_skip,
        results=results,
        pre_skip=pre_skip,
        elapsed=elapsed,
        max_wall=max_wall,
        cycle=cycle,
    )
    order = {p: i for i, p in enumerate(clean)}
    results.sort(key=lambda r: order.get(r.pair, 10_000))
    return results
