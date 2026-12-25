"""
Adaptive main-loop focus — prioritize open-position monitoring when the book is full.

When no entry slots remain, skip expensive pair screening / shadow feeds and use a
shorter inter-cycle sleep so ``check_positions`` runs more often on held pairs.
"""

from __future__ import annotations

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _unwrap(raw: Any) -> Any:
    try:
        from execution import _unwrap_position

        return _unwrap_position(raw) or raw
    except Exception:
        return raw


def held_live_pairs(engine: Any) -> list[str]:
    """Normalized pairs with an open live (or paper-as-live) position."""
    try:
        from core.ops.trading_mode import paper_simulates_live, risk_counts_position_type
    except Exception:
        paper_simulates_live = lambda: False  # type: ignore
        risk_counts_position_type = lambda _t: _t == "live"  # type: ignore
    out: list[str] = []
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap(raw)
        pair = str(getattr(p, "pair", "") or "").strip()
        if not pair:
            continue
        pt = str(getattr(p, "position_type", "live") or "live").lower()
        if paper_simulates_live() and getattr(engine, "mode", "paper") == "paper":
            if not risk_counts_position_type(pt):
                continue
        elif getattr(p, "is_paper", False) or pt != "live":
            continue
        out.append(config.normalize_pair(pair))
    return sorted(set(out))


def resolve_adaptive_cycle_focus(
    *,
    engine: Any,
    risk: Any,
    btc_bias: str,
    cycle: int,
    skip_new_entries: bool = False,
    circuit_pause: bool = False,
) -> dict[str, Any]:
    """
    Return cycle focus plan for the current loop iteration.

    Keys:
      mode: ``scan`` | ``portfolio_monitor``
      skip_pair_screening: bool
      skip_shadow_orchestration: bool
      probe_watchlist: bool — refresh scanner watchlist without screening
      held_pairs: list[str]
      loop_sleep_sec: float
      entry_slots: int
      effective_exposure: int
      reason: str
    """
    base_sleep = float(getattr(config, "LOOP_INTERVAL_SEC", 1) or 1)
    scan_sleep = float(getattr(config, "ADAPTIVE_FOCUS_SCAN_SLEEP_SEC", base_sleep) or base_sleep)
    monitor_sleep = float(
        getattr(config, "ADAPTIVE_FOCUS_MONITOR_SLEEP_SEC", 5) or 5
    )
    enabled = bool(getattr(config, "ADAPTIVE_CYCLE_FOCUS_ENABLED", True))

    from core.intelligence.live_ranking_selector import entry_slots_for_cycle
    from core.risk.exposure_governance import (
        effective_exposure_count,
        standard_entry_ceiling,
        target_open_positions,
    )

    eff = effective_exposure_count(risk=risk, engine=engine)
    held = held_live_pairs(engine)
    slots = 0
    ceiling = target_open_positions()
    try:
        slots = int(entry_slots_for_cycle(risk, engine, btc_bias=btc_bias) or 0)
        ceiling, _, _, _ = standard_entry_ceiling(risk=risk, btc_bias=btc_bias)
    except Exception:
        slots = 0

    default = {
        "mode": "scan",
        "skip_pair_screening": False,
        "skip_shadow_orchestration": False,
        "probe_watchlist": False,
        "held_pairs": held,
        "loop_sleep_sec": scan_sleep,
        "entry_slots": slots,
        "effective_exposure": eff,
        "entry_ceiling": int(ceiling),
        "reason": "scan_default",
        "cycle": int(cycle),
    }

    if not enabled:
        default["reason"] = "disabled"
        return default

    force_monitor = bool(skip_new_entries or circuit_pause)
    book_full = slots <= 0 and eff >= max(1, target_open_positions())
    at_ceiling = eff >= int(ceiling)

    nearly_full = eff >= max(1, int(ceiling) - 1)

    if not force_monitor and not book_full and not at_ceiling and not nearly_full:
        return default

    massive = bool(getattr(config, "LIVE_MASSIVE_SCREENING_ALWAYS", True))
    if (
        massive
        and slots > 0
        and not force_monitor
        and not at_ceiling
        and not nearly_full
    ):
        default_massive = dict(default)
        default_massive["reason"] = "massive_screening_slots_open"
        return default_massive

    probe_n = max(
        0, int(getattr(config, "ADAPTIVE_FOCUS_PROBE_EVERY_N_CYCLES", 15) or 15)
    )
    probe = probe_n > 0 and int(cycle) % probe_n == 0
    skip_shadow = bool(getattr(config, "ADAPTIVE_FOCUS_SKIP_SHADOW_WHEN_FULL", True))

    reason_parts: list[str] = []
    if force_monitor:
        reason_parts.append("entries_blocked")
    if book_full:
        reason_parts.append("book_full")
    if at_ceiling:
        reason_parts.append("at_ceiling")
    if nearly_full and not at_ceiling:
        reason_parts.append("nearly_full")

    # H9 (22 Sep 2026): saat nearly_full TAPI masih ada slot,
    # JANGAN skip screening. Bot tetap scan pair baru supaya
    # visibilitas terjaga dan slot terakhir bisa terisi.
    _skip_screening = at_ceiling or book_full or force_monitor

    focus = {
        "mode": "portfolio_monitor",
        "skip_pair_screening": _skip_screening,
        "skip_shadow_orchestration": skip_shadow,
        "probe_watchlist": probe,
        "held_pairs": held,
        "loop_sleep_sec": monitor_sleep,
        "entry_slots": slots,
        "effective_exposure": eff,
        "entry_ceiling": int(ceiling),
        "reason": "+".join(reason_parts) or "portfolio_monitor",
        "cycle": int(cycle),
    }
    try:
        from core.exchange.realtime_tier3_fallback import effective_monitor_sleep_sec

        focus["loop_sleep_sec"] = effective_monitor_sleep_sec(
            float(focus["loop_sleep_sec"] or monitor_sleep),
            held_count=len(held),
        )
    except Exception:
        pass
    return focus


def log_cycle_focus(focus: dict[str, Any], *, cycle: int) -> None:
    """Throttled info log when focus mode applies."""
    if focus.get("mode") != "portfolio_monitor":
        return
    if int(cycle) % 5 != 1:
        return
    log.info(
        "[ADAPTIVE_FOCUS] mode=%s eff=%s slots=%s held=%s sleep=%.0fs probe=%s reason=%s",
        focus.get("mode"),
        focus.get("effective_exposure"),
        focus.get("entry_slots"),
        len(focus.get("held_pairs") or []),
        float(focus.get("loop_sleep_sec") or 0),
        bool(focus.get("probe_watchlist")),
        focus.get("reason"),
    )
