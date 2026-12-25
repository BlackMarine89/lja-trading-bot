"""
LLM Team Stats — kinerja tiap model dalam Orchestrator V2.

Dua jenis ukuran, sengaja dipisah:

  OPERASIONAL (murah, selalu ada): berapa panggilan, berapa yang menjawab dengan benar, latensi p50/p95,
  timeout, dibatalkan karena kuorum, galat. Dihitung dari data/brain/v2_runs.jsonl (satu baris per siklus V2).

  KUALITAS (butuh waktu): apakah skor sebuah model memprediksi hasil nyata. Tiap siklus mencatat harga acuan
  per pair dan skor tiap model; proses terpisah (python -m core.brain.llm_team_stats --build-quality) mengambil
  harga 1 jam / 4 jam sesudahnya dari bursa publik dan menghitung korelasi peringkat (Spearman) yang
  DISESUAIKAN ARAH: positif = model punya keterampilan (analis/juri: skor tinggi -> harga naik; penantang/risk:
  skor tinggi -> harga turun). Ditampilkan hanya bila data cukup (>= MIN_N pengamatan dari >= MIN_RUN siklus);
  di bawah itu dashboard menulis "mengumpulkan data", bukan angka yang menyesatkan.

Catatan statistik: pengamatan dalam satu siklus saling berkorelasi (pasar yang sama) dan periode data pendek,
jadi korelasi kecil (|rho| < ~0,1) harus dianggap tidak berbeda dari acak.
"""
from __future__ import annotations

import json
import logging
import os
import statistics as st
import subprocess
import sys
import threading
import time
from collections import defaultdict
from typing import Any
from core.exchange import wilayah

log = logging.getLogger("llm_team_stats")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BRAIN = os.path.join(_REPO, "data", "brain")
RUNS_PATH = os.path.join(_BRAIN, "v2_runs.jsonl")
LABELS_PATH = os.path.join(_BRAIN, "v2_labels.json")
QUALITY_PATH = os.path.join(_BRAIN, "v2_quality.json")
_LOCK_PATH = os.path.join(_BRAIN, ".v2_quality.lock")

MIN_N = 30                     # pengamatan minimum untuk menampilkan korelasi
MIN_RUN = 5                    # siklus berbeda minimum
REFRESH_S = float(os.environ.get("LLM_TEAM_QUALITY_REFRESH_S", "1800") or 1800)
MAX_BYTES = 30 * 1024 * 1024   # rotasi: simpan 20 ribu baris terakhir bila melewati ini
_wlock = threading.Lock()


# ───────────────────────────────────────────────── pencatatan ──
def append_run(rec: dict) -> None:
    """Tambahkan satu siklus V2. Tidak pernah melempar (pencatatan bukan jalur keputusan)."""
    try:
        os.makedirs(os.path.dirname(RUNS_PATH), exist_ok=True)
        line = json.dumps(rec, default=str, ensure_ascii=False)
        with _wlock:
            with open(RUNS_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            try:
                if os.path.getsize(RUNS_PATH) > MAX_BYTES:
                    with open(RUNS_PATH, "rb") as f:
                        tail = f.readlines()[-20000:]
                    with open(RUNS_PATH + ".tmp", "wb") as f:
                        f.writelines(tail)
                    os.replace(RUNS_PATH + ".tmp", RUNS_PATH)
            except OSError:
                pass
        _maybe_refresh_quality()
    except Exception:  # noqa: BLE001
        log.debug("[LLM_TEAM] append_run gagal", exc_info=True)


def load_runs(path: str | None = None, since: float = 0.0, limit: int | None = None) -> list[dict]:
    p = path or RUNS_PATH
    out: list[dict] = []
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            for ln in f:
                try:
                    r = json.loads(ln)
                except Exception:
                    continue
                if r.get("ts", 0) >= since:
                    out.append(r)
    except OSError:
        return []
    return out[-limit:] if limit else out


# ───────────────────────────────────────────────── operasional ──
def _pct(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    v = sorted(vals)
    k = max(0, min(len(v) - 1, int(round((len(v) - 1) * q))))
    return v[k]


def ops_metrics(runs: list[dict]) -> dict[str, dict]:
    """{ 'stage|model': {...} } dari catatan per_model tiap siklus."""
    acc: dict[str, dict] = {}
    for r in runs:
        for m in r.get("per_model") or []:
            key = f"{m.get('stage')}|{m.get('model')}"
            a = acc.setdefault(key, {"stage": m.get("stage"), "model": m.get("model"), "calls": 0, "ok": 0,
                                     "timeout": 0, "cancelled": 0, "bad": 0, "lat": [], "spark": [],
                                     "errors": defaultdict(int), "last_ok": None, "last_ts": None, "last_ms": None,
                                     "last_status": None})
            a["calls"] += 1
            err = str(m.get("error") or "")
            if m.get("ok"):
                a["last_status"] = "ok"
                a["ok"] += 1
                if m.get("ms") is not None:
                    a["lat"].append(float(m["ms"]))
            elif err.startswith("dibatalkan"):
                a["last_status"] = "dibatalkan"
                a["cancelled"] += 1
            elif "timeout" in err:
                a["last_status"] = "timeout"
                a["timeout"] += 1
            else:
                a["last_status"] = "gagal"
                a["bad"] += 1
                a["errors"][err[:40] or "tidak diketahui"] += 1
            a["spark"].append(m.get("ms") if m.get("ok") else None)
            a["last_ok"], a["last_ts"], a["last_ms"] = bool(m.get("ok")), r.get("ts"), m.get("ms")
    out = {}
    for key, a in acc.items():
        n_eff = a["calls"] - a["cancelled"]
        out[key] = {
            "stage": a["stage"], "model": a["model"], "calls": a["calls"], "ok": a["ok"],
            "ok_pct": round(a["ok"] / n_eff * 100, 1) if n_eff > 0 else None,
            "timeout": a["timeout"], "cancelled": a["cancelled"], "bad": a["bad"],
            "p50_ms": _pct(a["lat"], 0.5), "p95_ms": _pct(a["lat"], 0.95),
            "spark": a["spark"][-24:], "errors": dict(sorted(a["errors"].items(), key=lambda x: -x[1])[:3]),
            "last_ok": a["last_ok"], "last_ts": a["last_ts"], "last_ms": a["last_ms"],
            "last_status": a["last_status"],
        }
    return out


def stage_metrics(runs: list[dict]) -> dict[str, dict]:
    acc: dict[str, dict] = defaultdict(lambda: {"runs": 0, "ms": [], "ok_frac": []})
    for r in runs:
        for key, s in (r.get("stages") or {}).items():
            a = acc[key]
            a["runs"] += 1
            if s.get("latency_ms") is not None:
                a["ms"].append(float(s["latency_ms"]))
            if s.get("dikirim"):
                a["ok_frac"].append((s.get("models") or 0) / s["dikirim"])
    return {k: {"runs": v["runs"], "p50_ms": _pct(v["ms"], 0.5),
                "menjawab_pct": round(st.mean(v["ok_frac"]) * 100, 1) if v["ok_frac"] else None}
            for k, v in acc.items()}


# ───────────────────────────────────────────────── kualitas ──
def _rank(v: list[float]) -> list[float]:
    idx = sorted(range(len(v)), key=lambda i: v[i])
    r = [0.0] * len(v)
    i = 0
    while i < len(idx):
        j = i
        while j + 1 < len(idx) and v[idx[j + 1]] == v[idx[i]]:
            j += 1
        for k in range(i, j + 1):
            r[idx[k]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return r


def spearman(x: list[float], y: list[float]) -> float | None:
    n = len(x)
    if n < 3 or n != len(y):
        return None
    rx, ry = _rank(x), _rank(y)
    mx, my = sum(rx) / n, sum(ry) / n
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = sum((a - mx) ** 2 for a in rx) ** 0.5
    dy = sum((b - my) ** 2 for b in ry) ** 0.5
    return None if dx == 0 or dy == 0 else num / (dx * dy)


# arah keterampilan: +1 skor tinggi harus diikuti harga naik; -1 skor tinggi harus diikuti harga turun
_ARAH = {"analis": +1, "juri": +1, "penantang": -1, "risk": -1}
_AMBANG_TINGGI = {"analis": 0.6, "juri": 60.0, "penantang": 0.85, "risk": 0.7}


def _stage_key(jenis: str) -> str:
    return {"analis": "analis_pasar", "juri": "juri", "penantang": "penantang", "risk": "risk_reviewer"}[jenis]


def quality_metrics(runs: list[dict], labels: dict) -> dict:
    """{'stage|model': {...kualitas...}} + ringkasan Ketua. Hanya pengamatan yang sudah berlabel 4 jam."""
    obs: dict[str, dict] = defaultdict(lambda: {"x": [], "y": [], "runs": set(), "jenis": None})
    ketua = {"entries": [], "exits": [], "holds": [], "runs": set()}
    for r in runs:
        ts = r.get("ts", 0)
        for jenis, per_model in (r.get("skor_model") or {}).items():
            for model, per_pair in per_model.items():
                for pair, val in per_pair.items():
                    lb = labels.get(f"{ts:.0f}|{pair}")
                    if not lb or lb.get("f4") is None or val is None:
                        continue
                    o = obs[f"{_stage_key(jenis)}|{model}"]
                    o["x"].append(float(val))
                    o["y"].append(float(lb["f4"]))
                    o["runs"].add(ts)
                    o["jenis"] = jenis
        k = r.get("ketua") or {}
        for e in k.get("entries") or []:
            lb = labels.get(f"{ts:.0f}|{e.get('pair')}")
            if lb and lb.get("f4") is not None:
                ketua["entries"].append(lb["f4"]); ketua["runs"].add(ts)
        for pair in k.get("exits") or []:
            lb = labels.get(f"{ts:.0f}|P:{pair}")
            if lb and lb.get("f4") is not None:
                ketua["exits"].append(lb["f4"]); ketua["runs"].add(ts)
        for pair in k.get("holds") or []:
            lb = labels.get(f"{ts:.0f}|P:{pair}")
            if lb and lb.get("f4") is not None:
                ketua["holds"].append(lb["f4"]); ketua["runs"].add(ts)
    out: dict[str, dict] = {}
    for key, o in obs.items():
        jenis, n = o["jenis"], len(o["x"])
        rho = spearman(o["x"], o["y"])
        thr = _AMBANG_TINGGI[jenis]
        hi = [y for x, y in zip(o["x"], o["y"]) if x >= thr]
        lo = [y for x, y in zip(o["x"], o["y"]) if x < thr]
        cukup = n >= MIN_N and len(o["runs"]) >= MIN_RUN
        out[key] = {
            "jenis": jenis, "n": n, "siklus": len(o["runs"]), "cukup": cukup,
            "skill_rho": round(rho * _ARAH[jenis], 3) if (rho is not None and cukup) else None,
            "rata_hasil_skor_tinggi": round(st.mean(hi), 2) if len(hi) >= 10 else None,
            "rata_hasil_skor_rendah": round(st.mean(lo), 2) if len(lo) >= 10 else None,
            "n_tinggi": len(hi),
            "benar_pct": (round(sum(1 for y in hi if (y < 0) == (_ARAH[jenis] < 0)) / len(hi) * 100)
                          if len(hi) >= 10 else None),
        }
    kt = {}
    for nama in ("entries", "exits", "holds"):
        v = ketua[nama]
        kt[nama] = {"n": len(v), "rata_f4": round(st.mean(v), 2) if len(v) >= 5 else None,
                    "positif_pct": round(sum(1 for y in v if y > 0) / len(v) * 100) if len(v) >= 5 else None}
    return {"models": out, "ketua": kt, "n_obs_total": sum(len(o["x"]) for o in obs.values()),
            "n_pairs_berlabel": len([1 for k in labels if labels[k].get("f4") is not None])}


def _perlu_label(lb: dict | None, umur_s: float) -> bool:
    """Label maju 1j/4j + 24j/72j (horizon swing; 11 Okt 2026) — hitung ulang bila horizon yang sudah lewat belum terisi."""
    if not lb:
        return True
    return ((lb.get("f4") is None and umur_s >= 4 * 3600) or (lb.get("f24") is None and umur_s >= 24 * 3600)
            or (lb.get("f72") is None and umur_s >= 72 * 3600))


def _label_runs(runs: list[dict], labels: dict) -> dict:
    """Lengkapi label return maju 1j/4j dari candle 15 menit publik Bybit (hanya yang belum ada)."""
    import ccxt
    ex = ccxt.bybit(wilayah.opsi_ccxt({"timeout": 20000, "enableRateLimit": True, "options": {"defaultType": "spot"}}))
    now = time.time()
    need: dict[str, list[tuple[str, float, float]]] = defaultdict(list)     # pair -> [(kunci, ts, ref)]
    for r in runs:
        ts = r.get("ts", 0)
        if now - ts < 3600:
            continue
        for pair, ref in (r.get("harga") or {}).items():
            k = f"{ts:.0f}|{pair}"
            if ref and _perlu_label(labels.get(k), now - ts):
                need[pair].append((k, ts, float(ref)))
        for pair, ref in (r.get("harga_posisi") or {}).items():
            k = f"{ts:.0f}|P:{pair}"
            if ref and _perlu_label(labels.get(k), now - ts):
                need[pair].append((k, ts, float(ref)))
    for pair, items in need.items():
        t_min = min(t for _, t, _ in items)
        try:
            rows, since = [], int(t_min * 1000) - 900_000
            while True:
                r = ex.fetch_ohlcv(pair, "15m", since=since, limit=1000)
                if not r:
                    break
                rows += r
                if r[-1][0] >= now * 1000 - 1_800_000 or len(r) < 2:
                    break
                since = r[-1][0] + 1
        except Exception:  # noqa: BLE001
            log.debug("[LLM_TEAM] candle %s gagal", pair, exc_info=True)
            continue
        if not rows:
            continue

        def harga_pada(t: float) -> float | None:
            ms = t * 1000
            best = None
            for c in rows:
                if c[0] <= ms < c[0] + 900_000:
                    return float(c[4])
                if c[0] <= ms:
                    best = float(c[4])
            return best if rows and ms <= rows[-1][0] + 900_000 else None

        for k, t, ref in items:
            f1 = f4 = f24 = f72 = None
            if now - t >= 3600:
                p1 = harga_pada(t + 3600)
                f1 = round((p1 / ref - 1) * 100, 3) if p1 else None
            if now - t >= 4 * 3600:
                p4 = harga_pada(t + 4 * 3600)
                f4 = round((p4 / ref - 1) * 100, 3) if p4 else None
            if now - t >= 24 * 3600:
                p24 = harga_pada(t + 24 * 3600)
                f24 = round((p24 / ref - 1) * 100, 3) if p24 else None
            if now - t >= 72 * 3600:
                p72 = harga_pada(t + 72 * 3600)
                f72 = round((p72 / ref - 1) * 100, 3) if p72 else None
            lama = labels.get(k) or {}
            labels[k] = {"f1": f1 if f1 is not None else lama.get("f1"), "f4": f4 if f4 is not None else lama.get("f4"),
                         "f24": f24 if f24 is not None else lama.get("f24"), "f72": f72 if f72 is not None else lama.get("f72")}
    return labels


def build_quality() -> dict:
    runs = load_runs()
    try:
        labels = json.loads(open(LABELS_PATH, encoding="utf-8").read())
    except Exception:
        labels = {}
    labels = _label_runs(runs, labels)
    os.makedirs(_BRAIN, exist_ok=True)
    for path, obj in ((LABELS_PATH, labels),):
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f)
        os.replace(tmp, path)
    q = quality_metrics(runs, labels)
    q["updated"] = time.time()
    q["n_runs"] = len(runs)
    tmp = QUALITY_PATH + ".%d.tmp" % os.getpid()
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(q, f, ensure_ascii=False)
    os.replace(tmp, QUALITY_PATH)
    return q


def _maybe_refresh_quality() -> None:
    try:
        age = time.time() - os.path.getmtime(QUALITY_PATH) if os.path.exists(QUALITY_PATH) else 1e9
        if age < REFRESH_S:
            return
        if os.path.exists(_LOCK_PATH) and time.time() - os.path.getmtime(_LOCK_PATH) < 900:
            return
        open(_LOCK_PATH, "w").close()
        subprocess.Popen(["nice", "-n", "10", sys.executable, "-m", "core.brain.llm_team_stats", "--build-quality"],
                         cwd=_REPO, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception:  # noqa: BLE001
        pass


# ───────────────────────────────────────────────── laporan untuk dashboard ──
def _roster() -> list[dict]:
    try:
        from core.brain import orchestrator_v2 as o2
    except Exception:
        return []
    def _l(x):
        return [{"name": m["name"], "role": m.get("role"), "desc": m.get("desc"), "lokal": bool(m.get("local"))}
                for m in ([x] if isinstance(x, dict) else x)]
    v31 = getattr(o2, "STRUKTUR", "lama") == "v31"
    try:
        from core.brain import v2_struktur as _vs
        _vs.segarkan(o2)                                           # roster yang diatur Ketua berubah -> muat ulang (proses dashboard)
    except Exception:                                              # noqa: BLE001
        pass
    kel = [{"key": "analis_pasar", "no": "1", "label": "Riset: Analis Pasar" if v31 else "Analis Pasar", "tugas": "Tren/momentum dan struktur harga: peluang beli tiap kandidat (skor 0–1)" if v31 else "Menilai peluang beli tiap kandidat (skor 0–1)", "models": _l(o2.ANALIS_PASAR)},
           {"key": "analis_konteks", "no": "2", "label": "Riset: Analis Konteks" if v31 else "Analis Konteks", "tugas": "Berita, sentimen, kalender dan narasi", "models": _l(o2.ANALIS_KONTEKS)},
           {"key": "panel_posisi", "no": "P", "label": "Panel Posisi", "tugas": "Meninjau tesis posisi yang terbuka (exit/hold)",
            "models": _l(o2.PANEL_POSISI_ANALIS) + _l(o2.PANEL_POSISI_PENANTANG) + (_l(o2.PANEL_POSISI_RISK) if o2.PANEL_POSISI_RISK else [])},
           {"key": "penantang", "no": "3", "label": "Penantang (veto)", "tugas": "Mencari alasan membatalkan entry berpatokan pada fakta Python", "models": _l(o2.PENANTANG)},
           {"key": "risk_reviewer", "no": "4", "label": "Direktur Risiko" if v31 else "Risk Reviewer", "tugas": "Menilai SL/TP/ukuran yang sudah ditetapkan sistem", "models": _l(o2.RISK_REVIEWER)}]
    if v31:
        kel.append({"key": "keuangan", "no": "5", "label": "Keuangan", "tugas": "Direktur Keuangan + Komite Target menilai realisme target (biaya ±1,3%); Bendahara: status kas; Akuntan: biaya pasca-trade",
                    "models": _l(list(o2.KEUANGAN) + ([o2.BENDAHARA] if o2.BENDAHARA else []) + ([o2.AKUNTAN] if o2.AKUNTAN else []))})
    else:
        kel.append({"key": "juri", "no": "5", "label": "Juri", "tugas": "Skor beli akhir 0–100 per pair", "models": _l(o2.JURI)})
    kel += [{"key": "ketua", "no": "6", "label": "Ketua / Pemutus", "tugas": "Keputusan final dengan aturan V1 + ringkasan panel", "models": _l(o2.KETUA)},
            {"key": "python", "no": "6a", "label": "Python (karyawan aturan, di bawah Ketua)", "tugas": "Bekerja tiap detik tanpa LLM: gerbang biaya, penjaga posisi sehat, tangga keluar, lantai trailing, trade belajar, mufakat, bukti & karakter; setelannya disetel Ketua",
             "models": [{"name": "python", "role": "Karyawan aturan", "desc": "Menjalankan aturan & hitungan bot (tanpa biaya LLM); kasus rutin diputuskan sendiri, kasus penting dinaikkan ke Ketua", "lokal": True}]},
            {"key": "auditor", "no": "7", "label": "Pemeriksa Keputusan: Auditor + Pengawas" + (" (lokal)" if o2.AUDITOR.get("local") else ""), "tugas": "Mencocokkan keputusan ENTRY Ketua dengan data mentah sebelum posisi dibuka; entry batal hanya jika keduanya menolak", "models": _l(o2.AUDITOR) + _l(o2.PENGAWAS)}]
    if v31 and o2.CADANGAN:
        kel.append({"key": "cadangan", "no": "C", "label": "Staf Cadangan", "tugas": "Tidak dipanggil; dinilai bayangan tiap siklus entry ke-4 untuk pengukuran kemampuan", "models": _l(o2.CADANGAN)})
    return kel


def get_report(window_s: float = 24 * 3600) -> dict:
    now = time.time()
    runs_all = load_runs()
    runs = [r for r in runs_all if r.get("ts", 0) >= now - window_s]
    try:
        q = json.loads(open(QUALITY_PATH, encoding="utf-8").read())
    except Exception:
        q = {}
    _maybe_refresh_quality()
    ops = ops_metrics(runs)
    ops_all = ops_metrics(runs_all)
    qm = (q.get("models") or {})
    models = {}
    for key, o in ops_all.items():
        m24 = ops.get(key) or {}
        models[key] = {**{k: o[k] for k in ("stage", "model", "spark", "last_ok", "last_ts", "last_ms",
                                            "last_status")},
                       "errors": m24.get("errors", {}),            # galat hanya dari 24 jam (bukan seumur hidup)
                       "calls_all": o["calls"], "ok_pct_all": o["ok_pct"],
                       "calls": m24.get("calls", 0), "ok": m24.get("ok", 0), "ok_pct": m24.get("ok_pct"),
                       "timeout": m24.get("timeout", 0), "cancelled": m24.get("cancelled", 0), "bad": m24.get("bad", 0),
                       "p50_ms": m24.get("p50_ms"), "p95_ms": m24.get("p95_ms"), "kualitas": qm.get(key)}
    ketua_mix = {"entries": 0, "exits": 0, "holds": 0}
    veto_n = audit_n = fallback_n = 0
    for r in runs:
        k = r.get("ketua") or {}
        ketua_mix["entries"] += len(k.get("entries") or [])
        ketua_mix["exits"] += len(k.get("exits") or [])
        ketua_mix["holds"] += len(k.get("holds") or [])
        veto_n += len(r.get("veto") or [])
        audit_n += len(r.get("audit_dropped") or [])
        fallback_n += 1 if r.get("fallback") else 0
    calls = sum(1 for r in runs for m in r.get("per_model") or [])
    oks = sum(1 for r in runs for m in r.get("per_model") or [] if m.get("ok"))
    cancel = sum(1 for r in runs for m in r.get("per_model") or [] if str(m.get("error") or "").startswith("dibatalkan"))
    last = runs_all[-1] if runs_all else None
    ms_list = [r["pipeline_ms"] for r in runs if r.get("pipeline_ms")]
    summary = {
        "runs_24h": len(runs), "runs_total": len(runs_all),
        "last_ts": last.get("ts") if last else None, "last_ms": last.get("pipeline_ms") if last else None,
        "ketua_model": ((last or {}).get("ketua") or {}).get("model"),
        "p50_pipeline_ms": _pct(ms_list, 0.5), "p95_pipeline_ms": _pct(ms_list, 0.95),
        "calls_24h": calls, "ok_pct_24h": round(oks / (calls - cancel) * 100, 1) if calls - cancel > 0 else None,
        "dibatalkan_24h": cancel, "keputusan_24h": ketua_mix, "veto_24h": veto_n, "audit_dibuang_24h": audit_n,
        "fallback_v1_24h": fallback_n,
    }
    recent = []
    for r in runs_all[-12:][::-1]:
        k = r.get("ketua") or {}
        recent.append({"ts": r.get("ts"), "ms": r.get("pipeline_ms"), "n_cand": r.get("n_cand"),
                       "entries": k.get("entries") or [], "exits": k.get("exits") or [], "holds": len(k.get("holds") or []),
                       "ketua": k.get("model"), "analysis": k.get("analysis"), "veto": r.get("veto") or [],
                       "audit_dropped": r.get("audit_dropped") or [], "fallback": r.get("fallback")})
    warnings: list[str] = []
    if not runs_all:
        warnings.append("Belum ada siklus V2 yang tercatat (bot belum menjalankan Orchestrator V2 setelah pembaruan).")
    elif now - (last.get("ts") or 0) > 1500:
        warnings.append("Siklus V2 terakhir %d menit lalu." % int((now - last["ts"]) // 60))
    if summary["fallback_v1_24h"]:
        warnings.append("%d siklus memakai cadangan karena Ketua utama tidak menjawab." % summary["fallback_v1_24h"])
    return {
        "ok": True, "generated": now, "roster": _roster(), "summary": summary, "models": models,
        "stages": stage_metrics(runs), "recent": recent, "warnings": warnings,
        "kualitas": {"updated": q.get("updated"), "n_obs": q.get("n_obs_total", 0),
                     "n_label": q.get("n_pairs_berlabel", 0), "ketua": q.get("ketua"),
                     "min_n": MIN_N, "min_siklus": MIN_RUN},
    }


if __name__ == "__main__":
    if "--build-quality" in sys.argv:
        try:
            r = build_quality()
            print("kualitas ok: %d siklus, %d pengamatan berlabel" % (r["n_runs"], r["n_obs_total"]))
        finally:
            try:
                os.remove(_LOCK_PATH)
            except OSError:
                pass
    else:
        print(json.dumps(get_report(), ensure_ascii=False, indent=1)[:3000])
