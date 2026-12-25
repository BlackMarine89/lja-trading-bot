"""
Live execution commit telemetry — bridge approved signals to open_position.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)


def _entry_notional_usdt(pos: Any) -> float:
    """Actual fill notional for Telegram — do not re-run sizing after open (returns 0 when book full)."""
    try:
        ep = float(getattr(pos, "entry_price", 0) or 0)
        qty = float(getattr(pos, "qty", 0) or getattr(pos, "real_qty", 0) or 0)
        if ep > 0 and qty > 0:
            return ep * qty
    except (TypeError, ValueError):
        pass
    return 0.0


def _mark_entry_skip(engine: Any | None, detail: str) -> None:
    if engine is not None and detail:
        engine._last_open_position_detail = detail


def _sync_monitor(
    *,
    engine: Any | None,
    pair: str,
    score: float,
    threshold: float,
    live_allow: bool,
    commit_attempted: bool,
    commit_success: bool,
    reason: str = "",
    reject_reason: str = "",
) -> None:
    if engine is None:
        return
    try:
        from core.ops.live_monitoring import log_live_commit

        log_live_commit(
            engine,
            pair=pair,
            attempted=commit_attempted,
            success=commit_success,
            reason=reason,
            reject_reason=reject_reason,
            score=score,
            threshold=threshold,
        )
    except Exception:
        pass


def log_live_commit_trace(
    *,
    pair: str,
    score: float,
    threshold: float,
    live_allow: bool,
    commit_attempted: bool,
    commit_success: bool,
    entry_created: bool = False,
    reason: str = "",
    reject_reason: str = "",
) -> None:
    log.info(
        "[LIVE_COMMIT_TRACE] pair=%s score=%.2f threshold=%.2f live_allow=%s "
        "commit_attempted=%s commit_success=%s entry_created=%s reason=%s reject=%s",
        pair,
        score,
        threshold,
        live_allow,
        commit_attempted,
        commit_success,
        entry_created,
        reason or "-",
        reject_reason or "-",
    )


def commit_live_entry(
    *,
    pair: str,
    decision_trace: dict[str, Any],
    open_fn: Any,
    signal: Any,
    qty: float,
    risk: Any | None = None,
    balance_quote: float = 0.0,
    engine: Any | None = None,
) -> Any:
    """
    Execute live open with commit tracing.
    ``open_fn`` is typically ``engine.open_position`` (sizes by IDR internally).
    """
    score = float(decision_trace.get("final_live_score") or 0)
    threshold = float(decision_trace.get("final_live_score_threshold") or 4.0)
    live_allow = bool(decision_trace.get("live_allow"))
    full_ml_lane = bool(decision_trace.get("full_ml_lane"))

    if full_ml_lane:
        score = float(decision_trace.get("full_ml_probability") or score)
        threshold = float(decision_trace.get("full_ml_threshold") or threshold)
        setattr(signal, "_experiment_arm", "FULL_ML")
        setattr(signal, "strategy_name", "FULL_ML")
        signal.final_score = score

    if engine is not None:
        try:
            from core.execution.live_exchange_reconciliation import (
                live_reconciliation_blocks_entry,
            )

            blocked, block_reason = live_reconciliation_blocks_entry(engine)
            if blocked:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=live_allow,
                    commit_attempted=False,
                    commit_success=False,
                    reason=block_reason,
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=live_allow,
                    commit_attempted=False,
                    commit_success=False,
                    reason=block_reason,
                )
                _mark_entry_skip(engine, f"skip:reconcile:{block_reason}")
                return None
        except Exception:
            log.debug("[LIVE_COMMIT] reconcile gate skipped", exc_info=True)

    if not live_allow:
        log_live_commit_trace(
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=False,
            commit_attempted=False,
            commit_success=False,
            reason="live_not_allowed",
        )
        _sync_monitor(
            engine=engine,
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=False,
            commit_attempted=False,
            commit_success=False,
            reason="live_not_allowed",
        )
        try:
            from core.ops.entry_veto_tracker import record_veto

            record_veto(
                pair=pair,
                reason="live_not_allowed",
                stage="live_commit",
                score=score,
                threshold=threshold,
                mode="live",
            )
        except Exception:
            pass
        _mark_entry_skip(engine, "skip:live_not_allowed")
        return None

    try:
        from core.risk.strategy_live_gate import is_strategy_live_committable

        if not full_ml_lane:
            strat = str(getattr(signal, "strategy_name", "") or "")
            regime = str(getattr(signal, "regime", "") or "")
            committable, em_reason = is_strategy_live_committable(strat, regime)
            if not committable:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=em_reason,
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=em_reason,
                )
                try:
                    from core.ops.entry_veto_tracker import record_veto

                    record_veto(
                        pair=pair,
                        reason=em_reason,
                        stage="live_commit:strategy_gate",
                        score=score,
                        threshold=threshold,
                        mode="live",
                    )
                except Exception:
                    pass
                _mark_entry_skip(engine, f"skip:{em_reason}")
                return None
    except Exception:
        log.debug("[LIVE_COMMIT] strategy live gate skipped", exc_info=True)

    try:
        from core.strategy.asym_guard import enabled as asym_on, entry_allowed as asym_entry_allowed

        if asym_on():
            ok_asym, asym_reason = asym_entry_allowed(engine, signal)
            if not ok_asym:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=asym_reason,
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=asym_reason,
                )
                try:
                    from core.ops.entry_veto_tracker import record_veto

                    record_veto(
                        pair=pair,
                        reason=asym_reason,
                        stage="live_commit:asym_guard",
                        score=score,
                        threshold=threshold,
                        mode="live",
                    )
                except Exception:
                    pass
                _mark_entry_skip(engine, f"skip:{asym_reason}")
                return None
            from core.strategy.asym_guard import apply_entry_stops

            meta = apply_entry_stops(signal)
            setattr(signal, "_asym_guard_meta", meta)
    except Exception:
        log.debug("[LIVE_COMMIT] asym_guard gate skipped", exc_info=True)

    try:
        from core.risk.pair_loss_attention import pair_loss_attention_entry_blocked

        _btc = str(getattr(engine, "_last_btc_bias", None) or "neutral")
        _regime = str((getattr(engine, "_last_regime", None) or "") or "")
        _breadth = None
        try:
            _ms = getattr(engine, "_market_sentiment", {}) or {}
            _breadth = float(_ms.get("breadth_ratio")) if _ms.get("breadth_ratio") is not None else None
        except (TypeError, ValueError):
            _breadth = None
        pa_blocked, pa_reason = pair_loss_attention_entry_blocked(
            pair,
            score=score,
            btc_bias=_btc,
            regime=_regime,
            breadth_ratio=_breadth,
        )
        if pa_blocked:
            log_live_commit_trace(
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason=pa_reason,
            )
            _sync_monitor(
                engine=engine,
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason=pa_reason,
            )
            try:
                from core.ops.entry_veto_tracker import record_veto

                record_veto(
                    pair=pair,
                    reason=pa_reason,
                    stage="live_commit:pair_loss_attention",
                    score=score,
                    threshold=threshold,
                    mode="live",
                )
            except Exception:
                pass
            _mark_entry_skip(engine, f"skip:{pa_reason}")
            return None
    except Exception:
        log.debug("[LIVE_COMMIT] pair_loss_attention gate skipped", exc_info=True)

    try:
        from core.risk.hard_stop_pair_gate import hard_stop_pair_blocks_entry

        hs_blocked, hs_reason = hard_stop_pair_blocks_entry(pair)
        if hs_blocked:
            log_live_commit_trace(
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason=hs_reason,
            )
            _sync_monitor(
                engine=engine,
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason=hs_reason,
            )
            try:
                from core.ops.entry_veto_tracker import record_veto

                record_veto(
                    pair=pair,
                    reason=hs_reason,
                    stage="live_commit:hard_stop_pair",
                    score=score,
                    threshold=threshold,
                    mode="live",
                )
            except Exception:
                pass
            _mark_entry_skip(engine, f"skip:{hs_reason}")
            return None
    except Exception:
        log.debug("[LIVE_COMMIT] hard_stop_pair gate skipped", exc_info=True)

    try:
        from core.risk.microstructure_entry_gate import microstructure_blocks_entry

        if not full_ml_lane:
            ms_blocked, ms_reason = microstructure_blocks_entry(signal, decision_trace)
            if ms_blocked:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=ms_reason,
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=ms_reason,
                )
                try:
                    from core.ops.entry_veto_tracker import record_veto

                    record_veto(
                        pair=pair,
                        reason=ms_reason,
                        stage="live_commit:microstructure",
                        score=score,
                        threshold=threshold,
                        mode="live",
                    )
                except Exception:
                    pass
                _mark_entry_skip(engine, f"skip:{ms_reason}")
                return None
    except Exception:
        log.debug("[LIVE_COMMIT] microstructure gate skipped", exc_info=True)

    entry_px = float(getattr(signal, "entry", 0) or 0)
    sanity_qty = float(qty or 0)
    if engine is not None:
        try:
            from execution import compute_live_allocation_usdt
            from core.execution.live_min_notional_gate import precheck_live_entry_allowed

            alloc, pool, block = compute_live_allocation_usdt(engine, signal)
            if block:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=f"alloc_blocked:{block}",
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason=f"alloc_blocked:{block}",
                )
                _mark_entry_skip(engine, f"skip:alloc_blocked:{block}")
                return None
            ok_pre, pre_reason, _eff_alloc = precheck_live_entry_allowed(
                engine,
                pair,
                alloc_usdt=alloc,
                pool_usdt=pool,
                price=entry_px,
                forensic_context={
                    "consensus_score": float(
                        (decision_trace or {}).get("consensus_score")
                        or score
                        or 0
                    ),
                },
            )
            if not ok_pre:
                log_live_commit_trace(
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason="min_notional_precheck",
                    reject_reason=pre_reason,
                )
                _sync_monitor(
                    engine=engine,
                    pair=pair,
                    score=score,
                    threshold=threshold,
                    live_allow=True,
                    commit_attempted=False,
                    commit_success=False,
                    reason="min_notional_precheck",
                    reject_reason=pre_reason,
                )
                try:
                    from core.ops.entry_veto_tracker import record_veto

                    record_veto(
                        pair=pair,
                        reason=pre_reason,
                        stage="live_commit:min_notional",
                        score=score,
                        threshold=threshold,
                        mode="live",
                    )
                except Exception:
                    pass
                try:
                    from core.ops.phase1_validation import note_cycle_funnel

                    note_cycle_funnel(blocked=1)
                except Exception:
                    pass
                _mark_entry_skip(engine, f"precheck:{pre_reason}")
                return None
        except Exception:
            log.debug("[LIVE_COMMIT] min_notional precheck skipped", exc_info=True)

    if sanity_qty <= 0:
        try:
            from core.execution.live_sizing import estimate_live_entry_qty

            bal = float(
                balance_quote
                or decision_trace.get("_balance_quote")
                or 0
            )
            sanity_qty = estimate_live_entry_qty(
                signal=signal,
                balance_quote=bal,
                risk=risk,
                ask_price=entry_px,
            )
        except Exception:
            sanity_qty = 0.0

    try:
        from core.execution.live_sanity import live_entry_sanity_check

        ok, sanity_reason = live_entry_sanity_check(
            pair=pair,
            price=entry_px,
            qty=sanity_qty,
            decision_trace=decision_trace,
            engine_sized_order=True,
        )
        if not ok:
            log_live_commit_trace(
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason="sanity_blocked",
                reject_reason=sanity_reason,
            )
            _sync_monitor(
                engine=engine,
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason="sanity_blocked",
                reject_reason=sanity_reason,
            )
            try:
                from core.ops.entry_veto_tracker import record_veto

                record_veto(
                    pair=pair,
                    reason=f"sanity:{sanity_reason}",
                    stage="live_commit:sanity",
                    score=score,
                    threshold=threshold,
                    mode="live",
                )
            except Exception:
                pass
            _mark_entry_skip(engine, f"skip:sanity:{sanity_reason}")
            return None
    except Exception as exc:
        log.warning("[LIVE_SANITY_BLOCK] pair=%s check_failed=%s", pair, exc)
        log_live_commit_trace(
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=False,
            commit_success=False,
            reason="sanity_error",
            reject_reason=str(exc),
        )
        _sync_monitor(
            engine=engine,
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=False,
            commit_success=False,
            reason="sanity_error",
            reject_reason=str(exc),
        )
        _mark_entry_skip(engine, f"skip:sanity_error:{exc}")
        return None

    try:
        from core.execution.wallet_entry_guard import (
            live_entry_orphan_prevention_blocked,
            live_pair_entry_inflight_blocked,
        )

        w_blocked, w_reason = live_entry_orphan_prevention_blocked(
            engine, pair, price=entry_px
        )
        if w_blocked:
            skip_tag = (
                "untracked_exposure"
                if "untracked_exposure_block" in w_reason
                else "wallet_orphan_blocked"
            )
            log_live_commit_trace(
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason=skip_tag,
                reject_reason=w_reason,
            )
            _mark_entry_skip(engine, f"skip:wallet_guard:{w_reason}")
            return None
        inflight, i_reason = live_pair_entry_inflight_blocked(engine, pair)
        if inflight:
            log_live_commit_trace(
                pair=pair,
                score=score,
                threshold=threshold,
                live_allow=True,
                commit_attempted=False,
                commit_success=False,
                reason="entry_inflight",
                reject_reason=i_reason,
            )
            _mark_entry_skip(engine, f"skip:wallet_guard:{i_reason}")
            return None
    except Exception:
        log.debug("[LIVE_COMMIT] wallet guard skipped pair=%s", pair, exc_info=True)

    log_live_commit_trace(
        pair=pair,
        score=score,
        threshold=threshold,
        live_allow=True,
        commit_attempted=True,
        commit_success=False,
        reason="opening",
    )
    try:
        pos = open_fn(signal, qty)
    except Exception as exc:
        log_live_commit_trace(
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=False,
            reject_reason=str(exc),
        )
        _sync_monitor(
            engine=engine,
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=False,
            reject_reason=str(exc),
        )
        raise

    if pos:
        log_live_commit_trace(
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=True,
            entry_created=True,
            reason="position_opened",
        )
        _sync_monitor(
            engine=engine,
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=True,
            reason="position_opened",
        )
        try:
            from core.ops.telegram_notifier import notify_trade_entry

            alloc_usdt = _entry_notional_usdt(pos)
            notify_trade_entry(
                pair=pair,
                strategy=str(getattr(signal, "strategy_name", "") or ""),
                regime=str(getattr(signal, "regime", "") or ""),
                alloc_usdt=alloc_usdt,
                entry_price=float(getattr(pos, "entry_price", 0) or getattr(signal, "entry", 0) or 0),
                score=float(getattr(signal, "final_score", 0) or 0),
                entry_reason=str(getattr(pos, "entry_reason", "") or getattr(signal, "reason", "") or ""),
                confidence=float(getattr(pos, "confidence", 0) or 0),
                trading_style=str(getattr(pos, "trading_style", "") or ""),
                sl_pct=float(getattr(pos, "sl_pct", 0) or 0) * 100 if getattr(pos, "sl_pct", 0) and float(getattr(pos, "sl_pct", 0) or 0) < 1 else float(getattr(pos, "sl_pct", 0) or 0),
                tp_pct=float(getattr(pos, "tp_pct", 0) or 0) * 100 if getattr(pos, "tp_pct", 0) and float(getattr(pos, "tp_pct", 0) or 0) < 1 else float(getattr(pos, "tp_pct", 0) or 0),
            )
        except Exception:
            log.debug("[TELEGRAM] entry notify skipped", exc_info=True)
        if full_ml_lane:
            try:
                from core.ml.full_ml_experiment import note_full_ml_open

                note_full_ml_open(engine, pair=pair, probability=score)
            except Exception:
                log.debug("[FULL_ML] open note skipped", exc_info=True)
    else:
        log_live_commit_trace(
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=False,
            reason="open_returned_none",
        )
        _sync_monitor(
            engine=engine,
            pair=pair,
            score=score,
            threshold=threshold,
            live_allow=True,
            commit_attempted=True,
            commit_success=False,
            reason="open_returned_none",
        )
    return pos
