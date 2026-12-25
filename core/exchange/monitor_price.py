"""
Execution-safe monitor mark price — exchange-scoped sanity for open positions.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import config

log = logging.getLogger(__name__)


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        return v if v == v else d
    except (TypeError, ValueError):
        return d


def _sanity_enabled() -> bool:
    return bool(getattr(config, "MONITOR_PRICE_SANITY_ENABLED", True))


def _max_jump_frac() -> float:
    return float(
        getattr(config, "MONITOR_PRICE_MAX_JUMP_FRAC", 0.25)
        or getattr(config, "PRICE_SANITY_MAX_JUMP_FRAC", 0.45)
        or 0.25
    )


def _reference_price(pos: Any | None) -> float:
    if pos is None:
        return 0.0
    good = _f(getattr(pos, "last_good_mark", 0))
    if good > 0:
        return good
    return _f(getattr(pos, "entry_price", 0))


def _note_good_mark(pos: Any | None, px: float) -> None:
    """Catat harga acuan.

    PATCH 43 (18 Sep 2026) — BUG DIPERBAIKI:
    Sebelumnya fungsi ini hanya menyimpan harga yang LEBIH TINGGI
    (``if px > prev``), sehingga ``last_good_mark`` = harga TERTINGGI dan
    tidak pernah turun. Begitu harga jatuh > MONITOR_PRICE_MAX_JUMP_FRAC
    (25%) dari puncak, SEMUA harga baru ditolak 'impossible_jump' dan bot
    BUTA terhadap tren turun.

    Bukti uji: harga jatuh 5%/langkah -> langkah 7-15 (1,0832 -> 0,7186)
    ditolak semua, sehingga stop loss tidak pernah melihat harga baru.

    Sekarang: simpan harga TERAKHIR YANG VALID. Acuan mengikuti pasar.
    """
    if pos is None or px <= 0:
        return
    prev = _f(getattr(pos, "last_good_mark", 0))
    if px > 0 and (px != prev or prev <= 0):
        setattr(pos, "last_good_mark", px)
        setattr(pos, "monitor_last_ts", time.time())


def validate_monitor_price(pair: str, px: float, pos: Any | None = None) -> tuple[float, bool, str]:
    """
    Return (accepted_px, rejected, reason).
    On reject, returns last good mark (or 0) and rejected=True.
    """
    if px <= 0:
        return 0.0, True, "non_positive"

    if not _sanity_enabled():
        _note_good_mark(pos, px)
        return px, False, "ok"

    ref = _reference_price(pos)
    if ref <= 0:
        _note_good_mark(pos, px)
        return px, False, "ok"

    jump = abs(px - ref) / ref
    max_jump = _max_jump_frac()

    # ── PATCH 43: lompatan besar WAJAR kalau sudah lama tidak diupdate ──
    # Kalau acuan sudah tua (mis. > 10 menit), harga boleh bergerak jauh
    # karena pasar memang bergerak. Ini mencegah bot buta pada tren turun.
    _now = time.time()
    _ref_ts = _f(getattr(pos, "monitor_last_ts", 0)) if pos is not None else 0.0
    _stale_ref = (_ref_ts > 0 and (_now - _ref_ts) > 600.0)

    # ── PATCH 43b (DIUBAH 19 Okt 2026): harga berulang BUKAN bukti ─────────
    # Dulu harga yang muncul 2x berturut-turut langsung diterima sebagai "tren nyata". Di mode hybrid (data Binance, eksekusi Bybit)
    # LIT/USDT Binance = Litentry, sedangkan LIT Bybit koin lain: harga salah itu berulang, diterima, dan memicu hard stop.
    # Sekarang lonjakan besar WAJIB dikonfirmasi bursa eksekusi; bila bursa eksekusi berbeda, harganya yang dipakai.
    _prev_seen = _f(getattr(pos, "monitor_last_px", 0)) if pos is not None else 0.0
    _repeat = (_prev_seen > 0 and abs(px - _prev_seen) / _prev_seen < 0.005)
    if pos is not None:
        setattr(pos, "monitor_last_px", px)
    if jump > max_jump:
        px_eks = _harga_bursa_eksekusi(pair)
        if px_eks > 0 and abs(px - px_eks) / px_eks <= 0.03:
            log.warning("[MONITOR_PRICE_ACCEPT_BIG] pair=%s px=%.6g ref=%.6g jump=%.3f — dikonfirmasi bursa eksekusi (%.6g)", pair, px, ref, jump, px_eks)
            _note_good_mark(pos, px)
            return px, False, "ok_dikonfirmasi"
        if px_eks > 0:
            log.error("[MONITOR_PRICE_SUMBER_SALAH] pair=%s px=%.6g tidak sesuai bursa eksekusi %.6g (ref %.6g) — memakai harga bursa eksekusi", pair, px, px_eks, ref)
            if abs(px_eks - ref) / ref <= max_jump:
                _note_good_mark(pos, px_eks)
            return px_eks, False, "harga_bursa_eksekusi"
        _stale_ref = _stale_ref and (_now - _ref_ts) > 1800.0          # tanpa konfirmasi: hanya acuan yang sangat tua (> 30 menit) yang boleh diganti
        _repeat = False

    if jump > max_jump and not _stale_ref and not _repeat:
        fallback = ref
        log.warning(
            "[MONITOR_PRICE_REJECT] pair=%s px=%.6g ref=%.6g jump=%.3f max=%.3f "
            "stale=%s repeat=%s — using last_good_mark",
            pair,
            px,
            ref,
            jump,
            max_jump,
            _stale_ref,
            _repeat,
        )
        setattr(pos, "monitor_price_reject_count",
                int(getattr(pos, "monitor_price_reject_count", 0) or 0) + 1)
        return fallback, True, f"impossible_jump frac={jump:.3f}"

    if jump > max_jump and (_stale_ref or _repeat):
        log.warning(
            "[MONITOR_PRICE_ACCEPT_BIG] pair=%s px=%.6g ref=%.6g jump=%.3f "
            "stale=%s repeat=%s — tren nyata, acuan diperbarui",
            pair, px, ref, jump, _stale_ref, _repeat,
        )

    _note_good_mark(pos, px)
    return px, False, "ok"


_EKS_CACHE: dict = {}


def _harga_bursa_eksekusi(pair: str) -> float:
    """Harga terakhir di bursa EKSEKUSI (config.EXCHANGE) — pembanding saat lonjakan besar. Cache 20 dtk; 0.0 bila gagal."""
    try:
        now = time.time()
        c = _EKS_CACHE.get(pair)
        if c and now - c[0] < 20:
            return c[1]
        from core.exchange.hybrid_pair_collision import _fetch_last
        px = _fetch_last(pair, str(getattr(config, "EXCHANGE", "bybit") or "bybit").strip().lower())
        _EKS_CACHE[pair] = (now, px)
        return px
    except Exception:                                              # noqa: BLE001
        return 0.0


def resolve_monitor_price(pair: str, coin_snap: dict, pos: Any | None = None) -> float:
    """
    Best-effort mark price for open-position monitoring on the execution exchange.
    """
    px = _f(coin_snap.get("last") or 0) or _f(coin_snap.get("bid") or 0)
    try:                                                           # pair bertabrakan simbol di mode hybrid: harga WAJIB dari bursa eksekusi
        from core.exchange.hybrid_pair_collision import pair_cross_exchange_collision
        if pair_cross_exchange_collision(pair)[0]:
            px_eks = _harga_bursa_eksekusi(pair)
            if px_eks > 0:
                px = px_eks
    except Exception:                                              # noqa: BLE001
        pass
    if px <= 0:
        try:
            from exchange_executor import fetch_orderbook

            ob = fetch_orderbook(pair)
            px = _f(ob.get("best_bid") or ob.get("best_ask") or 0)
            if px > 0:
                log.warning(
                    "[MONITOR_PRICE_FALLBACK] pair=%s source=orderbook px=%.6f",
                    pair,
                    px,
                )
        except Exception:
            log.debug("[MONITOR_PRICE_FALLBACK] failed pair=%s", pair, exc_info=True)

    if px <= 0:
        ref = _reference_price(pos)
        return ref if ref > 0 else 0.0

    accepted, rejected, _reason = validate_monitor_price(pair, px, pos)
    if rejected and accepted > 0:
        return accepted
    if rejected:
        return 0.0
    return accepted
