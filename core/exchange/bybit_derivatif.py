"""Data derivatif Bybit sebagai konteks kandidat (19 Okt 2026, arahan Pemilik: manfaatkan API Bybit yang belum dipakai).

Analis LLM & indikator teknikal membaca data harga yang sama (kartu skor: skill analis negatif). Data posisi/kerumunan trader adalah jenis
informasi BERBEDA. Per kandidat (kontrak perpetual linear Bybit simbol yang sama, publik tanpa kunci, cache 15 menit, diambil paralel):
  * funding rate (8 jam) — positif tinggi = long membayar (long ramai), negatif = short ramai;
  * open interest: perubahan 1 jam & 4 jam;
  * rasio AKUN long/short (1 jam) — persen akun yang long;
  * basis mark vs index.
SAAT INI hanya INFORMASI di prompt tim/Ketua dan dicatat di fitur kandidat (untuk uji pola); BELUM diberi bobot di juri sampai pola
terbukti (core/historis). Gagal/pair tanpa perpetual -> tidak ada baris. DERIVATIF_MODE=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from core.exchange import wilayah

log = logging.getLogger("bybit_derivatif")
_CACHE: dict[str, tuple[float, dict | None]] = {}
_KUNCI = threading.Lock()


def aktif() -> bool:
    return os.environ.get("DERIVATIF_MODE", "on").strip().lower() != "off"


def _get(path: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request(wilayah.rest(path), headers={"User-Agent": "jarvis-bot"}), timeout=6) as r:
        d = json.load(r)
    return d.get("result") or {}


def _ambil(pair: str) -> dict | None:
    sym = str(pair).replace("/", "").upper()
    t = (_get(f"/v5/market/tickers?category=linear&symbol={sym}").get("list") or [None])[0]
    if not t:
        return None                                                 # tidak ada perpetual untuk pair ini
    oi = _get(f"/v5/market/open-interest?category=linear&symbol={sym}&intervalTime=1h&limit=5").get("list") or []
    rr = (_get(f"/v5/market/account-ratio?category=linear&symbol={sym}&period=1h&limit=1").get("list") or [{}])[0]
    f = lambda v: float(v) if v not in (None, "") else None          # noqa: E731
    o = [f(x.get("openInterest")) for x in oi]                       # terbaru dulu
    mark, idx = f(t.get("markPrice")), f(t.get("indexPrice"))
    return {"funding_pct": round(f(t.get("fundingRate")) * 100, 4) if f(t.get("fundingRate")) is not None else None,
            "oi_1j_pct": round((o[0] / o[1] - 1) * 100, 2) if len(o) > 1 and o[1] else None,
            "oi_4j_pct": round((o[0] / o[4] - 1) * 100, 2) if len(o) > 4 and o[4] else None,
            "long_pct": round(f(rr.get("buyRatio")) * 100, 1) if rr.get("buyRatio") else None,
            "basis_pct": round((mark / idx - 1) * 100, 3) if mark and idx else None,
            "oi_nilai_usd": round(f(t.get("openInterestValue")) or 0)}


def untuk(pair: str) -> dict | None:
    now = time.time()
    with _KUNCI:
        c = _CACHE.get(pair)
    if c and now - c[0] < float(os.environ.get("DERIVATIF_CACHE_MENIT", "15") or 15) * 60:
        return c[1]
    try:
        d = _ambil(pair)
    except Exception as e:                                         # noqa: BLE001
        log.debug("[DERIVATIF] %s gagal: %s", pair, type(e).__name__)
        d = c[1] if c else None
    with _KUNCI:
        _CACHE[pair] = (now, d)
    return d


def siapkan(pairs: list[str]) -> dict[str, dict]:
    """Ambil paralel untuk semua kandidat (maks 8 thread). {pair: data} yang tersedia."""
    if not aktif() or not pairs:
        return {}
    with ThreadPoolExecutor(max_workers=8) as ex:
        hasil = dict(zip(pairs, ex.map(untuk, pairs)))
    ada = {p: dict(d) for p, d in hasil.items() if d}
    lp = sorted(d["long_pct"] for d in ada.values() if d.get("long_pct") is not None)
    med = lp[len(lp) // 2] if lp else None                         # akun Bybit mayoritas long (70-80% normal) -> kerumunan dinilai RELATIF
    for d in ada.values():
        d["long_median"] = med
    try:                                                           # potret per siklus untuk menguji pola nanti (sebelum diberi bobot)
        from pathlib import Path
        f = Path(__file__).resolve().parents[2] / "data" / "analytics" / "derivatif_log.jsonl"
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.time(), "data": ada}, ensure_ascii=False) + "\n")
    except OSError:
        pass
    return ada


def teks(d: dict | None, arah: str = "long") -> str:
    if not d:
        return ""
    bag = []
    if d.get("funding_pct") is not None:
        bag.append(f"funding {d['funding_pct']:+.4f}%/8j")
    if d.get("oi_1j_pct") is not None:
        bag.append(f"OI 1j {d['oi_1j_pct']:+.1f}%" + (f" / 4j {d['oi_4j_pct']:+.1f}%" if d.get("oi_4j_pct") is not None else ""))
    if d.get("long_pct") is not None:
        bag.append(f"akun long {d['long_pct']:.0f}%")
    if d.get("basis_pct") is not None:
        bag.append(f"basis {d['basis_pct']:+.2f}%")
    cat = []
    lp, fu, med = d.get("long_pct"), d.get("funding_pct"), d.get("long_median")
    if lp is not None and med is not None and lp - med >= 6:
        cat.append(f"akun lebih condong LONG dari biasa (median kandidat {med:.0f}%)")
    elif lp is not None and med is not None and med - lp >= 6:
        cat.append(f"akun lebih condong SHORT dari biasa (median kandidat {med:.0f}%)")
    if fu is not None and fu >= 0.03:
        cat.append("funding tinggi (long membayar)")
    elif fu is not None and fu <= -0.03:
        cat.append("funding negatif (short membayar)")
    return "DERIVATIF (Bybit perp): " + ", ".join(bag) + (f" — {'; '.join(cat)}" if cat else "") + " [konteks posisi trader, bukan sinyal]"
