"""Kartu skor efisiensi karyawan (tim LLM) — dihitung ulang dari data nyata, dengan ketidakpastian.

Untuk tiap karyawan: kemampuan (korelasi skor dengan hasil harga ke depan 4 jam / 24 jam / 72 jam; positif = skor berguna), keandalan (ok%),
kecepatan (median/p90 detik), beban (panggilan/hari). Untuk analis juga mencari SUBSET terbaik (semua kombinasi) dan membandingkannya dengan susunan aktif
lewat bootstrap berpasangan. Susunan baru HANYA disarankan bila selisihnya signifikan (batas bawah interval 90% > 0); kalau tidak, hasilnya "pertahankan".
Hanya membaca v2_runs.jsonl dan v2_labels.json; menulis data/brain/v2_kartu_skor.json. Tidak mengubah susunan karyawan.
"""
from __future__ import annotations

import itertools
import json
import os
import random
import statistics as st
import time
from collections import defaultdict
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
OUT = Path(os.environ.get("V2_KARTU_SKOR_PATH", str(_REPO / "data/brain/v2_kartu_skor.json")))
HORIZON = (("f4", "4j"), ("f24", "24j"), ("f72", "72j"))
MIN_N = 60                     # pengamatan minimum untuk menghitung korelasi
MIN_N_SUBSET = 300             # pengamatan bersama minimum untuk analisis subset


def _rho(x: list[float], y: list[float]) -> float | None:
    from core.brain.llm_team_stats import spearman
    return spearman(x, y) if len(x) >= MIN_N else None


def _ci_rho(x: list[float], y: list[float], b: int = 100, seed: int = 7) -> tuple[float, float] | None:
    if len(x) < MIN_N:
        return None
    from core.brain.llm_team_stats import spearman
    rnd = random.Random(seed)
    n = len(x)
    v = []
    for _ in range(b):
        idx = [rnd.randrange(n) for _ in range(n)]
        r = spearman([x[i] for i in idx], [y[i] for i in idx])
        if r is not None:
            v.append(r)
    v.sort()
    return (round(v[int(0.05 * len(v))], 3), round(v[int(0.95 * len(v)) - 1], 3)) if len(v) >= 20 else None


def _muat(hari: float) -> tuple[list[dict], dict]:
    from core.brain import llm_team_stats as lts
    runs = lts.load_runs(since=time.time() - hari * 86400)
    try:
        labels = json.loads(open(lts.LABELS_PATH, encoding="utf-8").read())
    except Exception:                                                  # noqa: BLE001
        labels = {}
    return runs, labels


def _aktif_set() -> tuple[dict[str, set[str]], set[str]]:
    """Karyawan aktif PER JENIS skor (analis/penantang/risk/juri) + himpunan staf cadangan. Berbasis peran, bukan nama:
    mis. deepseek-v4-pro kini Direktur Keuangan, jadi bukan lagi analis aktif."""
    try:
        from core.brain import orchestrator_v2 as o2
        aktif = {"analis": {m["name"] for m in o2.ANALIS_PASAR} | {m["name"] for m in o2.PANEL_POSISI_ANALIS},
                 "penantang": {m["name"] for m in o2.PENANTANG} | ({o2.PANEL_POSISI_PENANTANG["name"]} if o2.PANEL_POSISI_PENANTANG else set()),
                 "risk": {m["name"] for m in o2.RISK_REVIEWER}, "juri": {m["name"] for m in o2.JURI}}
        return aktif, {m["name"] for m in o2.CADANGAN}
    except Exception:                                                  # noqa: BLE001
        return {}, set()


def bangun(hari: float = 21.0, b: int = 100) -> dict:
    """Hitung kartu skor lengkap dan simpan ke data/brain/v2_kartu_skor.json."""
    from core.brain.llm_team_stats import _ARAH
    runs, labels = _muat(hari)
    aktif, cadangan = _aktif_set()
    obs: dict[tuple[str, str], dict[str, tuple[list, list]]] = defaultdict(lambda: {h: ([], []) for h, _ in HORIZON})
    ops: dict[str, dict] = defaultdict(lambda: {"n": 0, "ok": 0, "ms": []})
    skor_sub: dict[tuple[float, str], dict[str, float]] = defaultdict(dict)       # (ts,pair) -> {model: skor analis}
    hasil_sub: dict[tuple[float, str], float] = {}
    fin_x, fin_y = [], []
    for r in runs:
        ts = r.get("ts", 0)
        _sh = set(r.get("arah_short") or [])                                  # kandidat SHORT: label harga dibalik (harga turun = hasil baik)
        for v in r.get("per_model") or []:
            o = ops[v.get("model")]
            o["n"] += 1
            o["ok"] += 1 if v.get("ok") else 0
            if v.get("ms"):
                o["ms"].append(float(v["ms"]))
        for jenis, per_model in (r.get("skor_model") or {}).items():
            for model, per_pair in per_model.items():
                for pair, val in per_pair.items():
                    lb = labels.get(f"{ts:.0f}|{pair}")
                    if not lb or val is None:
                        continue
                    _sg = -1.0 if pair in _sh else 1.0
                    for h, _ in HORIZON:
                        if lb.get(h) is not None:
                            obs[(jenis, model)][h][0].append(float(val))
                            obs[(jenis, model)][h][1].append(float(lb[h]) * _sg)
                    if jenis == "analis" and lb.get("f4") is not None:
                        skor_sub[(ts, pair)][model] = float(val)
                        hasil_sub[(ts, pair)] = float(lb["f4"]) * _sg
        for pair, d in (r.get("keuangan") or {}).items():
            lb = labels.get(f"{ts:.0f}|{pair}")
            if lb and d.get("realistis") is not None and lb.get("f24") is not None:
                fin_x.append(float(d["realistis"])); fin_y.append(float(lb["f24"]) * (-1.0 if pair in _sh else 1.0))
    rentang_hari = max(1.0, (max((r.get("ts", 0) for r in runs), default=0) - min((r.get("ts", 0) for r in runs), default=0)) / 86400) if runs else 1.0
    kartu = []
    for (jenis, model), per_h in sorted(obs.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        arah = _ARAH.get(jenis, 1)
        row = {"model": model, "jenis": jenis,
               "status": "aktif" if model in aktif.get(jenis, set()) else ("cadangan" if model in cadangan else "peran lama (dialihkan)")}
        for h, nm in HORIZON:
            x, y = per_h[h]
            rho = _rho(x, y)
            row["n_" + nm] = len(x)
            row["skill_" + nm] = round(rho * arah, 3) if rho is not None else None
            if h == "f4":
                ci = _ci_rho(x, y, b)
                row["ci90_" + nm] = ([round(ci[0], 3), round(ci[1], 3)] if arah > 0 else [round(-ci[1], 3), round(-ci[0], 3)]) if ci else None
        o = ops.get(model) or {"n": 0, "ok": 0, "ms": []}
        ms = sorted(o["ms"])
        row.update({"panggilan": o["n"], "panggilan_per_hari": round(o["n"] / rentang_hari, 1), "ok_pct": round(100 * o["ok"] / o["n"]) if o["n"] else None,
                    "median_dtk": round(st.median(ms) / 1000, 1) if ms else None, "p90_dtk": round(ms[max(0, int(len(ms) * 0.9) - 1)] / 1000, 1) if ms else None})
        kartu.append(row)

    # ── analisis subset analis ───────────────────────────────────────────
    sub = {"tersedia": False}
    cnt = defaultdict(int)
    for d in skor_sub.values():
        for m in d:
            cnt[m] += 1
    kandidat = sorted(m for m, c in cnt.items() if c >= MIN_N_SUBSET)
    if len(kandidat) >= 2:
        rows = [(d, hasil_sub[k]) for k, d in skor_sub.items() if all(m in d for m in kandidat)]
        if len(rows) >= MIN_N_SUBSET:
            y = [r[1] for r in rows]
            def rho_sub(s_, idx=None):
                from core.brain.llm_team_stats import spearman
                ii = idx if idx is not None else range(len(rows))
                return spearman([sum(rows[i][0][m] for m in s_) / len(s_) for i in ii], [y[i] for i in ii])
            semua = []
            for k in range(1, min(len(kandidat), 6) + 1):
                for s_ in itertools.combinations(kandidat, k):
                    r_ = rho_sub(s_)
                    if r_ is not None:
                        semua.append((r_, s_))
            semua.sort(key=lambda t: -t[0])
            akt = tuple(sorted(m for m in kandidat if m in aktif.get("analis", set())))
            rho_akt = rho_sub(akt) if akt else None
            terbaik = next(((r_, s_) for r_, s_ in semua if len(s_) == len(akt)), semua[0]) if semua else None
            rek, alasan, selisih = "pertahankan", "tidak ada selisih yang signifikan", None
            if terbaik and akt and tuple(sorted(terbaik[1])) != akt:
                rnd = random.Random(11)
                diffs = []
                for _ in range(b):
                    idx = [rnd.randrange(len(rows)) for _ in rows]
                    a1, a2 = rho_sub(terbaik[1], idx), rho_sub(akt, idx)
                    if a1 is not None and a2 is not None:
                        diffs.append(a1 - a2)
                diffs.sort()
                if len(diffs) >= 20:
                    lo, hi = diffs[int(0.05 * len(diffs))], diffs[int(0.95 * len(diffs)) - 1]
                    selisih = {"rata": round(st.mean(diffs), 3), "ci90": [round(lo, 3), round(hi, 3)]}
                    if lo > 0:
                        rek, alasan = "ganti_disarankan", "subset terbaik lebih baik secara signifikan (batas bawah CI90 > 0)"
                    else:
                        alasan = "selisih %+.3f tidak signifikan (CI90 %.3f..%.3f mencakup 0)" % (st.mean(diffs), lo, hi)
            if rek == "ganti_disarankan" and all(r_ <= 0 for r_, _ in semua):
                alasan += " — NAMUN semua subset berkorelasi negatif: penggantian hanya memilih yang paling tidak buruk, bukan yang berguna"
            sub = {"tersedia": True, "n": len(rows), "kandidat": kandidat, "aktif": list(akt), "rho_aktif": round(rho_akt, 3) if rho_akt is not None else None,
                   "terbaik": {"rho": round(terbaik[0], 3), "anggota": list(terbaik[1])} if terbaik else None,
                   "semua_negatif": all(r_ <= 0 for r_, _ in semua), "rho_semua": round(rho_sub(tuple(kandidat)), 3) if kandidat else None,
                   "selisih_vs_aktif": selisih, "rekomendasi": rek, "alasan": alasan,
                   "top5": [{"rho": round(r_, 3), "anggota": list(s_)} for r_, s_ in semua[:5]]}

    # ── divisi keuangan: korelasi realisme target vs hasil 24 jam ───────
    fin = {"n": len(fin_x), "skill_24j": round(_rho(fin_x, fin_y), 3) if _rho(fin_x, fin_y) is not None else None,
           "catatan": "butuh >= %d pengamatan berlabel 24 jam" % MIN_N}
    out = {"ts": time.time(), "jendela_hari": hari, "n_run": len(runs), "n_label": sum(1 for v in labels.values() if v.get("f4") is not None),
           "n_label_24j": sum(1 for v in labels.values() if v.get("f24") is not None), "n_label_72j": sum(1 for v in labels.values() if v.get("f72") is not None),
           "kartu": kartu, "subset_analis": sub, "keuangan": fin,
           "panduan": "skill positif = skor berguna; negatif = skor justru berlawanan dengan hasil. Susunan hanya disarankan berubah bila selisih signifikan."}
    try:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT.with_suffix(".tmp")
        tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        tmp.replace(OUT)
    except OSError:
        pass
    return out


def muat() -> dict:
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        return {}


if __name__ == "__main__":                                              # python -m core.brain.v2_kartu_skor
    r = bangun()
    s = r["subset_analis"]
    print(f"run={r['n_run']} label4j={r['n_label']} label24j={r['n_label_24j']} label72j={r['n_label_72j']}")
    for k in r["kartu"]:
        print(f"{k['jenis']:9} {k['model'][:22]:22} {k['status']:8} n4j={k.get('n_4j'):>5} skill4j={k.get('skill_4j')} 24j={k.get('skill_24j')} ok={k['ok_pct']}% p50={k['median_dtk']}s")
    if s.get("tersedia"):
        print("SUBSET:", s["rekomendasi"], "-", s["alasan"], "| aktif rho", s["rho_aktif"], "| terbaik", s["terbaik"])
