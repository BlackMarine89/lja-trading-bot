"""Detect market events from incremental indicator snapshots."""

from __future__ import annotations

import logging
import time
from typing import Any

import config

from core.events.event_object import MarketEvent
from core.events.event_taxonomy import (
    ADX_ACCELERATION,
    ATR_EXPANSION,
    BREAKOUT,
    EMA_SEPARATION_EXPANSION,
    MOMENTUM_ACCELERATION,
    SPREAD_COLLAPSE,
    TICKER_MOMENTUM_SURGE,
    TREND_FLIP,
    VOLATILITY_REGIME_CHANGE,
    VOLUME_SPIKE,
)
from core.events.indicator_buffer import IndicatorSnapshot

log = logging.getLogger(__name__)


def _session_label() -> str:
    try:
        import datetime as _dt

        h = _dt.datetime.utcnow().hour
        if 0 <= h < 8:
            return "ASIA"
        if 8 <= h < 14:
            return "EU"
        if 14 <= h < 22:
            return "US"
        return "OFF"
    except Exception:
        return "OFF"


class EventDetector:
    """Pure detection — no I/O."""

    def detect(
        self,
        pair: str,
        snap: IndicatorSnapshot,
        *,
        btc_bias: str = "neutral",
        regime: str = "",
    ) -> list[MarketEvent]:
        events: list[MarketEvent] = []
        now = time.time()
        session = _session_label()

        if snap.ema_sep_delta >= 0.12 and snap.ema_sep_pct >= 0.25:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=EMA_SEPARATION_EXPANSION,
                    strength=min(1.0, snap.ema_sep_delta / 0.35),
                    confidence=0.72,
                    expected_edge=min(0.85, 0.45 + snap.ema_sep_pct * 0.08),
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"ema_sep_pct": snap.ema_sep_pct, "delta": snap.ema_sep_delta},
                )
            )

        if snap.roc_short > 0 and snap.roc_long > 0 and snap.roc_short > snap.roc_long * 1.8:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=MOMENTUM_ACCELERATION,
                    strength=min(1.0, snap.roc_short / 2.5),
                    confidence=0.68,
                    expected_edge=min(0.80, 0.40 + snap.roc_short * 0.05),
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"roc_short": snap.roc_short, "roc_long": snap.roc_long},
                )
            )

        if snap.adx_delta >= 3.0 and snap.adx >= 18:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=ADX_ACCELERATION,
                    strength=min(1.0, snap.adx_delta / 8.0),
                    confidence=0.65,
                    expected_edge=0.55,
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"adx": snap.adx, "adx_delta": snap.adx_delta},
                )
            )

        if snap.ema_fast > snap.ema_slow and snap.ema_sep_pct < 0.05 and snap.roc_short > 0.8:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=TREND_FLIP,
                    strength=0.75,
                    confidence=0.60,
                    expected_edge=0.65,
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"ema_fast": snap.ema_fast, "ema_slow": snap.ema_slow},
                )
            )

        if snap.atr_ratio >= 1.45 and snap.atr_pct >= 0.8:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=ATR_EXPANSION,
                    strength=min(1.0, (snap.atr_ratio - 1.0) / 1.2),
                    confidence=0.62,
                    expected_edge=0.58,
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"atr_pct": snap.atr_pct, "atr_ratio": snap.atr_ratio},
                )
            )

        if snap.atr_pct >= 2.5 and snap.atr_ratio >= 1.25:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=VOLATILITY_REGIME_CHANGE,
                    strength=min(1.0, snap.atr_pct / 5.0),
                    confidence=0.58,
                    expected_edge=0.52,
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"atr_pct": snap.atr_pct},
                )
            )

        min_vol = float(getattr(config, "EVENT_MIN_VOLUME_SPIKE_RATIO", 2.2) or 2.2)
        if snap.vol_ratio >= min_vol:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=VOLUME_SPIKE,
                    strength=min(1.0, snap.vol_ratio / 4.0),
                    confidence=0.70,
                    expected_edge=min(0.78, 0.42 + snap.vol_ratio * 0.06),
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"vol_ratio": snap.vol_ratio},
                )
            )

        if snap.last_close > snap.breakout_high > 0 and snap.vol_ratio >= 1.2:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=BREAKOUT,
                    strength=min(1.0, 0.55 + snap.vol_ratio * 0.12),
                    confidence=0.74,
                    expected_edge=min(0.88, 0.50 + snap.vol_ratio * 0.08),
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={
                        "close": snap.last_close,
                        "breakout_high": snap.breakout_high,
                        "vol_ratio": snap.vol_ratio,
                    },
                )
            )

        min_pct = float(getattr(config, "EVENT_TICKER_SURGE_MIN_PCT", 1.2) or 1.2)
        if snap.pct_change_24h >= min_pct:
            events.append(
                MarketEvent(
                    timestamp=now,
                    pair=pair,
                    event_type=TICKER_MOMENTUM_SURGE,
                    strength=min(1.0, snap.pct_change_24h / 5.0),
                    confidence=0.55,
                    expected_edge=min(0.70, 0.35 + snap.pct_change_24h * 0.04),
                    market_regime=regime,
                    session=session,
                    btc_bias=btc_bias,
                    metadata={"pct_change_24h": snap.pct_change_24h},
                )
            )

        for ev in events:
            ev.compute_priority()
            ev.lifecycle_state = "observed"
        return events
