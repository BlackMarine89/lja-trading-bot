"""
Live position rotation — free a slot by exiting the weakest held position.

Enables profit-hunter entries when the book is full but a stronger candidate exists.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return d


def _unwrap(raw: Any) -> Any:
    try:
        from execution import _unwrap_position

        return _unwrap_position(raw) or raw
    except Exception:
        return raw


def _rotation_enabled() -> bool:
    return bool(getattr(config, "LIVE_ROTATION_ENABLED", True))


def _min_hold_s() -> float:
    return float(getattr(config, "LIVE_ROTATION_MIN_HOLD_S", 900) or 900)


def find_weakest_live_position(
    engine: Any,
    *,
    btc_bias: str = "neutral",
) -> tuple[Any | None, float, dict[str, Any]]:
    """Return (position, pqs, meta) for the weakest rotatable live position."""
    best_pos = None
    best_pqs = 2.0
    meta: dict[str, Any] = {}
    min_hold = _min_hold_s()
    now = time.time()

    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap(raw)
        if pos is None:
            continue
        if getattr(pos, "is_paper", False) or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        opened = float(getattr(pos, "opened_at", 0) or 0)
        hold_s = now - opened if opened > 0 else 0.0
        if hold_s < min_hold:
            continue

        pqs = float(getattr(pos, "last_pqs_score", -1.0) or -1.0)
        if pqs < 0:
            try:
                import data as d
                from core.risk.position_quality_score import compute_position_quality

                btc_pair = str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT")
                btc_t = d.fetch_ticker(btc_pair)
                coin_t = d.fetch_ticker(str(getattr(pos, "pair", "") or ""))
                cur = float(coin_t.get("last") or coin_t.get("bid") or 0)
                if cur > 0:
                    pr = compute_position_quality(
                        pos,
                        cur,
                        btc_ticker=btc_t,
                        coin_ticker=coin_t,
                        btc_bias=btc_bias,
                    )
                    pqs = float(pr.pqs)
                    pos.last_pqs_score = pqs
                    # ── PATCH 36: jejak terendah (untuk menjawab apakah
                    # ambang rotasi 0.35 memotong pemenang)
                    try:
                        _pm = float(getattr(pos, "pqs_min_seen", -1.0) or -1.0)
                        if _pm < 0 or pqs < _pm:
                            pos.pqs_min_seen = pqs
                            pos.pqs_min_state = str(
                                getattr(pr, "state", "") or ""
                            )
                        pos.pqs_n_samples = int(
                            getattr(pos, "pqs_n_samples", 0) or 0
                        ) + 1
                    except Exception:
                        pass
            except Exception:
                continue

        if pqs < best_pqs:
            entry = _f(getattr(pos, "entry_price", 0))
            cur_guess = entry
            try:
                snap = getattr(engine, "_ticker_snapshot", lambda _: {})(
                    str(getattr(pos, "pair", "") or "")
                )
                from execution import resolve_monitor_price

                cur_guess = float(resolve_monitor_price(str(getattr(pos, "pair", "")), snap) or entry)
            except Exception:
                pass
            unreal = (cur_guess - entry) / entry if entry > 0 else 0.0
            best_pqs = pqs
            best_pos = pos
            meta = {
                "hold_minutes": round(hold_s / 60.0, 1),
                "unrealized_pct": round(unreal * 100.0, 3),
                "state": str(getattr(pos, "last_pqs_state", "") or ""),
            }

    return best_pos, best_pqs if best_pos else -1.0, meta


def evaluate_live_rotation(
    candidate: dict[str, Any],
    *,
    victim_pqs: float,
    victim_meta: dict[str, Any] | None = None,
    engine: Any | None = None,
) -> tuple[bool, str]:
    """True when incoming candidate is strong enough to replace weak victim."""
    if not _rotation_enabled():
        return False, "rotation_disabled"

    incoming = _f(
        candidate.get("adaptive_rank_score", candidate.get("consensus_score"))
    )
    min_incoming = float(
        getattr(config, "LIVE_ROTATION_MIN_INCOMING_SCORE", 58.0) or 58.0
    )
    if incoming < min_incoming:
        return False, "incoming_below_floor"

    max_victim_pqs = float(
        getattr(config, "LIVE_ROTATION_MAX_PQS_VICTIM", 0.35) or 0.35
    )
    if victim_pqs < 0 or victim_pqs > max_victim_pqs:
        return False, "victim_not_weak_enough"

    victim_scale = victim_pqs * 100.0
    delta = incoming - victim_scale
    min_delta = float(getattr(config, "LIVE_ROTATION_MIN_SCORE_DELTA", 12.0) or 12.0)

    stressed = False
    if engine is not None:
        try:
            from core.intelligence.opportunity_under_stress import get_market_stress_context

            stressed = bool(get_market_stress_context(engine).get("market_pressured"))
        except Exception:
            pass
    if stressed:
        min_delta *= float(getattr(config, "LIVE_ROTATION_STRESS_DELTA_MULT", 0.85) or 0.85)

    meta = victim_meta or {}
    unreal = _f(meta.get("unrealized_pct")) / 100.0
    if unreal < -0.02:
        min_delta *= 0.75

    if delta < min_delta:
        return False, f"delta_insufficient:{delta:.1f}<{min_delta:.1f}"

    celah_boost = _f(candidate.get("adaptive_celah_boost"))
    if celah_boost >= 2.0 and delta >= min_delta * 0.85:
        return True, "celah_strong_replacement"

    pair_tier = str(candidate.get("adaptive_pair_tier") or "")
    if pair_tier == "good":
        return True, "proven_pair_replacement"

    return True, "score_delta_ok"


def try_free_slot_via_rotation(
    engine: Any,
    risk: Any,
    candidate: dict[str, Any],
    *,
    btc_bias: str = "neutral",
) -> tuple[bool, str, Any | None]:
    """
    Exit weakest position to make room for a stronger candidate.
    Caller must run _finalize_closed_positions on returned closed pos.
    """
    if not _rotation_enabled():
        return False, "disabled", None

    from core.risk.exposure_governance import effective_exposure_count, operational_entry_ceiling

    eff = effective_exposure_count(risk=risk, engine=engine)
    ceiling, _, _ = operational_entry_ceiling(risk=risk, btc_bias=btc_bias)
    if eff < ceiling:
        return False, "slots_available", None

    victim, pqs, meta = find_weakest_live_position(engine, btc_bias=btc_bias)
    if victim is None:
        return False, "no_eligible_victim", None

    ok, note = evaluate_live_rotation(
        candidate,
        victim_pqs=pqs,
        victim_meta=meta,
        engine=engine,
    )
    if not ok:
        return False, note, None

    pair = str(getattr(victim, "pair", "") or "")
    fn = getattr(engine, "force_managed_exit", None)
    if not callable(fn):
        return False, "no_force_managed_exit", None

    reason = f"ROTATION EXIT ({note})"
    # ── PATCH 36: catat alasan rotasi pada korban supaya bisa diukur
    # apakah rotasi memotong pemenang atau menyelamatkan modal.
    try:
        victim.rotation_reason = str(note)
        victim.rotation_victim_pqs = float(pqs)
        victim.rotation_incoming = float(
            _f(candidate.get("adaptive_rank_score", candidate.get("consensus_score")))
        )
        victim.rotation_hold_min = float(_f(meta.get("hold_minutes")))
        victim.rotation_unreal_pct = float(_f(meta.get("unrealized_pct")))
    except Exception:
        pass
    closed = fn(victim, reason)
    if closed is None:
        log.warning(
            "[LIVE_ROTATION_FAIL] victim=%s incoming=%s note=%s",
            pair,
            candidate.get("pair"),
            note,
        )
        return False, "exit_failed", None

    log.warning(
        "[LIVE_ROTATION] freed=1 victim=%s pqs=%.3f incoming=%s rank=%.1f "
        "delta_note=%s hold_min=%.0f unreal=%.2f%%",
        pair,
        pqs,
        candidate.get("pair"),
        _f(candidate.get("adaptive_rank_score", candidate.get("consensus_score"))),
        note,
        _f(meta.get("hold_minutes")),
        _f(meta.get("unrealized_pct")),
    )
    try:
        from core.ops.runtime_incidents import record_incident

        record_incident(
            "live_position_rotation",
            detail=f"victim={pair} incoming={candidate.get('pair')} note={note}",
            pair=pair,
        )
    except Exception:
        pass
    return True, note, closed
