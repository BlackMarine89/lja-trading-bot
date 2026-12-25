"""
risk.py — Risk Management  (PATCHED: Swing-Adaptive)
──────────────────────────────────────────────────────
Key changes:
  • Removed excessive fear-lock: streak-5 no longer triggers EOD halt
  • Cooldowns reduced and made swing-appropriate
  • Adaptive risk scaling: strong trend allows slightly larger positions
  • Global cooldown after streak-3+ still active but shorter (10/20/40 min)
  • session lock threshold raised from 2 → 3 losses before pair is locked
  • No permanent defensive freeze state
"""

import os
import time
import datetime
import logging
from dataclasses import dataclass, field

import config

log = logging.getLogger("risk")


def effective_max_open_positions() -> int:
    """
    Ideal concurrent live book size (TARGET).

    Legacy name kept for call sites (sizing denominators, rotation hints, logs).
    Hard blocking for *new* entries uses ``hard_safety_open_positions()`` in
    ``can_trade``; wallet/orphan recovery may fill up to that ceiling.
    """
    from core.risk.exposure_governance import target_open_positions

    return target_open_positions()


# ══════════════════════════════════════════════
# STATE
# ══════════════════════════════════════════════
@dataclass
class RiskState:
    """Live bookkeeping: streaks, cooldowns, and MTM capital for adaptive compression."""

    starting_capital:    float = 0.0
    current_capital:     float = 0.0
    live_peak_capital:   float = 0.0   # paper/live wallet HWM only
    shadow_peak_capital: float = 0.0   # shadow virtual book HWM (analytics only)
    daily_start_capital: float = 0.0
    realized_daily_pnl:  float = 0.0
    day_str:             str   = ""

    consecutive_losses:  int   = 0
    cooldown_until:      float = 0.0

    pair_cooldowns:           dict = None
    pair_consecutive_losses:  dict = None
    pair_session_locks:       dict = None

    def __post_init__(self):
        if self.pair_cooldowns is None:
            self.pair_cooldowns = {}
        if self.pair_consecutive_losses is None:
            self.pair_consecutive_losses = {}
        if self.pair_session_locks is None:
            self.pair_session_locks = {}

    open_positions: int   = 0
    total_trades:   int   = 0
    total_wins:     int   = 0
    total_pnl:      float = 0.0

    @property
    def peak_capital(self) -> float:
        """Backward-compat alias — always the live wallet peak, never shadow."""
        return self.live_peak_capital

    @peak_capital.setter
    def peak_capital(self, value: float) -> None:
        self.live_peak_capital = float(value or 0.0)


# ══════════════════════════════════════════════
# RISK MANAGER
# ══════════════════════════════════════════════
import json as _json
import os   as _os

_RISK_STATE_FILE = "data/risk_state.json"


class RiskManager:
    """Risk management with swing-appropriate tolerances."""

    def __init__(self) -> None:
        self.state = RiskState()
        self._load_persistent_state()

    def _load_persistent_state(self) -> None:
        if not _os.path.exists(_RISK_STATE_FILE):
            return
        try:
            with open(_RISK_STATE_FILE) as f:
                data = _json.load(f)
            s   = self.state
            now = time.time()
            for pair, until in data.get("pair_cooldowns", {}).items():
                if until > now:
                    s.pair_cooldowns[pair] = until
            for pair, until in data.get("pair_session_locks", {}).items():
                if until > now:
                    s.pair_session_locks[pair] = until
                    log.warning(
                        f"[PAIR LOCKED] {pair} restored | "
                        f"{(until-now)/3600:.1f}h remaining"
                    )
            s.pair_consecutive_losses = data.get("pair_consecutive_losses", {})
            global_cd = data.get("cooldown_until", 0.0)
            if global_cd > now:
                s.cooldown_until = global_cd
                log.warning(f"[COOLDOWN] Restored | {(global_cd-now)/60:.0f}min remaining")
            s.consecutive_losses = data.get("consecutive_losses", 0)
            log.info(
                f"[RISK STATE] Loaded | "
                f"locks={len(s.pair_session_locks)} "
                f"cooldowns={len(s.pair_cooldowns)} "
                f"streak={s.consecutive_losses}"
            )
        except Exception as e:
            log.error(f"[RISK STATE] Failed to load: {e}")

    def sync_streak_from_trade_history(self) -> None:
        """
        Reconcile loss streak from Bybit-scoped ``trade_history.json`` only.

        Pre-Bybit / Indodax closes must not inflate ``consecutive_losses`` (live score gate).
        """
        if str(getattr(config, "EXCHANGE", "")).lower() not in ("bybit", "binance"):
            return
        try:
            from core.persistence.trade_history_json import (
                load_trade_history_json,
                recompute_consecutive_losses,
                recompute_pair_consecutive_losses,
            )

            trades = load_trade_history_json()
            new_streak = recompute_consecutive_losses(trades)
            new_pairs = recompute_pair_consecutive_losses(trades)
            old_streak = float(self.state.consecutive_losses or 0)
            old_pairs = dict(self.state.pair_consecutive_losses or {})
            if abs(new_streak - old_streak) > 1e-6 or new_pairs != old_pairs:
                log.warning(
                    "[RISK STREAK SYNC] consecutive_losses %.1f -> %.1f | pairs %s -> %s "
                    "(bybit-scoped trade history only)",
                    old_streak,
                    new_streak,
                    old_pairs,
                    new_pairs,
                )
                self.state.consecutive_losses = new_streak
                self.state.pair_consecutive_losses = new_pairs
                self._save_persistent_state()
        except Exception:
            log.debug("[RISK STREAK SYNC] skipped", exc_info=True)

    def _save_persistent_state(self) -> None:
        try:
            _os.makedirs(_os.path.dirname(_RISK_STATE_FILE), exist_ok=True)
            s = self.state
            data = {
                "pair_cooldowns":          s.pair_cooldowns,
                "pair_session_locks":      s.pair_session_locks,
                "pair_consecutive_losses": s.pair_consecutive_losses,
                "cooldown_until":          s.cooldown_until,
                "consecutive_losses":      s.consecutive_losses,
                "saved_at":                time.time(),
            }
            tmp = _RISK_STATE_FILE + ".tmp"
            with open(tmp, "w") as f:
                _json.dump(data, f, indent=2)
            _os.replace(tmp, _RISK_STATE_FILE)
        except Exception as e:
            log.error(f"[RISK STATE] Failed to save: {e}")

    def initialize(self, capital: float) -> None:
        s = self.state
        s.starting_capital    = capital
        s.current_capital     = capital
        s.live_peak_capital   = capital
        s.daily_start_capital = capital
        s.day_str             = datetime.date.today().isoformat()
        self._heal_live_peak_if_contaminated()
        log.info(f"RiskManager initialized | capital={capital:,.0f} IDR | mode={config.TRADING_MODE.upper()}")

    def rebase_capital(self, new_baseline: float, *, current_equity: float | None = None) -> None:
        """
        Realign drawdown baselines after external deposit/withdraw.

        ``new_baseline`` is invested capital (deposits − withdrawals + seed).
        ``daily_start_capital`` must track **mark-to-market equity**, not invested,
        or floating daily DD falsely blocks entries after ``update_equity``.
        """
        if new_baseline <= 0:
            return
        eq = float(current_equity if current_equity is not None else new_baseline)
        if eq <= 0:
            eq = float(new_baseline)
        old_peak = float(self.state.live_peak_capital or 0)
        self.state.starting_capital = float(new_baseline)
        self.state.daily_start_capital = eq
        self.state.live_peak_capital = max(old_peak, eq)
        log.warning(
            "[CAPITAL UPDATE] Rebased drawdown baselines | invested=%.2f equity=%.2f",
            float(new_baseline),
            eq,
        )

    def _heal_stale_floating_drawdown_baseline(self) -> None:
        """Fix daily_start inflated above current equity (e.g. legacy rebase bug)."""
        s = self.state
        dc = float(s.daily_start_capital or 0)
        cur = float(s.current_capital or 0)
        if dc <= 0 or cur <= 0 or cur >= dc:
            return
        max_float = float(getattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0) or 0)
        if max_float <= 0:
            return
        fdd = (dc - cur) / dc
        if fdd < max_float:
            return
        realized = self._daily_drawdown_pct()
        peak = float(s.live_peak_capital or 0)
        if realized >= max_float:
            return
        if peak > 0 and cur < peak * 0.85:
            peak_dd = (peak - cur) / peak
            if peak_dd >= 0.5 and realized < max_float:
                log.warning(
                    "[DRAWDOWN_HEAL] stale peak+daily vs equity "
                    "peak %.2f -> %.2f daily_start %.2f -> %.2f "
                    "(peak_dd=%.1f%% floating_dd=%.1f%% realized_dd=%.1f%%)",
                    peak,
                    cur,
                    dc,
                    cur,
                    peak_dd * 100.0,
                    fdd * 100.0,
                    realized * 100.0,
                )
                s.live_peak_capital = cur
                s.daily_start_capital = cur
            return
        log.warning(
            "[DRAWDOWN_HEAL] daily_start %.2f -> %.2f "
            "(floating_dd=%.1f%% realized_dd=%.1f%% peak=%.2f)",
            dc,
            cur,
            fdd * 100.0,
            realized * 100.0,
            peak,
        )
        s.daily_start_capital = cur

    def adjust_peak_after_withdrawal(
        self, gross_withdrawal: float, current_equity: float
    ) -> None:
        """
        Lower peak capital after an external withdrawal so max drawdown is not
        inflated by capital leaving the account (formula unchanged).
        """
        gross = float(gross_withdrawal or 0)
        if gross <= 0:
            return
        pk = float(self.state.live_peak_capital or 0)
        if pk <= 0:
            return
        new_peak = max(pk - gross, float(current_equity or 0))
        self.state.live_peak_capital = new_peak
        log.info(
            "[CAPITAL] 📉 Risk live_peak_capital adjusted after withdrawal: "
            "old_peak=%.0f new_peak=%.0f IDR",
            pk,
            new_peak,
        )

    def _heal_live_peak_if_contaminated(self) -> None:
        """Reset live peak when it clearly came from shadow-scale equity."""
        s = self.state
        cur = float(s.current_capital or 0)
        live_pk = float(s.live_peak_capital or 0)
        shadow_pk = float(s.shadow_peak_capital or 0)
        if cur <= 0 or live_pk <= 0:
            return
        if live_pk > cur * 1.5 and shadow_pk > 0 and abs(live_pk - shadow_pk) / max(shadow_pk, 1) < 0.05:
            healed = cur
            log.warning(
                "[DRAWDOWN_DOMAIN] healing contaminated live_peak=%.2f -> %.2f "
                "(shadow_peak=%.2f current=%.2f)",
                live_pk,
                healed,
                shadow_pk,
                cur,
            )
            s.live_peak_capital = healed
        elif live_pk > cur * 1.5 and cur > 0:
            realized = self._daily_drawdown_pct()
            peak_dd = (live_pk - cur) / live_pk if live_pk > 0 else 0.0
            if peak_dd >= 0.4 and realized < 0.05:
                healed = cur
                log.warning(
                    "[DRAWDOWN_DOMAIN] healing stale live_peak=%.2f -> %.2f "
                    "(peak_dd=%.1f%% realized_dd=%.1f%% current=%.2f)",
                    live_pk,
                    healed,
                    peak_dd * 100.0,
                    realized * 100.0,
                    cur,
                )
                s.live_peak_capital = healed
            elif live_pk > cur * 10:
                log.warning(
                    "[DRAWDOWN_DOMAIN] healing implausible live_peak=%.2f -> %.2f current=%.2f",
                    live_pk,
                    cur,
                    cur,
                )
                s.live_peak_capital = cur

    def emit_drawdown_domain_telemetry(self) -> None:
        s = self.state
        dd = self._max_drawdown_pct()
        log.info(
            "[DRAWDOWN_DOMAIN] live_peak=%.4f shadow_peak=%.4f current=%.4f dd=%.4f",
            float(s.live_peak_capital or 0),
            float(s.shadow_peak_capital or 0),
            float(s.current_capital or 0),
            dd,
        )

    def can_trade(self, pair: str = "") -> tuple[bool, str]:
        s   = self.state
        now = time.time()

        # 1. Global cooldown
        if s.cooldown_until > now:
            remaining = int((s.cooldown_until - now) / 60)
            return False, f"Cooldown active — {remaining} min remaining"

        # 2. Daily drawdown (realized only)
        dd = self._daily_drawdown_pct()
        if dd >= config.MAX_DAILY_DRAWDOWN_PCT:
            return False, (
                f"Daily drawdown limit: {dd*100:.2f}% ≥ "
                f"{config.MAX_DAILY_DRAWDOWN_PCT*100:.0f}%"
            )

        # 2b. Floating daily drawdown (mark-to-market vs day start)
        max_float_dd = float(
            getattr(config, "MAX_FLOATING_DAILY_DRAWDOWN_PCT", 0) or 0
        )
        if max_float_dd > 0:
            fdd = self._daily_drawdown_pct_floating()
            if fdd >= max_float_dd:
                return False, (
                    f"Floating daily drawdown: {fdd*100:.2f}% ≥ "
                    f"{max_float_dd*100:.0f}%"
                )

        # 2c. Peak drawdown from equity high-water mark
        max_peak_dd = float(getattr(config, "MAX_PEAK_DRAWDOWN_PCT", 0) or 0)
        if max_peak_dd > 0:
            mdd = self._max_drawdown_pct()
            if mdd >= max_peak_dd:
                return False, (
                    f"Peak drawdown: {mdd*100:.2f}% ≥ {max_peak_dd*100:.0f}%"
                )

        # 2d. Consecutive-loss hard stop (circuit breaker)
        if bool(getattr(config, "LIVE_STREAK_HARD_STOP_ENABLED", True)):
            limit = int(getattr(config, "LIVE_STREAK_HARD_STOP_AFTER", 0) or 0)
            if limit <= 0:
                max_cl = int(getattr(config, "MAX_CONSECUTIVE_LOSSES", 4) or 4)
                limit = max(1, max_cl * 3)
            streak = float(s.consecutive_losses or 0)
            if streak >= limit:
                return False, (
                    f"Consecutive loss hard stop: {streak:.0f} ≥ {limit} "
                    f"[reset via win or daily boundary]"
                )

        # 3. Max positions — LIVE: only **hard safety** blocks new risk-taking.
        # Target/soft congestion is handled via score gates + sizing (main / execution).
        from core.risk.exposure_governance import hard_safety_open_positions, position_count_limits_enabled

        if position_count_limits_enabled():
            cap = hard_safety_open_positions()
            if s.open_positions >= cap:
                return False, (
                    f"Hard exposure ceiling: {s.open_positions}/{cap} "
                    f"[LIVE — reduce book or raise HARD_SAFETY only if justified]"
                )

        # 4. Session lock
        if pair and pair in s.pair_session_locks:
            lock_until = s.pair_session_locks[pair]
            if now < lock_until:
                return False, (
                    f"{pair} SESSION LOCKED — "
                    f"{(lock_until-now)/3600:.1f}h remaining [PAIR LOCKED]"
                )
            else:
                del s.pair_session_locks[pair]
                log.info(f"[PAIR LOCK EXPIRED] {pair}")

        # 5. Per-pair cooldown
        if pair and pair in s.pair_cooldowns:
            cd_until = s.pair_cooldowns[pair]
            if now < cd_until:
                return False, (
                    f"{pair} pair cooldown — "
                    f"{int((cd_until-now)/60)} min remaining"
                )
            else:
                del s.pair_cooldowns[pair]

        # 6. Hard-stop repeat offender gate
        if pair:
            try:
                from core.risk.hard_stop_pair_gate import hard_stop_pair_blocks_entry

                hs_blocked, hs_reason = hard_stop_pair_blocks_entry(pair)
                if hs_blocked:
                    return False, hs_reason
            except Exception:
                log.debug("[RISK] hard_stop_pair_gate skipped", exc_info=True)

        return True, ""

    def on_position_open(self, position_type: str = "live") -> None:
        """
        Called when a position is opened.
        PATCHED: only increments counter for LIVE positions.
        PAPER positions must NOT call this — they have their own isolated counter.
        """
        from core.ops.trading_mode import risk_counts_position_type

        if not risk_counts_position_type(position_type):
            log.debug(
                "[RISK] on_position_open(%s) ignored — "
                "paper positions do not affect live risk state",
                position_type,
            )
            return
        self.state.open_positions += 1
        self.state.total_trades   += 1
        log.debug(
            f"[LIVE POSITION] opened | "
            f"live_open={self.state.open_positions}/{effective_max_open_positions()}"
        )

    def on_position_close(self, pnl: float, pair: str = "", reason: str = "",
                          position_type: str = "live",
                          peak_profit_pct: float = 0.0,
                          hold_minutes: float = 0.0,
                          pnl_pct: float | None = None) -> None:
        """
        Record trade outcome.
        PATCHED: only live positions affect risk state.
        Paper closures are ignored by risk manager.
        """
        from core.ops.trading_mode import risk_counts_position_type

        if not risk_counts_position_type(position_type):
            log.debug(
                f"[RISK] on_position_close({position_type}) {pair} pnl={pnl:+,.0f} ignored — "
                f"paper trades do not affect live risk state"
            )
            return

        s = self.state
        s.open_positions      = max(0, s.open_positions - 1)
        s.total_pnl          += pnl
        s.realized_daily_pnl += pnl

        if pnl <= 0:
            try:
                from core.execution.exit_failure_classifier import (
                    is_exit_infrastructure_loss,
                )

                if is_exit_infrastructure_loss(
                    reason=reason,
                    pnl=pnl,
                    peak_profit_pct=peak_profit_pct,
                    hold_minutes=hold_minutes,
                ):
                    log.warning(
                        "[RISK] exit-infrastructure loss — streak/cooldown unchanged | "
                        "pair=%s pnl=%+.0f peak=%.2f%% reason=%s",
                        pair,
                        pnl,
                        float(peak_profit_pct or 0) * 100.0,
                        (reason or "")[:64],
                    )
                    self._save_persistent_state()
                    return
            except Exception:
                log.debug("[RISK] exit infra classify skipped", exc_info=True)

        if pnl > 0:
            s.total_wins        += 1
            s.consecutive_losses = 0
            if pair:
                s.pair_consecutive_losses[pair] = 0
            log.info(f"✅ WIN [LIVE] | PNL={pnl:+,.0f} IDR | streak reset")
        else:
            soft_exit = any(tag in str(reason).upper() for tag in [
                "FORCE EXIT WEAK REBOUND", "TIME DECAY", "CAPITAL RECYCLE",
                "TESIS BATAL",                                 # 21 Okt 2026: pembatal tesis sengaja memotong rugi kecil lebih awal
            ])
            try:                                               # 21 Okt 2026: rugi kecil (> -STREAK_RUGI_KECIL_PCT %) setengah bobot —
                _batas_kecil = float(os.environ.get("STREAK_RUGI_KECIL_PCT", "0.5") or 0.5)
                if pnl_pct is not None and _batas_kecil > 0 and float(pnl_pct) > -_batas_kecil:
                    soft_exit = True
            except (TypeError, ValueError):
                pass
            loss_weight = getattr(config, "SOFT_REBOUND_EXIT_WEIGHT", 0.5) if soft_exit else 1.0
            s.consecutive_losses += loss_weight

            streak_display = (
                int(s.consecutive_losses)
                if float(s.consecutive_losses).is_integer()
                else round(s.consecutive_losses, 1)
            )
            severity = "SOFT" if soft_exit else "HARD"
            log.warning(f"❌ LOSS [LIVE] [{severity}] | PNL={pnl:+,.0f} IDR | streak={streak_display}")

            if pair:
                prev_losses = s.pair_consecutive_losses.get(pair, 0)
                s.pair_consecutive_losses[pair] = prev_losses + 1
                pair_losses = s.pair_consecutive_losses[pair]

                lock_threshold = 3   # PATCHED: raised from 2 → 3 (swing mode tolerance)
                lock_h = float(getattr(config, "PAIR_SESSION_LOCK_HOURS", 0) or 0)
                if pair_losses >= lock_threshold and lock_h > 0:
                    lock_until = time.time() + lock_h * 3600
                    s.pair_session_locks[pair] = lock_until
                    log.warning(
                        f"[PAIR LOCKED] {pair} — {pair_losses} consecutive losses | "
                        f"lock {lock_h}h"
                    )
                else:
                    cd_min = int(getattr(config, "PAIR_COOLDOWN_MINUTES", 0) or 0)
                    if cd_min > 0:
                        cd_until = time.time() + cd_min * 60
                        s.pair_cooldowns[pair] = cd_until
                        log.info(f"[{pair}] pair cooldown {cd_min}min (streak={pair_losses})")

            streak = int(s.consecutive_losses)
            if streak >= 3:
                _table = {
                    3: int(getattr(config, "GLOBAL_COOLDOWN_STREAK3_MIN", 0) or 0),
                    4: int(getattr(config, "GLOBAL_COOLDOWN_STREAK4_MIN", 0) or 0),
                    5: int(getattr(config, "GLOBAL_COOLDOWN_STREAK5_MIN", 0) or 0),
                }
                cd_min = _table.get(min(streak, 5), 0)
                if cd_min > 0:
                    s.cooldown_until = time.time() + cd_min * 60
                    _emoji = "🔴" if streak >= 5 else ("🟠" if streak >= 4 else "🟡")
                    log.warning(
                        f"{_emoji} COOLDOWN {cd_min}min — streak={streak} | "
                        f"review regime/bias before resuming"
                    )

        if pair:
            try:
                from core.risk.hard_stop_pair_gate import record_hard_stop_close

                record_hard_stop_close(pair, reason)
            except Exception:
                log.debug("[RISK] hard_stop_pair_gate record skipped", exc_info=True)

        self._save_persistent_state()

    # ── Position sizing ───────────────────────
    def position_size(self, entry: float, stop_loss: float, balance_quote: float) -> float:
        if entry <= 0:
            log.error("position_size: entry=0 — rejecting")
            return 0.0

        try:
            from core.risk.portfolio_position_sizing import (
                compute_portfolio_normalized_allocation,
                portfolio_normalized_sizing_enabled,
                resolve_equity_total,
            )

            if portfolio_normalized_sizing_enabled():
                eq = resolve_equity_total(
                    getattr(self, "_engine", None) or self,
                    equity_hint=float(self.state.current_capital or 0),
                )
                if eq <= 0:
                    eq = max(float(balance_quote or 0), 0.0)
                n_open = 0
                eng = getattr(self, "_engine", None)
                if eng is not None:
                    n_open = len(getattr(eng, "open_positions", []) or [])
                open_n = max(0.0, eq - max(0.0, float(balance_quote or 0)))
                result = compute_portfolio_normalized_allocation(
                    equity_total=eq,
                    free_cash=float(balance_quote or 0),
                    open_notional=open_n,
                    n_open=n_open,
                    candidate_count=max(n_open + 1, 1),
                )
                if result.ok and result.allocation_usdt > 0:
                    return result.allocation_usdt / entry
        except Exception:
            log.debug("[RISK] portfolio sizing path skipped", exc_info=True)

        cap = max(effective_max_open_positions(), 1)
        try:
            from core.risk.exposure_governance import (
                effective_exposure_count,
                sizing_divisor_for_live_entry,
                sizing_pressure_multiplier,
            )

            eff = effective_exposure_count(risk=self)
            cap = sizing_divisor_for_live_entry(eff)
            mult_press = sizing_pressure_multiplier(eff)
        except Exception:
            mult_press = 1.0
        allocation = (
            balance_quote
            * config.MAX_PORTFOLIO_USAGE_PCT
            / cap
        ) * mult_press

        # Adaptive risk scaling based on stop distance
        stop_distance_pct = abs(entry - stop_loss) / max(entry, 1)
        if stop_distance_pct > 0.04:
            allocation *= getattr(config, "LOW_CONFIDENCE_SIZE_MULTIPLIER", 0.65)
        elif stop_distance_pct < 0.015:
            allocation *= getattr(config, "HIGH_CONFIDENCE_SIZE_MULTIPLIER", 1.20)

        # Peak drawdown + loss streak: shrink deployable cheque (paper sizing path).
        try:
            from core.risk.adaptive_compression import position_size_compression_multiplier

            before_alloc = allocation
            allocation *= position_size_compression_multiplier(self)
            if allocation + 1e-6 < before_alloc:
                log.info(
                    "[ADAPTIVE_RISK_COMPRESSION] streak=%s peak_dd=%.2f%% "
                    "allocation %.0f→%.0f IDR",
                    self.state.consecutive_losses,
                    self._max_drawdown_pct() * 100,
                    before_alloc,
                    allocation,
                )
        except Exception:
            log.debug("[RISK] adaptive compression multiplier skipped", exc_info=True)

        # Hard cap: never deploy > 50% in one call
        hard_cap = balance_quote * 0.50
        max_pct = float(getattr(config, "MAX_POSITION_PCT", 0.02) or 0.02)
        if max_pct > 0:
            hard_cap = min(hard_cap, balance_quote * max_pct)
        if allocation > hard_cap:
            allocation = hard_cap

        min_cost = float(config.MIN_ORDER_VALUE_QUOTE)
        if allocation < min_cost:
            log.error(f"position_size: {allocation:,.0f} IDR < minimum {min_cost:,.0f} IDR")
            return 0.0

        qty = allocation / entry
        log.info(
            f"Position size: qty={qty:.8f} | "
            f"entry={entry:,.0f} cost={allocation:,.0f} IDR | "
            f"sl_dist={stop_distance_pct*100:.2f}%"
        )
        return qty

    # ── Equity tracking ───────────────────────
    def update_equity(
        self,
        total_equity_quote: float,
        quote_cash: float,
        crypto_mtm_quote: float,
    ) -> None:
        """
        Mark-to-market portfolio equity for drawdown / risk limits.

        total_equity_quote = IDR cash + Σ(crypto_qty × spot price in IDR), computed in data layer.
        """
        if total_equity_quote <= 0:
            return

        s = self.state
        prev = float(s.current_capital or 0)
        usdt_scale = prev < 500_000 and total_equity_quote < 500_000
        if prev > 0 and usdt_scale and total_equity_quote < prev * 0.6:
            realized = self._daily_drawdown_pct()
            peak = float(s.live_peak_capital or prev)
            peak_dd = (peak - total_equity_quote) / peak if peak > 0 else 0.0
            if peak_dd >= 0.4 and realized < 0.02:
                log.warning(
                    "[EQUITY_GUARD] ignoring stale equity drop %.2f -> %.2f "
                    "(peak_dd=%.1f%% realized_dd=%.1f%%)",
                    prev,
                    total_equity_quote,
                    peak_dd * 100.0,
                    realized * 100.0,
                )
                return
        s.current_capital = total_equity_quote
        s.live_peak_capital = max(float(s.live_peak_capital or 0), total_equity_quote)
        self._heal_live_peak_if_contaminated()
        self._heal_stale_floating_drawdown_baseline()
        log.info(
            f"Equity | IDR_cash={quote_cash:,.0f} crypto_mtm={crypto_mtm_quote:,.0f} "
            f"total={total_equity_quote:,.0f} daily_dd={self._daily_drawdown_pct()*100:.2f}%"
        )
        self.emit_drawdown_domain_telemetry()

    def on_api_error(self) -> None:
        pass   # managed by ApiHealthMonitor

    def on_api_success(self) -> None:
        pass

    # ── Daily reset ───────────────────────────
    def check_daily_reset(self, current_capital: float) -> None:
        today = datetime.date.today().isoformat()
        if self.state.day_str != today:
            self.state.day_str             = today
            self.state.daily_start_capital = current_capital
            self.state.realized_daily_pnl  = 0.0
            # PATCHED: also reset consecutive losses at day boundary
            # so overnight swing positions don't inherit yesterday's fear state
            if self.state.consecutive_losses >= 3:
                log.info(
                    f"[DAILY RESET] Resetting streak from "
                    f"{self.state.consecutive_losses} → 0 at day boundary"
                )
                self.state.consecutive_losses = 0
                self.state.cooldown_until     = 0.0
            log.info(f"📅 New day — daily risk reset | capital={current_capital:,.0f} IDR")

    # ── Metrics ───────────────────────────────
    def sesuaikan_aliran(self, delta: float) -> None:
        """21 Okt 2026: setoran (+) / penarikan (-) dari Log Transaksi Bybit menggeser titik awal hari & puncak ekuitas,
        supaya drawdown mengambang/puncak hanya mengukur hasil trading (penarikan bukan rugi, setoran bukan untung)."""
        s = self.state
        if s.daily_start_capital > 0:
            s.daily_start_capital = max(0.0, s.daily_start_capital + delta)
        if float(s.live_peak_capital or 0) > 0:
            s.live_peak_capital = max(0.0, float(s.live_peak_capital) + delta)
        log.warning("[ALIRAN] risk: awal hari & puncak digeser %+.2f (setoran/penarikan, bukan PnL)", delta)

    def _daily_drawdown_pct(self) -> float:
        dc = self.state.daily_start_capital
        if dc <= 0:
            return 0.0
        realized_loss = -min(0.0, self.state.realized_daily_pnl)
        return realized_loss / dc

    def _daily_drawdown_pct_floating(self) -> float:
        dc = self.state.daily_start_capital
        if dc <= 0:
            return 0.0
        return max(0.0, (dc - self.state.current_capital) / dc)

    def _max_drawdown_pct(self) -> float:
        """Peak-to-trough drawdown on live/paper wallet only (never shadow book)."""
        pk = float(self.state.live_peak_capital or 0)
        if pk <= 0:
            return 0.0
        return max(0.0, (pk - self.state.current_capital) / pk)

    def summary(self) -> dict:
        s = self.state
        wins  = s.total_wins
        total = s.total_trades
        return {
            "capital":        round(s.current_capital, 2),
            "total_pnl":      round(s.total_pnl, 2),
            "daily_dd_pct":   round(self._daily_drawdown_pct() * 100, 2),
            "max_dd_pct":     round(self._max_drawdown_pct() * 100, 2),
            "win_rate":       f"{wins/total*100:.1f}%" if total else "n/a",
            "total_trades":   total,
            "open_positions": s.open_positions,
            "consec_losses":  s.consecutive_losses,
            "in_cooldown":    s.cooldown_until > time.time(),
        }


# ── Legacy / backward-compat exports ────────────────────────────────
GLOBAL_COOLDOWN_DISABLED = False   # removed override; standard cooldown active
MAX_OPEN_POSITIONS       = config.MAX_OPEN_POSITIONS
SOFT_CORRELATION_FILTER  = True
DISABLE_GLOBAL_COOLDOWN  = False


def adaptive_cooldown_minutes(loss_streak: int) -> int:
    if loss_streak <= 1:
        return 5
    if loss_streak == 2:
        return 10
    if loss_streak == 3:
        return 15
    return 20


def pair_isolated_cooldown(pair, cooldowns):
    return cooldowns.get(pair, 0)


def should_pause_trading_globally(*args, **kwargs):
    return False


def get_global_cooldown_remaining():
    return 0


def classify_runtime_error(exc):
    if isinstance(exc, NameError):
        return "LOCAL_BUG"
    return "API_ERROR"
