"""Deteksi pergantian arah pasar dari hasil kandidat TERBARU (27 Okt 2026, Pemilik: "ketika pairs kebanyakan naik kenapa bot cenderung ambil short").

Tanpa ini, kecenderungan pasar bisa tertinggal dari pergantian arah: kandidat yang searah pasar baru terus ditolak.

Di sini: sampel bayangan berlabel exit nyata (data/brain/bayangan_exit_nyata.jsonl) yang ENTRY-nya dalam PERGANTIAN_JAM (24) terakhir dibandingkan
per arah. Arah D dianggap sedang unggul bila n_D >= PERGANTIAN_MIN_N (40), rata bersih D >= PERGANTIAN_MIN_RATA (0,1%), dan arah lain lebih buruk
>= PERGANTIAN_SELISIH (0,3 poin) atau sampelnya < 15 dengan rata <= 0. Berlaku dua arah. Dipakai oleh:
  - arah_pasar.hitung: kecenderungan pasar = D (menggantikan label BTC/breadth) -> ambang mufakat & teks prompt ikut;
  - orchestrator_v2 (juri): +PERGANTIAN_POIN poin juri untuk kandidat arah D (bukti terbaru di atas bukti minggu lalu).
PERGANTIAN_MODE=off mematikan. Cache 10 menit; tidak melempar.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
BERKAS = _REPO / "data" / "brain" / "bayangan_exit_nyata.jsonl"
_CACHE: dict = {"t": 0.0, "d": None}


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def aktif() -> bool:
    return os.environ.get("PERGANTIAN_MODE", "on").strip().lower() != "off"


def _biaya() -> float:
    try:
        from core.brain import v2_bayangan as _vb
        return float(_vb.biaya_putaran())
    except Exception:                                              # noqa: BLE001
        return 0.21


def status(paksa: bool = False) -> dict:
    """{'arah': 'long'|'short'|None, 'long': {n, rata, menang}, 'short': {...}, 'teks': str}."""
    if not paksa and _CACHE["d"] is not None and time.time() - _CACHE["t"] < 600:
        return _CACHE["d"]
    hasil = {"arah": None, "teks": ""}
    if aktif():
        batas = time.time() - _f("PERGANTIAN_JAM", 24) * 3600
        biaya, acc = _biaya(), {"long": [], "short": []}
        try:
            with open(BERKAS, encoding="utf-8") as fh:
                for ln in fh:
                    try:
                        d = json.loads(ln)
                    except ValueError:
                        continue
                    if float(d.get("ts") or 0) >= batas and d.get("arah") in acc:
                        acc[d["arah"]].append(float(d.get("gross") or 0) - biaya)
        except OSError:
            pass
        try:                                                       # 29 Okt 2026: label bot lain (ingatan bersama), tanpa duplikat pair|bucket|arah
            from core.brain import ingatan_bersama as _ib
            sendiri = set()
            with open(BERKAS, encoding="utf-8") as fh:
                for ln in fh:
                    try:
                        sendiri.add(_ib.kunci(json.loads(ln)))
                    except ValueError:
                        continue
            for d in _ib.baris(BERKAS.name):
                if float(d.get("ts") or 0) >= batas and d.get("arah") in acc and _ib.kunci(d) not in sendiri:
                    acc[d["arah"]].append(float(d.get("gross") or 0) - biaya)
        except Exception:                                          # noqa: BLE001
            pass
        for a, v in acc.items():
            hasil[a] = {"n": len(v), "rata": round(sum(v) / len(v), 2) if v else None,
                        "menang": round(100 * sum(1 for x in v if x > 0) / len(v)) if v else None}
        for a, b in (("long", "short"), ("short", "long")):
            sa, sb = hasil[a], hasil[b]
            if sa["n"] < _f("PERGANTIAN_MIN_N", 40) or sa["rata"] < _f("PERGANTIAN_MIN_RATA", 0.1):
                continue
            lain_buruk = (sb["n"] >= 15 and sa["rata"] - sb["rata"] >= _f("PERGANTIAN_SELISIH", 0.3)) or (sb["n"] < 15 and (sb["rata"] or 0) <= 0)
            if lain_buruk:
                hasil["arah"] = a
                hasil["teks"] = (f"PERGANTIAN ARAH: kandidat {a.upper()} {int(_f('PERGANTIAN_JAM', 24))} jam terakhir rata {sa['rata']:+.2f}%/trade "
                                 f"(menang {sa['menang']}%, n={sa['n']}) vs {b.upper()} "
                                 + (f"{sb['rata']:+.2f}% (n={sb['n']})" if sb["n"] else "tanpa sampel")
                                 + f" — bukti TERBARU mengalahkan bukti minggu lalu; utamakan {a.upper()} bila setup pair mendukung.")
                break
    _CACHE.update(t=time.time(), d=hasil)
    return hasil


def poin_juri(arah: str) -> float:
    """Poin juri tambahan untuk kandidat searah pergantian (0 bila tidak ada pergantian / berlawanan)."""
    s = status()
    a = "short" if str(arah).lower() == "short" else "long"
    return _f("PERGANTIAN_POIN", 10) if s.get("arah") == a else 0.0
