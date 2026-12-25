"""Kurva belajar (17 Okt 2026): apakah kualitas keputusan bot MEMBAIK dari hari ke hari?

Tiga ukuran per hari (WIB), sejak baseline reset:
  1. trade nyata: jumlah, PnL, % menang, ekspektasi (% per trade)
  2. edge seleksi (bayangan): rata hasil kandidat yang LOLOS gerbang dikurangi yang DITOLAK — positif = penyaringan tim memilih lebih baik dari acak
  3. trade belajar: jumlah & rata hasil
Plus ekspektasi bergulir 10 trade terakhir dan tren (apakah separuh kedua lebih baik dari separuh pertama).
Disimpan ke data/brain/kurva_belajar.json; ditampilkan di dashboard dan dibaca review 6 jam.
"""
from __future__ import annotations

import collections
import json
import os
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("KURVA_BELAJAR_BERKAS", str(_REPO / "data/brain/kurva_belajar.json")))


def _hari(ts: float) -> str:
    return time.strftime("%m-%d", time.localtime(ts))


def _trades(base: float) -> list[dict]:
    out = []
    try:
        for ln in (_REPO / "data/trades.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                t = json.loads(ln)
            except ValueError:
                continue
            if float(t.get("closed_at") or 0) >= base:
                out.append(t)
    except OSError:
        pass
    return out


def hitung(simpan: bool = True) -> dict:
    try:
        base = float(json.loads((_REPO / "data/paper_baseline.json").read_text(encoding="utf-8"))["ts"])
    except (OSError, ValueError, KeyError):
        base = 0.0
    T = _trades(base)
    per: dict[str, dict] = collections.OrderedDict()
    for t in sorted(T, key=lambda x: float(x.get("closed_at") or 0)):
        d = per.setdefault(_hari(float(t["closed_at"])), {"n": 0, "pnl": 0.0, "menang": 0, "pct": []})
        d["n"] += 1
        d["pnl"] += float(t.get("pnl_quote") or 0)
        d["menang"] += 1 if float(t.get("pnl_quote") or 0) > 0 else 0
        d["pct"].append(float(t.get("pnl_pct") or 0))
    hari = []
    for k, d in per.items():
        hari.append({"hari": k, "n": d["n"], "pnl": round(d["pnl"], 2), "menang_pct": round(100.0 * d["menang"] / d["n"], 0),
                     "ekspektasi_pct": round(sum(d["pct"]) / len(d["pct"]), 2)})
    # edge seleksi dari bayangan (net memakai biaya profil aktif)
    seleksi = collections.OrderedDict()
    try:
        from core.brain import v2_bayangan as _vb
        g = collections.defaultdict(lambda: {"lolos": [], "tolak": []})
        for r in _vb.hasil(30, bersama=False):              # kurva belajar = seleksi bot INI saja
            if float(r.get("ts", 0)) < base:
                continue
            g[_hari(float(r["ts"]))]["lolos" if r.get("lolos") else "tolak"].append(float(r.get("net") or 0))
        for k in sorted(g):
            L, R = g[k]["lolos"], g[k]["tolak"]
            seleksi[k] = {"n_lolos": len(L), "n_tolak": len(R), "lolos": round(sum(L) / len(L), 2) if L else None,
                          "tolak": round(sum(R) / len(R), 2) if R else None,
                          "edge": round(sum(L) / len(L) - sum(R) / len(R), 2) if (L and R) else None}
    except Exception:                                              # noqa: BLE001
        pass
    pcts = [float(t.get("pnl_pct") or 0) for t in sorted(T, key=lambda x: float(x.get("closed_at") or 0))]
    roll = round(sum(pcts[-10:]) / len(pcts[-10:]), 2) if pcts else None
    tren = None
    if len(pcts) >= 8:
        h = len(pcts) // 2
        tren = round(sum(pcts[h:]) / len(pcts[h:]) - sum(pcts[:h]) / h, 2)
    belajar = {"n": 0}
    try:
        from core.brain import trade_belajar as _tb
        hs = [r for r in _tb._baca() if r.get("jenis") == "hasil"]
        belajar = {"n_entry": len([r for r in _tb._baca() if r.get("jenis") == "entry"]), "n": len(hs),
                   "rata_pct": round(sum(float(r.get("pnl_pct") or 0) for r in hs) / len(hs), 2) if hs else None}
    except Exception:                                              # noqa: BLE001
        pass
    # efisiensi exit (arahan Pemilik: exit mendekati puncak): untung terealisasi / puncak untung (mfe), hanya trade yang pernah untung >= 1%
    eff = []
    for t in T:
        mfe, pct = float(t.get("mfe_pct") or 0), float(t.get("pnl_pct") or 0)
        if mfe >= 1.0:
            eff.append(max(-1.0, min(1.0, pct / mfe)))
    efisiensi = {"n": len(eff), "rata": round(sum(eff) / len(eff), 2) if eff else None,
                 "terakhir_10": round(sum(eff[-10:]) / len(eff[-10:]), 2) if eff else None}
    out = {"ts": time.time(), "hari": hari, "seleksi": seleksi, "ekspektasi_10_terakhir": roll, "tren_separuh": tren,
           "trade_belajar": belajar, "efisiensi_exit": efisiensi, "total": {"n": len(T), "pnl": round(sum(float(t.get("pnl_quote") or 0) for t in T), 2)}}
    if simpan:
        try:
            BERKAS.parent.mkdir(parents=True, exist_ok=True)
            BERKAS.write_text(json.dumps(out), encoding="utf-8")
        except OSError:
            pass
    return out


def faktor_karakter() -> float:
    """Karakter adaptif (18 Okt 2026, ide FinMem): lebih berani saat hasil terakhir bagus, lebih hati-hati saat memburuk — TIDAK pernah berhenti.
    Faktor = 1 + ekspektasi_10_trade_terakhir(%) / 4, dijepit [KARAKTER_MIN 0,6 .. KARAKTER_MAKS 1,4]; 1,0 bila trade < 5 atau data tak ada.
    Dipakai: ukuran trade belajar & pola pemenang (dikali), ambang juri mufakat (dikurangi (f-1) x 10)."""
    try:
        d = json.loads(BERKAS.read_text(encoding="utf-8"))
        eks = d.get("ekspektasi_10_terakhir")
        if eks is None or int((d.get("total") or {}).get("n", 0)) < 5:
            return 1.0
        lo = float(os.environ.get("KARAKTER_MIN", "0.6") or 0.6)
        hi = float(os.environ.get("KARAKTER_MAKS", "1.4") or 1.4)
        return round(max(lo, min(hi, 1.0 + float(eks) / 4.0)), 2)
    except Exception:                                              # noqa: BLE001
        return 1.0
