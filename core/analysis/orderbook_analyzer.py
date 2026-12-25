"""
orderbook_analyzer.py — Orderbook Intelligence Layer
──────────────────────────────────────────────────────
Provides real-time orderbook metrics for the Indodax bot.

Used by:
  • Entry filter  — reject low-liquidity or sell-wall conditions
  • Sell engine   — choose aggressive vs passive pricing
  • Position size — scale down in thin markets

All functions are stateless and non-blocking.
They return safe defaults on any fetch failure so they
can NEVER interrupt the main trading loop.

Public API:
  get_orderbook_metrics(pair)  → OrderbookMetrics
  check_entry_conditions(pair, metrics=None) → (allowed: bool, reason: str)
  best_sell_price(pair, base_price, aggression) → float
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Optional

import config
import data as d

log = logging.getLogger(__name__)


# ══════════════════════════════════════════════
# DATA TYPES
# ══════════════════════════════════════════════

@dataclass
class OrderbookMetrics:
    """
    Snapshot of orderbook state for one pair.
    All volume fields are in base-asset units (e.g. ETH, DOGE).
    """
    pair:             str
    fetched_at:       float = field(default_factory=time.time)
    valid:            bool  = False   # False if fetch failed — callers check this

    spread_pct:       float = 0.0    # (ask - bid) / bid × 100
    best_bid:         float = 0.0
    best_ask:         float = 0.0
    best_bid_volume:  float = 0.0    # base-asset qty at best bid
    best_ask_volume:  float = 0.0    # base-asset qty at best ask

    total_bid_volume: float = 0.0    # sum of top-10 bid levels
    total_ask_volume: float = 0.0    # sum of top-10 ask levels
    imbalance_ratio:  float = 1.0    # bid_vol / ask_vol  (>1 = buyer pressure)

    # Sell wall detection
    sell_wall_present: bool  = False
    sell_wall_distance: float = 0.0  # % above best_ask

    # Buy support detection
    buy_support_present: bool  = False
    buy_support_distance: float = 0.0  # % below best_bid


# ══════════════════════════════════════════════
# CONFIG DEFAULTS (safe fallbacks if not in config)
# ══════════════════════════════════════════════

def _cfg(name: str, default):
    return getattr(config, name, default)


# ── Entry filter thresholds ────────────────────
MAX_SPREAD_PCT         = lambda: _cfg("MAX_SPREAD_PCT",          0.005)   # 0.5%

# ── PATCH 40: gate likuiditas pakai KEDALAMAN (depth), bukan level-1 ──
# Alasan: best_bid_volume = satu order di harga terbaik, bisa ditarik
# kapan saja -> bukan ukuran likuiditas. Bukti: NEAR/USDT lvl1 = 15 USDT
# tapi depth-10 = 54.355 USDT (sangat likuid) -- tetap ditolak.
OB_USE_DEPTH_FOR_LIQUIDITY = lambda: bool(
    _cfg("OB_USE_DEPTH_FOR_LIQUIDITY", 1))
OB_DEPTH_MULT_FOR_ORDER    = lambda: float(
    _cfg("OB_DEPTH_MULT_FOR_ORDER", 5.0))
OB_ORDER_NOTIONAL_QUOTE    = lambda: float(
    _cfg("OB_ORDER_NOTIONAL_QUOTE", 0.0))

# ── PATCH 45: ambang RASIO (prinsip pemilik) ─────────────────────
# Prinsip: "orderbook 2000, modal 2000 = aman; orderbook 1000,
#           modal 2000 = pertimbangkan 2x sell/buy."
# rasio = kedalaman_bid / ukuran_order
OB_LIQ_MIN_RATIO_SAFE   = lambda: float(
    _cfg("OB_LIQ_MIN_RATIO_SAFE", 1.0))     # >= ini: aman 1 eksekusi
OB_LIQ_MIN_RATIO_ACCEPT = lambda: float(
    _cfg("OB_LIQ_MIN_RATIO_ACCEPT", 0.5))   # >= ini: boleh (perlu 2x)

# ── PATCH 46: HAPUS gate kedalaman (keputusan pemilik 18 Sep 2026) ──
# "Hapus KEDALAMAN saja — spread tetap dicek (fee tetap aman)"
# "Catat saja keputusan gate (tidak menolak) — supaya bisa
#  dibandingkan profitnya nanti"
#
# Alasan dihapus: gate kedalaman terlalu sering menolak pair yang sebenarnya likuid.
#
# 0 = kedalaman TIDAK menolak (hanya dicatat)  <- SEKARANG
# 1 = kedalaman menolak seperti PATCH 45 (bisa dihidupkan lagi)
OB_LIQ_DEPTH_BLOCKING = lambda: bool(
    _cfg("OB_LIQ_DEPTH_BLOCKING", 0))
MIN_IMBALANCE_RATIO    = lambda: _cfg("OB_MIN_IMBALANCE_RATIO",  0.8)
STRONG_IMBALANCE_RATIO = lambda: _cfg("OB_STRONG_IMBALANCE",     1.2)
SELL_WALL_RANGE_PCT    = lambda: _cfg("OB_SELL_WALL_RANGE_PCT",  0.01)    # 1% above price
SELL_WALL_MULT         = lambda: _cfg("OB_SELL_WALL_MULTIPLIER", 3.0)     # 3× avg ask level
BUY_SUPPORT_RANGE_PCT  = lambda: _cfg("OB_BUY_SUPPORT_RANGE",   0.01)    # 1% below price
BUY_SUPPORT_MULT       = lambda: _cfg("OB_BUY_SUPPORT_MULT",    3.0)
MIN_BID_VOL_IDR        = lambda: _cfg("OB_MIN_BID_VOL_QUOTE",     300_000)  # 5jt IDR liquidity


# ══════════════════════════════════════════════
# MAIN PUBLIC FUNCTION
# ══════════════════════════════════════════════

def get_orderbook_metrics(pair: str, depth: int = 10) -> OrderbookMetrics:
    """
    Fetch live orderbook and compute all metrics in one call.

    Always returns an OrderbookMetrics object. If fetch fails,
    returns one with valid=False and safe defaults (spread=0, imbalance=1).
    Caller checks .valid to decide whether to use or skip.
    """
    m = OrderbookMetrics(pair=pair)

    try:
        ob = d.fetch_orderbook(pair, depth=depth)
    except Exception as e:
        log.warning(f"[ORDERBOOK] fetch failed for {pair}: {e}")
        return m

    bids = ob.get("bids", [])   # [[price, qty], ...]
    asks = ob.get("asks", [])

    if not bids or not asks:
        log.warning(f"[ORDERBOOK] empty bids or asks for {pair}")
        return m

    # ── Basic prices ──────────────────────────────────────────────
    best_bid = float(bids[0][0])
    best_ask = float(asks[0][0])

    if best_bid <= 0 or best_ask <= 0 or best_ask <= best_bid:
        log.warning(f"[ORDERBOOK] invalid bid/ask for {pair}: bid={best_bid} ask={best_ask}")
        return m

    m.valid        = True
    m.best_bid     = best_bid
    m.best_ask     = best_ask
    m.spread_pct   = (best_ask - best_bid) / best_bid * 100
    m.best_bid_volume = float(bids[0][1])
    m.best_ask_volume = float(asks[0][1])

    # ── Depth volumes ─────────────────────────────────────────────
    m.total_bid_volume = sum(float(b[1]) for b in bids if len(b) >= 2)
    m.total_ask_volume = sum(float(a[1]) for a in asks if len(a) >= 2)

    if m.total_ask_volume > 0:
        m.imbalance_ratio = m.total_bid_volume / m.total_ask_volume
    else:
        m.imbalance_ratio = 99.0   # no ask supply — extreme buyer dominance

    # ── Sell wall detection ───────────────────────────────────────
    # A sell wall is a large ask cluster within SELL_WALL_RANGE_PCT of best ask.
    # "Large" = any single level > SELL_WALL_MULT × average ask level size.
    wall_ceiling = best_ask * (1 + SELL_WALL_RANGE_PCT())
    ask_levels_in_range = [a for a in asks if float(a[0]) <= wall_ceiling]

    if ask_levels_in_range:
        avg_ask_vol = m.total_ask_volume / max(len(asks), 1)
        max_ask_in_range = max(float(a[1]) for a in ask_levels_in_range)
        if max_ask_in_range >= avg_ask_vol * SELL_WALL_MULT():
            m.sell_wall_present  = True
            wall_level = next(
                float(a[0]) for a in ask_levels_in_range
                if float(a[1]) == max_ask_in_range
            )
            m.sell_wall_distance = (wall_level - best_ask) / best_ask * 100

    # ── Buy support detection ─────────────────────────────────────
    support_floor = best_bid * (1 - BUY_SUPPORT_RANGE_PCT())
    bids_in_range = [b for b in bids if float(b[0]) >= support_floor]

    if bids_in_range:
        avg_bid_vol = m.total_bid_volume / max(len(bids), 1)
        max_bid_in_range = max(float(b[1]) for b in bids_in_range)
        if max_bid_in_range >= avg_bid_vol * BUY_SUPPORT_MULT():
            m.buy_support_present  = True
            support_level = next(
                float(b[0]) for b in bids_in_range
                if float(b[1]) == max_bid_in_range
            )
            m.buy_support_distance = (best_bid - support_level) / best_bid * 100

    log.info(
        f"[ORDERBOOK] {pair} | "
        f"spread={m.spread_pct:.3f}%  "
        f"imbalance={m.imbalance_ratio:.2f}  "
        f"bid_vol={m.total_bid_volume:.4f}  ask_vol={m.total_ask_volume:.4f} | "
        f"sell_wall={m.sell_wall_present}({m.sell_wall_distance:.2f}%)  "
        f"buy_support={m.buy_support_present}({m.buy_support_distance:.2f}%)"
    )
    return m


# ══════════════════════════════════════════════
# ENTRY FILTER
# ══════════════════════════════════════════════

def check_entry_conditions(
    pair: str,
    metrics: Optional[OrderbookMetrics] = None,
    *,
    predictive_pre: Optional[dict[str, Any]] = None,
    equity_quote: float = 0.0,
    personality_tag: str = "",
) -> tuple[bool, str]:
    """
    Liquidity gate — blocks entry ONLY when the market is genuinely untradeable.

    Two hard blocks (market infrastructure):
      1. spread > MAX_SPREAD_PCT — round-trip cost exceeds TP margin
      2. best_bid_volume too thin — cannot exit without severe slippage

    Everything else (imbalance, sell walls, buy support) is LOGGED ONLY.
    These are market-context signals; the strategy scoring system already
    incorporates them. Duplicating them here as blockers caused the bot to
    sit out valid trend entries for hours.

    Returns (True, "") to allow entry.
    Returns (False, reason) only for genuine liquidity failures.

    If ``metrics`` is a valid ``OrderbookMetrics`` snapshot, reuse it to avoid
    a duplicate orderbook fetch (predictive layer may already have pulled it).
    """
    if metrics is not None and getattr(metrics, "valid", False):
        m = metrics
    else:
        m = get_orderbook_metrics(pair, depth=10)

    if not m.valid:
        log.warning(f"[ORDERBOOK] {pair} — fetch failed, allowing entry")
        return True, "ob_unavailable"

    # ── Hard block 1: spread — trading cost too high ───────────────
    max_spread = MAX_SPREAD_PCT() * 100
    if m.spread_pct > max_spread:
        reason = f"spread={m.spread_pct:.3f}% > {max_spread:.1f}% (cost)"
        log.info(f"[ORDERBOOK] {pair} SKIP — {reason}")
        return False, reason

    # ── Hard block 2: thin bid liquidity — exit risk ───────────────
    bid_idr_val = m.best_bid_volume * m.best_bid
    min_bid_idr = MIN_BID_VOL_IDR()
    liq_tag = "STATIC"
    fac: dict[str, Any] = {}
    if bool(getattr(config, "ADAPTIVE_ORDERBOOK_LIQUIDITY_ENABLED", True)):
        try:
            from core.analysis.adaptive_liquidity import compute_adaptive_min_bid_liquidity_quote

            min_bid_idr, fac = compute_adaptive_min_bid_liquidity_quote(
                pair,
                m,
                predictive_pre=predictive_pre,
                equity_quote=float(equity_quote or 0),
                personality_tag=personality_tag,
            )
            liq_tag = "ADAPTIVE"
        except Exception:
            log.debug("[ORDERBOOK] adaptive liquidity skipped", exc_info=True)
            min_bid_idr = MIN_BID_VOL_IDR()

    # ── PATCH 40: pakai KEDALAMAN (depth-10), bukan level-1 ───────────
    # best_bid_volume (lvl1) = satu order yang bisa ditarik kapan saja.
    # Bukti: NEAR/USDT lvl1 15 USDT tapi depth-10 54.355 USDT -> ditolak
    # padahal sangat likuid untuk order bot.
    _use_depth = bool(OB_USE_DEPTH_FOR_LIQUIDITY())
    _depth_quote = float(getattr(m, "total_bid_volume", 0.0) or 0.0) * float(
        getattr(m, "best_bid", 0.0) or 0.0)
    _lvl1_quote = float(getattr(m, "best_bid_volume", 0.0) or 0.0) * float(
        getattr(m, "best_bid", 0.0) or 0.0)

    # ambang dasar (floor lama) — tetap berlaku
    _floor = float(min_bid_idr)
    # syarat proporsional: kedalaman >= N x ukuran order yang akan dipasang
    # ── PATCH 40B: ukuran SATU ORDER, bukan seluruh equity ─────────────
    # Versi 40 memakai equity_quote langsung -> required jadi 50.108 USDT
    # padahal equity ~2.004. Itu memperketat gate, bukan memperbaiki.
    # Urutan: (1) nilai eksplisit dari config, (2) equity/jumlah slot,
    # (3) kalau tidak bisa -> 0 = syarat proporsional DILEWATI (hanya floor).
    _ord_q = float(OB_ORDER_NOTIONAL_QUOTE() or 0.0)
    if _ord_q <= 0:
        try:
            import config as _cfg2
            _eq = float(equity_quote or 0.0)
            _slots = int(getattr(_cfg2, "MAX_OPEN_POSITIONS", 4) or 4)
            _pos_pct = float(getattr(_cfg2, "MAX_POSITION_PCT", 0.25) or 0.25)
            if _eq > 0 and _slots > 0:
                # ukuran 1 posisi menurut aturan alokasi bot
                _ord_q = min(_eq / _slots, _eq * _pos_pct)
        except Exception:
            _ord_q = 0.0
    # ── PATCH 45: pakai RASIO kedalaman/order (prinsip pemilik) ─────────
    # rasio >= SAFE(1,0)   -> AMAN, 1 eksekusi
    # rasio >= ACCEPT(0,5) -> boleh, perlu 2x eksekusi (dicatat)
    # rasio <  ACCEPT      -> TOLAK (biaya/slippage naik tajam)
    _measured = _depth_quote if _use_depth else _lvl1_quote
    _ratio = (_measured / _ord_q) if _ord_q > 0 else 99.0
    _ratio_safe = float(OB_LIQ_MIN_RATIO_SAFE() or 1.0)
    _ratio_accept = float(OB_LIQ_MIN_RATIO_ACCEPT() or 0.5)

    # ── PATCH 46: kedalaman = OBSERVASI, bukan penolak ───────────────
    # Keputusan pemilik: "Hapus KEDALAMAN saja — spread tetap dicek",
    # "Catat saja keputusan gate (tidak menolak)".
    # Tetap DIHITUNG + DICATAT supaya bisa dibandingkan profitnya nanti.
    _blocking = bool(OB_LIQ_DEPTH_BLOCKING())
    try:
        import math as _m
        _splits = int(_m.ceil(_ord_q / _measured)) if _measured > 0 else 99
    except Exception:
        _splits = 99

    _would_reject = (_measured < _floor) or (_ratio < _ratio_accept)
    if _would_reject:
        _why = ("floor" if _measured < _floor else f"rasio={_ratio:.2f}x")
        if _blocking:
            reason = (
                f"{_why} depth={_measured:,.0f} order={_ord_q:,.0f} "
                f"perlu {_splits}x eksekusi"
            )
            log.info(f"[ORDERBOOK] {pair} SKIP — {reason}")
            return False, reason
        # TIDAK menolak — catat sebagai observasi
        log.info(
            "[LIQUIDITY_OBSERVE] pair=%s depth10=%.0f order=%.0f rasio=%.2fx "
            "tier=WOULD_REJECT(%s) splits=%dx floor=%.2f — DILEWATKAN (tidak menolak)",
            pair, _depth_quote, _ord_q, _ratio, _why, _splits, _floor,
        )

    _tier = "SAFE" if _ratio >= _ratio_safe else "SPLIT2X"
    log.info(
        "[LIQUIDITY_RATIO] pair=%s depth10=%.0f order=%.0f rasio=%.2fx tier=%s "
        "mode=%s",
        pair, _depth_quote, _ord_q, _ratio, _tier, liq_tag,
    )

    log.info(
        "[LIQUIDITY_MODEL] pair=%s required=%.0f actual=%.0f mode=%s decision=PASS %s",
        pair,
        min_bid_idr,
        bid_idr_val,
        liq_tag,
        ("factors=" + str(fac) if fac else ""),
    )

    # ── Context logging (no blocking) ─────────────────────────────
    # Imbalance and sell walls are informational. The strategy signal already
    # scored the setup; these add context but cannot override a ENTER decision.
    if m.imbalance_ratio < MIN_IMBALANCE_RATIO():
        log.info(
            f"[ORDERBOOK] {pair} imbalance={m.imbalance_ratio:.2f} → ask pressure "
            f"(logged, not blocking)"
        )
    elif m.imbalance_ratio >= STRONG_IMBALANCE_RATIO():
        log.info(
            f"[ORDERBOOK] {pair} imbalance={m.imbalance_ratio:.2f} → buyer dominance ✓"
        )
    else:
        log.info(
            f"[ORDERBOOK] {pair} imbalance={m.imbalance_ratio:.2f} → neutral"
        )

    if m.sell_wall_present:
        log.info(
            f"[ORDERBOOK] {pair} sell_wall at +{m.sell_wall_distance:.2f}% "
            f"(logged, not blocking)"
        )

    log.info(
        f"[ORDERBOOK] {pair} spread={m.spread_pct:.3f}%  "
        f"bid_liq={bid_idr_val:,.2f} → good liquidity ✓"
    )
    return True, "ok"


# ══════════════════════════════════════════════
# SELL PRICE SELECTION
# ══════════════════════════════════════════════

def best_sell_price(pair: str, base_price: float, aggression: int = 1) -> float:
    """
    Choose sell limit price based on orderbook depth and aggression level.

    aggression levels:
      1 — passive:    best_bid × 0.999  (default, awaits queue)
      2 — normal:     best_bid × 0.998  (queue jump)
      3 — aggressive: best_bid × 0.997  (immediate fill priority)

    If bid liquidity is thin (< MIN_BID_VOL_IDR), always use level 3.
    Falls back to base_price × (1 - aggression×0.001) if orderbook unavailable.

    Returns the IDR sell price to use.
    """
    _OFFSETS = {1: 0.999, 2: 0.998, 3: 0.997}
    offset   = _OFFSETS.get(aggression, 0.998)

    try:
        ob = d.fetch_orderbook(pair, depth=5)
        bids = ob.get("bids", [])
        if not bids:
            raise ValueError("empty bids")

        best_bid    = float(bids[0][0])
        bid_vol     = float(bids[0][1])
        bid_idr_val = best_bid * bid_vol

        # Force aggressive if liquidity is thin
        if bid_idr_val < MIN_BID_VOL_IDR():
            offset = 0.997
            log.info(
                f"[ORDERBOOK] {pair} thin bid ({bid_idr_val:,.0f} IDR) — "
                f"forcing aggressive sell price"
            )

        sell_price = best_bid * offset
        log.info(
            f"[ORDERBOOK] {pair} sell_price={sell_price:,.0f} IDR | "
            f"best_bid={best_bid:,.0f}  offset={offset}  aggression={aggression}"
        )
        return sell_price

    except Exception as e:
        log.warning(f"[ORDERBOOK] best_sell_price fallback for {pair}: {e}")
        return base_price * offset


# ══════════════════════════════════════════════
# POSITION SIZE ADAPTER
# ══════════════════════════════════════════════

def liquidity_size_factor(pair: str) -> float:
    """
    Returns a multiplier (0.5 – 1.0) to scale position size.

    1.0  — normal liquidity
    0.75 — moderate reduction
    0.5  — thin market, reduce size by half

    Based on:
      • spread (wider = less liquid)
      • total bid volume in IDR terms

    This multiplier is applied to the allocation before qty calculation
    in LiveEngine._compute_qty.
    """
    m = get_orderbook_metrics(pair, depth=5)

    if not m.valid:
        return 1.0   # fail open — don't penalise on data errors

    bid_quote = m.total_bid_volume * m.best_bid

    # Thin market: reduce to 50%
    if m.spread_pct > MAX_SPREAD_PCT() * 100 * 1.5 or bid_quote < MIN_BID_VOL_IDR() * 0.5:
        log.info(f"[ORDERBOOK] {pair} liquidity_factor=0.5 (thin market)")
        return 0.5

    # Moderate: reduce to 75%
    if m.spread_pct > MAX_SPREAD_PCT() * 100 or bid_quote < MIN_BID_VOL_IDR():
        log.info(f"[ORDERBOOK] {pair} liquidity_factor=0.75 (moderate)")
        return 0.75

    return 1.0


# ==========================================================
# JARVIS PATCH NOTES
# ==========================================================
# Philosophy:
# - Prefer NO TRADE over low quality entries
# - Avoid sideways chop
# - Avoid neutral BTC conditions
# - Reduce overtrading
# - Improve expectancy over winrate


# ============================================================
# JARVIS ADAPTIVE ORDERBOOK PATCH
# ============================================================

def adaptive_orderbook_threshold(pair: str) -> int:
    major = ["BTC", "ETH"]
    if any(x in pair for x in major):
        return 2_000_000
    return 300_000


# ==========================================================
# ML ORDERBOOK FEATURES V1
# ==========================================================
ML_ORDERBOOK_FEATURES_V1 = True

def export_orderbook_ml_features(
    spread=0,
    imbalance=0,
    bid_strength=0,
    ask_strength=0,
):
    return {
        "spread": float(spread),
        "imbalance": float(imbalance),
        "bid_strength": float(bid_strength),
        "ask_strength": float(ask_strength),
    }


# ==========================================================
# ML ORDERBOOK SCORER V2
# ==========================================================
ML_ORDERBOOK_SCORER_V2 = True

def score_orderbook_probability(
    imbalance=0,
    spread=0,
    bid_strength=0,
):
    score = 0.50

    try:

        if imbalance > 1.1:
            score += 0.10

        if spread < 0.4:
            score += 0.10

        if bid_strength > 1.0:
            score += 0.05

        score = max(0.0, min(score, 0.95))

        return round(score, 4)

    except Exception:
        return 0.50
