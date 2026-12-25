"""Lightweight rolling OHLCV buffer for incremental event detection."""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


@dataclass
class Bar:
    ts: float
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class IndicatorSnapshot:
    ema_fast: float = 0.0
    ema_slow: float = 0.0
    ema_sep_pct: float = 0.0
    ema_sep_delta: float = 0.0
    atr_pct: float = 0.0
    atr_ratio: float = 1.0
    adx: float = 0.0
    adx_delta: float = 0.0
    rsi: float = 50.0
    vol_ratio: float = 1.0
    roc_short: float = 0.0
    roc_long: float = 0.0
    breakout_high: float = 0.0
    last_close: float = 0.0
    spread_pct: float = 0.0
    pct_change_24h: float = 0.0


@dataclass
class PairIndicatorBuffer:
    pair: str
    max_bars: int = 120
    bars: deque[Bar] = field(default_factory=deque)
    _prev_ema_sep: float = 0.0
    _prev_adx: float = 0.0
    _prev_atr_pct: float = 0.0
    _prev_spread: float = 0.0
    last_ticker_ts: float = 0.0
    last_bar_ts: float = 0.0

    def append_bar(
        self,
        *,
        ts: float | None = None,
        open_: float,
        high: float,
        low: float,
        close: float,
        volume: float,
    ) -> None:
        bar = Bar(
            ts=float(ts or time.time()),
            open=_f(open_),
            high=_f(high),
            low=_f(low),
            close=_f(close),
            volume=_f(volume),
        )
        if self.bars and abs(self.bars[-1].ts - bar.ts) < 0.5:
            self.bars[-1] = bar
        else:
            self.bars.append(bar)
        while len(self.bars) > self.max_bars:
            self.bars.popleft()
        self.last_bar_ts = bar.ts

    def update_ticker(
        self,
        *,
        last: float,
        bid: float,
        ask: float,
        pct_change: float = 0.0,
        volume: float = 0.0,
    ) -> None:
        last_f = _f(last)
        bid_f = _f(bid)
        ask_f = _f(ask)
        spread = (ask_f - bid_f) / last_f if last_f > 0 and ask_f >= bid_f > 0 else 0.0
        self._prev_spread = spread if spread > 0 else self._prev_spread
        self.pct_change_24h = _f(pct_change)
        self.last_ticker_ts = time.time()
        if self.bars:
            b = self.bars[-1]
            b.close = last_f
            b.high = max(b.high, last_f)
            b.low = min(b.low, last_f) if b.low > 0 else last_f
            if volume > 0:
                b.volume = volume

    @staticmethod
    def _ema(values: list[float], period: int) -> float:
        if not values:
            return 0.0
        if len(values) < period:
            return sum(values) / len(values)
        k = 2.0 / (period + 1)
        ema = values[0]
        for v in values[1:]:
            ema = v * k + ema * (1 - k)
        return ema

    @staticmethod
    def _atr_pct(bars: list[Bar], period: int = 14) -> float:
        if len(bars) < 2:
            return 0.0
        trs: list[float] = []
        for i in range(1, len(bars)):
            h, l, pc = bars[i].high, bars[i].low, bars[i - 1].close
            tr = max(h - l, abs(h - pc), abs(l - pc))
            trs.append(tr)
        if not trs:
            return 0.0
        atr = sum(trs[-period:]) / min(period, len(trs))
        close = bars[-1].close
        return (atr / close * 100.0) if close > 0 else 0.0

    @staticmethod
    def _adx_approx(bars: list[Bar], period: int = 14) -> float:
        if len(bars) < period + 2:
            return 0.0
        plus_dm: list[float] = []
        minus_dm: list[float] = []
        tr_list: list[float] = []
        for i in range(1, len(bars)):
            up = bars[i].high - bars[i - 1].high
            down = bars[i - 1].low - bars[i].low
            plus_dm.append(up if up > down and up > 0 else 0.0)
            minus_dm.append(down if down > up and down > 0 else 0.0)
            h, l, pc = bars[i].high, bars[i].low, bars[i - 1].close
            tr_list.append(max(h - l, abs(h - pc), abs(l - pc)))
        n = min(period, len(tr_list))
        tr_s = sum(tr_list[-n:]) or 1e-9
        plus = sum(plus_dm[-n:]) / tr_s * 100
        minus = sum(minus_dm[-n:]) / tr_s * 100
        dx = abs(plus - minus) / max(plus + minus, 1e-9) * 100
        return min(100.0, dx * 1.2)

    def snapshot(self) -> IndicatorSnapshot:
        bars = list(self.bars)
        if not bars:
            return IndicatorSnapshot(spread_pct=self._prev_spread, pct_change_24h=self.pct_change_24h)
        closes = [b.close for b in bars]
        ema_fast = self._ema(closes, 20)
        ema_slow = self._ema(closes, 50)
        last = closes[-1]
        ema_sep = abs(ema_fast - ema_slow) / last * 100.0 if last > 0 else 0.0
        ema_delta = ema_sep - self._prev_ema_sep
        self._prev_ema_sep = ema_sep

        atr_pct = self._atr_pct(bars)
        atr_ratio = atr_pct / self._prev_atr_pct if self._prev_atr_pct > 1e-9 else 1.0
        self._prev_atr_pct = atr_pct if atr_pct > 0 else self._prev_atr_pct

        adx = self._adx_approx(bars)
        adx_delta = adx - self._prev_adx
        self._prev_adx = adx

        vols = [b.volume for b in bars if b.volume > 0]
        vol_avg = sum(vols[-20:]) / min(20, len(vols)) if vols else 0.0
        vol_ratio = (vols[-1] / vol_avg) if vol_avg > 0 and vols else 1.0

        roc_short = 0.0
        roc_long = 0.0
        if len(closes) >= 4 and closes[-4] > 0:
            roc_short = (closes[-1] - closes[-4]) / closes[-4] * 100.0
        if len(closes) >= 13 and closes[-13] > 0:
            roc_long = (closes[-1] - closes[-13]) / closes[-13] * 100.0

        window = closes[-21:-1] if len(closes) > 21 else closes[:-1]
        breakout_high = max(window) if window else last

        return IndicatorSnapshot(
            ema_fast=ema_fast,
            ema_slow=ema_slow,
            ema_sep_pct=ema_sep,
            ema_sep_delta=ema_delta,
            atr_pct=atr_pct,
            atr_ratio=atr_ratio,
            adx=adx,
            adx_delta=adx_delta,
            vol_ratio=vol_ratio,
            roc_short=roc_short,
            roc_long=roc_long,
            breakout_high=breakout_high,
            last_close=last,
            spread_pct=self._prev_spread,
            pct_change_24h=self.pct_change_24h,
        )
