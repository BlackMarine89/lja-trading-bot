"""
Feature vectors for shadow ML — uses MTM row + optional Position (no live side effects).
"""

from __future__ import annotations

import math
import re
import time
from typing import Any


def _f(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def parse_dist_to_tp_pct(dist_label: str) -> float | None:
    """Parse ``'3.2%'`` or ``'>100%'`` from MTM ``dist_to_tp``."""
    s = (dist_label or "").strip()
    if not s or s == "—" or s == "AT/TP":
        return None
    m = re.search(r"([\d.]+)\s*%", s)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def extract_features(
    pos_row: dict[str, Any],
    pos_obj: Any | None,
    *,
    btc_bias: str,
    rsi: float | None = None,
    ema_slope: float | None = None,
    candle_accel: float | None = None,
    spread_pct: float | None = None,
) -> dict[str, Any]:
    """
    Build a JSON-serializable feature dict.

    ``rsi`` / ``ema_slope`` / ``candle_accel`` may be None when OHLCV fetch is disabled.
    """
    dist_lbl = str(pos_row.get("dist_to_tp") or "")
    dtp = parse_dist_to_tp_pct(dist_lbl)
    upnl = _f(pos_row.get("unrealized_pnl_pct"))
    peak = _f(pos_row.get("peak_profit_pct"))
    if pos_obj is not None:
        peak = max(peak, _f(getattr(pos_obj, "peak_profit_pct", 0)))

    entry = _f(pos_row.get("entry"))
    cur = _f(pos_row.get("current_price"))
    tp = _f(pos_row.get("take_profit"))
    sl = _f(pos_row.get("stop_loss"))
    atr = _f(getattr(pos_obj, "atr", 0)) if pos_obj is not None else 0.0
    vol_ratio = _f(getattr(pos_obj, "vol_ratio", 1.0)) if pos_obj is not None else 1.0
    cq = _f(getattr(pos_obj, "continuation_quality", 0.0)) if pos_obj is not None else 0.0
    dur = _f(pos_row.get("duration_minutes"))

    dist_sl_pct: float | None = None
    if entry > 0 and sl > 0 and cur > 0:
        d_long = str(pos_row.get("direction", "long")).lower() != "short"
        if d_long:
            dist_sl_pct = max(0.0, (cur - sl) / entry * 100.0)
        else:
            dist_sl_pct = max(0.0, (sl - cur) / entry * 100.0)

    mom = cq
    if pos_obj is not None:
        mom = max(mom, _f(getattr(pos_obj, "final_score", 0)))

    return {
        "ts": time.time(),
        "pair": str(pos_row.get("pair") or ""),
        "rsi": None if rsi is None else round(_f(rsi), 2),
        "ema_slope": None if ema_slope is None else round(_f(ema_slope), 6),
        "atr": round(atr, 8),
        "atr_pct_of_price": round(atr / max(cur, 1e-12) * 100.0, 4) if cur > 0 else 0.0,
        "volume_expansion": round(max(0.0, vol_ratio - 1.0), 4),
        "dist_to_tp_pct": None if dtp is None else round(dtp, 4),
        "dist_to_sl_pct": None if dist_sl_pct is None else round(dist_sl_pct, 4),
        "unrealized_pnl_pct": round(upnl, 4),
        "peak_pnl_pct": round(peak, 4),
        "hold_minutes": round(dur, 2),
        "btc_bias": str(btc_bias or "neutral"),
        "spread_pct": None if spread_pct is None else round(_f(spread_pct), 4),
        "volatility_regime": "HIGH" if vol_ratio >= 1.25 else ("LOW" if vol_ratio <= 0.8 else "NORMAL"),
        "candle_acceleration": None if candle_accel is None else round(_f(candle_accel), 6),
        "momentum_score": round(mom, 4),
        "continuation_quality": round(cq, 4),
        "trail_phase": str(pos_row.get("trail_phase") or ""),
        "lifecycle": str(pos_row.get("lifecycle") or ""),
        "heat_zone": str(pos_row.get("heat_zone") or ""),
    }
