"""
Persistent per-policy peak equity — survives restart; drives safe drawdown.
"""

from __future__ import annotations

import logging
import math
import time
from pathlib import Path
from typing import Any

import config
from core.ml.shadow_policy_manager import POLICY_IDS
from core.ops.paths_layout import DIR_DATA_SHADOW
from core.ops.safe_persistence import atomic_write_json_safe, load_json_safe

log = logging.getLogger(__name__)

PEAK_PATH = DIR_DATA_SHADOW / "policy_peak_equity.json"


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _default_peaks() -> dict[str, Any]:
    cap = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    return {
        "version": 1,
        "updated_at": time.time(),
        "initial_capital_quote": cap,
        "peaks": {pid: cap for pid in POLICY_IDS},
    }


def load_peak_equity() -> dict[str, Any]:
    data = load_json_safe(PEAK_PATH, _default_peaks())
    peaks = data.get("peaks")
    if not isinstance(peaks, dict):
        data["peaks"] = {pid: _f(data.get("initial_capital_quote"), 100_000_000) for pid in POLICY_IDS}
    for pid in POLICY_IDS:
        peaks.setdefault(pid, _f(data.get("initial_capital_quote"), 100_000_000))
    return data


def persist_peak_equity(data: dict[str, Any]) -> bool:
    data["updated_at"] = time.time()
    return atomic_write_json_safe(PEAK_PATH, data)


def get_policy_peak(policy_id: str, *, fallback: float = 0.0) -> float:
    data = load_peak_equity()
    return _f((data.get("peaks") or {}).get(policy_id), fallback)


def update_policy_peak(policy_id: str, equity: float, *, cap0: float | None = None) -> float:
    """Update peak if equity exceeded; persist. Returns new peak."""
    cap0 = cap0 if cap0 is not None else float(
        getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000
    )
    data = load_peak_equity()
    peaks = data.setdefault("peaks", {})
    old = _f(peaks.get(policy_id), cap0)
    if old <= 0:
        old = max(cap0, equity, 1.0)
        log.info("[DD_RECOVERY] policy=%s peak fallback=%.0f", policy_id, old)
    new_peak = old
    if equity > old:
        new_peak = equity
        peaks[policy_id] = round(new_peak, 2)
        persist_peak_equity(data)
        log.info("[DD_REBUILD] policy=%s peak=%.0f equity=%.0f", policy_id, new_peak, equity)
    elif old > cap0 * 5 and equity <= cap0 * 1.2:
        # Corruption guard: peak is >5× initial capital but current equity is near cap0.
        # This is a stale / corrupted peak (e.g. from a prior rebuilt portfolio).
        # Rebase to current equity (or cap0 floor) so drawdown reports correctly.
        new_peak = max(equity, cap0)
        peaks[policy_id] = round(new_peak, 2)
        persist_peak_equity(data)
        log.warning(
            "[DD_CLAMP] policy=%s rebased corrupt peak old=%.0f new=%.0f equity=%.0f",
            policy_id,
            old,
            new_peak,
            equity,
        )
    return _f(peaks.get(policy_id), new_peak)


def compute_safe_drawdown_pct(
    policy_id: str,
    current_equity: float,
    *,
    cap0: float | None = None,
    stats_peak: float = 0.0,
) -> tuple[float, float, float]:
    """
    Returns (dd_pct 0–100, peak_equity, current_dd_frac).
    Never NaN; never > 100; never divide by zero.
    """
    cap0 = cap0 if cap0 is not None else float(
        getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000
    )
    equity = _f(current_equity, cap0)
    peak_file = update_policy_peak(policy_id, equity, cap0=cap0)
    peak = max(peak_file, _f(stats_peak, cap0), equity, cap0, 1.0)
    if peak <= 0:
        log.info("[DD_RECOVERY] policy=%s peak<=0 using equity=%.0f", policy_id, equity)
        peak = max(equity, cap0, 1.0)
    dd_frac = (peak - equity) / peak
    if math.isnan(dd_frac) or math.isinf(dd_frac):
        log.warning("[DD_CLAMP] policy=%s invalid dd_frac -> 0", policy_id)
        dd_frac = 0.0
    dd_frac = max(0.0, min(1.0, dd_frac))
    dd_pct = max(0.0, min(100.0, dd_frac * 100.0))
    if dd_pct >= 99.9 and equity >= cap0 * 0.5:
        log.warning(
            "[DD_CLAMP] policy=%s dd=%.1f%% with healthy equity=%.0f peak=%.0f — reset",
            policy_id,
            dd_pct,
            equity,
            peak,
        )
        peak = equity
        update_policy_peak(policy_id, equity, cap0=cap0)
        dd_pct = 0.0
        dd_frac = 0.0
    return round(dd_pct, 4), round(peak, 2), round(dd_frac, 6)


def restore_policy_peak_memory(store: dict[str, Any]) -> dict[str, Any]:
    """RESTORE_POLICY_MEMORY — sync peaks from store + file."""
    from core.ml import shadow_portfolio_engine as spe

    data = load_peak_equity()
    peaks = data.setdefault("peaks", {})
    cap0 = float(getattr(config, "SHADOW_INITIAL_CAPITAL_QUOTE", 100_000_000) or 100_000_000)
    updated = 0
    for pid in POLICY_IDS:
        port = spe.get_portfolio(store, pid)
        from core.ml.shadow_accounting import recompute_equity_canonical

        equity = recompute_equity_canonical(port)
        st = port.setdefault("stats", {})
        file_peak = _f(peaks.get(pid), cap0)
        stat_peak = _f(st.get("peak_equity_quote"), cap0)
        peak = max(file_peak, stat_peak, equity, cap0)
        peaks[pid] = round(peak, 2)
        st["peak_equity_quote"] = peaks[pid]
        updated += 1
    persist_peak_equity(data)
    log.info("[ORCH_RESTORE] RESTORE_POLICY_MEMORY policies=%s path=%s", updated, PEAK_PATH)
    return {"policies": updated, "path": str(PEAK_PATH)}
