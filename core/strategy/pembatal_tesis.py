"""Pembatal tesis (21 Okt 2026, ide "thesis breakers" dari prompt Investment Researcher repo agency-agents; Pemilik: lakukan sesuai rekomendasi).

Setiap posisi punya syarat pembatal yang jelas dan dipantau Python (bukan penilaian bebas LLM):
    posisi berumur >= PEMBATAL_MIN_JAM (2) jam, sedang RUGI, dan RSI 14 candle 1 jam (yang sudah selesai) berbalik MELAWAN arah
    (long: RSI < PEMBATAL_RSI [48]; short: RSI > 100 - PEMBATAL_RSI [52])  ->  keluar "TESIS BATAL".
Tidak memperlebar/menunda stop apa pun; hanya menambah alasan keluar lebih awal. PEMBATAL_TESIS_MODE=off mematikan.
"""
from __future__ import annotations

import logging
import os
import threading
import time

log = logging.getLogger("pembatal_tesis")
_CACHE: dict[str, tuple[float, float | None]] = {}
_KUNCI = threading.Lock()


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return d


def _rsi(c: list[float], n: int = 14) -> float | None:
    if len(c) < n + 2:
        return None
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    l = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(l[:n]) / n
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + l[i]) / n
    return 100.0 if al <= 0 else 100 - 100 / (1 + ag / al)


def rsi_1j(pair: str) -> float | None:
    """RSI 14 dari candle 1 jam yang SUDAH selesai (candle berjalan dibuang). Cache 5 menit per pair."""
    now = time.time()
    with _KUNCI:
        c = _CACHE.get(pair)
    if c and now - c[0] < 300:
        return c[1]
    val = None
    try:
        from data import fetch_ohlcv
        df = fetch_ohlcv(pair, timeframe="1h", limit=60)
        if df is not None and len(df) > 20:
            closes = [float(x) for x in list(df["close"])]
            ts = list(df["timestamp"]) if "timestamp" in df else None
            if ts is not None:
                try:
                    t_akhir = float(ts[-1].timestamp()) if hasattr(ts[-1], "timestamp") else float(ts[-1]) / (1000 if float(ts[-1]) > 1e12 else 1)
                    if now - t_akhir < 3600:                               # candle terakhir masih berjalan
                        closes = closes[:-1]
                except Exception:                                      # noqa: BLE001
                    closes = closes[:-1]
            else:
                closes = closes[:-1]
            val = _rsi(closes)
    except Exception:                                                  # noqa: BLE001
        log.debug("[PEMBATAL_TESIS] RSI %s gagal", pair, exc_info=True)
    with _KUNCI:
        _CACHE[pair] = (now, val)
    return val


def periksa(pos, current: float) -> str | None:
    """Alasan exit 'TESIS BATAL (...)' atau None. Dievaluasi paling sering sekali per menit per posisi."""
    if os.environ.get("PEMBATAL_TESIS_MODE", "on").strip().lower() == "off":
        return None
    try:
        now = time.time()
        e, cur = float(getattr(pos, "entry_price", 0) or 0), float(current or 0)
        oa = float(getattr(pos, "opened_at", 0) or 0)
        if e <= 0 or cur <= 0 or oa <= 0 or now - oa < _f("PEMBATAL_MIN_JAM", 2.0) * 3600:
            return None
        short = str(getattr(pos, "direction", "long") or "long").strip().lower() == "short"
        ret = (e - cur) / e if short else (cur - e) / e
        if ret >= 0:
            return None
        if now - float(getattr(pos, "_pembatal_ts", 0) or 0) < 60:
            return None
        setattr(pos, "_pembatal_ts", now)
        r = rsi_1j(str(getattr(pos, "pair", "")))
        if r is None:
            return None
        ambang = _f("PEMBATAL_RSI", 48.0)
        if (not short and r < ambang) or (short and r > 100.0 - ambang):
            return f"TESIS BATAL (RSI 1j {r:.0f} melawan {'short' if short else 'long'}, rugi {ret * 100:.1f}%)"
    except Exception:                                                  # noqa: BLE001
        log.debug("[PEMBATAL_TESIS] periksa gagal", exc_info=True)
    return None
