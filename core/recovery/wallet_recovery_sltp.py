"""
SL/TP planning for wallet-recovered (orphan) live positions.

When entry is approximate or price has moved far from inferred entry, anchors
risk from current market so the bot can still exit decisively.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import logging
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _round_px(pair: str, px: float) -> float:
    try:
        from core.risk.signal_rr_guard import round_signal_price

        return float(round_signal_price(pair, px))
    except Exception:
        return round(px, 8)


def _fetch_atr_pct(pair: str, entry: float) -> float:
    if entry <= 0:
        return 0.01
    try:
        import data as d

        ohlcv = d.fetch_ohlcv(pair, timeframe="15m", limit=20)
        if not ohlcv or len(ohlcv) < 5:
            return 0.01
        trs: list[float] = []
        for i in range(1, len(ohlcv)):
            h = _f(ohlcv[i][2])
            l = _f(ohlcv[i][3])
            pc = _f(ohlcv[i - 1][4])
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
        atr = sum(trs) / max(len(trs), 1)
        return max(0.005, min(0.08, atr / entry))
    except Exception:
        return 0.01


def compute_wallet_recovery_sltp(
    pair: str,
    entry: float,
    price_now: float,
    *,
    atr_pct: float | None = None,
) -> tuple[float, float, float, str]:
    """
    Return (stop_loss, take_profit, atr_abs, plan_tag) for a recovered long.
    """
    entry = _f(entry)
    px = _f(price_now)
    if entry <= 0:
        entry = px
    if px <= 0:
        px = entry
    if entry <= 0 or px <= 0:
        return 0.0, 0.0, 0.0, "invalid"

    sl_pct = max(0.005, _f(getattr(config, "WALLET_RECOVERY_SL_PCT", 0.015), 0.015))
    tp_pct = max(sl_pct * 1.2, _f(getattr(config, "WALLET_RECOVERY_TP_PCT", 0.025), 0.025))
    far_pct = max(0.02, _f(getattr(config, "WALLET_RECOVERY_FAR_FROM_ENTRY_PCT", 0.05), 0.05))
    min_rr = 1.2
    try:
        from core.risk.signal_rr_guard import min_risk_reward

        min_rr = max(1.1, float(min_risk_reward() or 1.2))
    except Exception:
        pass

    ap = _f(atr_pct) if atr_pct is not None and atr_pct > 0 else _fetch_atr_pct(pair, entry)
    atr_abs = entry * ap
    drift = (px - entry) / entry if entry > 0 else 0.0

    if drift <= -far_pct and bool(getattr(config, "WALLET_RECOVERY_UNDERWATER_SL_FROM_MARK", True)):
        # Underwater: cap loss from current price; aim for breakeven or small bounce TP.
        sl = px * (1.0 - sl_pct)
        tp = max(entry * 0.998, px * (1.0 + tp_pct * 0.6))
        plan = "underwater_market_anchor"
    elif drift >= far_pct:
        # In profit vs inferred entry: protect gains from current price.
        sl = max(entry, px * (1.0 - sl_pct))
        tp = px * (1.0 + tp_pct)
        plan = "profit_protect_mark"
    else:
        sl = entry * (1.0 - max(sl_pct, ap * 1.2))
        risk = entry - sl
        tp = entry + risk * min_rr
        if (tp - entry) / entry > tp_pct * 2:
            tp = entry * (1.0 + tp_pct)
        plan = "entry_atr_rr"
        # Small green vs inferred entry — never leave full underwater SL in place.
        if drift > 0:
            lock = float(
                getattr(config, "BREAKEVEN_RATCHET_LOCK_PCT", str(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015)))
                or getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015)
            )
            be_sl = entry * (1.0 + lock)
            if be_sl > sl:
                sl = be_sl
                plan = "entry_atr_rr_be_floor"

    sl = _round_px(pair, sl)
    tp = _round_px(pair, tp)
    if sl >= px and px > 0:
        sl = _round_px(pair, px * (1.0 - sl_pct))
    if tp <= px and px > 0:
        tp = _round_px(pair, px * (1.0 + tp_pct * 0.5))
    if sl >= entry and entry > 0 and drift <= 0:
        sl = _round_px(pair, entry * (1.0 - sl_pct))

    return sl, tp, atr_abs, plan


def is_wallet_recovered_position(pos: Any) -> bool:
    if pos is None:
        return False
    if di_perpetual(pos):
        return False                     # 19 Okt 2026: rumus SL/TP dompet = long (TP di atas entry) -> short langsung "kena target" & ditutup rugi
    # 22 Okt 2026: posisi milik bot yang dipulihkan dari berkasnya sendiri (managed_bot + persistence) sudah punya rencana SL/TP sendiri.
    # Dulu ikut dihitung ulang tiap restart (SL/TP jadi ATR ±3%: TRUMP SL 1,845->1,855, TP 2,040->1,977; di bawah pagar SL min 4%).
    if (str(getattr(pos, "position_source", "") or "") == "managed_bot" and not getattr(pos, "metadata_reconstructed", False)
            and str(getattr(pos, "strategy_name", "") or "").upper() != "EXCHANGE_RECOVERY"
            and float(getattr(pos, "stop_loss", 0) or 0) > 0 and float(getattr(pos, "take_profit", 0) or 0) > 0):
        return False
    if bool(getattr(pos, "recovered", False) or getattr(pos, "metadata_reconstructed", False)):
        return True
    strat = str(getattr(pos, "strategy_name", "") or "").upper()
    src = str(getattr(pos, "recovery_source", "") or getattr(pos, "position_source", "") or "")
    return strat == "EXCHANGE_RECOVERY" or "wallet" in src.lower() or "recovery" in src.lower()


def refresh_wallet_recovered_sltp(
    engine: Any,
    prices: dict[str, float],
    *,
    persist: bool = True,
) -> int:
    """Recompute SL/TP for recovered wallet positions (incl. far-from-entry cases)."""
    from execution import _unwrap_position

    updated = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if pos is None or not is_wallet_recovered_position(pos):
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        if not pair:
            continue
        px = _f(prices.get(pair))
        if px <= 0:
            try:
                import data as d

                t = d.fetch_ticker(pair)
                px = _f(t.get("last") or t.get("bid"))
            except Exception:
                continue
        entry = _f(getattr(pos, "entry_price", 0) or getattr(pos, "avg_entry", 0))
        sl, tp, atr, plan = compute_wallet_recovery_sltp(pair, entry, px)
        if sl <= 0 or tp <= 0:
            continue
        old_sl = _f(getattr(pos, "stop_loss", 0))
        old_tp = _f(getattr(pos, "take_profit", 0))
        try:
            from core.recovery.recovery_stabilization import in_recovery_grace, protection_active

            if (in_recovery_grace(pos) or protection_active(pos)) and sl > entry and sl > old_sl:
                sl = old_sl if old_sl > 0 else sl
                if plan == "entry_atr_rr_be_floor":
                    plan = "entry_atr_rr_grace_hold"
        except Exception:
            pass
        # Ratchet-only: wallet refresh must not undo breakeven / profit-watch floors.
        from core.execution.exit_layers import (
            get_hard_stop_loss,
            get_profit_floor,
            set_hard_stop_loss,
            set_profit_floor,
        )

        old_hs = get_hard_stop_loss(pos)
        old_pf = get_profit_floor(pos)
        hard_sl = sl
        pf = 0.0
        if entry > 0 and sl > entry:
            pf = sl
            min_pct = _f(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0.02), 0.02)
            hard_sl = entry * (1.0 - min_pct) if min_pct > 0 else entry * 0.98
        if old_hs > 0 and hard_sl < old_hs and hard_sl < entry:
            hard_sl = old_hs
        if old_pf > 0 and pf > 0:
            pf = max(pf, old_pf)
        elif old_pf > 0 and pf <= 0:
            pf = old_pf
        set_hard_stop_loss(pos, hard_sl, source="wallet_recovery_sltp")
        if pf > 0:
            set_profit_floor(pos, pf, source="wallet_recovery_sltp")
        setattr(pos, "take_profit", tp)
        setattr(pos, "initial_take_profit", float(tp))
        setattr(pos, "atr", atr)
        setattr(pos, "recovery_sltp_plan", plan)
        setattr(pos, "recovery_sltp_updated_at", __import__("time").time())
        try:
            from execution import _apply_breakeven_ratchet

            _apply_breakeven_ratchet(pos)
        except Exception:
            log.debug("[WALLET_RECOVERY_SLTP] breakeven ratchet skipped", exc_info=True)
        updated += 1
        sl = _f(getattr(pos, "stop_loss", 0))
        if abs(old_sl - sl) > 1e-12 or abs(old_tp - tp) > 1e-12:
            log.warning(
                "[WALLET_RECOVERY_SLTP] pair=%s entry=%.6f mark=%.6f sl=%.6f→%.6f "
                "tp=%.6f→%.6f plan=%s drift_pct=%.2f",
                pair,
                entry,
                px,
                old_sl,
                sl,
                old_tp,
                tp,
                plan,
                ((px - entry) / entry * 100.0) if entry > 0 else 0.0,
            )
    if updated and persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[WALLET_SLTP]",
            )
        except Exception:
            log.debug("[WALLET_RECOVERY_SLTP] persist failed", exc_info=True)
    return updated
