"""
fd_monitor.py — File-descriptor telemetry for the trading bot.

Provides:
  get_fd_count()        — current open-FD count for this process (macOS-compatible)
  get_fd_breakdown()    — dict of {fd_type: count} via lsof
  record_sample()       — append (cycle, fd_count) to the rolling history
  fd_health_check()     — return dict with count / limit / pct / status / trend
  get_fd_report()       — human-readable summary for dashboard / logs

Telemetry is purely read-only / observational.
No trading logic is touched.

Thresholds:
  >= 50 %  → WARNING
  >= 70 %  → CRITICAL
"""

from __future__ import annotations

import collections
import logging
import os
import resource
import subprocess
import time
from typing import Any

log = logging.getLogger(__name__)

# ── Rolling history ──────────────────────────────────────────────────────────
# Stores (cycle, timestamp, fd_count) tuples; capped at _HISTORY_MAX entries.
_HISTORY_MAX: int = 50
_history: collections.deque = collections.deque(maxlen=_HISTORY_MAX)

# ── Peak tracking ────────────────────────────────────────────────────────────
_peak_fd: int = 0
_peak_cycle: int = 0

# ── Thresholds ───────────────────────────────────────────────────────────────
_WARN_PCT:  float = 50.0
_CRIT_PCT:  float = 70.0


# ════════════════════════════════════════════════════════════════════════════
# Core helpers
# ════════════════════════════════════════════════════════════════════════════

def _ulimit_soft() -> int:
    """Return the soft FD limit for this process."""
    try:
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        return int(soft) if soft > 0 else 2560
    except Exception:
        return 2560


def get_fd_count() -> int:
    """
    Return the number of open file descriptors for this process.

    Strategy (macOS-compatible):
      1. /proc/<pid>/fd  (Linux fast path)
      2. lsof -p <pid>   (macOS / generic POSIX fallback)
      3. Manual scan of fd range 0..4095 (last resort, ~1 ms)

    Never raises; returns -1 on complete failure.
    """
    pid = os.getpid()

    # ── Linux fast path ──────────────────────────────────────────────────────
    proc_fd = f"/proc/{pid}/fd"
    if os.path.isdir(proc_fd):
        try:
            return len(os.listdir(proc_fd))
        except OSError:
            pass

    # ── macOS / generic: lsof ────────────────────────────────────────────────
    try:
        result = subprocess.run(
            ["lsof", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=3,
        )
        if result.returncode == 0:
            # First line is the header; remaining lines are FD entries
            lines = [l for l in result.stdout.splitlines() if l.strip()]
            # Subtract 1 for header row
            return max(0, len(lines) - 1)
    except (OSError, subprocess.TimeoutExpired):
        pass

    # ── Last resort: manual scan ─────────────────────────────────────────────
    try:
        import fcntl
        count = 0
        for fd in range(4096):
            try:
                fcntl.fcntl(fd, fcntl.F_GETFD)
                count += 1
            except OSError:
                pass
        return count
    except Exception:
        pass

    return -1


def get_fd_breakdown() -> dict[str, int]:
    """
    Return a dict of {fd_type: count} for the current process via lsof.

    Types collected:  REG, IPv4, IPv6, FIFO, DIR, CHR, unix, pipe
    Falls back to empty dict if lsof is unavailable.
    """
    pid = os.getpid()
    breakdown: dict[str, int] = {}
    try:
        result = subprocess.run(
            ["lsof", "-p", str(pid), "-F", "t"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            return breakdown
        for line in result.stdout.splitlines():
            line = line.strip()
            if line.startswith("t"):
                fd_type = line[1:].strip() or "unknown"
                breakdown[fd_type] = breakdown.get(fd_type, 0) + 1
    except (OSError, subprocess.TimeoutExpired):
        pass
    return breakdown


# ════════════════════════════════════════════════════════════════════════════
# History + sampling
# ════════════════════════════════════════════════════════════════════════════

def record_sample(cycle: int, fd_count: int | None = None) -> int:
    """
    Append a sample to the rolling history.

    If fd_count is not supplied it is measured automatically.
    Updates the global peak tracker.
    Returns the fd_count that was recorded.
    """
    global _peak_fd, _peak_cycle
    if fd_count is None:
        fd_count = get_fd_count()
    if fd_count > _peak_fd:
        _peak_fd = fd_count
        _peak_cycle = int(cycle)
    _history.append({
        "cycle": int(cycle),
        "ts": time.time(),
        "fd": fd_count,
    })
    return fd_count


def get_history() -> list[dict[str, Any]]:
    """Return a copy of the rolling sample history (newest last)."""
    return list(_history)


# ════════════════════════════════════════════════════════════════════════════
# Trend analysis
# ════════════════════════════════════════════════════════════════════════════

def _compute_trend() -> str:
    """
    Classify FD trend from the rolling history.

    Returns one of:  "stable"  |  "increasing"  |  "decreasing"  |  "unknown"
    Uses the first vs last half of the history window to detect direction.
    Requires at least 6 samples for a meaningful result.
    """
    samples = list(_history)
    if len(samples) < 6:
        return "unknown"
    half = len(samples) // 2
    first_half_avg = sum(s["fd"] for s in samples[:half]) / half
    second_half_avg = sum(s["fd"] for s in samples[half:]) / (len(samples) - half)
    delta = second_half_avg - first_half_avg
    # Ignore noise below 2 FDs across the window
    if abs(delta) < 2:
        return "stable"
    return "increasing" if delta > 0 else "decreasing"


def _compute_rate() -> float:
    """
    Estimate FDs-per-cycle growth rate from the history.
    Returns 0.0 if insufficient data or cannot compute.
    """
    samples = list(_history)
    if len(samples) < 2:
        return 0.0
    first = samples[0]
    last = samples[-1]
    cycle_span = last["cycle"] - first["cycle"]
    if cycle_span <= 0:
        return 0.0
    return (last["fd"] - first["fd"]) / cycle_span


# ════════════════════════════════════════════════════════════════════════════
# Health check + reporting
# ════════════════════════════════════════════════════════════════════════════

def fd_health_check(
    cycle: int = 0,
    *,
    collect_breakdown: bool = False,
) -> dict[str, Any]:
    """
    Sample FD count and return a health dict.

    Emits log warnings / criticals based on configured thresholds.
    Should be called at most once per N cycles (caller's responsibility).
    """
    fd_count = record_sample(cycle)
    limit = _ulimit_soft()
    pct = (fd_count / limit * 100.0) if limit > 0 and fd_count >= 0 else 0.0
    trend = _compute_trend()
    rate = _compute_rate()

    if fd_count < 0:
        status = "unavailable"
    elif pct >= _CRIT_PCT:
        status = "CRITICAL"
    elif pct >= _WARN_PCT:
        status = "WARNING"
    else:
        status = "ok"

    result: dict[str, Any] = {
        "fd_count":   fd_count,
        "fd_limit":   limit,
        "usage_pct":  round(pct, 1),
        "status":     status,
        "trend":      trend,
        "rate_per_cycle": round(rate, 3),
        "peak_fd":    _peak_fd,
        "peak_cycle": _peak_cycle,
        "sample_count": len(_history),
    }

    if collect_breakdown:
        result["breakdown"] = get_fd_breakdown()

    # ── Emit structured log alerts ───────────────────────────────────────────
    if status == "CRITICAL":
        log.critical(
            "[FD_MONITOR] fd_count=%s limit=%s usage=%.1f%% status=%s "
            "trend=%s rate_per_cycle=%+.3f peak_fd=%s peak_cycle=%s",
            fd_count, limit, pct, status,
            trend, rate, _peak_fd, _peak_cycle,
        )
    elif status == "WARNING":
        log.warning(
            "[FD_MONITOR] fd_count=%s limit=%s usage=%.1f%% status=%s "
            "trend=%s rate_per_cycle=%+.3f",
            fd_count, limit, pct, status, trend, rate,
        )
    else:
        log.info(
            "[FD_MONITOR] fd_count=%s limit=%s usage=%.1f%% status=%s "
            "trend=%s rate_per_cycle=%+.3f",
            fd_count, limit, pct, status, trend, rate,
        )

    return result


def log_fd_breakdown(cycle: int = 0) -> dict[str, int]:
    """Collect and log the FD-type breakdown (call every ~500 cycles)."""
    bd = get_fd_breakdown()
    if bd:
        parts = "  ".join(f"{k}={v}" for k, v in sorted(bd.items()))
        log.info("[FD_BREAKDOWN] cycle=%s  %s", cycle, parts)
    else:
        log.info("[FD_BREAKDOWN] cycle=%s  unavailable (lsof not reachable)", cycle)
    return bd


# ════════════════════════════════════════════════════════════════════════════
# Dashboard-friendly report dict
# ════════════════════════════════════════════════════════════════════════════

def get_fd_report() -> dict[str, Any]:
    """
    Return a compact report dict suitable for the runtime dashboard / heartbeat.

    Contains: current, peak, limit, pct, trend, rate, status, history_tail.
    Never raises.
    """
    try:
        current = get_fd_count()
        limit   = _ulimit_soft()
        pct     = round(current / limit * 100.0, 1) if limit > 0 and current >= 0 else 0.0
        trend   = _compute_trend()
        rate    = _compute_rate()

        # Last 5 samples for dashboard sparkline
        tail = [
            {"cycle": s["cycle"], "fd": s["fd"]}
            for s in list(_history)[-5:]
        ]

        if current < 0:
            growth_label = "unavailable"
        elif trend == "stable":
            growth_label = "Stable"
        elif trend == "increasing":
            growth_label = f"Increasing (+{rate:+.2f}/cycle)"
        elif trend == "decreasing":
            growth_label = f"Decreasing ({rate:+.2f}/cycle)"
        else:
            growth_label = "Unknown (insufficient data)"

        return {
            "fd_current":      current,
            "fd_peak":         _peak_fd,
            "fd_peak_cycle":   _peak_cycle,
            "fd_limit":        limit,
            "fd_usage_pct":    pct,
            "fd_trend":        trend,
            "fd_growth_label": growth_label,
            "fd_status":       (
                "CRITICAL" if pct >= _CRIT_PCT
                else "WARNING" if pct >= _WARN_PCT
                else "ok"
            ),
            "fd_history_tail": tail,
        }
    except Exception as exc:
        log.debug("[FD_MONITOR] get_fd_report failed: %s", exc)
        return {"fd_status": "error", "fd_current": -1}
