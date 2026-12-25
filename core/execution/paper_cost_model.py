"""
Paper execution cost model — Bybit spot simulation (fee, slippage, spread).

Known gaps (not simulated):
  - Partial fills for large orders (see PAPER_LARGE_ORDER_THRESHOLD_USDT).
  - Execution latency / signal-to-fill delay (paper uses candle/monitor price at poll time).
  - Order-book depth beyond flat slippage/spread percentages.
"""

from __future__ import annotations

import logging
import time
import random
from typing import Any

import config

log = logging.getLogger(__name__)

_PARTIAL_FILL_NOTED = False


def _f(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def paper_costs_enabled() -> bool:
    return bool(getattr(config, "PAPER_EXECUTION_COSTS_ENABLED", True))


def _taker_rate() -> float:
    return _f(getattr(config, "PAPER_FEE_RATE_TAKER", 0.001), 0.001)


def _maker_rate() -> float:
    return _f(getattr(config, "PAPER_FEE_RATE_MAKER", 0.0008), 0.0008)


def _fee_rate(*, use_maker: bool) -> float:
    return _maker_rate() if use_maker else _taker_rate()


def _base_slippage_pct() -> float:
    return max(0.0, _f(getattr(config, "PAPER_SLIPPAGE_PCT", 0.0005), 0.0005))


def _illiquid_slippage_pct() -> float:
    return max(0.0, _f(getattr(config, "PAPER_SLIPPAGE_PCT_ILLIQUID", 0.002), 0.002))


def _spread_pct() -> float:
    return max(0.0, _f(getattr(config, "PAPER_SPREAD_PCT", 0.0002), 0.0002))


def resolve_slippage_pct(pair: str = "", ticker: dict[str, Any] | None = None) -> float:
    """Higher slippage when 24h quote volume is below threshold."""
    threshold = _f(getattr(config, "PAPER_LIQ_VOLUME_24H_USDT", 500_000.0), 500_000.0)
    if threshold > 0 and isinstance(ticker, dict):
        vol = _f(ticker.get("quoteVolume") or ticker.get("quote_volume") or 0)
        if vol <= 0:
            last = _f(ticker.get("last") or 0)
            base_vol = _f(ticker.get("volume") or ticker.get("baseVolume") or 0)
            vol = base_vol * last if last > 0 else 0.0
        if 0 < vol < threshold:
            return _illiquid_slippage_pct()
    return _base_slippage_pct()


# ── PATCH T-C (20 Sep 2026): slippage dari ORDERBOOK ────────────────────
_OB_SLIP_CACHE: dict = {}


def _slip_dari_orderbook(pair: str, notional: float) -> float | None:
    """Slippage nyata menembus orderbook untuk BELI sebesar notional.

    Fail-safe: error / data tidak cukup -> None (pemanggil pakai model lama).
    Cache TTL supaya tidak membebani API.
    """
    try:
        if not bool(getattr(config, "PAPER_SLIPPAGE_ORDERBOOK_ENABLED", True)):
            return None
        ttl = float(getattr(config, "PAPER_SLIPPAGE_OB_CACHE_TTL_S", 60) or 60)
        key = (str(pair), round(float(notional or 0), 2))
        now = time.time()
        hit = _OB_SLIP_CACHE.get(key)
        if hit and (now - hit[0]) < ttl:
            return hit[1]
        import data as _md
        ob = _md.fetch_orderbook(pair, depth=20)
        if not ob:
            return None
        bids = [(float(x[0]), float(x[1])) for x in (ob.get("bids") or [])]
        asks = [(float(x[0]), float(x[1])) for x in (ob.get("asks") or [])]
        if not bids or not asks:
            return None
        mid = (bids[0][0] + asks[0][0]) / 2
        sisa = float(notional or 0)
        if sisa <= 0 or mid <= 0:
            return None
        biaya = 0.0
        qty = 0.0
        for px, q in asks:
            nilai = px * q
            ambil = min(sisa, nilai)
            biaya += ambil
            qty += ambil / px
            sisa -= ambil
            if sisa <= 0:
                break
        if qty <= 0 or sisa > 0:
            return None
        slip = ((biaya / qty) - mid) / mid
        if slip < 0:
            return None
        _OB_SLIP_CACHE[key] = (now, slip)
        return slip
    except Exception:
        return None


def resolve_slippage_pct_pro(pair: str = "", ticker: dict | None = None,
                            notional: float = 0.0) -> float:
    """PATCH T-C: slippage = MAX(model lama, orderbook x faktor).

    Tidak pernah lebih optimis dari model lama. Orderbook gagal -> model lama.
    """
    lama = resolve_slippage_pct(pair, ticker)
    try:
        if not bool(getattr(config, "PAPER_SLIPPAGE_ORDERBOOK_ENABLED", True)):
            return lama
        ny = _slip_dari_orderbook(pair, notional)
        if ny is None:
            return lama
        faktor = float(getattr(config, "PAPER_SLIPPAGE_ORDERBOOK_FACTOR", 1.5) or 1.5)
        return max(lama, ny * faktor)
    except Exception:
        return lama


def apply_partial_fill_qty(requested_qty: float, order_usdt: float) -> float:
    """
    Optional partial fill for large orders. Returns filled qty.

    Known gap: disabled by default (PAPER_PARTIAL_FILL_ENABLED=0).
    """
    global _PARTIAL_FILL_NOTED
    enabled = bool(getattr(config, "PAPER_PARTIAL_FILL_ENABLED", False))
    threshold = _f(getattr(config, "PAPER_LARGE_ORDER_THRESHOLD_USDT", 1000.0), 1000.0)
    if not enabled:
        if order_usdt > threshold and not _PARTIAL_FILL_NOTED:
            _PARTIAL_FILL_NOTED = True
            log.info(
                "[PAPER COST] partial fill not simulated (known gap) — "
                "orders > %.0f USDT assumed 100%% fill",
                threshold,
            )
        return requested_qty
    if order_usdt <= threshold or requested_qty <= 0:
        return requested_qty
    lo = _f(getattr(config, "PAPER_PARTIAL_FILL_MIN_RATIO", 0.85), 0.85)
    hi = _f(getattr(config, "PAPER_PARTIAL_FILL_MAX_RATIO", 0.95), 0.95)
    ratio = random.uniform(min(lo, hi), max(lo, hi))
    return requested_qty * ratio


def paper_entry_fill(
    mid_price: float,
    qty: float,
    *,
    pair: str = "",
    ticker: dict[str, Any] | None = None,
    use_maker: bool = False,
) -> dict[str, float]:
    """
    Simulate buy fill: pay ask-side (spread) + adverse slippage.

    Returns effective price/qty and per-leg cost breakdown in quote.
    """
    mid = max(0.0, _f(mid_price))
    q = max(0.0, _f(qty))
    # PATCH T-C2: pakai MAX(model lama, slippage orderbook x faktor)
    slip = resolve_slippage_pct_pro(pair, ticker, mid * q)
    spread = _spread_pct()
    order_usdt = mid * q
    q = apply_partial_fill_qty(q, order_usdt)

    slipped = mid * (1.0 + slip)
    effective = slipped * (1.0 + spread)
    entry_notional = effective * q

    slip_cost = (slipped - mid) * q
    spread_cost = (effective - slipped) * q
    fee = entry_notional * _fee_rate(use_maker=use_maker)

    return {
        "mid_price": mid,
        "effective_price": effective,
        "qty": q,
        "entry_notional": entry_notional,
        "slippage_pct": slip,
        "spread_pct": spread,
        "slippage_cost_quote": round(slip_cost, 6),
        "spread_cost_quote": round(spread_cost, 6),
        "fee_entry_quote": round(fee, 6),
        "fee_rate": _fee_rate(use_maker=use_maker),
    }


def paper_exit_fill(
    mid_price: float,
    qty: float,
    *,
    pair: str = "",
    ticker: dict[str, Any] | None = None,
    use_maker: bool = False,
) -> dict[str, float]:
    """Simulate sell fill: receive bid-side (spread) minus adverse slippage."""
    mid = max(0.0, _f(mid_price))
    q = max(0.0, _f(qty))
    # PATCH T-C2: pakai MAX(model lama, slippage orderbook x faktor)
    slip = resolve_slippage_pct_pro(pair, ticker, mid * q)
    spread = _spread_pct()

    slipped = mid * (1.0 - slip)
    effective = slipped * (1.0 - spread)
    exit_notional = effective * q

    slip_cost = (mid - slipped) * q
    spread_cost = (slipped - effective) * q
    fee = exit_notional * _fee_rate(use_maker=use_maker)

    return {
        "mid_price": mid,
        "effective_price": effective,
        "qty": q,
        "exit_notional": exit_notional,
        "slippage_pct": slip,
        "spread_pct": spread,
        "slippage_cost_quote": round(slip_cost, 6),
        "spread_cost_quote": round(spread_cost, 6),
        "fee_exit_quote": round(fee, 6),
        "fee_rate": _fee_rate(use_maker=use_maker),
    }


def paper_close_economics(
    *,
    entry_mid: float,
    exit_mid: float,
    qty: float,
    pair: str = "",
    entry_ticker: dict[str, Any] | None = None,
    exit_ticker: dict[str, Any] | None = None,
    use_maker: bool = False,
    fee_entry_preset: float = 0.0,
    direction: str = "long",
    hold_s: float = 0.0,
) -> dict[str, float]:
    """
    Full round-trip paper economics for a closed position.

    ``entry_mid`` / ``exit_mid`` are monitor prices (last/mid at poll time).
    Paper mode does not use realtime tick at signal fire — inherent latency gap.
    """
    if str(direction or "long").strip().lower() == "short":
        return _short_close_economics(entry_mid=entry_mid, exit_mid=exit_mid, qty=qty, pair=pair, entry_ticker=entry_ticker,
                                      exit_ticker=exit_ticker, use_maker=use_maker, fee_entry_preset=fee_entry_preset, hold_s=hold_s)
    ent = paper_entry_fill(
        entry_mid, qty, pair=pair, ticker=entry_ticker, use_maker=use_maker
    )
    ex = paper_exit_fill(
        exit_mid, ent["qty"], pair=pair, ticker=exit_ticker, use_maker=use_maker
    )
    fee_entry = fee_entry_preset if fee_entry_preset > 0 else ent["fee_entry_quote"]
    fee_exit = ex["fee_exit_quote"]
    fee_total = fee_entry + fee_exit
    slippage_total = ent["slippage_cost_quote"] + ex["slippage_cost_quote"]
    spread_total = ent["spread_cost_quote"] + ex["spread_cost_quote"]
    gross_mid = (exit_mid - entry_mid) * ent["qty"]
    gross_effective = ex["exit_notional"] - ent["entry_notional"]
    net_pnl = gross_effective - fee_total
    total_drag = gross_mid - net_pnl

    return {
        "entry_mid": entry_mid,
        "exit_mid": exit_mid,
        "entry_effective": ent["effective_price"],
        "exit_effective": ex["effective_price"],
        "qty": ent["qty"],
        "pnl_gross_mid_quote": round(gross_mid, 4),
        "pnl_gross_effective_quote": round(gross_effective, 4),
        "pnl_quote": round(net_pnl, 4),
        "fee_entry_quote": round(fee_entry, 6),
        "fee_exit_quote": round(fee_exit, 6),
        "fee_paid_quote": round(fee_total, 6),
        "slippage_cost_quote": round(slippage_total, 6),
        "spread_cost_quote": round(spread_total, 6),
        "total_execution_drag_quote": round(total_drag, 6),
        "entry_notional": round(ent["entry_notional"], 6),
        "exit_notional": round(ex["exit_notional"], 6),
        "slippage_pct_entry": ent["slippage_pct"],
        "slippage_pct_exit": ex["slippage_pct"],
    }


def _short_close_economics(*, entry_mid: float, exit_mid: float, qty: float, pair: str = "", entry_ticker=None, exit_ticker=None,
                           use_maker: bool = False, fee_entry_preset: float = 0.0, hold_s: float = 0.0) -> dict[str, float]:
    """Ekonomi putaran penuh untuk SHORT: jual di bid (harga lebih rendah), beli kembali di ask (lebih tinggi), biaya + pendanaan.

    cash_credit = margin yang dikunci saat entry (entry_mid x qty) + pnl bersih; dengan itu perubahan kas total = pnl bersih."""
    from core.short.shortlib import biaya_funding

    q = max(0.0, _f(qty))
    em, xm = max(0.0, _f(entry_mid)), max(0.0, _f(exit_mid))
    spread = _spread_pct()
    slip_e = resolve_slippage_pct_pro(pair, entry_ticker, em * q)
    slip_x = resolve_slippage_pct_pro(pair, exit_ticker, xm * q)
    ent_eff = em * (1.0 - slip_e) * (1.0 - spread)                    # jual di sisi bid
    ex_eff = xm * (1.0 + slip_x) * (1.0 + spread)                     # beli kembali di sisi ask
    ent_notional, ex_notional = ent_eff * q, ex_eff * q
    rate = _fee_rate(use_maker=use_maker)
    fee_entry = fee_entry_preset if fee_entry_preset > 0 else ent_notional * rate
    fee_exit = ex_notional * rate
    funding = biaya_funding(ent_notional, hold_s)
    gross_mid = (em - xm) * q
    gross_eff = ent_notional - ex_notional
    net = gross_eff - fee_entry - fee_exit - funding
    slip_cost = ((em - em * (1.0 - slip_e)) + (xm * (1.0 + slip_x) - xm)) * q
    spread_cost = (em * (1.0 - slip_e) - ent_eff + ex_eff - xm * (1.0 + slip_x)) * q
    return {
        "direction": "short",
        "entry_mid": em, "exit_mid": xm,
        "entry_effective": ent_eff, "exit_effective": ex_eff, "qty": q,
        "pnl_gross_mid_quote": round(gross_mid, 4),
        "pnl_gross_effective_quote": round(gross_eff, 4),
        "pnl_quote": round(net, 4),
        "fee_entry_quote": round(fee_entry, 6), "fee_exit_quote": round(fee_exit, 6), "fee_paid_quote": round(fee_entry + fee_exit, 6),
        "funding_quote": round(funding, 6),
        "slippage_cost_quote": round(slip_cost, 6), "spread_cost_quote": round(spread_cost, 6),
        "total_execution_drag_quote": round(gross_mid - net, 6),
        "entry_notional": round(ent_notional, 6), "exit_notional": round(ex_notional, 6),
        "slippage_pct_entry": slip_e, "slippage_pct_exit": slip_x,
        "cash_credit": round(em * q + net, 6),                         # margin + pnl bersih
        "tax_base": round(ent_notional, 6),                            # pajak atas sisi JUAL = sisi entry untuk short
    }


def log_paper_cost_summary(pair: str, breakdown: dict[str, float]) -> None:
    log.info(
        "[PAPER COST] %s fee=%.4f slippage=%.4f spread=%.4f total_drag=%.4f USDT | "
        "net_pnl=%+.4f (exit=monitor/candle price, not signal-fire tick)",
        pair,
        _f(breakdown.get("fee_paid_quote")),
        _f(breakdown.get("slippage_cost_quote")),
        _f(breakdown.get("spread_cost_quote")),
        _f(breakdown.get("total_execution_drag_quote")),
        _f(breakdown.get("pnl_quote")),
    )
