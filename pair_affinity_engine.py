"""
Pair Affinity Engine — pair character → strategy affinity routing.

Sits between regime detection and strategy selection.  Learns per (symbol, strategy)
outcomes via EWMA and persists to data/pair_affinity_memory.json.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

import config
from experiment_config import EXPERIMENT_CONFIG
from core.risk.trend_strategy_gate import (
    filter_trend_strategy_candidates,
    is_trend_strategy_blocked,
)

log = logging.getLogger(__name__)

_ROOT = os.path.abspath(os.path.dirname(__file__))
_MEMORY_PATH = os.path.join(_ROOT, "data", "pair_affinity_memory.json")
_PHASE_STATE_PATH = os.path.join(_ROOT, "data", "experiment_phase_state.json")

STRATEGIES = ("TREND", "EARLY_MOMENTUM", "CONSENSUS_CONT", "MEAN_REV", "BREAKOUT")
PAIR_TYPES = ("TRENDING_CLEAN", "VOLATILE_MEME", "CHOPPY_LOW", "HIGH_VOL_BREAK", "UNKNOWN")

AFFINITY_MATRIX: dict[str, dict[str, dict[str, Any]]] = {
    "TRENDING_CLEAN": {
        "TREND": {"allowed": True, "boost": 0.10},
        "EARLY_MOMENTUM": {"allowed": True, "boost": 0.05},
        "CONSENSUS_CONT": {"allowed": True, "boost": 0.00},
        "MEAN_REV": {"allowed": False, "boost": 0.00},
        "BREAKOUT": {"allowed": False, "boost": 0.00},
    },
    "VOLATILE_MEME": {
        "TREND": {"allowed": True, "boost": 0.00},
        "EARLY_MOMENTUM": {"allowed": True, "boost": -0.05},
        "CONSENSUS_CONT": {"allowed": False, "boost": 0.00},
        "MEAN_REV": {"allowed": False, "boost": 0.00},
        "BREAKOUT": {"allowed": False, "boost": 0.00},
    },
    "CHOPPY_LOW": {
        "TREND": {"allowed": False, "boost": 0.00},
        "EARLY_MOMENTUM": {"allowed": False, "boost": 0.00},
        "CONSENSUS_CONT": {"allowed": False, "boost": 0.00},
        "MEAN_REV": {"allowed": True, "boost": 0.10},
        "BREAKOUT": {"allowed": False, "boost": 0.00},
    },
    "HIGH_VOL_BREAK": {
        "TREND": {"allowed": True, "boost": -0.05},
        "EARLY_MOMENTUM": {"allowed": True, "boost": 0.05},
        "CONSENSUS_CONT": {"allowed": True, "boost": 0.00},
        "MEAN_REV": {"allowed": False, "boost": 0.00},
        "BREAKOUT": {"allowed": True, "boost": 0.15},
    },
    "UNKNOWN": {
        "TREND": {"allowed": True, "boost": 0.00},
        "EARLY_MOMENTUM": {"allowed": False, "boost": 0.00},
        "CONSENSUS_CONT": {"allowed": True, "boost": 0.00},
        "MEAN_REV": {"allowed": False, "boost": 0.00},
        "BREAKOUT": {"allowed": False, "boost": 0.00},
    },
}

_EWMA_ALPHA = 0.2


def get_regime_candidate_strategies(regime: str) -> list[str]:
    """Map regime label to candidate strategies (existing flat routing)."""
    r = str(regime or "UNKNOWN").upper()
    if r in ("TRENDING", "TRENDING_VOLATILE"):
        base = ["TREND", "EARLY_MOMENTUM", "CONSENSUS_CONT"]
    elif r == "SIDEWAYS":
        base = ["MEAN_REV", "CONSENSUS_CONT"]
    elif r == "HIGH_VOLATILITY":
        base = ["BREAKOUT", "EARLY_MOMENTUM", "TREND"]
    else:
        base = ["TREND"]
    return filter_trend_strategy_candidates(base, r)


def _is_meme_asset(asset_class: str) -> bool:
    ac = str(asset_class or "").lower()
    return ac in ("meme_coin", "meme")


def _spread_decimal(orderbook: Any) -> float:
    """(ask - bid) / mid as decimal fraction."""
    if orderbook is None:
        return 0.0
    try:
        if hasattr(orderbook, "valid") and orderbook.valid:
            bid = float(orderbook.best_bid or 0)
            ask = float(orderbook.best_ask or 0)
            if bid > 0 and ask > bid:
                mid = (bid + ask) / 2.0
                return (ask - bid) / mid
            sp = float(getattr(orderbook, "spread_pct", 0) or 0)
            return sp / 100.0 if sp > 0 else 0.0
        if isinstance(orderbook, dict):
            bids = orderbook.get("bids") or []
            asks = orderbook.get("asks") or []
            if bids and asks:
                bid = float(bids[0][0])
                ask = float(asks[0][0])
                if bid > 0 and ask > bid:
                    mid = (bid + ask) / 2.0
                    return (ask - bid) / mid
    except Exception:
        pass
    return 0.0


def _atr_pct_last(df: pd.DataFrame | None) -> float:
    if df is None or len(df) < 2:
        return 0.0
    try:
        from core.analysis.regime_detector import _atr_series

        atr_s = _atr_series(df, 14)
        close = float(df["close"].iloc[-1])
        atr_v = float(atr_s.iloc[-1])
        if close > 0 and atr_v > 0:
            return atr_v / close
    except Exception:
        try:
            if "atr" in df.columns:
                close = float(df["close"].iloc[-1])
                atr_v = float(df["atr"].iloc[-1])
                if close > 0 and atr_v > 0:
                    return atr_v / close
        except Exception:
            pass
    return 0.0


def _vol_ratio_1h(df_1h: pd.DataFrame | None) -> float:
    if df_1h is None or len(df_1h) < 3:
        return 1.0
    try:
        if "volume" not in df_1h.columns:
            return 1.0
        vol_now = float(df_1h["volume"].iloc[-1])
        if len(df_1h) > 21:
            vol_avg = float(df_1h["volume"].iloc[-21:-1].mean())
        else:
            vol_avg = float(df_1h["volume"].iloc[:-1].mean()) if len(df_1h) > 1 else vol_now
        return vol_now / max(vol_avg, 1e-9)
    except Exception:
        return 1.0


def _adx_4h(df_4h: pd.DataFrame | None) -> float:
    if df_4h is None or len(df_4h) < 20:
        return 0.0
    try:
        from core.analysis.regime_detector import detect_regime_detail

        rd = detect_regime_detail(df_4h)
        return float(rd.adx or 0)
    except Exception:
        return 0.0


def _paper_gate_blocks(strategy: str) -> bool:
    s = str(strategy or "").upper()
    if s == "MEAN_REV" and not bool(getattr(config, "MEAN_REV_LIVE_ENABLED", False)):
        return True
    if s == "BREAKOUT" and not bool(getattr(config, "BREAKOUT_LIVE_ENABLED", False)):
        return True
    return False


@dataclass
class AffinityRouteResult:
    selected_strategy: str = "TREND"
    pair_type: str = "UNKNOWN"
    allowed_strategies: list[tuple[str, float]] = field(default_factory=list)
    affinity_active: bool = False
    phase: str = "OFF"


class PairAffinityEngine:
    """Pair character classifier + affinity matrix + EWMA outcome memory."""

    def __init__(self) -> None:
        self.outcome_memory: dict[tuple[str, str], dict[str, Any]] = {}
        self._character_cache: dict[str, tuple[int, str]] = {}
        self._cycle_id: int = -1
        self._load_memory()
        self._load_phase_state()

    # ── persistence ───────────────────────────────────────────────────

    def _load_memory(self) -> None:
        if not os.path.isfile(_MEMORY_PATH):
            return
        try:
            with open(_MEMORY_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                return
            out: dict[tuple[str, str], dict[str, Any]] = {}
            for key, val in raw.items():
                if not isinstance(val, dict):
                    continue
                parts = str(key).split("|", 1)
                if len(parts) != 2:
                    continue
                out[(parts[0], parts[1])] = val
            self.outcome_memory = out
        except Exception as exc:
            log.warning("[AFFINITY] corrupt pair_affinity_memory.json — starting fresh: %s", exc)
            self.outcome_memory = {}

    def _save_memory(self) -> None:
        try:
            os.makedirs(os.path.dirname(_MEMORY_PATH), exist_ok=True)
            serial = {
                f"{sym}|{strat}": stats
                for (sym, strat), stats in self.outcome_memory.items()
            }
            tmp = _MEMORY_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(serial, f, indent=2, default=str)
            os.replace(tmp, _MEMORY_PATH)
        except Exception as exc:
            log.warning("[AFFINITY] save memory failed: %s", exc)

    def _load_phase_state(self) -> None:
        self._phase_state: dict[str, Any] = {
            "phase": str(EXPERIMENT_CONFIG.get("phase", "OFF")),
            "phase_a_trades": 0,
            "phase_b_trades": 0,
            "trades_today": 0,
            "trades_today_date": "",
        }
        if not os.path.isfile(_PHASE_STATE_PATH):
            return
        try:
            with open(_PHASE_STATE_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self._phase_state.update(raw)
        except Exception as exc:
            log.warning("[EXPERIMENT] corrupt phase state — reset: %s", exc)

    def _save_phase_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(_PHASE_STATE_PATH), exist_ok=True)
            tmp = _PHASE_STATE_PATH + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self._phase_state, f, indent=2, default=str)
            os.replace(tmp, _PHASE_STATE_PATH)
        except Exception as exc:
            log.warning("[EXPERIMENT] save phase state failed: %s", exc)

    # ── cycle cache ───────────────────────────────────────────────────

    def begin_cycle(self, cycle_id: int) -> None:
        """Invalidate per-symbol character cache once per bot cycle."""
        if int(cycle_id) != self._cycle_id:
            self._character_cache.clear()
            self._cycle_id = int(cycle_id)

    # ── experiment phase ──────────────────────────────────────────────

    def effective_phase(self) -> str:
        cfg_phase = str(EXPERIMENT_CONFIG.get("phase", "OFF")).upper()
        if cfg_phase == "OFF":
            return "OFF"
        stored = str(self._phase_state.get("phase", cfg_phase) or cfg_phase).upper()
        if stored in ("A", "B"):
            return stored
        return cfg_phase if cfg_phase in ("A", "B") else "OFF"

    def record_phase_trade(self) -> str:
        """Increment phase trade counter; auto-advance A→B when limit hit."""
        import datetime

        today = datetime.date.today().isoformat()
        if self._phase_state.get("trades_today_date") != today:
            self._phase_state["trades_today_date"] = today
            self._phase_state["trades_today"] = 0
        self._phase_state["trades_today"] = int(self._phase_state.get("trades_today", 0) or 0) + 1

        phase = self.effective_phase()
        if phase == "A":
            n = int(self._phase_state.get("phase_a_trades", 0) or 0) + 1
            self._phase_state["phase_a_trades"] = n
            limit = int(EXPERIMENT_CONFIG.get("phase_a_trade_limit", 50) or 50)
            if n >= limit:
                self._phase_state["phase"] = "B"
                log.warning(
                    "[EXPERIMENT] Phase A limit %s reached — auto-switching to Phase B",
                    limit,
                )
                phase = "B"
        elif phase == "B":
            n = int(self._phase_state.get("phase_b_trades", 0) or 0) + 1
            self._phase_state["phase_b_trades"] = n
        self._save_phase_state()
        return phase

    def max_trades_per_day_reached(self) -> bool:
        """Deprecated — daily experiment cap removed; always allows entries."""
        return False

    # ── classification ────────────────────────────────────────────────

    def classify_pair_character(
        self,
        symbol: str,
        df_1h: pd.DataFrame | None,
        df_4h: pd.DataFrame | None,
        orderbook: Any,
    ) -> str:
        sym = str(symbol or "").strip()
        if sym and self._cycle_id >= 0:
            cached = self._character_cache.get(sym)
            if cached and cached[0] == self._cycle_id:
                return cached[1]

        try:
            from core.analysis.asset_classifier import MEME_COIN, classify_pair

            aci = classify_pair(sym)
            asset_class = str(aci.asset_class or "")
        except Exception:
            asset_class = ""

        adx_4h = _adx_4h(df_4h)
        atr_pct_4h = _atr_pct_last(df_4h)
        atr_pct_1h = _atr_pct_last(df_1h)
        vol_ratio_1h = _vol_ratio_1h(df_1h)
        spread_pct = _spread_decimal(orderbook)

        if _is_meme_asset(asset_class) or (atr_pct_1h > 0.018 and vol_ratio_1h > 2.5):
            result = "VOLATILE_MEME"
        elif adx_4h > 25 and atr_pct_4h < 0.022 and spread_pct < 0.003:
            result = "TRENDING_CLEAN"
        elif adx_4h > 30 and atr_pct_1h > 0.015 and vol_ratio_1h > 3.0:
            result = "HIGH_VOL_BREAK"
        elif adx_4h < 20 and atr_pct_4h < 0.015:
            result = "CHOPPY_LOW"
        else:
            result = "UNKNOWN"

        if sym and self._cycle_id >= 0:
            self._character_cache[sym] = (self._cycle_id, result)
        return result

    # ── affinity matrix ───────────────────────────────────────────────

    def get_affinity(self, pair_type: str, strategy: str) -> dict[str, Any]:
        pt = str(pair_type or "UNKNOWN").upper()
        if pt not in AFFINITY_MATRIX:
            pt = "UNKNOWN"
        st = str(strategy or "").upper()
        base = dict(AFFINITY_MATRIX[pt].get(st, {"allowed": False, "boost": 0.0}))
        allowed = bool(base.get("allowed", False))
        if _paper_gate_blocks(st):
            allowed = False
        return {
            "allowed": allowed,
            "base_boost": float(base.get("boost", 0.0) or 0.0),
            "dynamic_boost": 0.0,
        }

    def get_affinity_for_symbol(
        self, pair_type: str, strategy: str, symbol: str
    ) -> dict[str, Any]:
        entry = self.get_affinity(pair_type, strategy)
        entry["dynamic_boost"] = self._compute_dynamic_boost(symbol, strategy)
        entry["allowed"] = bool(entry["allowed"])
        if _paper_gate_blocks(strategy):
            entry["allowed"] = False
        eff = entry["base_boost"] + entry["dynamic_boost"]
        entry["effective_boost"] = eff
        return entry

    def _compute_dynamic_boost(self, symbol: str, strategy: str) -> float:
        key = (str(symbol or "").strip(), str(strategy or "").upper())
        stats = self.outcome_memory.get(key)
        if not stats or int(stats.get("n_trades", 0) or 0) < 5:
            return 0.0
        wr = float(stats.get("wr_ewma", 0.5) or 0.5)
        sl_r = float(stats.get("sl_rate_ewma", 0.0) or 0.0)
        if wr >= 0.65 and sl_r < 0.20:
            return 0.10
        if wr < 0.40 or sl_r > 0.40:
            return -0.15
        return 0.0

    # ── outcome memory ────────────────────────────────────────────────

    def record_outcome(
        self,
        symbol: str,
        strategy: str,
        pnl_pct: float,
        was_sl: bool,
    ) -> None:
        sym = str(symbol or "").strip()
        strat = str(strategy or "UNKNOWN").upper()
        if not sym or not strat:
            return
        key = (sym, strat)
        prev = self.outcome_memory.get(key, {})
        n = int(prev.get("n_trades", 0) or 0) + 1
        won = float(pnl_pct) > 0
        wr_prev = float(prev.get("wr_ewma", 0.5) or 0.5)
        sl_prev = float(prev.get("sl_rate_ewma", 0.0) or 0.0)
        wr_ewma = (1 - _EWMA_ALPHA) * wr_prev + _EWMA_ALPHA * (1.0 if won else 0.0)
        sl_ewma = (1 - _EWMA_ALPHA) * sl_prev + _EWMA_ALPHA * (1.0 if was_sl else 0.0)
        self.outcome_memory[key] = {
            "wr_ewma": wr_ewma,
            "sl_rate_ewma": sl_ewma,
            "n_trades": n,
        }
        self._save_memory()

    # ── strategy routing ──────────────────────────────────────────────

    def is_strategy_allowed(
        self,
        symbol: str,
        strategy: str,
        pair_type: str,
        *,
        phase: str | None = None,
    ) -> tuple[bool, float, str]:
        """Return (allowed, effective_boost, pair_type)."""
        ph = str(phase or self.effective_phase()).upper()
        st = str(strategy or "").upper()

        if ph == "A":
            if st != "TREND":
                log.info(
                    "[AFFINITY_BLOCK] %s %s blocked — pair_type=%s (EXPERIMENT_A TREND-only)",
                    symbol,
                    st,
                    pair_type,
                )
                return False, 0.0, pair_type
            return True, 0.0, pair_type

        if ph == "OFF":
            return True, 0.0, pair_type

        if ph == "B" and st == "CONSENSUS_CONT":
            blocked_types = list(
                EXPERIMENT_CONFIG.get("consensus_cont_blocked_types") or []
            )
            if pair_type in blocked_types:
                log.info(
                    "[AFFINITY_BLOCK] %s %s blocked — pair_type=%s (consensus_cont_blocked_types)",
                    symbol,
                    st,
                    pair_type,
                )
                return False, 0.0, pair_type
            allowed_types = list(
                EXPERIMENT_CONFIG.get("consensus_cont_allowed_types")
                or ["TRENDING_CLEAN"]
            )
            if allowed_types and pair_type not in allowed_types:
                log.info(
                    "[AFFINITY_BLOCK] %s %s blocked — pair_type=%s (consensus_cont_allowed=%s)",
                    symbol,
                    st,
                    pair_type,
                    ",".join(allowed_types),
                )
                return False, 0.0, pair_type

        entry = self.get_affinity_for_symbol(pair_type, st, symbol)
        if not entry["allowed"]:
            log.info(
                "[AFFINITY_BLOCK] %s %s blocked — pair_type=%s",
                symbol,
                st,
                pair_type,
            )
            return False, float(entry.get("effective_boost", 0.0) or 0.0), pair_type

        eff = float(entry.get("effective_boost", 0.0) or 0.0)
        if eff != 0.0:
            log.info(
                "[AFFINITY_BOOST] %s %s boost=%+.2f",
                symbol,
                st,
                eff,
            )
        return True, eff, pair_type

    def route_strategy(
        self,
        symbol: str,
        regime: str,
        df_1h: pd.DataFrame | None,
        df_4h: pd.DataFrame | None,
        orderbook: Any,
    ) -> AffinityRouteResult:
        """
        Select strategy via affinity gate.  Returns affinity_active=False when phase=OFF
        (caller should use legacy regime routing).
        """
        phase = self.effective_phase()
        pair_type = self.classify_pair_character(symbol, df_1h, df_4h, orderbook)

        if phase == "OFF":
            return AffinityRouteResult(
                selected_strategy="",
                pair_type=pair_type,
                affinity_active=False,
                phase=phase,
            )

        if phase == "A":
            if is_trend_strategy_blocked(regime):
                log.debug(
                    "[AFFINITY] %s phase=A → TREND blocked for regime=%s",
                    symbol,
                    regime,
                )
                return AffinityRouteResult(
                    selected_strategy="",
                    pair_type=pair_type,
                    affinity_active=False,
                    phase=phase,
                )
            log.debug(
                "[AFFINITY] %s phase=A → forced TREND (pair_type=%s)",
                symbol,
                pair_type,
            )
            return AffinityRouteResult(
                selected_strategy="TREND",
                pair_type=pair_type,
                allowed_strategies=[("TREND", 0.0)],
                affinity_active=True,
                phase=phase,
            )

        candidates = get_regime_candidate_strategies(regime)
        allowed_strategies: list[tuple[str, float]] = []

        for strat in candidates:
            ok, eff_boost, _ = self.is_strategy_allowed(
                symbol, strat, pair_type, phase=phase
            )
            if not ok:
                log.debug(
                    "[AFFINITY] %s blocked %s (pair_type=%s)",
                    symbol,
                    strat,
                    pair_type,
                )
                continue
            allowed_strategies.append((strat, eff_boost))

        if not allowed_strategies:
            fallback = filter_trend_strategy_candidates(
                ["CONSENSUS_CONT", "EARLY_MOMENTUM", "TREND"],
                regime,
            )
            if fallback:
                log.warning(
                    "[AFFINITY] %s no allowed strategy → fallback %s (pair_type=%s)",
                    symbol,
                    fallback[0],
                    pair_type,
                )
                allowed_strategies = [(fallback[0], 0.0)]
            else:
                log.warning(
                    "[AFFINITY] %s no allowed strategy after TREND gate (pair_type=%s)",
                    symbol,
                    pair_type,
                )
                return AffinityRouteResult(
                    selected_strategy="",
                    pair_type=pair_type,
                    allowed_strategies=[],
                    affinity_active=True,
                    phase=phase,
                )

        selected = sorted(allowed_strategies, key=lambda x: x[1], reverse=True)[0][0]
        return AffinityRouteResult(
            selected_strategy=selected,
            pair_type=pair_type,
            allowed_strategies=allowed_strategies,
            affinity_active=True,
            phase=phase,
        )


_ENGINE: PairAffinityEngine | None = None


def get_affinity_engine() -> PairAffinityEngine:
    global _ENGINE
    if _ENGINE is None:
        _ENGINE = PairAffinityEngine()
    return _ENGINE
