"""
Adaptive exposure governance — replaces a single hard MAX as the only ceiling.

- TARGET: ideal operational book size (used for sizing denominators & “ideal” UX).
- SOFT: congestion band — standard entries need higher signal quality; grid slots shrink.
- HARD: emergency ceiling — last resort block for *new* risk-taking; wallet/orphan
  recovery is allowed up to here so real exchange assets are never ignored.

Future: ``effective_exposure_count`` can move to distinct-pair / layered legs without
changing call sites.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Optional

import config

log = logging.getLogger("exposure_governance")

_UNLIMITED_POSITION_SLOTS = 9999


def _hybrid_comfort_target() -> int:
    if getattr(config, "SAFE_MODE", False):
        return 1
    hc = int(getattr(config, "HYBRID_COMFORT_TARGET_SLOTS", 0) or 0)
    if hc > 0:
        return max(1, hc)
    return max(1, int(getattr(config, "TARGET_OPEN_POSITIONS", 4) or 4))


def _hybrid_comfort_soft() -> int:
    hs = int(getattr(config, "HYBRID_COMFORT_SOFT_SLOTS", 0) or 0)
    if hs > 0:
        return max(_hybrid_comfort_target(), hs)
    return max(
        _hybrid_comfort_target(),
        int(getattr(config, "SOFT_LIMIT_OPEN_POSITIONS", 6) or 6),
    )


def _hybrid_comfort_hard() -> int:
    hh = int(getattr(config, "HYBRID_COMFORT_HARD_SLOTS", 0) or 0)
    if hh > 0:
        return max(_hybrid_comfort_soft(), hh)
    return max(
        _hybrid_comfort_soft(),
        int(getattr(config, "HARD_SAFETY_LIMIT_OPEN_POSITIONS", 10) or 10),
        int(getattr(config, "MAX_OPEN_POSITIONS", 12) or 12),
    )


def sizing_slot_target() -> int:
    """Portfolio sizing denominator — always a finite hybrid-comfort target (never 9999)."""
    return _hybrid_comfort_target()


def target_open_positions() -> int:
    """Ideal operational concurrent live positions."""
    if not position_count_limits_enabled():
        return sizing_slot_target()
    if getattr(config, "SAFE_MODE", False):
        return 1
    return _hybrid_comfort_target()


def soft_limit_open_positions() -> int:
    """Above this: throttle standard entries (score floor); grid uses remaining headroom."""
    if not position_count_limits_enabled():
        return _hybrid_comfort_soft()
    if getattr(config, "SAFE_MODE", False):
        return 1
    return _hybrid_comfort_soft()


def hard_safety_open_positions() -> int:
    """Absolute live book ceiling (recovery/orphans included)."""
    if not position_count_limits_enabled():
        return _hybrid_comfort_hard()
    if getattr(config, "SAFE_MODE", False):
        return max(2, soft_limit_open_positions() + 1)
    return _hybrid_comfort_hard()


def position_count_limits_enabled() -> bool:
    return bool(getattr(config, "POSITION_COUNT_LIMIT_ENABLED", False))


def is_bullish_btc_bias(btc_bias: str) -> bool:
    return str(btc_bias or "neutral").strip().lower() in ("bullish", "bull")


def bullish_reserve_slots_config() -> int:
    if not bool(getattr(config, "BULLISH_RESERVE_SLOTS_ENABLED", True)):
        return 0
    return max(0, int(getattr(config, "BULLISH_RESERVE_SLOTS", 4) or 4))


def operational_entry_ceiling(
    *,
    risk: Any | None = None,
    btc_bias: str = "neutral",
) -> tuple[int, int, int]:
    """
    Return (entry_ceiling, base_target, reserve_slots).

    When BTC is bullish and reserve is enabled, ceiling = base + reserve (capped at hard safety).
    """
    from core.risk.adaptive_compression import compressed_operational_target

    base = compressed_operational_target(risk)
    reserve = 0
    if is_bullish_btc_bias(btc_bias):
        reserve = bullish_reserve_slots_config()
    hard = hard_safety_open_positions()
    ceiling = min(hard, base + reserve)
    return int(ceiling), int(base), int(reserve)


def reserved_full_ml_book_slots() -> int:
    """Slots reserved for FULL_ML lane (0 when experiment off or reserve disabled)."""
    try:
        from core.ml.full_ml_experiment import reserved_book_slots_for_full_ml

        return int(reserved_book_slots_for_full_ml())
    except Exception:
        if not bool(getattr(config, "FULL_ML_EXPERIMENT_ENABLED", False)):
            return 0
        if not bool(getattr(config, "FULL_ML_RESERVE_SLOTS_FROM_BOOK", False)):
            return 0
        return max(0, int(getattr(config, "FULL_ML_SLOT_COUNT", 0) or 0))


def standard_entry_ceiling(
    *,
    risk: Any | None = None,
    btc_bias: str = "neutral",
) -> tuple[int, int, int, int]:
    """
    Entry ceiling for rule-based strategies (non-FULL_ML).

    Returns (ceiling, base_target, bullish_reserve_slots, full_ml_reserved_slots).
    """
    ceiling, base, reserve = operational_entry_ceiling(risk=risk, btc_bias=btc_bias)
    ml_reserved = reserved_full_ml_book_slots()
    std_ceiling = max(1, int(ceiling) - ml_reserved)
    std_base = max(1, int(base) - ml_reserved)
    return int(std_ceiling), int(std_base), int(reserve), int(ml_reserved)


def using_bullish_reserve_band(
    *,
    eff: int,
    risk: Any | None = None,
    btc_bias: str = "neutral",
) -> bool:
    """True when eff >= base target and bullish reserve headroom is active."""
    if not bool(getattr(config, "BULLISH_RESERVE_SLOTS_ENABLED", True)):
        return False
    if not is_bullish_btc_bias(btc_bias):
        return False
    ceiling, base, reserve = operational_entry_ceiling(risk=risk, btc_bias=btc_bias)
    if reserve <= 0:
        return False
    if bool(getattr(config, "BULLISH_RESERVE_ONLY_WHEN_FULL", True)) and eff < base:
        return False
    return base <= eff < ceiling


def _unwrap(pos_raw: Any) -> Any:
    try:
        from execution import _unwrap_position

        return _unwrap_position(pos_raw) or pos_raw
    except Exception:
        return pos_raw


def _count_engine_live_positions(engine: Any) -> int:
    try:
        from core.ops.trading_mode import count_book_positions, paper_simulates_live

        if paper_simulates_live() and getattr(engine, "mode", "paper") == "paper":
            return count_book_positions(engine)
    except Exception:
        pass
    n_live = 0
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap(raw)
        if p is None:
            continue
        if getattr(p, "is_paper", False) or getattr(p, "position_type", "live") != "live":
            continue
        n_live += 1
    return n_live


def count_wallet_sourced_positions(engine: Any) -> int:
    """Positions adopted from exchange wallet (reconstruction / orphan recovery)."""
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap(raw)
        if p is None:
            continue
        src = str(
            getattr(p, "position_source", "") or getattr(p, "recovery_source", "") or ""
        ).lower()
        if getattr(p, "recovered", False) or "wallet" in src or "exchange_recovery" in src:
            n += 1
    return n


def effective_exposure_count(
    *,
    risk: Any | None = None,
    engine: Any | None = None,
) -> int:
    """
    Monotonic live exposure count (today: one slot per open live ``Position``).

    When engine and risk diverge, use the **higher** count (conservative for new entries).
    """
    risk_n: int | None = None
    if risk is not None:
        try:
            risk_n = int(getattr(getattr(risk, "state", None), "open_positions", -1) or -1)
            if risk_n < 0:
                risk_n = None
        except Exception:
            risk_n = None
    eng_n: int | None = None
    if engine is not None:
        eng_n = _count_engine_live_positions(engine)
    if eng_n is not None and risk_n is not None:
        if eng_n != risk_n:
            log.debug(
                "[EXPOSURE_COUNT] engine=%s risk_counter=%s — using max (conservative)",
                eng_n,
                risk_n,
            )
        return max(eng_n, risk_n)
    if eng_n is not None:
        return eng_n
    if risk_n is not None:
        return risk_n
    return 0


def position_exposure_priority(pos: Any) -> str:
    """
    Coarse priority for lifecycle / risk / UI (layering-safe: not keyed on 1 pair = 1 row).
    """
    src = str(getattr(pos, "position_source", "") or "").lower()
    if getattr(pos, "recovered", False) or "wallet_inventory_audit" in src:
        return "CRITICAL"
    if "exchange_recovery" in src or "recovery" in src:
        return "CRITICAL"
    if getattr(pos, "safe_mode", False) or getattr(pos, "metadata_reconstructed", False):
        return "HIGH"
    sn = str(getattr(pos, "strategy_name", "") or "").upper()
    if "GRID" in sn or "REBOUND" in sn:
        return "LOW"
    return "NORMAL"


def exposure_pressure_label(eff: int) -> str:
    t, s, h = target_open_positions(), soft_limit_open_positions(), hard_safety_open_positions()
    if eff >= h:
        return "CRITICAL"
    if eff >= s:
        return "CONGESTED"
    if eff > t:
        return "ELEVATED"
    return "NORMAL"


def exposure_pressure_ratio(eff: int) -> float:
    """0 = empty book vs target; >1 means above target (clamped)."""
    t = max(1, target_open_positions())
    return max(0.0, float(eff) / float(t))


def standard_entry_min_final_score(eff: int, risk: Any | None = None) -> float:
    """Dynamic floor for *new* speculative entries (not used for wallet/orphan recovery)."""
    t = target_open_positions()
    s = soft_limit_open_positions()
    if risk is not None:
        try:
            from core.risk.adaptive_compression import adaptive_soft_limit_open_positions

            s = adaptive_soft_limit_open_positions(risk)
        except Exception:
            pass
    h = hard_safety_open_positions()
    if eff >= h:
        return 1.01  # impossible — hard gate elsewhere
    if eff >= s:
        return float(getattr(config, "EXPOSURE_SOFT_ZONE_MIN_FINAL_SCORE", 0.62) or 0.62)
    if eff > t:
        return float(getattr(config, "EXPOSURE_TARGET_OVER_MIN_FINAL_SCORE", 0.52) or 0.52)
    return 0.0


def sizing_divisor_for_live_entry(current_live_count: int) -> int:
    """Widen allocation denominator when book is above target (capital pressure)."""
    t = sizing_slot_target()
    raw = max(t, max(int(current_live_count), 1), 1)
    cap = int(getattr(config, "PORTFOLIO_SIZING_MAX_SLOTS", 0) or 0)
    if cap <= 0:
        cap = _hybrid_comfort_hard()
    return min(raw, max(1, cap))


def sizing_pressure_multiplier(eff: int) -> float:
    """Additional shrink when between target and soft (and further near hard)."""
    t = target_open_positions()
    s = soft_limit_open_positions()
    h = hard_safety_open_positions()
    if eff <= t:
        return 1.0
    if eff < s:
        return float(getattr(config, "EXPOSURE_SIZING_MULT_TARGET_TO_SOFT", 0.88) or 0.88)
    if eff < h:
        return float(getattr(config, "EXPOSURE_SIZING_MULT_SOFT_TO_HARD", 0.72) or 0.72)
    return float(getattr(config, "EXPOSURE_SIZING_MULT_ABOVE_HARD", 0.55) or 0.55)


def grid_slots_remaining(risk: Any) -> int:
    """Headroom for grid levels under soft congestion (not hard)."""
    eff = effective_exposure_count(risk=risk)
    cap = soft_limit_open_positions()
    return max(0, cap - eff)


def collect_exposure_alerts(eff: int, *, orphan_recovery_bypass: bool = False) -> list[str]:
    out: list[str] = []
    t, s, h = target_open_positions(), soft_limit_open_positions(), hard_safety_open_positions()
    if eff > t:
        out.append(
            f"[EXPOSURE_WARNING] effective_exposure={eff} > target={t} "
            f"soft={s} hard={h} pressure={exposure_pressure_label(eff)}"
        )
    if eff >= h:
        out.append(
            f"[EXPOSURE_CRITICAL] effective_exposure={eff} >= hard_safety={h} — "
            "reduce risk / close losers / verify wallet sync"
        )
    if orphan_recovery_bypass and eff > s:
        out.append(
            f"[ORPHAN_BYPASS] wallet/orphan recovery applied while exposure={eff} > soft={s}"
        )
    return out


def build_exposure_runtime_snapshot(engine: Any, risk: Any) -> dict[str, Any]:
    eff = effective_exposure_count(risk=risk, engine=engine)
    t, s, h = target_open_positions(), soft_limit_open_positions(), hard_safety_open_positions()
    pri_counts: dict[str, int] = {"CRITICAL": 0, "HIGH": 0, "NORMAL": 0, "LOW": 0}
    recovered_n = 0
    orphan_like = 0
    pairs_seen: set[str] = set()
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap(raw)
        if p is None or not getattr(p, "is_live", True):
            continue
        pr = str(getattr(p, "pair", "") or "")
        if pr:
            pairs_seen.add(pr)
        pri = position_exposure_priority(p)
        pri_counts[pri] = pri_counts.get(pri, 0) + 1
        if getattr(p, "recovered", False):
            recovered_n += 1
        if pri == "CRITICAL":
            orphan_like += 1
    wallet_src = count_wallet_sourced_positions(engine)
    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    wallet_recon_last = int(
        inv.get("synthetic_restored", 0) or inv.get("orphans_recovered", 0) or 0
    )
    eng_total = _count_engine_live_positions(engine)
    managed_n = max(0, eng_total - wallet_src)
    btc_bias = str(getattr(engine, "current_btc_bias", "neutral") or "neutral")
    ceiling, base_tgt, reserve_n, ml_reserved = standard_entry_ceiling(
        risk=risk, btc_bias=btc_bias
    )
    op_ceiling, op_base, _ = operational_entry_ceiling(risk=risk, btc_bias=btc_bias)
    reserve_active = using_bullish_reserve_band(eff=eff, risk=risk, btc_bias=btc_bias)
    return {
        "effective_exposure": int(eff),
        "distinct_pairs_open": int(len(pairs_seen)),
        "target_limit": int(t),
        "soft_limit": int(s),
        "hard_limit": int(h),
        "entry_ceiling": int(ceiling),
        "operational_entry_ceiling": int(op_ceiling),
        "base_operational_target": int(base_tgt),
        "operational_base_target": int(op_base),
        "full_ml_reserved_slots": int(ml_reserved),
        "bullish_reserve_slots": int(reserve_n),
        "bullish_reserve_active": bool(reserve_active),
        "btc_bias": btc_bias,
        "exposure_pressure": exposure_pressure_label(eff),
        "exposure_pressure_ratio": round(exposure_pressure_ratio(eff), 3),
        "priority_counts": dict(pri_counts),
        "recovered_positions": int(recovered_n),
        "orphan_or_recovery_slots": int(orphan_like),
        "tracked_positions_engine": int(eng_total),
        "wallet_sourced_positions": int(wallet_src),
        "managed_positions_engine": int(managed_n),
        "wallet_reconstructed_last_cycle": int(wallet_recon_last),
        "open_positions_risk_counter": int(
            getattr(getattr(risk, "state", None), "open_positions", eff) or eff
        ),
    }


def merge_exposure_into_ml_shadow(ml: dict[str, Any], engine: Any, risk: Any) -> dict[str, Any]:
    """Non-mutating merge for dashboard JSON."""
    base = dict(ml) if isinstance(ml, dict) else {}
    try:
        base["exposure_governance"] = build_exposure_runtime_snapshot(engine, risk)
    except Exception:
        base["exposure_governance"] = {}
    return base
