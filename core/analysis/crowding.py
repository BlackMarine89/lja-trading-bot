"""CROWDING — indikator psikologi pasar (PATCH M2, 20 Sep 2026).

MARCUS #3c: "berapa orang yang mungkin akan bertindak berdasarkan suatu gagasan
tertentu? Anda seharusnya bisa mengira-ngira apakah market mengabaikan gagasan
yang kamu miliki."

Funding rate perpetual = proksi crowding:
  positif TINGGI -> banyak yang long -> crowded long (gagasan sudah ramai)
  negatif        -> banyak yang short -> crowded short
  dekat nol      -> netral

PENTING: modul ini HANYA MENCATAT. Tidak mempengaruhi keputusan apa pun.
Field None kalau gagal ambil (BUKAN 0.0) supaya bisa dibedakan dari nol.

TERBUKTI (20 Sep 2026): Bybit perpetual BTC 0,0001 | ETH 0,0000484 | SOL 0,0001
"""
from __future__ import annotations

import logging
import time
from typing import Any
from core.exchange import wilayah

log = logging.getLogger(__name__)

_CACHE: dict = {}
_CACHE_TTL_S = 300.0

# ambang label crowding (funding rate per 8 jam, desimal)
CROWD_LONG_HIGH = 0.0005      # >= 0,05% per 8 jam = crowding long kuat
CROWD_LONG_MILD = 0.0002      # >= 0,02% = agak crowded long
CROWD_SHORT_MILD = -0.0002    # <= -0,02% = agak crowded short
CROWD_SHORT_HIGH = -0.0005    # <= -0,05% = crowding short kuat


def _perp_symbol(pair: str) -> str:
    """Ubah 'BTC/USDT' -> 'BTC/USDT:USDT' (format perpetual ccxt)."""
    p = str(pair or "").strip().upper()
    if not p:
        return ""
    if ":" in p:
        return p
    base = p.split("/")[0]
    return f"{base}/USDT:USDT"


def ambil_funding(pair: str) -> float | None:
    """Funding rate perpetual untuk pair. None kalau gagal (JANGAN 0.0)."""
    try:
        key = str(pair or "").strip().upper()
        if not key:
            return None
        now = time.time()
        hit = _CACHE.get(key)
        if hit and (now - hit[0]) < _CACHE_TTL_S:
            return hit[1]
        sym = _perp_symbol(key)
        if not sym:
            return None
        import ccxt
        ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True}))
        fr = ex.fetch_funding_rate(sym)
        if not fr:
            return None
        rate = fr.get("fundingRate")
        if rate is None:
            return None
        rate = float(rate)
        _CACHE[key] = (now, rate)
        return rate
    except Exception as exc:
        log.debug("[CROWDING] funding gagal pair=%s err=%s", pair, type(exc).__name__)
        return None


def label_crowding(funding: float | None) -> str:
    """Label crowding dari funding rate. '' kalau None (tidak direkam)."""
    if funding is None:
        return ""
    try:
        f = float(funding)
    except (TypeError, ValueError):
        return ""
    if f >= CROWD_LONG_HIGH:
        return "CROWDED_LONG"
    if f >= CROWD_LONG_MILD:
        return "LEAN_LONG"
    if f <= CROWD_SHORT_HIGH:
        return "CROWDED_SHORT"
    if f <= CROWD_SHORT_MILD:
        return "LEAN_SHORT"
    return "NETRAL"


def crowding_context(pair: str) -> dict[str, Any]:
    """Konteks crowding untuk dicatat di trade history.

    FAIL-SAFE: gagal -> {'funding_at_entry': None, 'crowding_label': ''}
    Tidak pernah mengarang angka.
    """
    try:
        f = ambil_funding(pair)
        return {"funding_at_entry": f, "crowding_label": label_crowding(f)}
    except Exception:
        return {"funding_at_entry": None, "crowding_label": ""}
