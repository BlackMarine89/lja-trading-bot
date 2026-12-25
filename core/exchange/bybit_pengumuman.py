"""Pengumuman RESMI Bybit (19 Okt 2026): delisting, listing baru, pemeliharaan — sumber yang lebih pasti daripada berita RSS.

/v5/announcements/index (publik, tanpa kunci), cache 30 menit. Dipakai untuk:
  * BLOKIR entry pair yang muncul di pengumuman delisting 21 hari terakhir (spot maupun perpetual — bot memakai keduanya: spot untuk long,
    perpetual linear untuk short; delisting salah satunya = likuiditas/harga berisiko);
  * judul pengumuman listing/delisting ikut dibaca Analis Berita (sumber 'bybit_resmi').
Gagal ambil -> tidak memblokir apa pun (dan memakai cache terakhir). PENGUMUMAN_MODE=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.request
from core.exchange import wilayah

log = logging.getLogger("bybit_pengumuman")
_CACHE: dict = {"t": 0.0, "data": []}
_JENIS = ("delistings", "new_crypto", "maintenance_updates")


def aktif() -> bool:
    return os.environ.get("PENGUMUMAN_MODE", "on").strip().lower() != "off"


def daftar() -> list[dict]:
    """[{jenis, judul, ts, simbol:set}] 30 hari terakhir (cache 30 menit)."""
    if not aktif():
        return []
    if time.time() - _CACHE["t"] < 1800 and _CACHE["data"]:
        return _CACHE["data"]
    out = []
    try:
        for j in _JENIS:
            url = wilayah.rest(f"/v5/announcements/index?locale=en-US&type={j}&limit=50")
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "jarvis-bot"}), timeout=8) as r:
                lst = (json.load(r).get("result") or {}).get("list") or []
            for x in lst:
                ts = int(x.get("dateTimestamp") or x.get("publishTime") or 0) / 1000
                if ts < time.time() - 30 * 86400:
                    continue
                teks = f"{x.get('title', '')} {x.get('description', '')}"
                sim = set(re.findall(r"\b([A-Z0-9]{2,15})USDT\b", teks)) | set(re.findall(r"\(([A-Z0-9]{2,15})\)", teks))
                out.append({"jenis": j, "judul": " ".join(str(x.get("title", "")).split())[:160], "ts": ts, "simbol": sorted(sim)})
        _CACHE.update(t=time.time(), data=out)
    except Exception as e:                                         # noqa: BLE001
        log.debug("[PENGUMUMAN] gagal ambil: %s", type(e).__name__)
        return _CACHE["data"]
    return out


def blokir(pairs: list[str]) -> dict[str, str]:
    """{pair: alasan} untuk pair yang dijadwalkan/baru delisting (21 hari)."""
    batas = time.time() - 21 * 86400
    out = {}
    for p in pairs:
        koin = str(p).split("/")[0].upper()
        for a in daftar():
            if a["jenis"] == "delistings" and a["ts"] >= batas and koin in a["simbol"]:
                out[p] = f"pengumuman resmi Bybit: {a['judul'][:110]}"
                break
    return out


def judul_untuk(pair: str) -> list[dict]:
    koin = str(pair).split("/")[0].upper()
    return [a for a in daftar() if koin in a["simbol"] and a["jenis"] in ("delistings", "new_crypto")]
