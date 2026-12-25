from __future__ import annotations

LAST_VALID_EQUITY=None
"""
capital_tracker.py — Capital Flow Tracking & True PnL
──────────────────────────────────────────────────────
Problem:
  A trading bot that uses total equity as its performance baseline will
  treat deposits as profit and withdrawals as loss. If you add 500k IDR
  to your account, equity rises — but that's not trading profit. The
  drawdown and win-rate calculations become meaningless.

Solution:
  tracker.net_capital               — fixed baseline (initial_capital)

  This separates what you put in from what the trading earned.

Storage: capital.json  (atomic write, survives power loss)
Optional CSV log: capital_flow.csv (one row per detected event)

Public API:
  CapitalTracker(initial_equity)    — construct, loads or creates capital.json
  tracker.update(current_equity)    — call every cycle; detects flows, logs
  tracker.true_pnl(current_equity)  — returns (pnl_quote, pnl_pct)
  tracker.net_capital               — what's "yours" (deposits − withdrawals)
  tracker.summary()                 — dict for logging

Integration:
  In main.py _update_equity(), after computing total_equity (IDR cash + crypto MTM):
    tracker.update(total_equity)
    pnl_quote, pnl_pct = tracker.true_pnl(total_equity)
    log [EQUITY][V23] with true_pnl values
"""


import csv
import json
import logging
import os
import time
from dataclasses import dataclass, field, asdict

import config
from core.quote_money import fmt_money, quote_asset

log = logging.getLogger(__name__)

_REPO_ROOT_DIR = os.path.abspath(os.path.dirname(__file__))


_CAPITAL_FILE = os.path.join(_REPO_ROOT_DIR, "capital.json")
_CAPITAL_FLOW_CSV = os.path.join(_REPO_ROOT_DIR, "capital_flow.csv")

# Process-local reference: last CapitalTracker constructed by the running bot.
# Used by reset_capital_baseline() to refresh in-memory state without restart.
_live_capital_tracker_instance: CapitalTracker | None = None

# Minimum delta treated as a real deposit/withdrawal (not noise/fee/rounding).
# 500,000 USDT — below this, treat as normal PnL movement.
_FLOW_THRESHOLD_QUOTE = 500_000


def _flow_threshold() -> float:
    """Quote-aware minimum equity delta for capital-flow detection."""
    try:
        quote = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
        if quote == "USDT":
            return float(getattr(config, "CAPITAL_FLOW_THRESHOLD_USDT", 50) or 50)
    except Exception:
        pass
    return float(_FLOW_THRESHOLD_QUOTE)


def _quote_asset() -> str:
    try:
        return str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
    except Exception:
        return "USDT"


def _min_equity_for_pct_warning() -> float:
    """Minimum equity before abnormal-flow % warnings are meaningful."""
    return 10.0 if _quote_asset() == "USDT" else 10_000.0


def _fmt_amount(value: float, *, quote: str | None = None) -> str:
    q = (quote or _quote_asset()).upper()
    v = float(value or 0)
    if q == "USDT":
        return f"{v:,.2f} {q}"
    return f"{v:,.0f} {q}"

# Warning threshold: if a single-cycle delta > 50% of current balance,
# it's either a very large deposit or a data error — log a warning.
_ABNORMAL_FLOW_PCT = 0.50


# ══════════════════════════════════════════════
# PERSISTENT STATE
# ══════════════════════════════════════════════

@dataclass
class CapitalState:
    """Persisted state in capital.json."""
    initial_capital:    float = 0.0   # first-ever equity at bot startup
    total_deposit:      float = 0.0   # cumulative external deposits
    total_withdraw:     float = 0.0   # cumulative external withdrawals
    last_known_equity:  float = 0.0   # equity at end of last cycle
    peak_equity:        float = 0.0   # high-water mark for drawdown (flow-adjusted)
    total_off_trading:  float = 0.0   # moved to Earn/savings (still user capital, not trading DD)
    off_trading_balance: float = 0.0  # pending apply on next cycle (manual / dashboard)
    off_trading_applied: bool = False
    last_updated:       float = field(default_factory=time.time)
    last_updated_str:   str   = ""

    def __post_init__(self):
        if not self.last_updated_str:
            import datetime
            self.last_updated_str = datetime.datetime.fromtimestamp(
                self.last_updated
            ).strftime("%Y-%m-%d %H:%M:%S")


def _register_live_capital_tracker(tracker) -> None:
    global _live_capital_tracker_instance
    _live_capital_tracker_instance = tracker


# ══════════════════════════════════════════════
# MAIN CLASS
# ══════════════════════════════════════════════

class CapitalTracker:
    """
    Tracks capital flows and computes true trading PnL.

    Usage:
        tracker = CapitalTracker(initial_equity=engine.get_balance() + asset_value)
        # each cycle:
        tracker.update(current_total_equity)
        pnl_quote, pnl_pct = tracker.true_pnl(current_total_equity)
    """

    def __init__(self, initial_equity: float) -> None:
        self._startup_ts = time.time()
        self._startup_grace_window_s = float(
            getattr(config, "CAPITAL_STARTUP_GRACE_SEC", 180) or 180
        )
        # Timestamp of the last baseline reset/rebase so we can suppress
        # abnormal-equity warnings during the alignment window.
        self._last_capital_rebase_ts = 0.0

        self._state = self._load_or_create(initial_equity)
        self._heal_stale_peak_on_boot(float(initial_equity or 0))

        # LIVE MODE GUARD (early): align persisted baseline to current exchange
        # equity before the first tracker log + before any cycle can corrupt PnL/DD.
        try:
            is_live = str(getattr(config, "TRADING_MODE", "paper")).lower() == "live"
        except Exception:
            is_live = False

        if is_live:
            # Compare invested capital (baseline + deposits − withdrawals), not initial
            # alone — otherwise a large deposit triggers live_bootstrap_alignment and
            # wipes total_deposit on restart.
            old_baseline = float(self.invested_capital or 0)
            new_baseline = float(initial_equity or 0)
            thr = float(
                getattr(config, "CAPITAL_LIVE_BASELINE_REBASE_THRESHOLD_PCT", 0.25)
                or 0.25
            )
            rel_diff = abs(old_baseline - new_baseline) / max(float(new_baseline or 0), 1e-9)
            if old_baseline > 0 and new_baseline > 0 and rel_diff > thr:
                wd_window_s = float(
                    getattr(
                        config,
                        "CAPITAL_WITHDRAW_REBASE_SAFETY_SEC",
                        getattr(config, "CAPITAL_STARTUP_GRACE_SEC", 180),
                    )
                    or 180
                )
                if not self._recent_withdrawal_record_exists(window_s=wd_window_s):
                    log.warning(
                        "[CAPITAL_REBASE_LIVE] old=%.2f new=%.2f reason=live_bootstrap_alignment",
                        old_baseline,
                        new_baseline,
                    )
                    self._last_capital_rebase_ts = time.time()
                    self._reset_to(new_baseline, "live_bootstrap_alignment")

        # Boot validation: net_capital must never be negative.
        # Bug: repeated restarts corrupt deposit/withdrawal counters, producing
        # net_capital sangat negatif. When this happens, reset to initial_equity
        # as a safe fallback and restart P&L tracking from zero.
        if self.net_capital <= 0:
            log.error(
                f"[CAPITAL] ❌ net_capital={self.net_capital:,.0f} USDT — "
                f"INVALID (deposit/withdrawal counter corrupted across restarts) | "
                f"Resetting to current equity={initial_equity:,.0f} IDR"
            )
            s = self._state
            s.initial_capital = initial_equity
            s.total_deposit   = 0.0
            s.total_withdraw  = 0.0
            s.peak_equity     = initial_equity
            self._save()
            log.warning(
                f"[CAPITAL] ⚠️  Capital state reset. "
                f"P&L tracking restarts from equity={initial_equity:,.0f} USDT. "
                f"Historical P&L before this reset is not recoverable from this file."
            )

        log.warning(
            f"[CAPITAL] Tracker initialised | "
            f"initial={self._state.initial_capital:,.0f} USDT | "
            f"net_capital={self.net_capital:,.0f} USDT | "
            f"total_deposit={self._state.total_deposit:,.0f} USDT | "
            f"total_withdraw={self._state.total_withdraw:,.0f} IDR"
        )
        _register_live_capital_tracker(self)

    @classmethod
    def get_instance(cls) -> CapitalTracker | None:
        """Return the last tracker registered in this process (typically main bot)."""
        return _live_capital_tracker_instance

    def _reload_from_disk(self) -> None:
        """Force re-read ``capital.json`` into this instance (discards in-memory counters)."""
        if not os.path.exists(_CAPITAL_FILE):
            log.warning("[CAPITAL] Reload skipped — %s missing", _CAPITAL_FILE)
            return
        try:
            with open(_CAPITAL_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("capital.json root must be an object")
            self._state = CapitalState(
                **{
                    k: v
                    for k, v in data.items()
                    if k in CapitalState.__dataclass_fields__
                }
            )
            log.info(
                "[CAPITAL] Reloaded from disk | net_capital=%.0f IDR",
                self.net_capital,
            )
        except Exception as e:
            log.warning("[CAPITAL] Reload from disk failed: %s", e)

    # ── Properties ────────────────────────────────────────────────

    @property
    def net_capital(self) -> float:
        """Fixed PnL baseline (initial capital at reset). Deposits do not inflate this."""
        return self._state.initial_capital

    @property
    def baseline(self) -> float:
        """The fixed starting capital — never changes after reset (unless explicit reset)."""
        return self._state.initial_capital

    @property
    def invested_capital(self) -> float:
        """Total external capital in the account (baseline + deposits − withdrawals)."""
        s = self._state
        return s.initial_capital + s.total_deposit - s.total_withdraw

    @property
    def baseline_capital(self) -> float:
        """Compatibility alias — same as ``baseline`` / ``net_capital``."""
        return self.baseline

    @property
    def state(self) -> CapitalState:
        return self._state

    def get_trading_capital(self) -> float:
        """
        Last mark-to-market total equity (IDR cash + valued crypto) after capital.update().

        For **position sizing in IDR**, use `engine.get_balance()` (free IDR only), not this
        property, unless you intentionally size from full net worth.
        """
        return max(0.0, self._state.last_known_equity)

    def boot_reset_if_corrupt(
        self,
        live_quote_cash: float,
        live_total_equity: float | None = None,
    ) -> None:
        """
        Call once at bot startup with live IDR cash and optional full mark-to-market equity.

        If net_capital is negative or implausibly different from the live
        portfolio, reset accounting counters to a clean baseline.

        live_total_equity should be IDR cash + crypto MTM when available; otherwise
        falls back to live_quote_cash for ratio checks (legacy).
        """
        total = float(live_total_equity) if live_total_equity and live_total_equity > 0 else 0.0
        baseline = total if total > 0 else float(live_quote_cash)
        if baseline <= 0:
            return

        nc = self.net_capital
        invested = self.invested_capital

        # Case 1: baseline negative — definitely corrupt
        if nc < 0:
            log.error(
                f"[CAPITAL RESET] baseline={nc:,.0f} IDR NEGATIVE — "
                f"accounting counter corrupt after restarts. "
                f"Resetting to live total equity={baseline:,.0f} IDR"
            )
            self._reset_to(baseline, "net_capital_negative")
            return

        # Case 2: declared invested capital >> live portfolio — stale/inflated
        if invested > 0 and baseline > 0:
            ratio = invested / baseline
            if ratio > 10.0:
                log.warning(
                    f"[CAPITAL RESET] invested_capital={invested:,.0f} is {ratio:.1f}× "
                    f"live_total_equity={baseline:,.0f} — likely stale. Resetting."
                )
                self._reset_to(baseline, "net_capital_inflated")
                return
            if ratio > 1.15 and self._state.total_deposit > 0:
                log.warning(
                    "[CAPITAL RESET] false deposit heal | invested=%.2f baseline=%.2f "
                    "total_deposit=%.2f (likely API-equity glitch recovery)",
                    invested,
                    baseline,
                    self._state.total_deposit,
                )
                self._state.total_deposit = 0.0
                self._state.last_known_equity = baseline
                self._state.peak_equity = max(float(self._state.peak_equity or 0), baseline)
                self._save()
                invested = self.invested_capital

        # Case 3: last_known_equity=0 but we have a live portfolio — seed it
        if self._state.last_known_equity <= 0:
            self._state.last_known_equity = baseline
            self._save()
            log.info(
                f"[CAPITAL] Seeded last_known_equity={baseline:,.0f} IDR "
                f"(mark-to-market total)"
            )

        log.info(
            f"[CAPITAL] Boot check OK | "
            f"baseline={nc:,.0f} IDR invested={invested:,.0f} USDT | "
            f"live_quote_cash={live_quote_cash:,.0f} USDT | "
            f"live_total_equity={baseline:,.0f} IDR"
        )

    def _reset_to(self, baseline: float, reason: str) -> None:
        """Atomically reset all accounting fields to a clean baseline."""
        self._last_capital_rebase_ts = time.time()
        import datetime as _dt
        s = self._state
        old = {"initial": s.initial_capital,
               "deposit": s.total_deposit,
               "withdraw": s.total_withdraw}
        s.initial_capital     = baseline
        s.total_deposit       = 0.0
        s.total_withdraw      = 0.0
        s.last_known_equity   = baseline
        s.peak_equity         = baseline
        self._save()
        log.warning(
            f"[CAPITAL RESET] ✅ Done | reason={reason} | "
            f"baseline={baseline:,.0f} USDT | "
            f"old: initial={old['initial']:,.0f} "
            f"dep={old['deposit']:,.0f} wdw={old['withdraw']:,.0f} | "
            f"P&L tracking restarts from zero at "
            f"{_dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def update(self, current_equity: float, risk=None, *, equity_context: dict | None = None) -> bool:
        """
        Call every cycle after computing total equity.

        Guards against API timeout producing equity=0 or implausible drops
        that would be falsely classified as withdrawals.

        Returns True if a genuine capital event was detected this cycle.
        """
        s = self._state
        ctx = equity_context if isinstance(equity_context, dict) else {}

        if ctx and not bool(ctx.get("trusted", True)):
            adj = float(ctx.get("total_equity") or current_equity or 0)
            if adj > 0:
                current_equity = adj
            else:
                log.warning(
                    "[CAPITAL] equity snapshot untrusted — skipping capital flow "
                    "detection (reasons=%s)",
                    ",".join(ctx.get("reasons") or []) or "unknown",
                )
                return False

        if self._apply_pending_off_trading(current_equity, risk=risk):
            s.last_known_equity = current_equity
            s.last_updated = time.time()
            import datetime as _dt

            s.last_updated_str = _dt.datetime.fromtimestamp(s.last_updated).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            self._save()
            self._sync_risk_peak(current_equity, risk=risk)
            return True

        # ── Guard 1: reject equity=0 absolutely ───────────────────
        # equity=0 almost always means fetch_balance timed out.
        # An actual zero balance would be a separate error state.
        if current_equity <= 0:
            log.warning(
                f"[CAPITAL] ❌ equity={current_equity:,.0f} IDR rejected — "
                f"API timeout or zero-balance error. No capital event recorded."
            )
            return False

        # Guard 3: reject >90% single-cycle drop — always API error
        if s.last_known_equity > 0:
            if current_equity < s.last_known_equity * 0.10:
                log.warning(
                    f"[CAPITAL] ❌ equity dropped >90% in one cycle "
                    f"({s.last_known_equity:,.0f}→{current_equity:,.0f}) "
                    f"— API error or manual trade detected. Skipping."
                )
                s.last_known_equity = current_equity
                self._save()
                return False

        # ── Guard 2: reject >50% drop in one cycle ────────────────
        # Natural trading losses cannot drop equity 50% in 60 seconds.
        # This is an API anomaly (stale ticker, partial balance response, etc.)
        if s.last_known_equity > 0:
            drop_pct = (s.last_known_equity - current_equity) / s.last_known_equity
            if drop_pct > 0.50:
                # Require 2 consecutive cycles confirming the same large drop
                pending = getattr(s, "_pending_large_drop", None)
                if pending and abs(pending - current_equity) / max(pending, 1) < 0.10:
                    # Second confirmation — accept it
                    log.warning(
                        f"[CAPITAL] ⚠️  Large equity drop confirmed 2× "
                        f"({drop_pct*100:.1f}% → {current_equity:,.0f} USDT) — accepting"
                    )
                    s._pending_large_drop = None
                else:
                    s._pending_large_drop = current_equity
                    log.warning(
                        f"[CAPITAL] ❌ Suspicious equity drop {drop_pct*100:.1f}% "
                        f"({s.last_known_equity:,.0f}→{current_equity:,.0f}) — "
                        f"waiting 1 more cycle to confirm before recording"
                    )
                    return False
            else:
                s._pending_large_drop = None

        if s.last_known_equity <= 0:
            s.last_known_equity = current_equity
            self._save()
            return False

        delta      = current_equity - s.last_known_equity
        change_pct = abs(delta) / s.last_known_equity

        # ── Abnormal size warning ──────────────────────────────────
        # Only warn if the baseline equity is large enough to make percentage
        # meaningful.  At tiny balances the % is noise/rounding.
        _min_eq_warn = _min_equity_for_pct_warning()
        _quote = _quote_asset()
        if not self._should_suppress_abnormal_warnings():
            if (
                change_pct > _ABNORMAL_FLOW_PCT
                and s.last_known_equity >= _min_eq_warn
            ):
                log.warning(
                    "[CAPITAL] Abnormal equity change: %s (%+.1f%% of last equity) — "
                    "possible large deposit/withdrawal or data anomaly",
                    _fmt_amount(delta, quote=_quote),
                    change_pct * 100,
                )
            elif change_pct > _ABNORMAL_FLOW_PCT:
                log.debug(
                    "[CAPITAL] Equity change %.1f%% ignored for warning — "
                    "last_known_equity %s too small to be meaningful",
                    change_pct * 100,
                    _fmt_amount(s.last_known_equity, quote=_quote),
                )

        import datetime
        event_time    = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        capital_event = False

        flow_thr = _flow_threshold()

        peak_ref = float(s.peak_equity or s.initial_capital or 0)
        if (
            delta >= flow_thr
            and peak_ref > 0
            and s.last_known_equity < peak_ref * 0.5
        ):
            log.warning(
                "[CAPITAL] Ignoring deposit-like spike %.2f -> %.2f "
                "(last equity was API-stale vs peak %.2f)",
                s.last_known_equity,
                current_equity,
                peak_ref,
            )
            s.last_known_equity = current_equity
            s.peak_equity = max(peak_ref, current_equity)
            s.last_updated = time.time()
            import datetime as _dt

            s.last_updated_str = _dt.datetime.fromtimestamp(s.last_updated).strftime(
                "%Y-%m-%d %H:%M:%S"
            )
            self._save()
            self._sync_risk_peak(current_equity, risk=risk)
            return False

        if delta >= flow_thr:
            # FB2: paper mode never has external deposits — always suppress
            _trading_mode = str(getattr(config, "TRADING_MODE", "live") or "live").lower()
            if _trading_mode in ("paper", "paper_trading", "simulation"):
                log.info(
                    "[CAPITAL] Paper mode — suppressed deposit detection: delta=%.2f USDT",
                    float(delta),
                )
                s.last_known_equity = current_equity
                s.peak_equity = max(float(s.peak_equity or 0), current_equity)
                self._save()
                return False

            # H60: suppress deposit detection during startup grace period
            if self._should_suppress_abnormal_warnings():
                log.info(
                    "[CAPITAL] Suppressed deposit-like rise %.2f USDT during startup grace",
                    float(delta),
                )
                s.last_known_equity = current_equity
                s.peak_equity = max(float(s.peak_equity or 0), current_equity)
                self._save()
                return False

            detected_delta = float(delta)
            quote = _quote_asset()
            s.total_deposit += detected_delta
            capital_event = True
            if quote == "USDT":
                log.info(
                    "[CAPITAL] DEPOSIT detected: credited=%.2f USDT | "
                    "total_deposit=%.2f | net_capital=%.2f",
                    detected_delta,
                    s.total_deposit,
                    self.net_capital,
                )
            else:
                service_fee = float(
                    getattr(config, "QUOTE_DEPOSIT_SERVICE_FEE", 0) or 0
                )
                actual_deposit = detected_delta + service_fee
                log.info(
                    "[CAPITAL] DEPOSIT detected: credited=%s service_fee=%s "
                    "actual_sent=%s | total_deposit=%s | net_capital=%s",
                    _fmt_amount(detected_delta, quote=quote),
                    _fmt_amount(service_fee, quote=quote),
                    _fmt_amount(actual_deposit, quote=quote),
                    _fmt_amount(s.total_deposit, quote=quote),
                    _fmt_amount(self.net_capital, quote=quote),
                )
            self._log_flow_csv(event_time, "DEPOSIT", detected_delta, current_equity)

        elif delta <= -flow_thr:
            # H60: suppress withdrawal detection during startup grace period
            if self._should_suppress_abnormal_warnings():
                log.info(
                    "[CAPITAL] Suppressed withdrawal-like drop %.2f USDT during startup grace",
                    abs(float(delta)),
                )
                s.last_known_equity = current_equity
                self._save()
                return False

            gross_withdrawal = abs(float(delta))
            open_n = int(ctx.get("open_positions") or 0)

            # H68: paper mode NEVER has real withdrawals
            try:
                _mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").lower()
                if _mode == "paper" and gross_withdrawal > 10:
                    log.info("[H68] Suppressed paper withdrawal %.2f USDT", gross_withdrawal)
                    s.last_known_equity = current_equity
                    self._save()
                    return False
            except Exception:
                pass
            raw_crypto = float(ctx.get("raw_crypto_mtm", ctx.get("crypto_mtm")) or 0)
            if open_n > 0 and raw_crypto <= 0:
                log.warning(
                    "[CAPITAL] Ignoring withdrawal-like drop %.2f USDT — "
                    "crypto MTM missing with %s open position(s) (API/stale data)",
                    gross_withdrawal,
                    open_n,
                )
                s.last_known_equity = max(float(s.last_known_equity or 0), current_equity)
                self._save()
                return False
            quote = _quote_asset()
            if quote == "USDT":
                s.total_withdraw += gross_withdrawal
                capital_event = True
                log.info(
                    "[CAPITAL] 💸 OFF-TRADING / WITHDRAW detected: %.2f USDT | "
                    "total_withdraw=%.2f | peak will be adjusted",
                    gross_withdrawal,
                    s.total_withdraw,
                )
                self._log_flow_csv(
                    event_time, "OFF_TRADING", -gross_withdrawal, current_equity
                )
            else:
                withdrawal_fee = float(
                    getattr(config, "QUOTE_WITHDRAWAL_FEE", 0) or 0
                )
                net_to_bank = gross_withdrawal - withdrawal_fee
                s.total_withdraw += gross_withdrawal
                capital_event = True
                log.info(
                    f"[CAPITAL] 💸 WITHDRAW detected: "
                    f"from_account={gross_withdrawal:,.0f} IDR "
                    f"bank_fee={withdrawal_fee:,.0f} IDR "
                    f"net_received={net_to_bank:,.0f} USDT | "
                    f"total_withdraw={s.total_withdraw:,.0f} USDT | "
                    f"baseline={self.net_capital:,.0f} IDR"
                )
                self._log_flow_csv(event_time, "WITHDRAW", -gross_withdrawal, current_equity)
            self._adjust_peak_after_withdrawal(gross_withdrawal, current_equity)
            if risk is not None:
                try:
                    risk.adjust_peak_after_withdrawal(gross_withdrawal, current_equity)
                except Exception as e:
                    log.warning("[CAPITAL] risk peak adjust failed: %s", e)

        # ── Rebase risk manager on significant capital events ──────
        # A deposit inflates equity above the drawdown baseline, making
        # drawdown look artificially high. A withdrawal does the opposite.
        # Rebase starting_capital and daily_start_capital so drawdown
        # percentages reflect trading performance, not capital flows.
        if capital_event and risk is not None and change_pct >= 0.10:
            invested = self.invested_capital
            log.warning(
                f"[CAPITAL UPDATE] Capital changed >{change_pct*100:.0f}% | "
                f"Rebasing risk drawdown baseline to equity={current_equity:,.2f} "
                f"USDT (invested={invested:,.2f}) | "
                f"Only FUTURE trades use updated sizing (open positions unchanged)"
            )
            risk.rebase_capital(invested, current_equity=current_equity)
            self._last_capital_rebase_ts = time.time()

        s.last_known_equity = current_equity
        s.last_updated      = time.time()
        import datetime as _dt
        s.last_updated_str  = _dt.datetime.fromtimestamp(s.last_updated).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        self._save()
        self._sync_risk_peak(current_equity, risk=risk)
        return capital_event

    def record_off_trading_transfer(
        self,
        amount: float,
        current_equity: float,
        *,
        risk=None,
        note: str = "earn",
        from_pending: bool = False,
    ) -> None:
        """
        Record funds moved out of the trading wallet (e.g. Bybit Earn).

        Does not change true trading PnL semantics: treated like withdraw for
        peak drawdown, added back in ``true_pnl`` via ``total_withdraw``.
        """
        gross = abs(float(amount or 0))
        if gross <= 0:
            return
        s = self._state
        import datetime as _dt

        event_time = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        s.total_off_trading = float(s.total_off_trading or 0) + gross
        s.total_withdraw = float(s.total_withdraw or 0) + gross
        if not from_pending:
            s.off_trading_balance = float(s.off_trading_balance or 0) + gross
        s.off_trading_applied = True
        self._adjust_peak_after_withdrawal(gross, current_equity)
        if risk is not None:
            try:
                risk.adjust_peak_after_withdrawal(gross, current_equity)
            except Exception as e:
                log.warning("[CAPITAL] risk peak adjust failed: %s", e)
        self._log_flow_csv(event_time, "OFF_TRADING", -gross, current_equity)
        s.last_known_equity = float(current_equity or 0)
        s.last_updated = time.time()
        s.last_updated_str = event_time
        self._save()
        self._sync_risk_peak(current_equity, risk=risk)
        log.info(
            "[CAPITAL] Off-trading transfer recorded: %.2f (%s) | "
            "peak=%.2f trading_equity=%.2f",
            gross,
            note,
            s.peak_equity,
            current_equity,
        )

    def _heal_stale_peak_on_boot(self, current_equity: float) -> None:
        """
        Heal inflated ``peak_equity`` when funds left the trading wallet (e.g. Earn)
        but were not recorded as withdraw/off-trading before restart.
        """
        if _quote_asset() != "USDT":
            return
        s = self._state
        cur = max(float(current_equity or 0), float(s.last_known_equity or 0))
        pk = float(s.peak_equity or 0)
        if pk <= 0 or cur <= 0 or pk <= cur * 1.02:
            return
        gap = pk - cur
        thr = _flow_threshold()
        if gap < thr:
            return
        recorded = float(s.total_withdraw or 0) + float(s.total_off_trading or 0)
        unexplained = gap - recorded
        if unexplained < thr:
            return
        log.warning(
            "[CAPITAL] Boot heal: unexplained peak gap %s (peak=%s equity=%s) "
            "— recording off-trading",
            _fmt_amount(unexplained),
            _fmt_amount(pk),
            _fmt_amount(cur),
        )
        self.record_off_trading_transfer(
            unexplained,
            cur,
            note="boot_heal_stale_peak",
            from_pending=True,
        )

    def _apply_pending_off_trading(self, current_equity: float, *, risk=None) -> bool:
        """Apply ``off_trading_balance`` once (set manually after Earn transfer)."""
        s = self._state
        pending = float(getattr(s, "off_trading_balance", 0) or 0)
        if pending <= 0 or bool(getattr(s, "off_trading_applied", False)):
            return False
        self.record_off_trading_transfer(
            pending,
            current_equity,
            risk=risk,
            note="pending_apply",
            from_pending=True,
        )
        return True

    def _sync_risk_peak(self, current_equity: float, *, risk=None) -> None:
        """Keep RiskManager live peak aligned with flow-adjusted capital.json peak."""
        if risk is None:
            return
        cur_eq = float(current_equity or 0)
        cap_peak = float(self._state.peak_equity or 0)
        if cap_peak <= 0 and cur_eq <= 0:
            return
        if cur_eq > cap_peak * 1.0001:
            self._state.peak_equity = cur_eq
            cap_peak = cur_eq
        target = cap_peak if cap_peak > 0 else cur_eq
        cur_pk = float(risk.state.live_peak_capital or 0)
        if cur_pk > target * 1.001:
            risk.state.live_peak_capital = target
            log.info(
                "[CAPITAL] Risk live_peak synced down: %.2f -> %.2f "
                "(cap_peak=%.2f equity=%.2f)",
                cur_pk,
                target,
                cap_peak,
                cur_eq,
            )

    def _should_suppress_abnormal_warnings(self) -> bool:
        """Suppress abnormal-equity warnings during startup/baseline alignment."""
        now = time.time()
        if self._startup_grace_window_s and now - float(self._startup_ts or 0) < float(
            self._startup_grace_window_s
        ):
            return True
        if self._last_capital_rebase_ts and now - float(self._last_capital_rebase_ts) < float(
            self._startup_grace_window_s
        ):
            return True
        return False

    def _recent_withdrawal_record_exists(self, *, window_s: float) -> bool:
        """
        Best-effort check: if the last capital_flow.csv event is WITHDRAW
        within the configured safety window, consider it "recent".
        """
        import datetime as _dt

        if not os.path.exists(_CAPITAL_FLOW_CSV):
            return False

        try:
            window_s = float(window_s or 0) or 0
            if window_s <= 0:
                return False

            # Read only the tail to avoid loading huge CSVs.
            with open(_CAPITAL_FLOW_CSV, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                back = min(size, 64 * 1024)
                f.seek(size - back if size > back else 0)
                raw = f.read().decode("utf-8", errors="ignore")

            lines = [ln for ln in raw.splitlines() if ln.strip()]
            for ln in reversed(lines):
                cols = [c.strip() for c in ln.split(",")]
                if len(cols) < 2:
                    continue
                flow_type = cols[1].upper()
                if flow_type in ("TYPE", "FLOW_TYPE"):
                    continue
                if flow_type not in ("WITHDRAW", "OFF_TRADING"):
                    continue
                ts_str = cols[0]
                try:
                    ts = _dt.datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
                except Exception:
                    return True  # cannot parse => treat as recent to be safe
                age_s = ( _dt.datetime.now() - ts ).total_seconds()
                return age_s <= window_s
            return False
        except Exception:
            # If the file is corrupted/unreadable, fail safe by assuming a recent withdrawal.
            return True

    # Stable public alias — older modules or forks may call sync_equity.
    sync_equity = update

    def _adjust_peak_after_withdrawal(
        self, gross_withdrawal: float, current_equity: float
    ) -> None:
        """Lower persisted peak equity so drawdown is not inflated by withdrawals."""
        s = self._state
        gross = float(gross_withdrawal or 0)
        if gross <= 0:
            return
        if s.peak_equity > 0:
            s.peak_equity = max(s.peak_equity - gross, float(current_equity or 0))
            log.info(
                "[CAPITAL] Peak equity adjusted after withdrawal: new_peak=%s",
                _fmt_amount(s.peak_equity),
            )

    # ── PnL calculation ────────────────────────────────────────────

    def _true_pnl_quote(self, current_equity: float) -> float:
        """
        Trading-only PnL: equity minus baseline and net external flows.

        Deposits increase equity but are not trading profit; withdrawals are
        added back so they are not counted as trading loss.
        """
        s = self._state
        return (
            float(current_equity)
            - float(s.initial_capital)
            - float(s.total_deposit)
            + float(s.total_withdraw)
        )

    def true_pnl(self, current_equity: float) -> tuple[float, float]:
        """
        Compute true trading PnL excluding capital flows.

        Returns (pnl_quote, pnl_pct). Percent is vs ``initial_capital`` only.
        """
        baseline = self.baseline
        if baseline <= 0:
            return 0.0, 0.0
        pnl_quote = self._true_pnl_quote(current_equity)
        pnl_pct = pnl_quote / baseline * 100.0
        return round(pnl_quote, 2), round(pnl_pct, 4)

    def summary(self, current_equity: float) -> dict:
        """Return a dict suitable for logging and stats."""
        s          = self._state
        pnl_quote, pnl_pct = self.true_pnl(current_equity)
        return {
            "initial_capital":   round(s.initial_capital, 2),
            "total_deposit":     round(s.total_deposit, 2),
            "total_withdraw":    round(s.total_withdraw, 2),
            "net_capital":       round(self.net_capital, 2),
            "invested_capital":  round(self.invested_capital, 2),
            "current_equity":    round(current_equity, 2),
            "true_pnl_quote":      pnl_quote,
            "true_pnl_pct":      pnl_pct,
        }

    def log_equity_line(
        self,
        current_equity: float,
        *,
        quote_cash: float | None = None,
        crypto_mtm: float | None = None,
    ) -> None:
        """Emit [EQUITY][V23] log line with true PnL (equity = cash + crypto MTM)."""
        pnl_quote, pnl_pct = self.true_pnl(current_equity)
        sign = "+" if pnl_quote >= 0 else ""
        q = quote_asset()
        parts = [
            f"total={fmt_money(current_equity, quote=q)}",
            f"baseline={fmt_money(self.baseline, quote=q)}",
            f"invested={fmt_money(self.invested_capital, quote=q)}",
            f"true_pnl={sign}{fmt_money(pnl_quote, quote=q)} ({sign}{pnl_pct:.2f}%)",
        ]
        if quote_cash is not None and crypto_mtm is not None:
            parts.insert(
                1,
                f"cash={fmt_money(quote_cash, quote=q)} crypto_mtm={fmt_money(crypto_mtm, quote=q)}",
            )
        log.info("[EQUITY][V23] " + " | ".join(parts))

    # ── Persistence ────────────────────────────────────────────────

    def _load_or_create(self, initial_equity: float) -> CapitalState:
        """Load capital.json or create it with initial_equity as baseline."""
        if os.path.exists(_CAPITAL_FILE):
            try:
                with open(_CAPITAL_FILE, "r") as f:
                    data = json.load(f)
                state = CapitalState(**{
                    k: v for k, v in data.items()
                    if k in CapitalState.__dataclass_fields__
                })
                if float(state.peak_equity or 0) <= 0:
                    state.peak_equity = max(
                        float(state.last_known_equity or 0),
                        float(state.initial_capital or 0),
                    )
                # H68: paper mode — force reset withdraw/off_trading
                _mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").lower()
                if _mode == "paper" and (state.total_withdraw > 0 or state.total_off_trading > 0):
                    log.info("[H68] Reset paper withdraw=%.2f off_trading=%.2f to 0",
                             state.total_withdraw, state.total_off_trading)
                    state.total_withdraw = 0.0
                    state.total_off_trading = 0.0
                    state.off_trading_balance = 0.0

                log.info(
                    f"[CAPITAL] Loaded {_CAPITAL_FILE} | "
                    f"initial={state.initial_capital:,.0f}  "
                    f"baseline={state.initial_capital:,.0f} IDR "
                    f"invested={state.initial_capital + state.total_deposit - state.total_withdraw:,.0f} IDR"
                )
                return state
            except Exception as e:
                log.error(
                    f"[CAPITAL] Failed to load {_CAPITAL_FILE}: {e} — "
                    f"creating fresh record"
                )

        # First run — initialise from current equity
        state = CapitalState(
            initial_capital   = initial_equity,
            total_deposit     = 0.0,
            total_withdraw    = 0.0,
            last_known_equity = initial_equity,
            peak_equity       = initial_equity,
        )
        log.warning(
            f"[CAPITAL] First run — initialising | "
            f"initial_capital={initial_equity:,.0f} IDR → saved to {_CAPITAL_FILE}"
        )
        self._state = state
        self._save()
        return state

    def _save(self) -> None:
        """Atomically write capital.json (temp + replace)."""
        tmp = _CAPITAL_FILE + ".tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(asdict(self._state), f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, _CAPITAL_FILE)
        except Exception as e:
            log.error(f"[CAPITAL] Failed to save {_CAPITAL_FILE}: {e}")
            try:
                os.remove(tmp)
            except Exception:
                pass

    def _log_flow_csv(
        self, event_time: str, flow_type: str, delta: float, equity: float
    ) -> None:
        """Append one row to capital_flow.csv."""
        write_header = not os.path.exists(_CAPITAL_FLOW_CSV)
        try:
            with open(_CAPITAL_FLOW_CSV, "a", newline="") as f:
                writer = csv.writer(f)
                if write_header:
                    writer.writerow([
                        "timestamp", "type", "delta_quote",
                        "equity_after", "net_capital_after",
                    ])
                writer.writerow([
                    event_time, flow_type, round(delta, 2),
                    round(equity, 2), round(self.net_capital, 2),
                ])
        except Exception as e:
            log.warning(f"[CAPITAL] CSV log failed: {e}")

# V8 portfolio reconciliation placeholder


# ============================================================
# JARVIS V9 FULL PORTFOLIO EQUITY
# ============================================================

def calculate_full_portfolio_equity(cash_balance:float,
                                    open_positions:list):
    '''
    Sum ALL open positions.
    '''
    try:
        total_assets = 0.0

        for pos in open_positions:
            qty = float(pos.get("qty", 0))
            price = float(pos.get("price", 0))

            total_assets += qty * price

        return cash_balance + total_assets

    except Exception:
        return cash_balance


# ============================================================
# JARVIS V10 MULTI POSITION RECONCILIATION
# ============================================================

def calculate_portfolio_asset_value(open_positions):
    total_value = 0.0

    for pos in open_positions:
        try:
            qty = float(pos.get("qty", 0))
            current_price = float(
                pos.get("current_price", pos.get("price", 0))
            )

            total_value += qty * current_price

        except Exception:
            continue

    return total_value


# ==========================================================
# V23 CAPITAL PATCH
# ==========================================================
V23_CAPITAL_PATCH = True


# ==========================================================
# CAPITAL_TRACKER_PHASE4_SYNC
# ==========================================================
CAPITAL_TRACKER_PHASE4_SYNC = True

def validate_equity_consistency(
    risk_equity,
    tracker_equity,
):
    try:

        diff = abs(float(risk_equity) - float(tracker_equity))

        return {
            "consistent": diff < 1000,
            "difference": diff,
        }

    except Exception:
        return {
            "consistent": False,
            "difference": -1,
        }


# ===== PHASE6_CAPITAL_SYNC =====
def phase6_validate_equity(risk_equity, tracker_equity):
    diff = abs(risk_equity - tracker_equity)

    if diff > 10000:
        log.warning(
            f"[CAPITAL MISMATCH] "
            f"risk={risk_equity:,.0f} "
            f"tracker={tracker_equity:,.0f} "
            f"diff={diff:,.0f}"
        )

    return diff


# ===== PHASE7 CAPITAL VALIDATION =====
def phase7_validate_runtime_equity(risk_total, tracker_total):
    diff = abs(float(risk_total) - float(tracker_total))

    if diff > 25000:
        log.warning(
            f"[CAPITAL DRIFT] risk={risk_total:,.0f} "
            f"tracker={tracker_total:,.0f} "
            f"diff={diff:,.0f}"
        )

    return diff


def reset_capital_baseline(new_baseline_quote: float) -> None:
    """
    Complete reset of persisted capital baseline and dashboard-related snapshots.

    Writes ``capital.json`` (CapitalTracker shape), syncs ``data/capital_accounting.json``,
    patches ``data/runtime_state.json`` trading / true PnL fields from current equity in
    that file, clears Streamlit cache dirs and repo ``__pycache__``, and reloads the live
    ``CapitalTracker`` instance if the bot already constructed one.

    Run with the bot **stopped** (or expect the next emit to overwrite runtime_state again),
    then restart the bot.

    Usage:
        python3 -c "
        from capital_tracker import reset_capital_baseline
        reset_capital_baseline(1_500_000)
        "
    """
    import datetime as _dt
    import json
    import shutil
    import time

    baseline = float(new_baseline_quote)
    now_ts = time.time()
    now_str = _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # 1. capital.json — net = initial + total_deposit - total_withdraw (deposit 0 here)
    cap_state = {
        "initial_capital": baseline,
        "total_deposit": 0.0,
        "total_withdraw": 0.0,
        "last_known_equity": baseline,
        "peak_equity": baseline,
        "last_updated": now_ts,
        "last_updated_str": now_str,
        "reset_at": now_str,
        "reset_baseline": baseline,
    }
    tmp = _CAPITAL_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cap_state, f, indent=2)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _CAPITAL_FILE)
    print(
        f"[CAPITAL RESET] ✅ capital.json written: "
        f"net_capital={baseline:,.0f} IDR (initial={baseline:,.0f}, dep=0, wdw=0)"
    )

    # 2. Declared accounting used by dashboard Trading PnL (main.py → runtime_state)
    try:
        from core.persistence.capital_accounting import save_capital_accounting

        save_capital_accounting(
            {
                "starting_capital": baseline,
                "total_deposit": 0.0,
                "total_withdrawal": 0.0,
                "notes": f"reset_capital_baseline at {now_str}",
            }
        )
        print("[CAPITAL RESET] ✅ data/capital_accounting.json synced to baseline")
    except Exception as e:
        print(f"[CAPITAL RESET] ⚠️  capital_accounting sync failed: {e}")

    # 3–4. runtime_state.json (+ example fixture) — equity − net_invested
    try:
        from ui.utils.runtime_state import RUNTIME_STATE_PATH, _atomic_write_json

        def _patch_runtime_pnl_file(path: str) -> bool:
            if not os.path.isfile(path):
                return False
            with open(path, encoding="utf-8") as rf:
                data = json.load(rf)
            if not isinstance(data, dict):
                return False
            ce = float(data.get("current_equity") or data.get("equity_quote") or 0.0)
            td = float(data.get("total_deposit", 0) or 0)
            tw = float(data.get("total_withdrawal", 0) or 0)
            tp = ce - baseline - td + tw
            pct = (tp / baseline * 100.0) if baseline > 0 else 0.0
            data["starting_capital"] = baseline
            data["total_deposit"] = 0.0
            data["total_withdrawal"] = 0.0
            data["net_invested_capital"] = baseline
            data["trading_pnl_quote"] = round(tp, 2)
            data["trading_pnl_pct"] = round(pct, 4)
            data["true_pnl_quote"] = round(tp, 2)
            data["true_pnl_pct"] = round(pct, 4)
            return bool(_atomic_write_json(path, data))

        rs_path = os.path.abspath(RUNTIME_STATE_PATH)
        if _patch_runtime_pnl_file(rs_path):
            print("[CAPITAL RESET] ✅ data/runtime_state.json PnL fields synced")
        else:
            print("[CAPITAL RESET] (runtime_state.json absent — skip)")

        ex_path = os.path.join(_REPO_ROOT_DIR, "data", "runtime_state.example.json")
        if _patch_runtime_pnl_file(ex_path):
            print(f"[CAPITAL RESET] ✅ Also reset {ex_path}")
    except Exception as e:
        print(f"[CAPITAL RESET] ⚠️  runtime_state patch failed: {e}")

    # 5. Streamlit cache (narrow — do not delete entire ~/.streamlit)
    for cache_dir in (
        os.path.join(os.path.expanduser("~"), ".streamlit", "cache"),
        "/tmp/streamlit",
    ):
        if os.path.isdir(cache_dir):
            try:
                shutil.rmtree(cache_dir, ignore_errors=True)
                print(f"[CAPITAL RESET] 🧹 Cleared cache: {cache_dir}")
            except Exception:
                pass

    # 6. Repo __pycache__ only
    for root, dirs, _ in os.walk(_REPO_ROOT_DIR):
        if "__pycache__" in dirs:
            pyc = os.path.join(root, "__pycache__")
            shutil.rmtree(pyc, ignore_errors=True)

    # 7. Live CapitalTracker in this process
    try:
        tr = CapitalTracker.get_instance()
        if tr is not None:
            tr._reload_from_disk()
            print(
                f"[CAPITAL RESET] 🔄 Live tracker reloaded "
                f"(net_capital={tr.net_capital:,.0f} USDT)"
            )
    except Exception:
        pass

    print("[CAPITAL RESET] ✅ All done. STOP the bot if running, then restart.")
    print(
        f"[CAPITAL RESET] Expected PnL after restart: "
        f"equity_at_restart − {baseline:,.0f}"
    )