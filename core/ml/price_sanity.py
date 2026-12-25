"""
Quality-based market price validation — low absolute IDR price is never a reject by itself.
"""

from __future__ import annotations

import logging
import math
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _major_min_quote(base: str) -> float | None:
    """
    Optional price floor for high-ticket majors — detects bad feed data.
    Exchange-aware: Bybit values in USDT, Indodax values in IDR.
    """
    raw = str(
        getattr(config, "PRICE_SANITY_MAJOR_MIN_QUOTE", "")
        or getattr(config, "PRICE_SANITY_MAJOR_MIN_IDR", "")
        or ""
    ).strip()
    if not raw:
        _is_bybit = True
        if _is_bybit:
            # USDT floors — detect feed corruption (e.g. BTC showing as $5)
            defaults = {
                "BTC": 5_000.0,    # USDT — BTC below $5k = bad feed
                "ETH": 200.0,      # USDT — ETH below $200 = bad feed
                "BNB": 20.0,       # USDT — BNB below $20 = bad feed
                "SOL": 5.0,        # USDT — SOL below $5 = bad feed
            }
        else:
            # IDR floors — Indodax
            defaults = {
                "BTC": 500_000.0,
                "ETH": 50_000.0,
                "BNB": 50_000.0,
                "SOL": 10_000.0,
            }
        return defaults.get(base.upper())
    out: dict[str, float] = {}
    for part in raw.replace(";", ",").split(","):
        if ":" not in part:
            continue
        b, v = part.split(":", 1)
        b = b.strip().upper()
        try:
            out[b] = float(v.strip())
        except ValueError:
            continue
    return out.get(base.upper())


def is_invalid_market_price(
    price: float,
    *,
    pair: str = "",
    bid: float = 0.0,
    ask: float = 0.0,
    tick_ts: float = 0.0,
    now_ts: float | None = None,
    previous_price: float | None = None,
    spread_pct: float | None = None,
    synthetic_flag: bool = False,
) -> tuple[bool, str]:
    """
    Return (invalid, reason). ``invalid`` True means reject the tick.

    Low price alone (PENGU 161, AURA 286) is always valid when finite and > 0.
    """
    if synthetic_flag:
        return True, "synthetic_flag"
    px = _f(price)
    if px <= 0:
        return True, "non_positive"
    if not math.isfinite(px):
        return True, "non_finite"

    now = float(now_ts if now_ts is not None else time.time())
    if tick_ts > 0:
        age_ms = max(0.0, (now - tick_ts) * 1000.0)
        max_age = float(getattr(config, "PRICE_SANITY_MAX_TICK_AGE_S", 120) or 120) * 1000.0
        if age_ms > max_age:
            return True, f"stale_tick age_ms={age_ms:.0f}"

    sp = spread_pct
    if sp is None and bid > 0 and ask > 0:
        mid = (bid + ask) / 2.0
        sp = abs(ask - bid) / max(mid, 1e-12) * 100.0
    if sp is not None:
        max_sp = float(getattr(config, "PRICE_SANITY_MAX_SPREAD_PCT", 15.0) or 15.0)
        if _f(sp) > max_sp:
            return True, f"spread_insane pct={_f(sp):.2f}"

    if previous_price is not None and _f(previous_price) > 0:
        prev = _f(previous_price)
        jump = abs(px - prev) / prev
        max_jump = float(getattr(config, "PRICE_SANITY_MAX_JUMP_FRAC", 0.45) or 0.45)
        if jump > max_jump:
            return True, f"impossible_jump frac={jump:.3f}"

    p = str(pair or "").upper()
    if "/" in p:
        base = p.split("/", 1)[0].strip()
        major_min = _major_min_quote(base)
        if major_min is not None and px < major_min:
            return True, f"major_feed_scale base={base} px={px:.4g} min={major_min:.0f}"

    return False, "ok"


def log_price_sanity_ok(
    *,
    pair: str,
    price: float,
    spread_pct: float = 0.0,
    tick_age_ms: float = 0.0,
) -> None:
    log.info(
        "[PRICE_SANITY_OK] pair=%s price=%s spread_pct=%.4f tick_age_ms=%.0f",
        pair,
        price,
        spread_pct,
        tick_age_ms,
    )


def log_price_sanity_reject(*, pair: str, reason: str, price: float) -> None:
    log.warning(
        "[PRICE_SANITY_REJECT] pair=%s reason=%s price=%s",
        pair,
        reason,
        price,
    )
