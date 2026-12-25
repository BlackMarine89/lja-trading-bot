"""
V2 Experience — pengalaman terukur dari SETIAP keputusan tim, termasuk yang tidak berujung trade.

Mengapa (6 Okt 2026): tim memutuskan SKIP/VETO/HOLD berkali-kali, tetapi tanpa trade tidak ada "hasil" yang bisa
dipelajari. Padahal tiap keputusan punya akibat yang bisa diukur: harga pair sesudah keputusan (label return maju
1 j / 4 j yang sudah dihitung llm_team_stats -> v2_labels.json). Modul ini mencocokkan ledger keputusan
(v2_memory.db) dengan label itu, lalu menilai tiap keputusan secara kontrafaktual:

  entry  SKIP/VETO/DIBUANG_AUDIT : benar bila harga TIDAK naik melebihi biaya (<= BIAYA_PCT); "terlewat" bila naik
  entry  ENTRY                   : benar bila harga naik melebihi biaya
  hold                           : benar bila harga tidak jatuh melebihi biaya (>= -BIAYA_PCT)
  exit                           : benar bila harga tidak naik melebihi biaya sesudah keluar (<= BIAYA_PCT)

Hasil: data/brain/v2_experience.json (statistik per fungsi/aksi, contoh kasus, pelajaran berbahasa manusia) dan blok
teks untuk prompt Ketua. Penjaga overfit: statistik baru masuk prompt bila n >= MIN_N; selalu dilabeli sebagai
kecenderungan masa lalu, bukan aturan. Tidak melempar (pencatatan, bukan jalur keputusan).
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections import defaultdict

log = logging.getLogger("v2_experience")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BRAIN = os.path.join(_REPO, "data", "brain")
OUT_PATH = os.path.join(_BRAIN, "v2_experience.json")

BIAYA_PCT = 0.35        # biaya putaran (sama dengan experience.py)
MIN_N = 8               # n minimum per kelompok agar masuk prompt
REFRESH_S = 120.0

_cache = {"ts": 0.0, "data": None}


def _paths():
    from core.brain import llm_team_stats as lts, v2_memory as vm
    return lts.RUNS_PATH, lts.LABELS_PATH, vm.DB_PATH


def _menilai(fungsi: str, aksi: str, ret: float) -> str:
    """'benar' | 'salah' untuk satu keputusan, dari return maju (%)."""
    if fungsi == "entry":
        if aksi == "ENTRY":
            return "benar" if ret > BIAYA_PCT else "salah"
        return "benar" if ret <= BIAYA_PCT else "salah"          # SKIP/VETO/DIBUANG: salah = peluang terlewat
    if fungsi == "hold":
        return "benar" if ret >= -BIAYA_PCT else "salah"
    if fungsi == "exit":
        return "benar" if ret <= BIAYA_PCT else "salah"
    return "benar"


def _kumpulkan_nilai() -> tuple[list[dict], int]:
    """(keputusan ternilai, total keputusan). Dipakai build() dan rapat (sebelum/sesudah usulan diterapkan)."""
    runs_path, labels_path, db_path = _paths()
    run_ts: dict[str, float] = {}
    try:
        with open(runs_path, encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                    run_ts[str(r.get("run_id"))] = float(r.get("ts", 0))
                except Exception:                                # noqa: BLE001
                    continue
    except OSError:
        pass
    try:
        labels = json.load(open(labels_path, encoding="utf-8"))
    except Exception:                                            # noqa: BLE001
        labels = {}
    rows: list[dict] = []
    try:
        c = sqlite3.connect(db_path, timeout=10)
        c.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in c.execute(
                "SELECT ts, run_id, fungsi, pair, aksi, harga, alasan, panel FROM keputusan ORDER BY ts").fetchall()]
        finally:
            c.close()
    except Exception:                                            # noqa: BLE001
        rows = []

    nilai: list[dict] = []
    for r in rows:
        ts = run_ts.get(str(r["run_id"]))
        if ts is None:
            continue
        key = f"{ts:.0f}|{'P:' if r['fungsi'] in ('hold', 'exit') else ''}{r['pair']}"
        lab = labels.get(key)
        if not lab:
            continue
        if lab.get("f4") is not None:
            ret, hz = float(lab["f4"]), "4j"
        elif lab.get("f1") is not None:
            ret, hz = float(lab["f1"]), "1j"
        else:
            continue
        if '"arah": "short"' in str(r.get("panel") or ""):
            ret = -ret                                           # keputusan SHORT: return yang menguntungkan = harga TURUN
        nilai.append({**r, "ret": ret, "hz": hz, "hasil": _menilai(r["fungsi"], r["aksi"], ret)})

    return nilai, len(rows)


def semua_nilai() -> list[dict]:
    try:
        return _kumpulkan_nilai()[0]
    except Exception:                                            # noqa: BLE001
        return []


def build(now: float | None = None) -> dict:
    now = now or time.time()
    nilai, n_rows = _kumpulkan_nilai()
    stat: dict[str, dict] = {}
    grp: dict[str, list] = defaultdict(list)
    for v in nilai:
        grp[f"{v['fungsi']}/{v['aksi']}"].append(v)
    for k, vs in grp.items():
        n = len(vs)
        stat[k] = {"n": n, "benar_pct": round(100 * sum(1 for v in vs if v["hasil"] == "benar") / n),
                   "rata_ret": round(sum(v["ret"] for v in vs) / n, 3),
                   "n_4j": sum(1 for v in vs if v["hz"] == "4j")}

    def kasus(filter_fn, urut_naik, k=3):
        vs = sorted((v for v in nilai if filter_fn(v)), key=lambda v: v["ret"], reverse=not urut_naik)
        out, seen = [], set()
        for v in vs:
            if v["pair"] in seen:
                continue
            seen.add(v["pair"])
            out.append({"pair": v["pair"], "aksi": f"{v['fungsi']}/{v['aksi']}", "ret": round(v["ret"], 2), "hz": v["hz"],
                        "ts": v["ts"], "alasan": str(v.get("alasan") or "")[:110]})
            if len(out) >= k:
                break
        return out

    terlewat = kasus(lambda v: v["fungsi"] == "entry" and v["aksi"] != "ENTRY" and v["ret"] > BIAYA_PCT, urut_naik=False)
    terhindar = kasus(lambda v: v["fungsi"] == "entry" and v["aksi"] in ("VETO", "DIBUANG_AUDIT") and v["ret"] < -BIAYA_PCT,
                      urut_naik=True)

    pelajaran: list[dict] = []
    ts_s = time.strftime("%Y-%m-%d %H:%M", time.localtime(now))
    for k, s in sorted(stat.items()):
        if s["n"] < MIN_N:
            continue
        fungsi, aksi = k.split("/")
        if fungsi == "entry" and aksi == "VETO":
            pelajaran.append({"ts": ts_s, "source": "v2_experience", "lesson":
                f"VETO penantang benar {s['benar_pct']}% (n={s['n']}): rata-rata return maju pair yang di-veto {s['rata_ret']:+.2f}%."})
        elif fungsi == "entry" and aksi == "SKIP":
            terl = sum(1 for v in grp[k] if v["hasil"] == "salah")
            pelajaran.append({"ts": ts_s, "source": "v2_experience", "lesson":
                f"SKIP (tidak dipilih Ketua) benar {s['benar_pct']}% (n={s['n']}); {terl} pair ternyata naik > biaya "
                f"(rata-rata return maju {s['rata_ret']:+.2f}%)."})
        elif fungsi == "entry" and aksi == "ENTRY":
            pelajaran.append({"ts": ts_s, "source": "v2_experience", "lesson":
                f"ENTRY menguntungkan {s['benar_pct']}% (n={s['n']}), rata-rata return maju {s['rata_ret']:+.2f}%."})
        elif fungsi == "hold":
            pelajaran.append({"ts": ts_s, "source": "v2_experience", "lesson":
                f"HOLD tepat {s['benar_pct']}% (n={s['n']}): harga tidak jatuh melebihi biaya sesudah keputusan hold."})
        elif fungsi == "exit":
            pelajaran.append({"ts": ts_s, "source": "v2_experience", "lesson":
                f"EXIT tepat {s['benar_pct']}% (n={s['n']}): harga tidak naik lagi melebihi biaya sesudah keluar."})
    for t in terlewat[:2]:
        pelajaran.append({"ts": time.strftime("%Y-%m-%d %H:%M", time.localtime(t["ts"])), "source": "v2_experience",
                          "lesson": f"Peluang terlewat: {t['pair']} {t['aksi']} lalu naik {t['ret']:+.2f}% ({t['hz']}); alasan saat itu: {t['alasan']}"})
    for t in terhindar[:2]:
        pelajaran.append({"ts": time.strftime("%Y-%m-%d %H:%M", time.localtime(t["ts"])), "source": "v2_experience",
                          "lesson": f"Kerugian terhindar: {t['pair']} {t['aksi']} lalu turun {t['ret']:+.2f}% ({t['hz']}); alasan: {t['alasan']}"})

    out = {"updated": now, "n_keputusan": n_rows, "n_berlabel": len(nilai), "stat": stat,
           "terlewat": terlewat, "terhindar": terhindar, "pelajaran": pelajaran, "min_n": MIN_N, "biaya_pct": BIAYA_PCT}
    try:
        os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
        tmp = OUT_PATH + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False)
        os.replace(tmp, OUT_PATH)
    except OSError:
        log.debug("[V2_EXP] tulis gagal", exc_info=True)
    return out


def get(max_age: float = REFRESH_S) -> dict:
    """Digest terbaru (dibangun ulang bila basi). Tidak melempar."""
    try:
        if _cache["data"] is not None and time.time() - _cache["ts"] < max_age:
            return _cache["data"]
        d = build()
        _cache["ts"], _cache["data"] = time.time(), d
        return d
    except Exception:                                            # noqa: BLE001
        log.debug("[V2_EXP] build gagal", exc_info=True)
        return _cache["data"] or {}


def prompt_block() -> str:
    """Blok untuk prompt Ketua: hasil terukur keputusan tim sendiri ("" bila belum ada n cukup)."""
    d = get()
    stat = (d or {}).get("stat") or {}
    baris = []
    for k in ("entry/SKIP", "entry/VETO", "entry/ENTRY", "hold/HOLD", "exit/EXIT"):
        s = stat.get(k)
        if s and s["n"] >= MIN_N:
            baris.append(f"- {k}: n={s['n']}, tepat {s['benar_pct']}%, rata-rata return maju {s['rata_ret']:+.2f}%")
    for t in (d.get("terlewat") or [])[:2]:
        baris.append(f"- terlewat: {t['pair']} ({t['aksi']}) kemudian {t['ret']:+.2f}% ({t['hz']}); alasan saat itu: {t['alasan'][:80]}")
    for t in (d.get("terhindar") or [])[:2]:
        baris.append(f"- terhindar: {t['pair']} ({t['aksi']}) kemudian {t['ret']:+.2f}% ({t['hz']})")
    if not baris:
        return ""
    return ("\nPENGALAMAN KEPUTUSAN TIM SENDIRI (hasil terukur dari harga sesudah keputusan; n=%d berlabel):\n" % d.get("n_berlabel", 0)
            + "\n".join(baris) +
            "\nPakai sebagai kalibrasi (mis. bila SKIP sering terlewat, periksa apakah syaratnya terlalu ketat; bila VETO "
            "akurat, hormati), bukan sebagai aturan mutlak; ini kecenderungan satu periode pasar.\n")
