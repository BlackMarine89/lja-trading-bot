"""
Screening performance instrumentation — [PERF] logs, API audit, cycle aggregates.

Non-invasive: when SCREENING_PERF_ENABLED=0, all helpers are no-ops.
"""

from __future__ import annotations

import contextvars
import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

import config

log = logging.getLogger(__name__)

_current_trace: contextvars.ContextVar["PairPerfTrace | None"] = contextvars.ContextVar(
    "screening_perf_trace", default=None
)

# Stage keys → display labels for [PERF] block
STAGE_LABELS: dict[str, str] = {
    "config_gates": "Load Config",
    "fetch_candles": "Fetch Candles",
    "regime": "Market Regime",
    "fetch_market_data": "Fetch Market Data",
    "fetch_orderbook": "Fetch Orderbook",
    "indicators": "Indicators",
    "scoring_pre": "Scoring (pre)",
    "scoring": "Confidence Scoring",
    "signal_generation": "Signal Generation",
    "risk_filter": "Risk Filtering",
    "ranking": "Ranking",
    "candidate_selection": "Trade Candidate Selection",
}


def perf_enabled() -> bool:
    return bool(getattr(config, "SCREENING_PERF_ENABLED", True))


def perf_log_every_pair() -> bool:
    return bool(getattr(config, "SCREENING_PERF_LOG_EVERY_PAIR", False))


@dataclass
class PairPerfTrace:
    pair: str
    t0: float = field(default_factory=time.monotonic)
    marks: list[tuple[str, float]] = field(default_factory=list)
    outcome: str = "unknown"
    api_calls: dict[str, int] = field(default_factory=dict)

    def mark(self, stage: str) -> None:
        self.marks.append((stage, time.monotonic()))

    def duration_ms(self, start: str, end: str) -> float:
        t_start = t_end = None
        for name, ts in self.marks:
            if name == start:
                t_start = ts
            if name == end:
                t_end = ts
        if t_start is None or t_end is None:
            return 0.0
        return max(0.0, (t_end - t_start) * 1000.0)

    def stage_ms(self, stage: str) -> float:
        """Time from previous mark (or t0) to this stage mark."""
        prev = self.t0
        for name, ts in self.marks:
            if name == stage:
                return max(0.0, (ts - prev) * 1000.0)
            prev = ts
        return 0.0

    def bucket_ms(self) -> dict[str, float]:
        """Aggregate marks into user-facing PERF buckets."""
        buckets: dict[str, float] = defaultdict(float)
        prev = self.t0
        prev_name = "_start"
        for name, ts in self.marks:
            delta = max(0.0, (ts - prev) * 1000.0)
            if name == "config_gates":
                buckets["config_gates"] += delta
            elif name in ("fetch_candles",):
                buckets["fetch_data"] += delta
            elif name in ("fetch_market_data", "fetch_orderbook"):
                buckets["fetch_data"] += delta
            elif name == "regime":
                buckets["regime"] += delta
            elif name in ("indicators",):
                buckets["indicators"] += delta
            elif name in ("scoring_pre", "scoring", "scoring_post"):
                buckets["scoring"] += delta
            elif name == "signal_generation":
                buckets["signal"] += delta
            elif name == "risk_filter":
                buckets["risk"] += delta
            elif name == "ranking":
                buckets["ranking"] += delta
            elif name == "candidate_selection":
                buckets["candidate"] += delta
            else:
                buckets["other"] += delta
            prev, prev_name = ts, name
        buckets["total"] = max(0.0, (time.monotonic() - self.t0) * 1000.0)
        return dict(buckets)

    def emit(self) -> None:
        if not perf_enabled():
            return
        b = self.bucket_ms()
        log.info(
            "[PERF] pair=%s outcome=%s\n"
            "  Fetch Data        : %.0f ms\n"
            "  Indicators        : %.0f ms\n"
            "  Regime            : %.0f ms\n"
            "  Scoring           : %.0f ms\n"
            "  Signal Generation : %.0f ms\n"
            "  Risk Filtering    : %.0f ms\n"
            "  Ranking           : %.0f ms\n"
            "  Candidate Select  : %.0f ms\n"
            "  TOTAL             : %.0f ms",
            self.pair,
            self.outcome,
            b.get("fetch_data", 0),
            b.get("indicators", 0),
            b.get("regime", 0),
            b.get("scoring", 0),
            b.get("signal", 0),
            b.get("risk", 0),
            b.get("ranking", 0),
            b.get("candidate", 0),
            b.get("total", 0),
        )


@dataclass
class CyclePerfSummary:
    cycle: int = 0
    pairs_screened: int = 0
    pairs_deep: int = 0
    pre_screen_skipped: int = 0
    stage1_ms: float = 0.0
    batch_wall_ms: float = 0.0
    pair_times_ms: list[float] = field(default_factory=list)

    def emit(self) -> None:
        if not perf_enabled():
            return
        avg = sum(self.pair_times_ms) / len(self.pair_times_ms) if self.pair_times_ms else 0.0
        p95 = sorted(self.pair_times_ms)[int(len(self.pair_times_ms) * 0.95)] if self.pair_times_ms else 0.0
        log.info(
            "[PERF] cycle=%s screened=%s deep=%s pre_skip=%s "
            "batch_wall_ms=%.0f avg_pair_ms=%.0f p95_pair_ms=%.0f",
            self.cycle,
            self.pairs_screened,
            self.pairs_deep,
            self.pre_screen_skipped,
            self.batch_wall_ms,
            avg,
            p95,
        )
        emit_api_audit()


_CYCLE_DURATIONS: list[float] = []
_CYCLE_NUMBERS: list[int] = []


def record_cycle_perf(cycle: int, duration_s: float) -> None:
    """Track rolling cycle durations for [PERF_REPORT]."""
    if not perf_enabled():
        return
    _CYCLE_DURATIONS.append(float(duration_s))
    _CYCLE_NUMBERS.append(int(cycle))
    every = int(getattr(config, "PERF_REPORT_EVERY_N_CYCLES", 10) or 10)
    if every > 0 and cycle > 0 and cycle % every == 0:
        emit_perf_report(cycle)


def emit_perf_report(cycle: int) -> None:
    """Aggregate performance report every N cycles."""
    if not perf_enabled():
        return
    if not _CYCLE_DURATIONS:
        return

    avg_s = sum(_CYCLE_DURATIONS) / len(_CYCLE_DURATIONS)
    max_s = max(_CYCLE_DURATIONS)
    cpu_pct = 0.0
    mem_mb = 0.0
    try:
        import psutil

        proc = psutil.Process()
        cpu_pct = proc.cpu_percent(interval=0.05)
        mem_mb = proc.memory_info().rss / (1024 * 1024)
    except Exception:
        pass

    rest_requests = 0
    cache_hit_rate = 0.0
    try:
        from core.data import api_budget

        stats = api_budget.get_budget_stats()
        rest_requests = int(stats.get("used_last_minute") or 0)
        cache_hit_rate = float(stats.get("cache_hit_rate_pct") or 0)
    except Exception:
        pass

    ob_hits = 0
    ohlcv_ws_hits = 0
    try:
        from core.data.market_data_cache import MarketDataCache

        mstats = MarketDataCache.stats()
        ob_hits = int(mstats.get("orderbook_hits") or 0)
        ohlcv_ws_hits = int(mstats.get("ohlcv_ws_hits") or 0)
    except Exception:
        pass

    log.info(
        "[PERF_REPORT] cycle=%s window=%s\n"
        "  Cycle Duration Avg : %.1fs\n"
        "  Cycle Duration Max : %.1fs\n"
        "  REST Requests/min  : %s\n"
        "  Cache Hit Rate     : %.1f%%\n"
        "  Orderbook Hits     : %s\n"
        "  OHLCV WS Hits      : %s\n"
        "  CPU Usage          : %.1f%%\n"
        "  Memory Usage       : %.0f MB",
        cycle,
        len(_CYCLE_DURATIONS),
        avg_s,
        max_s,
        rest_requests,
        cache_hit_rate,
        ob_hits,
        ohlcv_ws_hits,
        cpu_pct,
        mem_mb,
    )
    emit_cpu_top_n(n=10)
    _CYCLE_DURATIONS.clear()
    _CYCLE_NUMBERS.clear()


def begin_pair_perf(pair: str) -> PairPerfTrace | None:
    if not perf_enabled():
        return None
    trace = PairPerfTrace(pair=pair)
    trace.mark("config_gates")
    _current_trace.set(trace)
    return trace


def end_pair_perf(trace: PairPerfTrace | None, *, outcome: str = "ok") -> None:
    if trace is None:
        return
    trace.outcome = outcome
    trace.mark("candidate_selection")
    if perf_log_every_pair() or trace.bucket_ms().get("total", 0) >= float(
        getattr(config, "SCREENING_PERF_SLOW_PAIR_MS", 3000) or 3000
    ):
        trace.emit()
    _current_trace.set(None)


def current_trace_mark(stage: str) -> None:
    trace = _current_trace.get()
    if trace is not None:
        trace.mark(stage)


def emit_api_audit() -> None:
    """Log API efficiency snapshot for current cycle."""
    if not perf_enabled():
        return
    try:
        from core.data import api_budget

        stats = api_budget.get_budget_stats()
        dup = api_budget.get_duplicate_stats()
    except Exception:
        return
    log.info(
        "[PERF] API_AUDIT requests=%s remaining=%s cache_hit_rate=%.1f%% "
        "duplicates=%s denied=%s top_endpoints=%s",
        stats.get("used_last_minute"),
        stats.get("remaining"),
        float(stats.get("cache_hit_rate_pct") or 0),
        dup.get("duplicate_count"),
        stats.get("denied"),
        _top_endpoints(stats.get("by_endpoint") or {}, n=8),
    )


def _top_endpoints(by_ep: dict[str, int], *, n: int = 8) -> str:
    items = sorted(by_ep.items(), key=lambda x: -x[1])[:n]
    return ",".join(f"{k}:{v}" for k, v in items) if items else "-"


def emit_exchange_comparison_note() -> None:
    """One-line Binance vs Bybit path hint (static config audit)."""
    if not perf_enabled():
        return
    ex = str(getattr(config, "EXCHANGE", "") or "").lower()
    if ex == "binance":
        log.info(
            "[PERF] EXCHANGE_PATH exchange=binance ohlcv=REST+WS-kline ticker=WS-first "
            "orderbook=REST+smart-TTL bulk_tickers=REST"
        )
    elif ex == "bybit":
        log.info(
            "[PERF] EXCHANGE_PATH exchange=bybit ohlcv=REST+WS-patch ticker=WS-first "
            "orderbook=REST bulk_tickers=direct-HTTP"
        )


def record_function_timing(name: str, duration_ms: float) -> None:
    """Feed CPU hotspot aggregator (top-N by total time)."""
    if not perf_enabled():
        return
    _CPU_AGG[name]["total_ms"] += duration_ms
    _CPU_AGG[name]["calls"] += 1


_CPU_AGG: dict[str, dict[str, float]] = defaultdict(lambda: {"total_ms": 0.0, "calls": 0.0})


def emit_cpu_top_n(*, n: int = 20) -> None:
    if not perf_enabled() or not _CPU_AGG:
        return
    ranked = sorted(
        _CPU_AGG.items(),
        key=lambda x: -x[1]["total_ms"],
    )[:n]
    lines = ["[PERF] CPU_TOP functions (total_ms avg_ms calls):"]
    for name, st in ranked:
        calls = max(1.0, st["calls"])
        lines.append(
            f"  {name:40s} total={st['total_ms']:8.0f}ms "
            f"avg={st['total_ms']/calls:6.1f}ms calls={int(st['calls'])}"
        )
    log.info("\n".join(lines))


def estimate_vps_capacity(pairs: int) -> dict[str, Any]:
    """
    Rough VPS sizing from observed per-pair REST + compute (Binance live config).
    Assumes: 2 workers, 15s timeout, ~4 REST/pair on cache miss, ~1 on warm cache.
    """
    workers = max(1, int(getattr(config, "PAIR_SCREEN_PARALLEL_WORKERS", 2) or 2))
    timeout_s = float(getattr(config, "PAIR_ANALYSIS_TIMEOUT_S", 15) or 15)
    cycles_per_hour = max(1, int(3600 / max(90, timeout_s * pairs / workers / 2)))
    rest_per_pair_warm = 1.5
    rest_per_pair_cold = 4.0
    rest_per_cycle = pairs * ((rest_per_pair_warm + rest_per_pair_cold) / 2)
    rest_per_min = rest_per_cycle * (cycles_per_hour / 60)
    ram_mb = 512 + pairs * 2.5 + 256  # base + df footprint + shadow
    cpu_cores = max(1.0, min(8.0, pairs / 40.0))
    bandwidth_mbps = max(1.0, rest_per_min * 0.05)  # ~50KB/request rough
    return {
        "pairs": pairs,
        "workers": workers,
        "est_cycle_s": round(pairs * timeout_s / workers / 2, 1),
        "est_rest_per_cycle": round(rest_per_cycle, 0),
        "est_rest_per_minute": round(rest_per_min, 0),
        "ram_mb_recommended": round(ram_mb, 0),
        "cpu_cores_recommended": round(cpu_cores, 1),
        "bandwidth_mbps_recommended": round(bandwidth_mbps, 2),
    }


def emit_vps_estimates() -> None:
    if not perf_enabled():
        return
    for n in (100, 200, 500, 1000):
        est = estimate_vps_capacity(n)
        log.info(
            "[PERF] VPS_EST pairs=%s cycle_s~=%s rest/min~=%s RAM_MB~=%s CPU~=%s bw_Mbps~=%s",
            est["pairs"],
            est["est_cycle_s"],
            est["est_rest_per_minute"],
            est["ram_mb_recommended"],
            est["cpu_cores_recommended"],
            est["bandwidth_mbps_recommended"],
        )
