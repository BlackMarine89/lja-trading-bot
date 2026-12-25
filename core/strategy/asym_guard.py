"""
ASYM_GUARD — asymmetric risk guard (exit + portfolio layer).

Reuses existing signal generators; gates entries and replaces legacy exit stack
for positions tagged ``exit_stack=ASYM_GUARD``.

Phase A (default): CONSENSUS_CONT signals only, TREND disabled.
Phase B: re-enable TREND through full ASYM_GUARD stack.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config
from core.risk.signal_rr_guard import long_planned_rr, round_signal_price

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
_STATE_PATH = _REPO / "data" / "ops" / "asym_guard_state.json"
_DAILY_SUMMARY_PATH = _REPO / "data" / "ops" / "asym_guard_daily.jsonl"
_TRADES_PATH = _REPO / "data" / "trades.jsonl"
_DAILY_ROLLUP_PATH = _REPO / "data" / "ops" / "asym_guard_daily_summary.jsonl"

_EXIT_INITIAL = "INITIAL_STOP"
_EXIT_BE = "BE_STOP"
_EXIT_TRAIL = "TRAIL_STOP"
_EXIT_TIME = "TIME_STOP"
_EXIT_CATASTROPHE = "CATASTROPHE_STOP"
_EXIT_TREND_STALL = "TREND_STALL_EXIT"
_EXIT_ENTRY_QUALITY = "ENTRY_QUALITY_ABORT"

_TF_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "2h": 120, "4h": 240, "1d": 1440}


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d

def _cap_efektif(nama_nominal: str, nama_persen: str, default_nominal: float) -> float:
    """PATCH T-A: cap rugi harian = MIN(nominal, persen x ekuitas).

    Fail-safe: persen 0 / ekuitas tidak terbaca -> nominal lama.
    TIDAK PERNAH mengembalikan nilai lebih besar dari nominal lama.
    """
    try:
        nominal = _f(getattr(config, nama_nominal, default_nominal), default_nominal)
    except Exception:
        nominal = float(default_nominal)
    try:
        pct = float(getattr(config, nama_persen, 0.0) or 0.0)
    except Exception:
        pct = 0.0
    if pct <= 0:
        return nominal
    eq = 0.0
    try:
        from core.recovery.trade_memory import _equity_baseline_for_daily_pct
        eq = float(_equity_baseline_for_daily_pct() or 0)
    except Exception:
        eq = 0.0
    if eq <= 0:
        return nominal
    dari_persen = eq * pct
    if nominal <= 0:
        return dari_persen
    return min(nominal, dari_persen)



def _utc_day() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def enabled() -> bool:
    return bool(getattr(config, "ASYM_GUARD_ENABLED", False))


def phase() -> str:
    return str(getattr(config, "ASYM_GUARD_PHASE", "A") or "A").strip().upper()


def _allowed_sources() -> frozenset[str]:
    raw = str(getattr(config, "ASYM_GUARD_ALLOWED_SOURCES", "") or "").strip()
    if raw:
        return frozenset(s.strip().upper() for s in raw.replace(";", ",").split(",") if s.strip())
    if phase() == "B":
        return frozenset({"CONSENSUS_CONT", "EARLY_MOMENTUM", "TREND"})
    return frozenset({"CONSENSUS_CONT"})


def _allowed_regimes(strategy: str) -> frozenset[str]:
    s = str(strategy or "").upper()
    key = f"ASYM_GUARD_ALLOWED_REGIMES_{s}"
    raw = str(getattr(config, key, "") or "").strip()
    if not raw:
        if s == "CONSENSUS_CONT":
            raw = str(
                getattr(config, "ASYM_GUARD_ALLOWED_REGIMES_CONSENSUS_CONT", "TRENDING,SIDEWAYS")
                or "TRENDING,SIDEWAYS"
            )
        elif s == "TREND":
            raw = str(getattr(config, "ASYM_GUARD_ALLOWED_REGIMES_TREND", "TRENDING") or "TRENDING")
        elif s == "EARLY_MOMENTUM":
            raw = str(
                getattr(
                    config,
                    "ASYM_GUARD_ALLOWED_REGIMES_EARLY_MOMENTUM",
                    "TRENDING,TRENDING_VOLATILE",
                )
                or "TRENDING,TRENDING_VOLATILE",
            )
        else:
            raw = "TRENDING,SIDEWAYS,TRENDING_VOLATILE,HIGH_VOLATILITY"
    return frozenset(r.strip().upper() for r in raw.replace(";", ",").split(",") if r.strip())


def _max_trades_per_day_cap() -> int:
    """Daily entry cap; 0 disables the limit."""
    try:
        return int(getattr(config, "ASYM_GUARD_MAX_TRADES_PER_DAY", 60))
    except (TypeError, ValueError):
        return 60


@dataclass
class AsymGuardState:
    utc_day: str = ""
    pair_daily_pnl: dict[str, float] = field(default_factory=dict)
    account_daily_pnl: float = 0.0
    entries_today: int = 0
    soft_overflow_used_today: int = 0
    regime_overflow_used_today: int = 0
    loss_streak: int = 0
    cooldown_until: float = 0.0
    pair_blacklist_until: dict[str, float] = field(default_factory=dict)
    guard_counts: dict[str, int] = field(default_factory=dict)
    size_halved_until: float = 0.0
    activated_at: float = 0.0
    stress_window_epoch: float = 0.0
    stress_reset_applied_at: float = 0.0


def _default_state() -> AsymGuardState:
    return AsymGuardState(utc_day=_utc_day())


def _load_state() -> AsymGuardState:
    if not _STATE_PATH.is_file():
        return _default_state()
    try:
        raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
        st = AsymGuardState(
            utc_day=str(raw.get("utc_day") or _utc_day()),
            pair_daily_pnl={str(k): _f(v) for k, v in (raw.get("pair_daily_pnl") or {}).items()},
            account_daily_pnl=_f(raw.get("account_daily_pnl")),
            entries_today=int(raw.get("entries_today") or 0),
            soft_overflow_used_today=int(raw.get("soft_overflow_used_today") or 0),
            regime_overflow_used_today=int(raw.get("regime_overflow_used_today") or 0),
            loss_streak=int(raw.get("loss_streak") or 0),
            cooldown_until=_f(raw.get("cooldown_until")),
            pair_blacklist_until={
                str(k): _f(v) for k, v in (raw.get("pair_blacklist_until") or {}).items()
            },
            guard_counts={str(k): int(v) for k, v in (raw.get("guard_counts") or {}).items()},
            size_halved_until=_f(raw.get("size_halved_until")),
            activated_at=_f(raw.get("activated_at")),
            stress_window_epoch=_f(raw.get("stress_window_epoch")),
            stress_reset_applied_at=_f(raw.get("stress_reset_applied_at")),
        )
    except Exception:
        return _default_state()
    return _roll_day_if_needed(st)


def _save_state(st: AsymGuardState) -> None:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_PATH.with_suffix(".tmp")
    payload = {
        "utc_day": st.utc_day,
        "pair_daily_pnl": st.pair_daily_pnl,
        "account_daily_pnl": round(st.account_daily_pnl, 4),
        "entries_today": st.entries_today,
        "soft_overflow_used_today": st.soft_overflow_used_today,
        "regime_overflow_used_today": st.regime_overflow_used_today,
        "loss_streak": st.loss_streak,
        "cooldown_until": st.cooldown_until,
        "pair_blacklist_until": st.pair_blacklist_until,
        "guard_counts": st.guard_counts,
        "size_halved_until": st.size_halved_until,
        "activated_at": st.activated_at,
        "stress_window_epoch": st.stress_window_epoch,
        "stress_reset_applied_at": st.stress_reset_applied_at,
    }
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp, _STATE_PATH)


def _roll_day_if_needed(st: AsymGuardState) -> AsymGuardState:
    today = _utc_day()
    if st.utc_day == today:
        return st
    log.info("[ASYM_GUARD] day roll %s → %s — reset daily counters", st.utc_day, today)
    st.utc_day = today
    st.pair_daily_pnl = {}
    st.account_daily_pnl = 0.0
    st.entries_today = 0
    st.soft_overflow_used_today = 0
    st.regime_overflow_used_today = 0
    st.pair_blacklist_until = {
        k: v for k, v in st.pair_blacklist_until.items() if v > time.time()
    }
    return st


def _normalize_signal_source(raw: str) -> str:
    src = str(raw or "").strip().upper()
    if not src or src == "ASYM_GUARD":
        return ""
    if src in ("EXCHANGE_RECOVERY", "WALLET_RECOVERY", "RECOVERY"):
        return "EXCHANGE_RECOVERY"
    return src


def signal_source_from(pos: Any) -> str:
    """Originating signal for attribution (P1)."""
    for attr in ("signal_source", "asym_source_strategy"):
        val = _normalize_signal_source(str(getattr(pos, attr, "") or ""))
        if val:
            return val
    strat = _normalize_signal_source(str(getattr(pos, "strategy_name", "") or ""))
    if strat and strat != "ASYM_GUARD":
        return strat
    return "UNKNOWN"


def is_legacy_pre_asym(pos: Any) -> bool:
    return bool(getattr(pos, "legacy_pre_asym", False))


def asym_guard_stress_mode_enabled() -> bool:
    return enabled()


def _trade_closed_ts(rec: dict[str, Any]) -> float:
    raw = rec.get("closed_at")
    if raw is not None:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    s = str(rec.get("closed_at_str") or "").strip()
    if s:
        try:
            return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            pass
    return 0.0


def _trade_signal_source(rec: dict[str, Any]) -> str:
    for key in ("signal_source", "asym_source_strategy"):
        val = _normalize_signal_source(str(rec.get(key) or ""))
        if val:
            return val
    strat = _normalize_signal_source(str(rec.get("strategy") or ""))
    if strat and strat != "ASYM_GUARD":
        return strat
    return "UNKNOWN"


def _is_asym_era_trade(rec: dict[str, Any], *, stress_epoch: float) -> bool:
    if bool(rec.get("legacy_pre_asym")):
        return False
    closed_ts = _trade_closed_ts(rec)
    if stress_epoch > 0 and closed_ts > 0 and closed_ts + 1e-6 < stress_epoch:
        return False
    strat = str(rec.get("strategy") or "").upper()
    if strat == "ASYM_GUARD":
        return True
    src = _trade_signal_source(rec)
    return src not in ("", "UNKNOWN")


def _load_asym_era_trades(*, max_rows: int = 500) -> list[dict[str, Any]]:
    if not _TRADES_PATH.is_file():
        return []
    st = _load_state()
    epoch = _f(st.stress_window_epoch) or _f(st.activated_at)
    rows: list[dict[str, Any]] = []
    try:
        with _TRADES_PATH.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    t = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if str(t.get("trade_outcome_class") or "") in ("excluded", "system_failure"):
                    continue
                if "counts_toward_strategy_learning" in t:
                    if not bool(t.get("counts_toward_strategy_learning")):
                        continue
                if not _is_asym_era_trade(t, stress_epoch=epoch):
                    continue
                rows.append(t)
    except OSError:
        return []
    return rows[-max_rows:]


def rolling_asym_stress_wr(*, window: int | None = None) -> dict[str, Any]:
    """Rolling WR from ASYM-era closes only (excludes legacy carry-over)."""
    win = int(getattr(config, "CONSENSUS_ADAPTIVE_WR_WINDOW", 25) or 25)
    if window is not None:
        win = max(5, int(window))
    rows = _load_asym_era_trades(max_rows=max(80, win * 4))
    sample = rows[-win:]
    wins = losses = be = 0
    for t in sample:
        r = str(t.get("result") or "").lower()
        if r == "win":
            wins += 1
        elif r == "loss":
            losses += 1
        else:
            be += 1
    decided = wins + losses
    wr = (wins / decided) if decided > 0 else 1.0
    return {
        "n": len(sample),
        "wins": wins,
        "losses": losses,
        "breakeven": be,
        "wr": wr,
        "window": win,
        "asym_guard_quarantine": True,
    }


def _maybe_apply_stress_reset(st: AsymGuardState, now: float) -> bool:
    want = bool(getattr(config, "ASYM_GUARD_RESET_STRESS", False))
    if not want or st.guard_counts.get("stress_reset_env_consumed"):
        return False
    st.stress_window_epoch = now
    st.stress_reset_applied_at = now
    st.guard_counts["stress_reset_env_consumed"] = 1
    _bump_guard(st, "stress_window_reset")
    log.warning(
        "[ASYM_GUARD] stress window reset epoch=%.0f (ASYM_GUARD_RESET_STRESS consumed)",
        now,
    )
    return True


def ensure_experiment_initialized(engine: Any | None = None) -> None:
    """P2/P3: activation timestamp, stress quarantine, legacy carry-over tagging."""
    if not enabled():
        return
    st = _load_state()
    now = time.time()
    changed = False
    if _maybe_apply_stress_reset(st, now):
        changed = True
    if st.activated_at <= 0:
        st.activated_at = now
        if st.stress_window_epoch <= 0:
            st.stress_window_epoch = now
        changed = True
        log.warning("[ASYM_GUARD] experiment activated_at=%.0f phase=%s", now, phase())
    elif st.stress_window_epoch <= 0:
        st.stress_window_epoch = st.activated_at
        changed = True
    if changed:
        _save_state(st)
    mark_legacy_carryover_positions(engine)


def mark_legacy_carryover_positions(engine: Any | None) -> int:
    """P3: tag positions opened before ASYM_GUARD activation (stats-only exclusion)."""
    if not enabled() or engine is None:
        return 0
    st = _load_state()
    activated = _f(st.activated_at)
    if activated <= 0:
        return 0
    tagged = 0
    try:
        from execution import _unwrap_position

        for raw in getattr(engine, "open_positions", []) or []:
            pos = _unwrap_position(raw) or raw
            if pos is None:
                continue
            if is_asym_guard_position(pos) and not is_legacy_pre_asym(pos):
                continue
            opened = _f(getattr(pos, "opened_at", 0))
            pre_asym = opened <= 0 or opened + 1e-6 < activated
            if not pre_asym and getattr(pos, "legacy_pre_asym", None) is False:
                continue
            if pre_asym or not getattr(pos, "signal_source", ""):
                pos.legacy_pre_asym = True
                if not getattr(pos, "signal_source", ""):
                    pos.signal_source = signal_source_from(pos)
                tagged += 1
    except Exception:
        log.debug("[ASYM_GUARD] legacy carry-over tagging skipped", exc_info=True)
    if tagged:
        log.warning(
            "[ASYM_GUARD] legacy_pre_asym tagged=%s activated_at=%.0f",
            tagged,
            activated,
        )
    return tagged


def _bump_guard(st: AsymGuardState, name: str) -> None:
    st.guard_counts[name] = int(st.guard_counts.get(name, 0)) + 1


def _breakeven_pct() -> float:
    fee = _f(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015), 0.0091)
    return max(fee, _f(getattr(config, "BREAKEVEN_MIN_LOCK_PCT", fee), fee))


def _timeframe_minutes() -> float:
    tf = str(getattr(config, "TIMEFRAME_PRIMARY", "1h") or "1h").strip().lower()
    return float(_TF_MINUTES.get(tf, 60))


def _hold_candles(pos: Any) -> int:
    opened = _f(getattr(pos, "opened_at", 0))
    if opened <= 0:
        return 0
    mins = max(0.0, (time.time() - opened) / 60.0)
    return int(mins / max(_timeframe_minutes(), 1.0))


def _signed_profit_pct(pos: Any, current: float) -> float:
    ep = _f(getattr(pos, "entry_price", 0))
    if ep <= 0 or current <= 0:
        return 0.0
    direction = str(getattr(pos, "direction", "long") or "long").strip().lower()
    if direction == "short":
        return (ep - current) / ep
    return (current - ep) / ep


def _risk_pct(entry: float, stop: float) -> float:
    if entry <= 0 or stop <= 0 or stop >= entry:
        return 0.0
    return (entry - stop) / entry


def is_asym_guard_position(pos: Any) -> bool:
    if not enabled():
        return False
    return str(getattr(pos, "exit_stack", "") or "").upper() == "ASYM_GUARD"


def _pair_norm(pair: str) -> str:
    try:
        return config.normalize_pair(str(pair or ""))
    except Exception:
        return str(pair or "").strip().upper()


def _regime_from_obj(obj: Any) -> str:
    return str(getattr(obj, "regime", "") or "").strip().upper()


def _is_sideways_regime(regime: str) -> bool:
    r = regime.strip().upper()
    return r in ("SIDEWAYS", "RANGE", "CHOP", "SIDEWAYS_LOW_VOL") or r.startswith("SIDEWAYS")


def _pair_base(pair: str) -> str:
    p = _pair_norm(pair)
    if "/" in p:
        return p.split("/", 1)[0].strip().upper()
    for suffix in ("USDT", "USDC", "USD"):
        if p.endswith(suffix) and len(p) > len(suffix):
            return p[: -len(suffix)].strip().upper()
    return p.strip().upper()


def _is_major_pair(obj: Any) -> bool:
    pair = str(getattr(obj, "pair", "") or "")
    base = _pair_base(pair)
    majors = getattr(config, "MAJOR_CRYPTO_BASES", ()) or ()
    return bool(base and base in majors)


def _is_weekend_wib() -> bool:
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo

        tz_name = str(getattr(config, "WIB_SESSION_TIMEZONE", "Asia/Jakarta") or "Asia/Jakarta")
        return datetime.now(ZoneInfo(tz_name)).weekday() >= 5
    except Exception:
        return False


def _atr_pct(obj: Any) -> float:
    entry = _f(getattr(obj, "entry_price", 0) or getattr(obj, "entry", 0))
    atr = _f(getattr(obj, "atr", 0))
    if entry <= 0 or atr <= 0:
        return 0.0
    return (atr / entry) * 100.0


def time_stop_params(obj: Any) -> tuple[int, float, dict[str, Any]]:
    """
    Effective TIME_STOP hold (candles) and peak-profit floor.

    Majors, weekend (WIB), and low ATR% extend hold and lower the peak bar so
    slow pairs (e.g. BTC on quiet weekends) are not cut for flat candles alone.
    """
    if _is_sideways_regime(_regime_from_obj(obj)):
        # LANGKAH 3B: `or 48` membatalkan nilai 0 (0 = nonaktif).
        # Baca dgn cara yang membedakan None vs 0.
        _v = getattr(config, "ASYM_GUARD_SIDEWAYS_MAX_HOLD_CANDLES", None)
        hold = 48 if _v is None else int(_v)
        peak = _f(getattr(config, "ASYM_GUARD_SIDEWAYS_TIME_STOP_PEAK_PCT", 0.002), 0.002)
    else:
        # LANGKAH 3B: sama seperti di atas -- 0 tetap 0 = nonaktif.
        _v2 = getattr(config, "ASYM_GUARD_MAX_HOLD_CANDLES", None)
        hold = 36 if _v2 is None else int(_v2)
        peak = _f(getattr(config, "ASYM_GUARD_TIME_STOP_PEAK_PCT", 0.003), 0.003)

    detail: dict[str, Any] = {
        "base_hold_candles": hold,
        "base_peak_pct": round(peak, 6),
        "adjustments": [],
    }

    if not bool(getattr(config, "ASYM_GUARD_TIME_STOP_CONTEXT_ENABLED", True)):
        detail["effective_hold_candles"] = hold
        detail["effective_peak_pct"] = round(peak, 6)
        return hold, peak, detail

    if bool(getattr(config, "ASYM_GUARD_TIME_STOP_MAJOR_ENABLED", True)) and _is_major_pair(obj):
        mult = _f(getattr(config, "ASYM_GUARD_MAJOR_TIME_STOP_HOLD_MULT", 1.5), 1.5)
        hold = int(hold * mult)
        peak = min(
            peak,
            _f(getattr(config, "ASYM_GUARD_MAJOR_TIME_STOP_PEAK_PCT", 0.0015), 0.0015),
        )
        detail["adjustments"].append("major")

    if bool(getattr(config, "ASYM_GUARD_TIME_STOP_WEEKEND_ENABLED", True)) and _is_weekend_wib():
        mult = _f(getattr(config, "ASYM_GUARD_WEEKEND_TIME_STOP_HOLD_MULT", 1.5), 1.5)
        hold = int(hold * mult)
        peak = min(
            peak,
            _f(getattr(config, "ASYM_GUARD_WEEKEND_TIME_STOP_PEAK_PCT", 0.0015), 0.0015),
        )
        detail["adjustments"].append("weekend")

    atr_pct = _atr_pct(obj)
    low_thr = _f(getattr(config, "ASYM_GUARD_LOW_VOL_ATR_PCT_THRESHOLD", 0.45), 0.45)
    if (
        bool(getattr(config, "ASYM_GUARD_TIME_STOP_LOW_VOL_ENABLED", True))
        and atr_pct > 0
        and atr_pct < low_thr
    ):
        mult = _f(getattr(config, "ASYM_GUARD_LOW_VOL_TIME_STOP_HOLD_MULT", 1.35), 1.35)
        hold = int(hold * mult)
        peak = min(
            peak,
            _f(getattr(config, "ASYM_GUARD_LOW_VOL_TIME_STOP_PEAK_PCT", 0.0012), 0.0012),
        )
        detail["adjustments"].append("low_vol")
        detail["atr_pct"] = round(atr_pct, 4)

    cap = int(getattr(config, "ASYM_GUARD_TIME_STOP_MAX_HOLD_CANDLES", 72) or 72)
    if cap > 0:
        hold = min(hold, cap)
    floor = _f(getattr(config, "ASYM_GUARD_TIME_STOP_PEAK_FLOOR", 0.0008), 0.0008)
    peak = max(floor, peak)

    detail["effective_hold_candles"] = hold
    detail["effective_peak_pct"] = round(peak, 6)
    if _is_major_pair(obj):
        detail["pair_base"] = _pair_base(str(getattr(obj, "pair", "") or ""))
    detail["weekend_wib"] = _is_weekend_wib()
    return hold, peak, detail


def _max_hold_candles_for(obj: Any) -> int:
    hold, _peak, _detail = time_stop_params(obj)
    return hold


def _time_stop_peak_threshold_for(obj: Any) -> float:
    _hold, peak, _detail = time_stop_params(obj)
    return peak


def _entry_stop_params(signal: Any) -> tuple[float, float, float]:
    """Return (stop_atr_mult, min_stop_pct, max_stop_pct) — wider in sideways."""
    if _is_sideways_regime(_regime_from_obj(signal)):
        return (
            _f(getattr(config, "ASYM_GUARD_SIDEWAYS_STOP_ATR_MULT", 2.0), 2.0),
            _f(getattr(config, "ASYM_GUARD_SIDEWAYS_MIN_STOP_PCT", 0.008), 0.008),
            _f(getattr(config, "ASYM_GUARD_SIDEWAYS_MAX_STOP_PCT", 0.020), 0.020),
        )
    return (
        _f(getattr(config, "ASYM_GUARD_STOP_ATR_MULT", 1.3), 1.3),
        _f(getattr(config, "ASYM_GUARD_MIN_STOP_PCT", 0.006), 0.006),
        _f(getattr(config, "ASYM_GUARD_MAX_STOP_PCT", 0.012), 0.012),
    )


def _trend_volume_ratio(signal: Any) -> float:
    """Last closed candle volume / 20-candle mean (from signal snapshot or attrs)."""
    fp = getattr(signal, "feature_payload", None) or {}
    if isinstance(fp, dict) and fp.get("vol_ratio") is not None:
        return _f(fp.get("vol_ratio"))
    return _f(getattr(signal, "vol_ratio", 0))


def _trend_volume_confirmed(signal: Any) -> tuple[bool, str]:
    min_ratio = _f(getattr(config, "ASYM_GUARD_TREND_MIN_VOL_RATIO", 1.3), 1.3)
    vr = _trend_volume_ratio(signal)
    if vr <= 0:
        return False, "no_volume_data"
    if vr + 1e-9 < min_ratio:
        return False, f"vol_ratio={vr:.2f}<{min_ratio:.2f}"
    return True, f"vol_ratio={vr:.2f}"


def _open_trend_asym_count(engine: Any | None) -> int:
    if engine is None:
        return 0
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = raw
        if not is_asym_guard_position(pos):
            continue
        if signal_source_from(pos) == "TREND":
            n += 1
    return n


def entry_size_multiplier(engine: Any | None) -> float:
    """Halve size when loss-streak cooldown just ended."""
    if not enabled():
        return 1.0
    st = _load_state()
    if st.size_halved_until > time.time():
        return 0.5
    return 1.0


def apply_signal_source_size_mult(signal: Any) -> float:
    """
    ASYM_GUARD entry sizing by signal source.

    TREND entries are scaled down (default 0.70×); CONSENSUS_CONT / EARLY_MOMENTUM unchanged.
    """
    if not enabled():
        return 1.0
    src = signal_source_from(signal)
    if src != "TREND":
        return 1.0
    mult = _f(getattr(config, "ASYM_GUARD_TREND_SIZE_MULT", 0.70), 0.70)
    if mult <= 0 or mult >= 1.0:
        return 1.0
    prev = _f(getattr(signal, "risk_compression_mult", 1.0), 1.0)
    signal.risk_compression_mult = max(
        float(getattr(config, "EXEC_SIZE_FLOOR", 0.12) or 0.12),
        prev * mult,
    )
    return mult


def is_catastrophe_exit(pos: Any, exit_reason: str | None = None) -> bool:
    """True when close reason is ASYM catastrophe stop (any signal_source)."""
    raw = str(exit_reason if exit_reason is not None else getattr(pos, "exit_reason", "") or "")
    if not raw:
        return False
    if raw.strip().upper() == _EXIT_CATASTROPHE:
        return True
    try:
        from core.execution.exit_layers import normalize_exit_reason

        return str(normalize_exit_reason(raw) or "").upper() == _EXIT_CATASTROPHE
    except Exception:
        return "CATASTROPHE" in raw.upper()


def register_catastrophe_attention_from_close(
    pos: Any,
    pnl_quote: float,
    *,
    caller: str = "on_trade_closed",
) -> bool:
    """
    Persist catastrophe counter for pair_loss_attention (all ASYM_GUARD signal sources).

    Call stack (live close):
      execution.LiveExecutionEngine.check_positions
        → main._finalize_closed_positions
          → asym_guard.on_trade_closed  (caller=on_trade_closed)
        → trade_memory.record_trade     (caller=record_trade, backup)
    """
    if not is_asym_guard_position(pos):
        return False
    if not is_catastrophe_exit(pos):
        return False
    pair = _pair_norm(getattr(pos, "pair", "") or "")
    if not pair:
        return False
    src = signal_source_from(pos)
    try:
        from core.risk.pair_loss_attention import register_catastrophe_attention

        register_catastrophe_attention(
            pair,
            pnl_usdt=_f(pnl_quote),
            signal_source=src,
            caller=caller,
        )
        log.warning(
            "[ASYM_GUARD] catastrophe registry | pair=%s signal_source=%s pnl=%.2f caller=%s",
            pair,
            src or "?",
            _f(pnl_quote),
            caller,
        )
        return True
    except Exception:
        log.debug(
            "[ASYM_GUARD] catastrophe registry skipped pair=%s caller=%s",
            pair,
            caller,
            exc_info=True,
        )
        return False


def _signal_conviction_score(signal: Any) -> float:
    for attr in ("final_score", "signal_score", "score"):
        v = _f(getattr(signal, attr, 0))
        if v > 0:
            return v
    return 0.0


def _apply_overflow_size_mult(signal: Any) -> None:
    mult = _f(getattr(config, "ASYM_GUARD_SOFT_OVERFLOW_SIZE_MULT", 0.6), 0.6)
    if mult <= 0 or mult >= 1.0:
        return
    prev = _f(getattr(signal, "risk_compression_mult", 1.0), 1.0)
    signal.risk_compression_mult = min(prev, mult)


def _reserve_overflow_slot(signal: Any, kind: str, *, log_msg: str, **fields: Any) -> None:
    setattr(signal, "_asym_overflow_pending", kind)
    _apply_overflow_size_mult(signal)
    log.info("[ASYM_GUARD] opportunity reserve | %s | %s", kind, log_msg)
    if fields:
        log.debug("[ASYM_GUARD] overflow context | %s", fields)


def _try_regime_overflow(
    st: AsymGuardState, signal: Any, regime: str, source: str
) -> bool:
    max_ov = int(getattr(config, "ASYM_GUARD_REGIME_OVERFLOW_TRADES", 10) or 10)
    if max_ov <= 0:
        return False
    min_score = _f(getattr(config, "ASYM_GUARD_REGIME_OVERFLOW_MIN_SCORE", 65.0), 65.0)
    score = _signal_conviction_score(signal)
    if score < min_score:
        return False
    used = int(st.regime_overflow_used_today or 0)
    if used >= max_ov:
        return False
    _reserve_overflow_slot(
        signal,
        "regime",
        log_msg=f"score={score:.1f} regime={regime} source={source} slot={used + 1}/{max_ov}",
    )
    return True


def _try_max_trades_overflow(st: AsymGuardState, signal: Any) -> bool:
    max_trades = _max_trades_per_day_cap()
    extra = int(getattr(config, "ASYM_GUARD_SOFT_OVERFLOW_TRADES", 8) or 8)
    if max_trades <= 0 or extra <= 0:
        return False
    if st.entries_today < max_trades:
        return False
    min_score = _f(getattr(config, "ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE", 68.0), 68.0)
    score = _signal_conviction_score(signal)
    if score < min_score:
        return False
    used = int(st.soft_overflow_used_today or 0)
    if used >= extra or st.entries_today >= max_trades + extra:
        return False
    _reserve_overflow_slot(
        signal,
        "max_trades",
        log_msg=f"score={score:.1f} entries={st.entries_today}/{max_trades}+{extra} reserve={used + 1}/{extra}",
    )
    return True


def _try_concurrent_overflow(st: AsymGuardState, signal: Any, open_n: int, max_pos: int) -> bool:
    extra = int(getattr(config, "ASYM_GUARD_SOFT_OVERFLOW_CONCURRENT", 2) or 2)
    if max_pos <= 0 or extra <= 0 or open_n < max_pos:
        return False
    if open_n >= max_pos + extra:
        return False
    min_score = _f(getattr(config, "ASYM_GUARD_SOFT_OVERFLOW_MIN_SCORE", 68.0), 68.0)
    score = _signal_conviction_score(signal)
    if score < min_score:
        return False
    _reserve_overflow_slot(
        signal,
        "concurrent",
        log_msg=f"score={score:.1f} open={open_n}/{max_pos}+{extra}",
    )
    return True


# HERMES_GATE_EXPERIMENT_HELPER
# Instrumentasi eksperimen vonis gerbang (17 Sep 2026).
# Mencatat nasib kandidat yang ditolak _entry_signal_preflight ke
# missed_edge.jsonl supaya harga forward-nya bisa diukur.
# MURNI INSTRUMENTASI: tidak mengubah satu pun keputusan entry.
def _experiment_record_gate_veto(signal: Any, reason: str) -> None:
    try:
        _px = float(getattr(signal, "entry", 0) or 0)
        if _px <= 0:
            return
        from core.analytics.missed_edge_tracker import record_defensive_veto

        record_defensive_veto(
            pair=str(getattr(signal, "pair", "") or ""),
            veto_reason=f"GATE_{reason}",
            price=_px,
            final_edge=float(getattr(signal, "final_edge_score", 0) or 0),
            predictive_confidence=float(
                getattr(signal, "calibrated_confidence", 0) or 0
            ),
            structure_penalty=float(getattr(signal, "structure_penalty", 0) or 0),
            expansion_state=str(getattr(signal, "expansion_state", "") or ""),
            candidate_id=str(getattr(signal, "_candidate_id", "") or ""),
        )
    except Exception:
        pass


def _entry_signal_preflight(signal: Any) -> tuple[bool, str]:
    """Reject weak ASYM candidates at entry instead of opening then aborting."""
    if not bool(getattr(config, "ASYM_GUARD_ENTRY_PREFLIGHT_ENABLED", True)):
        return True, "ok"

    pair = _pair_norm(getattr(signal, "pair", "") or "")
    min_final = _f(getattr(config, "ASYM_GUARD_ENTRY_MIN_FINAL_SCORE", 0.58), 0.58)
    final = _f(getattr(signal, "final_score", 0))
    if min_final > 0 and final > 0 and final < min_final:
        log.info(
            "[ASYM_GUARD] ENTRY_PREFLIGHT_FAIL pair=%s final_score=%.3f < %.3f",
            pair,
            final,
            min_final,
        )
        _experiment_record_gate_veto(signal, "FINAL_SCORE")
        return False, f"asym_entry_final_score:{final:.3f}<{min_final:.3f}"

    min_ml = _f(getattr(config, "ASYM_GUARD_ENTRY_MIN_ML_CONFIDENCE", 0.52), 0.52)
    ml = _f(getattr(signal, "ml_confidence", 0))
    if min_ml > 0 and ml > 0 and ml < min_ml:
        log.info(
            "[ASYM_GUARD] ENTRY_PREFLIGHT_FAIL pair=%s ml_confidence=%.3f < %.3f",
            pair,
            ml,
            min_ml,
        )
        _experiment_record_gate_veto(signal, "ML_CONFIDENCE")
        return False, f"asym_entry_ml_confidence:{ml:.3f}<{min_ml:.3f}"

    min_exec = _f(getattr(config, "ASYM_GUARD_ENTRY_MIN_EXEC_QUALITY", 0.40), 0.40)
    exec_q = _f(getattr(signal, "exec_quality_at_entry", 0))
    if min_exec > 0 and exec_q > 0 and exec_q < min_exec:
        log.info(
            "[ASYM_GUARD] ENTRY_PREFLIGHT_FAIL pair=%s exec_quality=%.3f < %.3f",
            pair,
            exec_q,
            min_exec,
        )
        _experiment_record_gate_veto(signal, "EXEC_QUALITY")
        return False, f"asym_entry_exec_quality:{exec_q:.3f}<{min_exec:.3f}"

    return True, "ok"


def entry_allowed(engine: Any | None, signal: Any) -> tuple[bool, str]:
    """Portfolio + signal gates before live commit."""
    if not enabled():
        return True, "disabled"

    st = _load_state()
    now = time.time()
    pair = _pair_norm(getattr(signal, "pair", "") or "")
    source = str(getattr(signal, "strategy_name", "") or "").strip().upper()

    try:
        from core.execution.live_pair_blacklist import is_pair_entry_blacklisted

        bl, _norm = is_pair_entry_blacklisted(pair)
        if bl:
            return False, f"pair_blacklist:{_norm}"
    except Exception:
        pass

    try:
        from core.exchange.hybrid_pair_collision import entry_blocked_by_collision

        collided, coll_reason = entry_blocked_by_collision(pair)
        if collided:
            return False, coll_reason
    except Exception:
        pass

    if source not in _allowed_sources():
        return False, f"asym_source_blocked:{source}:phase_{phase()}"

    pre_ok, pre_reason = _entry_signal_preflight(signal)
    if not pre_ok:
        return False, pre_reason

    if source == "TREND":
        vol_ok, vol_detail = _trend_volume_confirmed(signal)
        if not vol_ok:
            log.info(
                "[ASYM_GUARD] TREND_VOLUME_CONFIRM_FAIL pair=%s %s",
                pair,
                vol_detail,
            )
            return False, f"TREND_VOLUME_CONFIRM_FAIL:{vol_detail}"
        max_trend = int(getattr(config, "ASYM_GUARD_TREND_MAX_CONCURRENT", 4) or 4)
        if max_trend > 0:
            trend_open = _open_trend_asym_count(engine)
            if trend_open >= max_trend:
                log.info(
                    "[ASYM_GUARD] TREND_CONCURRENT_CAP pair=%s open=%s cap=%s",
                    pair,
                    trend_open,
                    max_trend,
                )
                return False, f"TREND_CONCURRENT_CAP:{trend_open}>={max_trend}"

    regime = str(getattr(signal, "regime", "") or "").strip().upper()
    allowed_reg = _allowed_regimes(source)
    if allowed_reg and regime and regime not in allowed_reg:
        if not _try_regime_overflow(st, signal, regime, source):
            return False, f"asym_regime_blocked:{regime}:for_{source}"

    if st.cooldown_until > now:
        _bump_guard(st, "loss_streak_cooldown")
        _save_state(st)
        return False, "asym_loss_streak_cooldown"

    bl_until = _f(st.pair_blacklist_until.get(pair))
    if bl_until > now:
        _bump_guard(st, "pair_daily_cap")
        return False, f"asym_pair_daily_cap:{pair}"

    max_trades = _max_trades_per_day_cap()
    if max_trades > 0 and st.entries_today >= max_trades:
        if not _try_max_trades_overflow(st, signal):
            _bump_guard(st, "max_trades_day")
            _save_state(st)
            return False, "asym_max_trades_per_day"

    acct_cap = _cap_efektif("ASYM_GUARD_ACCOUNT_DAILY_LOSS_CAP",
                          "ASYM_GUARD_ACCOUNT_DAILY_LOSS_PCT", 150.0)
    if acct_cap > 0 and st.account_daily_pnl <= -acct_cap:
        _bump_guard(st, "account_daily_cap")
        _save_state(st)
        return False, "asym_account_daily_cap"

    max_pos = int(getattr(config, "ASYM_GUARD_MAX_CONCURRENT_POSITIONS", 12) or 12)
    if max_pos > 0 and engine is not None:
        open_n = len(getattr(engine, "open_positions", []) or [])
        if open_n >= max_pos:
            if not _try_concurrent_overflow(st, signal, open_n, max_pos):
                _bump_guard(st, "max_concurrent")
                _save_state(st)
                return False, f"asym_max_concurrent:{open_n}>={max_pos}"

    entry = _f(getattr(signal, "entry", 0))
    sl = _f(getattr(signal, "stop_loss", 0))
    tp = _f(getattr(signal, "take_profit", 0))
    min_rr = _f(getattr(config, "ASYM_GUARD_MIN_PLANNED_RR", 2.0), 2.0)
    rr = long_planned_rr(entry, sl, tp)
    if min_rr > 0 and rr + 1e-9 < min_rr:
        return False, f"asym_planned_rr_{rr:.2f}_lt_{min_rr:.2f}"

    atr = _f(getattr(signal, "atr", 0))
    atr_pct = (atr / entry * 100.0) if entry > 0 and atr > 0 else 0.0
    max_atr = _f(getattr(config, "ASYM_GUARD_MAX_ATR_PCT", 6.0), 6.0)
    hard_reject = _f(getattr(config, "ASYM_GUARD_MAX_ATR_REJECT_PCT", 10.0), 10.0)
    if hard_reject > 0 and atr_pct > hard_reject:
        return False, f"asym_atr_reject:{atr_pct:.2f}%"
    if max_atr > 0 and atr_pct > max_atr:
        cap_mult = _f(getattr(config, "ASYM_GUARD_HIGH_ATR_SIZE_MULT", 0.25), 0.25)
        prev = _f(getattr(signal, "risk_compression_mult", 1.0), 1.0)
        signal.risk_compression_mult = min(prev, cap_mult)

    apply_signal_source_size_mult(signal)
    _save_state(st)
    return True, "ok"


def apply_entry_stops(signal: Any) -> dict[str, float]:
    """
    Tight ATR-based initial stop + far catastrophe backstop; no fixed TP target.
    Returns metadata dict for logging.
    """
    entry = _f(getattr(signal, "entry", 0))
    atr = _f(getattr(signal, "atr", 0))
    pair = str(getattr(signal, "pair", "") or "")
    if entry <= 0:
        return {}

    stop_mult, min_pct, max_pct = _entry_stop_params(signal)

    if atr > 0 and stop_mult > 0:
        dist = stop_mult * atr
    else:
        dist = entry * min_pct
    dist = max(entry * min_pct, min(entry * max_pct, dist))

    initial_sl = round_signal_price(pair, entry - dist)
    cat_pct = max(max_pct * 2.0, _f(getattr(config, "ASYM_GUARD_CATASTROPHE_STOP_PCT", 0.024), 0.024))
    catastrophe_sl = round_signal_price(pair, entry * (1.0 - cat_pct))

    # 2026-07-04: floor placeholder diturunkan 0.15 -> 0.03 agar TP bisa disetel
    # realistis via ASYM_GUARD_TP_PLACEHOLDER_PCT (dulu min 15% = tak terjangkau,
    # membuat gate MIN_PLANNED_RR selalu lolos terhadap target fantasi).
    tp_far = round_signal_price(pair, entry * (1.0 + max(0.03, _f(getattr(config, "ASYM_GUARD_TP_PLACEHOLDER_PCT", 0.15), 0.15))))

    # H34 (24 Sep 2026): gunakan adaptive SL kalau sudah ada & dalam band
    existing_sl = _f(getattr(signal, "stop_loss", 0))
    if existing_sl > 0:
        existing_dist = abs(entry - existing_sl)
        existing_pct = existing_dist / entry
        if min_pct <= existing_pct <= max_pct:
            # Adaptive SL valid — pakai, jangan timpa
            initial_sl = round_signal_price(pair, existing_sl)
            dist = existing_dist
    signal.stop_loss = initial_sl

    # TP: pakai adaptive kalau sudah ada & lebih tinggi dari placeholder
    existing_tp = _f(getattr(signal, "take_profit", 0))
    if existing_tp > entry * 1.05:  # adaptive TP harus > 5% dari entry
        tp_far = round_signal_price(pair, existing_tp)
    signal.take_profit = tp_far
    planned_rr = long_planned_rr(entry, initial_sl, tp_far)

    return {
        "initial_sl": initial_sl,
        "catastrophe_sl": catastrophe_sl,
        "planned_rr": planned_rr,
        "stop_dist_pct": dist / entry,
    }


def tag_position(pos: Any, signal: Any, meta: dict[str, float] | None = None) -> None:
    """Mark position for ASYM_GUARD exit stack."""
    source = _normalize_signal_source(str(getattr(signal, "strategy_name", "") or "")) or "UNKNOWN"
    meta = meta or {}
    pos.exit_stack = "ASYM_GUARD"
    pos.asym_source_strategy = source
    pos.signal_source = source
    pos.asym_guard_phase_at_entry = phase()
    pos.legacy_pre_asym = False
    pos.strategy_name = "ASYM_GUARD"
    pos.asym_planned_rr = _f(meta.get("planned_rr"))
    pos.asym_catastrophe_sl = _f(meta.get("catastrophe_sl"))
    pos.asym_be_armed = False
    pos.asym_trail_armed = False
    pos.profit_watch_active = False
    pos.trailing_active = False
    regime = _regime_from_obj(signal)
    if regime:
        pos.regime = regime

    from core.execution.exit_layers import set_hard_stop_loss, set_profit_floor

    initial = _f(meta.get("initial_sl"), _f(getattr(signal, "stop_loss", 0)))
    if initial > 0:
        pos.asym_initial_sl = initial
        set_hard_stop_loss(pos, initial, source="asym_initial")
        pos.stop_loss = initial
    cat = _f(meta.get("catastrophe_sl"))
    if cat > 0:
        pos.asym_catastrophe_sl = cat
    set_profit_floor(pos, 0.0, source="asym_clear")


def on_entry_committed(engine: Any | None, signal: Any | None = None) -> None:
    st = _load_state()
    st.entries_today += 1
    if signal is not None:
        kind = str(getattr(signal, "_asym_overflow_pending", "") or "").strip()
        if kind == "max_trades":
            st.soft_overflow_used_today = int(st.soft_overflow_used_today or 0) + 1
        elif kind == "regime":
            st.regime_overflow_used_today = int(st.regime_overflow_used_today or 0) + 1
        try:
            delattr(signal, "_asym_overflow_pending")
        except Exception:
            pass
    _save_state(st)


def update_monitor(pos: Any, current: float) -> None:
    """Breakeven ratchet + trailing stop maintenance."""
    if not is_asym_guard_position(pos) or current <= 0:
        return

    cur_pct = _signed_profit_pct(pos, current)
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    if cur_pct > peak:
        pos.peak_profit_pct = cur_pct
        peak = cur_pct
    mfe = _f(getattr(pos, "mfe_pct", 0))
    if cur_pct > mfe:
        pos.mfe_pct = cur_pct

    entry = _f(getattr(pos, "entry_price", 0))
    atr = _f(getattr(pos, "atr", 0))
    if entry <= 0:
        return

    be_trigger = _f(getattr(config, "ASYM_GUARD_BE_TRIGGER_PCT", 0.005), 0.005)
    be_r = _f(getattr(config, "ASYM_GUARD_BE_TRIGGER_R", 0.7), 0.7)

    # ── BUG H12 (22 Sep 2026): R diukur dari stop BERJALAN, bukan stop AWAL ──
    #
    # Dulu baris ini membaca `hard_stop_loss` — stop yang SEDANG berlaku —
    # lalu menamainya `initial_sl`. Namanya bilang "awal", perilakunya
    # "sekarang". Begitu lapisan exit lain mengetatkan stop, `risk`
    # mengecil dan ambang `be_by_r = cur_pct >= risk * 2.5` ikut runtuh:
    #
    #     stop berlaku   risk terbaca   BE arm pada
    #     97,0 (awal 3%)     0,0300       +4,50%   <- yang dimaksud
    #     99,0 (1%)          0,0100       +2,60%
    #     99,5 (0,5%)        0,0050       +1,30%
    #     99,8 (0,2%)        0,0020       +0,60%
    #     99,95 (0,05%)      0,0005       +0,20%
    #
    # Umpan balik yang memperkuat diri: stop diketatkan -> R mengecil ->
    # BE arm lebih dini -> stop diketatkan lagi. Akibatnya posisi
    # dipulangkan ke titik nol sebelum sempat bergerak.
    #
    # `asym_initial_sl` sudah ditulis `tag_position()` sejak entry dan
    # TIDAK PERNAH berubah — itu yang seharusnya dipakai sejak awal.
    # Fallback ke stop berjalan hanya untuk posisi lama yang dibuka
    # sebelum patch ini dan tidak punya field tersebut.
    initial_sl = _f(getattr(pos, "asym_initial_sl", 0))
    if initial_sl <= 0:
        initial_sl = _f(getattr(pos, "hard_stop_loss", 0) or getattr(pos, "stop_loss", 0))
    risk = _risk_pct(entry, initial_sl) if initial_sl > 0 else 0.0
    be_by_r = risk > 0 and cur_pct >= risk * be_r
    be_by_pct = peak >= be_trigger

    from core.execution.exit_layers import get_hard_stop_loss, set_hard_stop_loss, set_profit_floor

    if not bool(getattr(pos, "asym_be_armed", False)) and (be_by_pct or be_by_r):
        be_sl = round_signal_price(
            str(getattr(pos, "pair", "")),
            entry * (1.0 + _breakeven_pct()),
        )
        hs = get_hard_stop_loss(pos)
        if be_sl > hs:
            set_hard_stop_loss(pos, be_sl, source="asym_be")
            set_profit_floor(pos, be_sl, source="asym_be")
            pos.stop_loss = be_sl
        pos.asym_be_armed = True

    trail_trigger = _f(getattr(config, "ASYM_GUARD_TRAIL_TRIGGER_PCT", 0.01), 0.01)
    trail_r = _f(getattr(config, "ASYM_GUARD_TRAIL_TRIGGER_R", 1.0), 1.0)
    trail_by_r = risk > 0 and peak >= risk * trail_r
    trail_by_pct = peak >= trail_trigger

    if trail_by_pct or trail_by_r:
        pos.asym_trail_armed = True
        pos.trailing_active = True
        floor_pct = _f(getattr(config, "ASYM_GUARD_TRAIL_MIN_PROFIT_PCT", 0.005), 0.005)
        trail_floor = round_signal_price(
            str(getattr(pos, "pair", "")),
            entry * (1.0 + floor_pct),
        )
        pos.asym_trail_floor = trail_floor
        trail_mult = _f(getattr(config, "ASYM_GUARD_TRAIL_ATR_MULT", 1.0), 1.0)
        if atr > 0 and trail_mult > 0:
            trail_sl = round_signal_price(
                str(getattr(pos, "pair", "")),
                current - trail_mult * atr,
            )
        else:
            trail_sl = round_signal_price(
                str(getattr(pos, "pair", "")),
                current * (1.0 - _f(getattr(config, "ASYM_GUARD_TRAIL_MIN_PCT", 0.008), 0.008)),
            )
        trail_sl = max(trail_sl, trail_floor)
        hs = get_hard_stop_loss(pos)
        if trail_sl > hs:
            set_hard_stop_loss(pos, trail_sl, source="asym_trail")
            set_profit_floor(pos, trail_sl, source="asym_trail")
            pos.trailing_stop = trail_sl
            pos.stop_loss = trail_sl


def check_exit(pos: Any, current: float) -> str:
    """Return canonical ASYM_GUARD exit reason or empty string."""
    if not is_asym_guard_position(pos) or current <= 0:
        return ""

    update_monitor(pos, current)

    try:
        _mh = float(getattr(config, "MIN_HOLD_BEFORE_EXIT_S", 60) or 0)
        if _mh > 0:
            _e = float(getattr(pos, "entry_price", 0.0) or 0.0)
            _held = float(getattr(pos, "hold_minutes", 0.0) or 0.0) * 60.0
            if _e > 0 and _held < _mh:
                _pnl = (current - _e) / _e
                _sl = abs(_f(getattr(pos, "sl_pct", 0.0)))
                if _sl <= 0:
                    _sl = abs(float(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0.03) or 0.03))
                if _pnl > -2.0 * _sl:
                    try:
                        log.debug(
                            "[ASYM_MIN_HOLD] %s tahan %.0fs/%.0fs pnl=%.3f%%",
                            getattr(pos, "pair", "?"), _held, _mh, _pnl * 100)
                    except Exception:
                        pass
                    return ""
    except Exception:
        pass

    from core.execution.exit_layers import get_hard_stop_loss

    hs = get_hard_stop_loss(pos)
    cat = _f(getattr(pos, "asym_catastrophe_sl", 0))
    initial = _f(getattr(pos, "asym_initial_sl", 0) or getattr(pos, "hard_stop_loss", 0))

    hold_candles = _hold_candles(pos)
    if bool(getattr(config, "ASYM_GUARD_ENTRY_QUALITY_GATE_ENABLED", False)):
        min_q = int(getattr(config, "ASYM_GUARD_ENTRY_QUALITY_MIN_CANDLES", 3) or 3)
        max_q = int(getattr(config, "ASYM_GUARD_ENTRY_QUALITY_MAX_CANDLES", 6) or 6)
        max_mfe_q = _f(getattr(config, "ASYM_GUARD_ENTRY_QUALITY_MAX_MFE_PCT", 0.002), 0.002)
        if min_q <= hold_candles < max_q:
            mfe_q = max(
                _f(getattr(pos, "peak_profit_pct", 0)),
                _f(getattr(pos, "mfe_pct", 0)),
            )
            cur_pct = _signed_profit_pct(pos, current)
            if mfe_q < max_mfe_q and cur_pct < 0:
                return _EXIT_ENTRY_QUALITY

    if cat > 0 and current <= cat and not bool(getattr(pos, "asym_be_armed", False)):
        return _EXIT_CATASTROPHE

    if bool(getattr(config, "ASYM_GUARD_TREND_STALL_EXIT_ENABLED", True)):
        min_candles = int(getattr(config, "ASYM_GUARD_TREND_STALL_MIN_CANDLES", 6) or 6)
        max_mfe = _f(getattr(config, "ASYM_GUARD_TREND_STALL_MAX_MFE_PCT", 0.003), 0.003)
        if (
            min_candles > 0
            and signal_source_from(pos) == "TREND"
            and _hold_candles(pos) >= min_candles
        ):
            mfe = max(
                _f(getattr(pos, "peak_profit_pct", 0)),
                _f(getattr(pos, "mfe_pct", 0)),
            )
            if mfe < max_mfe:
                return _EXIT_TREND_STALL

    max_candles = _max_hold_candles_for(pos)
    time_stop_peak = _time_stop_peak_threshold_for(pos)
    _, _, ts_detail = time_stop_params(pos)
    try:
        pos.asym_time_stop_detail = ts_detail
    except Exception:
        pass
    if (
        max_candles > 0
        and _hold_candles(pos) >= max_candles
        and _f(getattr(pos, "peak_profit_pct", 0)) < time_stop_peak
    ):
        skip_uw = bool(getattr(config, "ASYM_GUARD_TIME_STOP_SKIP_UNDERWATER", True))
        if skip_uw and _signed_profit_pct(pos, current) < 0:
            return ""
        return _EXIT_TIME

    stop_px = hs
    if bool(getattr(pos, "asym_trail_armed", False)):
        trail_floor = _f(getattr(pos, "asym_trail_floor", 0))
        if trail_floor > 0:
            stop_px = max(hs, trail_floor)
    # PATCH-AD (20 Sep 2026): hormati Position.trailing_stop di jalur ASYM_GUARD.
    # Tanpa ini stop bisa tersentuh tanpa exit. Field trailing_stop
    # ditulis execution.py & update_monitor, tapi check_exit ini tidak membacanya.
    if bool(getattr(pos, "trailing_active", False)):
        _trail_live = _f(getattr(pos, "trailing_stop", 0))
        if _trail_live > 0:
            stop_px = max(stop_px, _trail_live)

    if stop_px > 0 and current <= stop_px:
        # A4-3 (21 Sep 2026) — LABEL DITENTUKAN HARGA, BUKAN FLAG.
        #
        # Versi lama mengembalikan _EXIT_TRAIL/_EXIT_BE hanya karena flag
        # `asym_trail_armed`/`asym_be_armed` pernah menyala, TANPA melihat
        # harga keluar sama sekali. Akibatnya posisi yang sempat meng-arm BE
        # lalu harganya jatuh menembus stop asli tetap dilabeli BE_STOP.
        #
        # Ini bukan kosmetik. live_min_notional_gate.py:80 SENGAJA
        # mengecualikan TRAILING_STOP & BE_STOP dari cooldown 2 jam karena
        # dianggap "exit PROFIT". Jadi stop-loss nyata lolos cooldown
        # dan bot bebas masuk lagi ke pair yang baru menjatuhkannya.
        #
        # Aturan: exit di BAWAH harga masuk adalah stop RUGI, apa pun
        # flag-nya. Toleransi 0,25% menampung fee round-trip (~0,15-0,20%)
        # supaya BE sejati — yang sengaja dipasang sedikit di atas entry
        # untuk menutup fee — tidak ikut terlabel ulang.
        _entry_px = _f(getattr(pos, "entry_price", 0))
        _rugi_nyata = _entry_px > 0 and current < _entry_px * 0.9975

        if bool(getattr(pos, "asym_trail_armed", False)) and not _rugi_nyata:
            return _EXIT_TRAIL
        # H19 (23 Sep 2026): BE_STOP DIHAPUS.
        # Alasan: 3 fix sebelumnya (H5/H16/H17) gagal karena:
        # - H5/H16: stop di atas harga → exit prematur
        # - H17: PQS tidak terisi (pqs_min_seen NOT_FOUND)
        # - H18: trigger dimatikan tapi flag asym_be_armed tetap True dari posisi lama
        #
        # Sekarang: posisi jalan sampai trailing stop, profit lock, atau hard stop.
        # asym_be_armed tetap ada sebagai metadata, tapi TIDAK memicu exit.
        if bool(getattr(pos, "asym_be_armed", False)) and not _rugi_nyata:
            pass  # H19: BE_STOP dihapus — biarkan posisi jalan
        if _rugi_nyata:
            return _EXIT_INITIAL
        if initial > 0 and abs(stop_px - initial) / max(_f(getattr(pos, "entry_price", 1)), 1e-9) < 0.002:
            return _EXIT_INITIAL
        # A4-2 (21 Sep 2026): kalau stop ADA DI ATAS entry, ini exit PROFIT
        # (BE/trail ratchet) -> label BE_STOP, bukan INITIAL_STOP.
        # Tanpa ini bucket "stop" tampak rugi semua padahal sebagian profit.
        _e = _f(getattr(pos, "entry_price", 0))
        # H19b: BE_STOP dihapus — stop di atas entry = trailing, bukan BE
        return _EXIT_TRAIL if (_e > 0 and stop_px >= _e) else _EXIT_INITIAL

    return ""


def on_trade_closed(pos: Any, pnl_quote: float) -> None:
    """Update streak, daily caps, pair blacklist."""
    if not is_asym_guard_position(pos):
        return

    st = _load_state()
    pair = _pair_norm(getattr(pos, "pair", "") or "")
    st.account_daily_pnl += _f(pnl_quote)
    st.pair_daily_pnl[pair] = st.pair_daily_pnl.get(pair, 0.0) + _f(pnl_quote)

    pause_after = int(getattr(config, "ASYM_GUARD_LOSS_STREAK_PAUSE", 5) or 5)
    cooldown_min = _f(getattr(config, "ASYM_GUARD_COOLDOWN_MINUTES", 60.0), 60.0)
    if pnl_quote < 0:
        st.loss_streak += 1
        if pause_after > 0 and st.loss_streak >= pause_after:
            st.cooldown_until = time.time() + cooldown_min * 60.0
            st.size_halved_until = st.cooldown_until
            st.loss_streak = 0
            _bump_guard(st, "loss_streak_pause")
            log.warning(
                "[ASYM_GUARD] loss-streak pause %.0f min after %s losses",
                cooldown_min,
                pause_after,
            )
    else:
        st.loss_streak = 0

    pair_cap = _cap_efektif("ASYM_GUARD_PAIR_DAILY_LOSS_CAP",
                          "ASYM_GUARD_PAIR_DAILY_LOSS_PCT", 50.0)
    if pair_cap > 0 and st.pair_daily_pnl.get(pair, 0.0) <= -pair_cap:
        tomorrow = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        from datetime import timedelta

        next_day = tomorrow + timedelta(days=1)
        st.pair_blacklist_until[pair] = next_day.timestamp()
        _bump_guard(st, "pair_daily_cap_hit")
        log.warning(
            "[ASYM_GUARD] pair daily cap hit %s pnl=%.2f cap=-%.2f",
            pair,
            st.pair_daily_pnl.get(pair, 0),
            pair_cap,
        )

    _save_state(st)
    register_catastrophe_attention_from_close(pos, pnl_quote, caller="on_trade_closed")
    _append_trade_analytics(pos, pnl_quote)


def _append_trade_analytics(pos: Any, pnl_quote: float) -> None:
    entry = _f(getattr(pos, "entry_price", 0))
    exit_p = _f(getattr(pos, "exit_price", 0))
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    mfe = max(peak, _f(getattr(pos, "mfe_pct", 0)))
    realized_pct = _signed_profit_pct(pos, exit_p) if exit_p > 0 else 0.0
    capture = (realized_pct / mfe) if mfe > 1e-9 else 0.0
    initial_sl = _f(getattr(pos, "asym_initial_sl", 0) or getattr(pos, "hard_stop_loss", 0))
    risk = _risk_pct(entry, initial_sl)
    realized_r = (realized_pct / risk) if risk > 1e-9 else 0.0

    row = {
        "ts": time.time(),
        "strategy": "ASYM_GUARD",
        "signal_source": signal_source_from(pos),
        "source_strategy": str(getattr(pos, "asym_source_strategy", "") or ""),
        "asym_guard_phase": str(getattr(pos, "asym_guard_phase_at_entry", "") or phase()),
        "legacy_pre_asym": is_legacy_pre_asym(pos),
        "pair": getattr(pos, "pair", ""),
        "regime_at_entry": getattr(pos, "regime", ""),
        "atr_at_entry": _f(getattr(pos, "atr", 0)),
        "planned_rr": _f(getattr(pos, "asym_planned_rr", 0)),
        "realized_rr": round(realized_r, 4),
        "mfe_pct": round(mfe * 100.0, 4),
        "mae_pct": round(_f(getattr(pos, "mae_pct", 0)) * 100.0, 4),
        "capture_ratio": round(capture, 4),
        "exit_reason": str(getattr(pos, "exit_reason", "") or ""),
        "fees_included": True,
        "hold_candles": _hold_candles(pos),
        "pnl_quote": round(_f(pnl_quote), 4),
        "guard_block_pair": _pair_norm(getattr(pos, "pair", ""))
        in _load_state().pair_blacklist_until,
    }
    _DAILY_SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _DAILY_SUMMARY_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")


def enrich_trade_record(rec: dict[str, Any], pos: Any) -> dict[str, Any]:
    """P1: persist signal_source + experiment metadata on every closed trade."""
    src = signal_source_from(pos)
    rec["signal_source"] = src
    rec["legacy_pre_asym"] = is_legacy_pre_asym(pos)
    if not rec.get("regime_at_entry"):
        rec["regime_at_entry"] = getattr(pos, "regime", "") or rec.get("regime", "")
    if not rec.get("planned_rr") and rec.get("rr_planned") is not None:
        rec["planned_rr"] = _f(rec.get("rr_planned"))

    if not is_asym_guard_position(pos):
        return rec

    entry = _f(getattr(pos, "entry_price", 0))
    exit_p = _f(getattr(pos, "exit_price", 0))
    peak = _f(getattr(pos, "peak_profit_pct", 0))
    mfe = max(peak, _f(getattr(pos, "mfe_pct", 0)))
    realized_pct = _f(rec.get("pnl_pct", 0)) / 100.0 if rec.get("pnl_pct") else _signed_profit_pct(pos, exit_p)
    rec["strategy"] = "ASYM_GUARD"
    rec["asym_source_strategy"] = src
    rec["asym_guard_phase"] = str(getattr(pos, "asym_guard_phase_at_entry", "") or phase())
    rec["regime_at_entry"] = getattr(pos, "regime", "") or rec.get("regime_at_entry", "")
    rec["planned_rr"] = _f(getattr(pos, "asym_planned_rr", rec.get("rr_planned", 0)))
    initial_sl = _f(getattr(pos, "asym_initial_sl", 0) or getattr(pos, "hard_stop_loss", 0))
    risk = _risk_pct(entry, initial_sl)
    rec["realized_rr"] = round(realized_pct / risk, 4) if risk > 1e-9 else 0.0
    rec["capture_ratio"] = round(realized_pct / mfe, 4) if mfe > 1e-9 else 0.0
    rec["hold_candles"] = _hold_candles(pos)
    rec["mfe_pct"] = round(mfe * 100.0, 4)
    return rec


def _stats_bundle(trades: list[dict[str, Any]]) -> dict[str, Any]:
    if not trades:
        return {
            "trades": 0,
            "net_pnl": 0.0,
            "profit_factor": 0.0,
            "avg_win": 0.0,
            "avg_loss": 0.0,
            "median_capture_ratio": 0.0,
            "win_rate": 0.0,
        }
    wins = [t for t in trades if _f(t.get("pnl_quote", 0)) > 0]
    losses = [t for t in trades if _f(t.get("pnl_quote", 0)) < 0]
    gross_w = sum(_f(t.get("pnl_quote", 0)) for t in wins)
    gross_l = sum(_f(t.get("pnl_quote", 0)) for t in losses)
    pf = abs(gross_w / gross_l) if gross_l else (99.0 if gross_w > 0 else 0.0)
    captures = [_f(t.get("capture_ratio", 0)) for t in trades if t.get("capture_ratio") is not None]
    captures.sort()
    med_cap = captures[len(captures) // 2] if captures else 0.0
    decided = len(wins) + len(losses)
    wr = (100.0 * len(wins) / decided) if decided else 0.0
    return {
        "trades": len(trades),
        "net_pnl": round(sum(_f(t.get("pnl_quote", 0)) for t in trades), 2),
        "profit_factor": round(pf, 3),
        "avg_win": round(gross_w / len(wins), 2) if wins else 0.0,
        "avg_loss": round(gross_l / len(losses), 2) if losses else 0.0,
        "median_capture_ratio": round(med_cap, 4),
        "win_rate": round(wr, 1),
    }


def maybe_emit_daily_summary() -> None:
    """Append one daily rollup row (idempotent per UTC day via state flag)."""
    if not enabled():
        return
    st = _load_state()
    flag_key = f"summary_{st.utc_day}"
    if st.guard_counts.get(flag_key):
        return
    path = _TRADES_PATH
    if not path.is_file():
        return
    trades = []
    for line in path.read_text(encoding="utf-8", errors="ignore").strip().split("\n"):
        if not line.strip():
            continue
        try:
            trades.append(json.loads(line))
        except Exception:
            continue
    day_trades = [t for t in trades if str(t.get("closed_at_str", "")).startswith(st.utc_day)]
    era = [t for t in day_trades if not bool(t.get("legacy_pre_asym")) and _is_asym_era_trade(
        t, stress_epoch=_f(st.stress_window_epoch) or _f(st.activated_at)
    )]
    legacy = [t for t in day_trades if bool(t.get("legacy_pre_asym"))]
    if not era and not legacy:
        return

    by_source: dict[str, list[dict[str, Any]]] = {}
    for t in era:
        src = _trade_signal_source(t)
        by_source.setdefault(src, []).append(t)

    summary = {
        "date": st.utc_day,
        "phase": phase(),
        "asym_guard_era": {
            **_stats_bundle(era),
            "by_signal_source": {src: _stats_bundle(rows) for src, rows in sorted(by_source.items())},
        },
        "legacy_carryover": _stats_bundle(legacy),
        "guard_counts": dict(st.guard_counts),
    }
    _DAILY_ROLLUP_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _DAILY_ROLLUP_PATH.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(summary) + "\n")
    st.guard_counts[flag_key] = 1
    _save_state(st)
    log.info("[ASYM_GUARD] daily summary %s", summary)
