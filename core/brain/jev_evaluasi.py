"""Rapor keputusan Jev (5 Nov 2026, Pemilik: "dia bisa evaluasi keputusannya").

Jev tidak bisa menulis alasan, jadi evaluasinya dihitung di sini: tiap penilaian dibandingkan dengan harga 4 jam sesudahnya, searah posisi.
Entry dan scan dipotong BIAYA (0,21%); penilaian posisi tidak, karena posisinya sudah terbuka. Tanpa SL/TP, jadi ini ukuran penilaian, bukan PnL.
Sumber: ketua_ganda.jsonl (putusan nyata) dan jev_scan.jsonl (penilaian cepat tanpa order). Hasil: jev_evaluasi.jsonl.
Ringkasannya kembali ke state Jev bila sampel cukup (JEV_RAPOR_MIN_N). Ambang keputusan TIDAK diubah otomatis; perubahan ambang menunggu Pemilik.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from collections import defaultdict
from core.exchange import wilayah

log = logging.getLogger("jev_evaluasi")
_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain")
BIAYA = 0.21
JAM = 4
_ZONA = ((0.0, 0.30, "di bawah 30%"), (0.30, 0.68, "30-68%"), (0.68, 1.01, "68% ke atas"))
_KUNCI = threading.Lock()
_TERAKHIR = {"ts": 0.0}


def _baca(path: str) -> list[dict]:
    out = []
    try:
        with open(path, errors="replace") as f:
            for b in f:
                try:
                    out.append(json.loads(b))
                except ValueError:
                    pass
    except OSError:
        pass
    return out


def _harga_jam(pair: str) -> dict[int, float]:
    try:
        u = wilayah.rest(f"/v5/market/kline?category=linear&symbol={pair.replace('/', '')}&interval=60&limit=300")
        r = json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "jarvis-bot"}), timeout=15))
        return {int(x[0]) // 3600000: float(x[1]) for x in r["result"]["list"]}
    except Exception:                                              # noqa: BLE001
        return {}


def nilai_baris(x: dict, sumber: str, harga: dict[int, float]) -> dict | None:
    """Hasil satu penilaian; None bila candle belum/tidak tersedia. Awal = harga saat penilaian, bila tidak ada = pembukaan jam berikutnya."""
    j = int(float(x["ts"]) // 3600)
    awal, akhir = float(x.get("harga") or 0) or harga.get(j + 1), harga.get(j + 1 + JAM)
    if not awal or not akhir:
        return None
    hasil = (akhir / awal - 1) * 100 * (-1 if x.get("arah") == "short" else 1) - (0 if sumber == "posisi" else BIAYA)
    return {"ts": x["ts"], "sumber": sumber, "pair": x.get("pair"), "arah": x.get("arah"), "jev": x.get("jev"), "putusan": x.get("putusan"),
            "rute": x.get("rute"), "skenario": x.get("skenario"), "tren": x.get("tren"), "hasil": round(hasil, 3)}


def perbarui(direktori: str | None = None, ambil_harga=_harga_jam, sekarang: float | None = None) -> int:
    """Nilai penilaian yang sudah berumur cukup dan belum dinilai. Mengembalikan jumlah baris baru."""
    d, now = direktori or _DIR, sekarang or time.time()
    keluar = os.path.join(d, "jev_evaluasi.jsonl")
    with _KUNCI:
        sudah = {(x.get("sumber"), x.get("ts"), x.get("pair")) for x in _baca(keluar)}
        calon = []
        for x in _baca(os.path.join(d, "ketua_ganda.jsonl")):
            calon.append(("posisi" if x.get("jenis") == "posisi" else "entry", x))
        calon += [("scan", x) for x in _baca(os.path.join(d, "jev_scan.jsonl"))]
        calon = [(s, x) for s, x in calon if x.get("pair") and float(x.get("ts") or 0) <= now - (JAM + 1) * 3600 and (s, x.get("ts"), x.get("pair")) not in sudah]
        if not calon:
            return 0
        harga, baru = {}, []
        for s, x in calon:
            p = str(x["pair"])
            if p not in harga:
                harga[p] = ambil_harga(p)
            r = nilai_baris(x, s, harga[p])
            if r:
                baru.append(r)
        if baru:
            with open(keluar, "a", encoding="utf-8") as f:
                f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in baru)
        return len(baru)


def perbarui_latar(jeda_s: float = 3600) -> None:
    if time.time() - _TERAKHIR["ts"] < jeda_s:
        return
    _TERAKHIR["ts"] = time.time()

    def jalan():
        try:
            n = perbarui()
            log.info("[JEV_RAPOR] %d penilaian baru dinilai", n)
            from core.brain import tren_harian as _th
            _th.perbarui_bayangan()
        except Exception:                                          # noqa: BLE001
            log.warning("[JEV_RAPOR] gagal", exc_info=True)
    threading.Thread(target=jalan, name="jev_rapor", daemon=True).start()


def ringkas(direktori: str | None = None, sejak: float = 0.0) -> list[dict]:
    g = defaultdict(list)
    for x in _baca(os.path.join(direktori or _DIR, "jev_evaluasi.jsonl")):
        if float(x.get("ts") or 0) < sejak or x.get("jev") is None or x.get("hasil") is None:
            continue
        zona = next((z for a, b, z in _ZONA if a <= float(x["jev"]) < b), "?")
        g[(x["sumber"], zona)].append(float(x["hasil"]))
    urut = {z: i for i, (_, _, z) in enumerate(_ZONA)}
    return [{"sumber": s, "zona": z, "n": len(v), "rata": round(sum(v) / len(v), 3), "menang": round(100 * sum(h > 0 for h in v) / len(v))}
            for (s, z), v in sorted(g.items(), key=lambda kv: (kv[0][0], urut.get(kv[0][1], 9)))]


def ringkas_tren(direktori: str | None = None, sejak: float = 0.0) -> list[dict]:
    """Uji maju tren harian pada scan: hasil 4 jam menurut searah/melawan tren. Bahan keputusan, belum dipakai Ketua."""
    g = defaultdict(list)
    for x in _baca(os.path.join(direktori or _DIR, "jev_evaluasi.jsonl")):
        if x.get("sumber") != "scan" or x.get("tren") is None or x.get("hasil") is None or float(x.get("ts") or 0) < sejak:
            continue
        v = float(x["tren"]) * (-1 if x.get("arah") == "short" else 1)
        g["searah" if v > 0 else "melawan" if v < 0 else "datar"].append(float(x["hasil"]))
    return [{"tren": k, "n": len(v), "rata": round(sum(v) / len(v), 3), "menang": round(100 * sum(h > 0 for h in v) / len(v))} for k, v in sorted(g.items())]


def blok_state(direktori: str | None = None) -> str:
    """Rapor untuk state Jev. Kosong bila sampel belum cukup, supaya Jev tidak belajar dari segelintir kasus."""
    r = [x for x in ringkas(direktori) if x["sumber"] in ("entry", "scan")]
    if sum(x["n"] for x in r) < int(float(os.environ.get("JEV_RAPOR_MIN_N", "30") or 30)):
        return ""
    return "\n\nREKAM JEJAK PENILAIANMU SENDIRI (hasil 4 jam setelah biaya, tanpa SL/TP):\n" + "\n".join(
        f"- {x['sumber']}, nilaimu {x['zona']}: n={x['n']}, rata-rata {x['rata']:+.2f}%, menang {x['menang']}%" for x in r)
