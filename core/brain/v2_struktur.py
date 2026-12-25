"""v2_struktur.py - Ketua mengelola karyawan: memindahkan posisi, mengubah divisi, menambah/mengurangi jumlah staf.

Ketua (atau rapat) mengusulkan reorganisasi; dewan memeriksa BUKTI (ok% dan latensi tiap model dari v2_runs.jsonl), batasan struktur dan laju,
lalu menerapkannya langsung ke daftar karyawan orkestra (in-place, tanpa restart), memantau KPI trade sesudahnya, dan mengembalikan struktur lama
bila memburuk. Semua tercatat. Yang TIDAK bisa diubah: Ketua sendiri, Auditor/Pengawas lokal, lantai keselamatan.

Aksi: pindah (model dari divisi A ke B), tambah (dari cadangan ke divisi aktif), kurangi (dari divisi aktif ke cadangan).
Batas jumlah per divisi (selaras tempat duduk di Kantor): analis_pasar 1-4, analis_konteks 1-2, penantang 1-2, risk_reviewer 1-2, keuangan 1-2, panel_posisi 1-2;
total model aktif (unik) <= 12. Model lokal hanya boleh di cadangan. Laju: 1 reorganisasi per 3 hari.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("v2_struktur")

_REPO = Path(__file__).resolve().parents[2]
ROSTER = Path(os.environ.get("STRUKTUR_ROSTER", str(_REPO / "data/brain/v2_roster.json")))
USUL = Path(os.environ.get("STRUKTUR_USUL", str(_REPO / "data/brain/v2_struktur_usul.json")))
TINJAU = Path(os.environ.get("STRUKTUR_TINJAU", str(_REPO / "data/brain/v2_struktur_tinjau")))
RUNS = Path(os.environ.get("STRUKTUR_RUNS", str(_REPO / "data/brain/v2_runs.jsonl")))

# divisi -> (nama daftar di orchestrator_v2, min, maks, peran bawaan, deskripsi bawaan)
DIV = {
    "analis_pasar": ("ANALIS_PASAR", 1, 4, "tren_momentum", "Tren 4H/1D, RSI, MACD, volume relatif, struktur harga — peluang beli tiap kandidat"),
    "analis_konteks": ("ANALIS_KONTEKS", 1, 2, "berita", "Berita, regulasi, sentimen, kalender dan narasi pasar"),
    "penantang": ("PENANTANG", 1, 2, "penantang", "Alasan KUAT membatalkan entry, berpatokan pada fakta Python"),
    "risk_reviewer": ("RISK_REVIEWER", 1, 2, "direktur_risiko", "Kualitas SL, R:R, kerugian skenario terburuk"),
    "keuangan": ("KEUANGAN", 1, 2, "komite_target", "Komite Target: pendapat atas realisme target dan biaya"),
    "panel_posisi": ("PANEL_POSISI_ANALIS", 1, 2, "tren_momentum", "Panel posisi: tren dan momentum posisi yang sedang hold"),
}
CADANGAN = "cadangan"
MAKS_AKTIF = int(os.environ.get("STRUKTUR_MAKS_AKTIF", "12"))
JEDA_S = 3 * 86400
AMATI_JAM = 72
AMATI_MIN_TRADE = 8
BEKU_S = 14 * 86400
OK_MIN_PINDAH = 80.0       # model yang dimasukkan harus ok >= 80% (n >= 5)
OK_BURUK = 70.0            # model dengan ok < 70% (n >= 6) boleh dikurangi
LAMBAT_MS = 30000          # median > 30 dtk dianggap lambat


def aktif() -> bool:
    return os.environ.get("STRUKTUR_MODE", "on").strip().lower() in ("on", "1", "true")


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _baca(p: Path, d):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return d


def _tulis(p: Path, v) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(v, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _o2():
    from core.brain import orchestrator_v2 as o2
    return o2


# ───────────────────────── roster ─────────────────────────

def roster_sekarang(o2=None) -> dict[str, list[str]]:
    o2 = o2 or _o2()
    r = {d: [m["name"] for m in getattr(o2, v[0], [])] for d, v in DIV.items()}
    r[CADANGAN] = [m["name"] for m in getattr(o2, "CADANGAN", [])]
    return r


def _pool(o2) -> dict[str, dict]:
    pool: dict[str, dict] = {}
    for nama in ("CADANGAN", "ANALIS_PASAR", "ANALIS_KONTEKS", "PENANTANG", "RISK_REVIEWER", "KEUANGAN", "PANEL_POSISI_ANALIS"):
        for m in getattr(o2, nama, []) or []:
            pool.setdefault(m["name"], dict(m))
    for _ga in ("GEMINI_ANALIS", "NVIDIA_ANALIS"):
        g = getattr(o2, _ga, None)
        if g:
            pool.setdefault(g["name"], dict(g))
    for nama in ("_LAMA",):
        for lst in getattr(o2, nama, {}).values():
            for m in lst:
                pool.setdefault(m["name"], dict(m))
    return pool


def terapkan(o2=None, roster: dict | None = None) -> bool:
    """Bangun ulang daftar karyawan orkestra di tempat (in-place) dari roster. Tidak melempar."""
    try:
        o2 = o2 or _o2()
        roster = roster if roster is not None else (_baca(ROSTER, {}).get("divisi"))
        if not roster:
            return False
        pool = _pool(o2)
        baru: dict[str, list[dict]] = {}
        for d, (attr, mn, mx, role, desc) in DIV.items():
            nama_list = roster.get(d)
            if not nama_list or not (mn <= len(nama_list) <= mx) or any(n not in pool for n in nama_list):
                return False
            cur = {m["name"]: m for m in getattr(o2, attr, [])}
            baru[d] = [cur[n] if n in cur else {**pool[n], "role": role, "desc": desc, "cadangan": False} for n in nama_list]
            for m in baru[d]:
                m.pop("cadangan", None)
        cad = [dict(pool[n], cadangan=True) for n in roster.get(CADANGAN, []) if n in pool]
        # 21 Okt 2026: analis bayangan berkunci (NVIDIA) yang belum tercatat di roster tersimpan tetap ikut bangku cadangan selama kuncinya aktif
        _nva = getattr(o2, "NVIDIA_ANALIS", None)
        _di_roster = {n for v in roster.values() if isinstance(v, list) for n in v}
        if (_nva and _nva["name"] not in _di_roster and os.environ.get("NVIDIA_API_KEY", "").strip()
                and os.environ.get("NVIDIA_MODE", "on").strip().lower() != "off"):
            cad.append(dict(_nva, cadangan=True))
        for d, (attr, *_r) in DIV.items():
            lst = getattr(o2, attr)
            lst[:] = baru[d]
        o2.CADANGAN[:] = cad
        o2.PANEL_POSISI_PENANTANG = o2.PENANTANG[0]
        return True
    except Exception:                                              # noqa: BLE001
        log.error("[STRUKTUR] terapkan gagal", exc_info=True)
        return False


_mt = {"v": 0.0}


def segarkan(o2=None) -> None:
    """Dipanggil proses lain (mis. dashboard) agar ikut memuat roster terbaru bila berkasnya berubah."""
    try:
        m = ROSTER.stat().st_mtime
    except OSError:
        return
    if m != _mt["v"]:
        _mt["v"] = m
        terapkan(o2)


def validasi_roster(roster: dict, o2=None) -> str | None:
    """None bila sah; selain itu alasan penolakan."""
    o2 = o2 or _o2()
    pool = _pool(o2)
    semua = []
    for d, (attr, mn, mx, *_r) in DIV.items():
        L = roster.get(d) or []
        if not (mn <= len(L) <= mx):
            return f"jumlah_{d}_{len(L)}_di_luar_{mn}-{mx}"
        if len(set(L)) != len(L):
            return f"duplikat_di_{d}"
        for n in L:
            if n not in pool:
                return f"model_tak_dikenal:{n}"
            if pool[n].get("local"):
                return f"model_lokal_tak_boleh_aktif:{n}"
        semua += L
    if len(set(semua)) > MAKS_AKTIF:
        return f"total_aktif_{len(set(semua))}_melebihi_{MAKS_AKTIF}"
    return None


def terapkan_aksi(roster: dict, a: dict) -> tuple[dict | None, str]:
    """Hitung roster baru dari satu aksi. (roster|None, alasan_galat)."""
    r = {k: list(v) for k, v in roster.items()}
    aksi, model = str(a.get("aksi")), str(a.get("model"))
    dari, ke = str(a.get("dari") or ""), str(a.get("ke") or "")
    if aksi == "tambah":
        dari = CADANGAN
    if aksi == "kurangi":
        ke = CADANGAN
    if aksi not in ("pindah", "tambah", "kurangi"):
        return None, "aksi_tak_dikenal"
    if dari not in r or ke not in r or dari == ke:
        return None, "divisi_tak_valid"
    if model not in r[dari]:
        return None, f"{model}_tidak_ada_di_{dari}"
    r[dari].remove(model)
    if model not in r[ke]:
        r[ke].append(model)
    aktif_set = {n for d in DIV for n in r[d]}
    if model in aktif_set:
        if model in r[CADANGAN]:
            r[CADANGAN].remove(model)
    elif model not in r[CADANGAN]:
        r[CADANGAN].append(model)
    return r, ""


# ───────────────────────── bukti ─────────────────────────

def statistik_model(hari: float = 7.0, sekarang: float | None = None) -> dict[str, dict]:
    now = sekarang or time.time()
    st: dict[str, list] = {}
    try:
        size = RUNS.stat().st_size
        with open(RUNS, "rb") as f:
            f.seek(max(0, size - 6_000_000))
            lines = f.read().decode("utf-8", "replace").splitlines()[1:]
        for ln in lines:
            try:
                r = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if now - _f(r.get("ts")) > hari * 86400:
                continue
            for m in r.get("per_model") or []:
                a = st.setdefault(str(m.get("model")), [0, 0, []])
                a[1] += 1
                a[0] += 1 if m.get("ok") else 0
                if m.get("ok") and m.get("ms"):
                    a[2].append(_f(m["ms"]))
    except OSError:
        pass
    return {k: {"n": a[1], "ok_pct": round(100 * a[0] / a[1], 1) if a[1] else 0.0, "ms_med": round(sorted(a[2])[len(a[2]) // 2]) if a[2] else None}
            for k, a in st.items()}


def bukti(a: dict, roster: dict, stats: dict) -> dict:
    """Pembuktian aksi: model yang dikeluarkan harus bermasalah (ok rendah/lambat) ATAU divisi punya >1 anggota dan ada pengganti lebih baik;
    model yang dimasukkan harus terbukti handal (ok >= 80%, n >= 5)."""
    aksi, model = str(a.get("aksi")), str(a.get("model"))
    s = stats.get(model) or {"n": 0, "ok_pct": 0.0, "ms_med": None}
    masuk_aktif = aksi in ("tambah",) or (aksi == "pindah" and str(a.get("ke")) != CADANGAN)
    if masuk_aktif:
        if s["n"] < 5:
            return {"ok": False, "alasan": f"data_{model}_kurang(n={s['n']}<5)"}
        if s["ok_pct"] < OK_MIN_PINDAH:
            return {"ok": False, "alasan": f"{model}_ok_{s['ok_pct']}%<{OK_MIN_PINDAH}%"}
        if s["ms_med"] and s["ms_med"] > LAMBAT_MS:
            return {"ok": False, "alasan": f"{model}_lambat_{s['ms_med']}ms"}
        return {"ok": True, "alasan": f"{model} handal: ok {s['ok_pct']}% n={s['n']} median {s['ms_med']}ms"}
    # keluar dari divisi aktif (kurangi) atau pindah antar divisi aktif
    buruk = s["n"] >= 6 and s["ok_pct"] < OK_BURUK
    lambat = bool(s["ms_med"] and s["ms_med"] > LAMBAT_MS)
    if aksi == "pindah" and not (buruk or lambat):
        # pemindahan antar divisi tanpa masalah kinerja: boleh bila model dapat dipercaya di divisi tujuan
        if s["n"] >= 5 and s["ok_pct"] >= OK_MIN_PINDAH:
            return {"ok": True, "alasan": f"{model} handal (ok {s['ok_pct']}%), dipindah ke divisi {a.get('ke')}"}
        return {"ok": False, "alasan": f"pindah_tanpa_bukti_{model}(ok {s['ok_pct']}%, n={s['n']})"}
    if buruk or lambat:
        return {"ok": True, "alasan": f"{model} bermasalah: ok {s['ok_pct']}% n={s['n']} median {s['ms_med']}ms"}
    return {"ok": False, "alasan": f"kurangi_tanpa_bukti_{model}(ok {s['ok_pct']}%, n={s['n']})"}


# ───────────────────────── usulan & keputusan ─────────────────────────

def _usul() -> list[dict]:
    return _baca(USUL, [])


def ajukan(daftar: list[dict], sumber: str = "Ketua", rapat_id: int = 0) -> list[int]:
    """Terima usulan reorganisasi dari Ketua (maks 2 aksi). Hanya menyimpan usulan yang sah secara struktur."""
    if not aktif() or not isinstance(daftar, list):
        return []
    U = _usul()
    o2 = _o2()
    r = roster_sekarang(o2)
    ids = []
    for a in daftar[:2]:
        if not isinstance(a, dict):
            continue
        baru, err = terapkan_aksi(r, a)
        if baru is None or validasi_roster(baru, o2):
            continue
        if any(u["status"] == "menunggu" and u["aksi"] == a.get("aksi") and u["model"] == a.get("model") for u in U):
            continue
        uid = (max([u["id"] for u in U]) + 1) if U else 1
        U.append({"id": uid, "ts": time.time(), "sumber": sumber, "rapat_id": rapat_id, "aksi": str(a["aksi"]), "model": str(a["model"]),
                  "dari": str(a.get("dari") or ""), "ke": str(a.get("ke") or ""), "alasan": str(a.get("alasan") or "")[:240], "status": "menunggu"})
        ids.append(uid)
    if ids:
        _tulis(USUL, U[-100:])
    return ids


def _buku(event: str, **kw) -> None:
    try:
        from core.brain import v2_otonom as ot
        ot.buku("struktur_" + event, **kw)
    except Exception:                                              # noqa: BLE001
        pass


def putuskan(sekarang: float | None = None) -> list[int]:
    """Dewan memutus usulan menunggu (laju 1 per 3 hari). Menerapkan langsung bila bukti dan batasan terpenuhi."""
    if not aktif():
        return []
    now = sekarang or time.time()
    o2 = _o2()
    U = _usul()
    S = _baca(ROSTER, {})
    diterapkan: list[int] = []
    stats = statistik_model(sekarang=now)
    baru_siap = False
    for u in U:
        if u["status"] != "menunggu":
            continue
        if now - _f(S.get("ts_terapan")) < JEDA_S or any(x["status"] == "diterapkan" and x.get("amati") for x in U):
            continue                                               # laju / masih ada yang diamati
        if S.get("beku", {}).get(f"{u['aksi']}|{u['model']}", 0) > now:
            u["status"] = "ditolak"; u["bukti"] = {"alasan": "dibekukan_pasca_rollback"}
            continue
        r = roster_sekarang(o2)
        r2, err = terapkan_aksi(r, u)
        gal = err or (validasi_roster(r2, o2) if r2 else "galat")
        if gal:
            u["status"] = "ditolak"; u["bukti"] = {"alasan": gal}
            _buku("tolak", id=u["id"], aksi=u["aksi"], model=u["model"], alasan=gal)
            continue
        b = bukti(u, r, stats)
        u["bukti"] = b
        if not b["ok"]:
            u["status"] = "ditolak"
            _buku("tolak", id=u["id"], aksi=u["aksi"], model=u["model"], alasan=b["alasan"])
            continue
        try:
            from core.brain import v2_otonom as ot
            base = ot.kpi(ot._trades(now - AMATI_JAM * 3600, now))
        except Exception:                                          # noqa: BLE001
            base = {"n": 0, "rata": 0.0, "pf": 0.0}
        if not terapkan(o2, r2):
            u["status"] = "ditolak"; u["bukti"] = {"alasan": "gagal_menerapkan"}
            continue
        S = {"divisi": r2, "ts_terapan": now, "beku": S.get("beku", {}), "versi": int(S.get("versi", 0)) + 1, "sebelumnya": r}
        _tulis(ROSTER, S)
        u.update(status="diterapkan", ts_terapan=now, amati=True, baseline=base)
        _buku("terapkan", id=u["id"], aksi=u["aksi"], model=u["model"], dari=u["dari"], ke=u["ke"], bukti=b, alasan=u["alasan"])
        try:
            from core.brain import v2_office as vo
            vo.catat_peristiwa("usulan_terapkan", None, None, f"Ketua mereorganisasi tim: {u['aksi']} {u['model']} ({u['dari'] or '-'} → {u['ke'] or '-'}). {b['alasan']}"[:240], "", "struktur", "info", u["id"])
            from core.ops.telegram_notifier import send_telegram_message
            send_telegram_message(f"🏢 <b>Reorganisasi tim</b>: {u['aksi']} {u['model']} ({u['dari'] or '-'} → {u['ke'] or '-'})\nAlasan Ketua: {u['alasan']}\nBukti: {b['alasan']}\nDiamati {AMATI_JAM} jam; kembali otomatis bila KPI memburuk.")
        except Exception:                                          # noqa: BLE001
            pass
        diterapkan.append(u["id"])
        break
    _tulis(USUL, U[-100:])
    return diterapkan


def pantau(sekarang: float | None = None) -> list[tuple[int, str]]:
    """Evaluasi reorganisasi yang sedang diamati: lulus, atau kembalikan struktur lama."""
    now = sekarang or time.time()
    U = _usul()
    S = _baca(ROSTER, {})
    out = []
    stats = None
    for u in U:
        if not (u["status"] == "diterapkan" and u.get("amati")):
            continue
        try:
            from core.brain import v2_otonom as ot
            sesudah = ot.kpi(ot._trades(u["ts_terapan"], now))
        except Exception:                                          # noqa: BLE001
            sesudah = {"n": 0, "rata": 0.0, "pf": 0.0, "wr": 0.0}
        base = u.get("baseline") or {"rata": 0.0, "pf": 0.0}
        umur_j = (now - u["ts_terapan"]) / 3600
        stats = stats or statistik_model(hari=max(0.1, umur_j / 24 + 0.01), sekarang=now)
        s = stats.get(u["model"]) or {"n": 0, "ok_pct": 100.0}
        masuk_aktif = u["aksi"] == "tambah" or (u["aksi"] == "pindah" and u.get("ke") != CADANGAN)
        buruk = masuk_aktif and s["n"] >= 6 and s["ok_pct"] < 60
        buruk = buruk or (sesudah["n"] >= AMATI_MIN_TRADE and sesudah["rata"] < base["rata"] - max(0.5, abs(base["rata"]) * 0.5)
                          and sesudah["pf"] < max(base["pf"], 1.0) * 0.8)
        if buruk and S.get("sebelumnya"):
            terapkan(None, S["sebelumnya"])
            S.update(divisi=S["sebelumnya"], versi=int(S.get("versi", 0)) + 1)
            S.setdefault("beku", {})[f"{u['aksi']}|{u['model']}"] = now + BEKU_S
            _tulis(ROSTER, S)
            u.update(status="dikembalikan", amati=False)
            _buku("rollback", id=u["id"], aksi=u["aksi"], model=u["model"], sesudah=sesudah, baseline=base, stat_model=s)
            out.append((u["id"], "rollback"))
        elif umur_j >= AMATI_JAM and (sesudah["n"] >= AMATI_MIN_TRADE or umur_j >= 7 * 24):
            u.update(amati=False)
            _buku("lulus", id=u["id"], aksi=u["aksi"], model=u["model"], sesudah=sesudah, baseline=base)
            out.append((u["id"], "lulus"))
    if out:
        _tulis(USUL, U[-100:])
    return out


# ───────────────────────── Ketua meninjau struktur ─────────────────────────

def blok_struktur(o2=None) -> str:
    """Teks untuk Ketua: susunan tim, kinerja tiap model (7 hari), batasan, dan kinerja trade bayangan."""
    o2 = o2 or _o2()
    r = roster_sekarang(o2)
    st = statistik_model()
    L = ["STRUKTUR TIM SAAT INI (kamu boleh mengusulkan reorganisasi; batas jumlah per divisi dan bukti dicek Python/dewan):"]
    for d, (attr, mn, mx, *_x) in DIV.items():
        L.append(f"- {d} (min {mn}, maks {mx}): " + ", ".join(f"{n} [ok {st.get(n, {}).get('ok_pct', '-')}%, n={st.get(n, {}).get('n', 0)}, {st.get(n, {}).get('ms_med', '-')}ms]" for n in r[d]))
    L.append("- cadangan (tidak dipanggil, hanya dinilai bayangan): " + ", ".join(f"{n} [ok {st.get(n, {}).get('ok_pct', '-')}%, n={st.get(n, {}).get('n', 0)}]" for n in r[CADANGAN]))
    try:
        b = json.loads((_REPO / "data/brain/v2_bayangan_ringkas.json").read_text(encoding="utf-8"))
        L.append(f"KINERJA TRADE BAYANGAN (kandidat tertolak gerbang, disimulasikan, n={b.get('n')}): " + "; ".join(
            f"net RR {k}: rata {v['rata_net']:+.1f}% menang {int(v['wr'] * 100)}% (n={v['n']})" for k, v in (b.get("pita_net_rr") or {}).items()))
    except Exception:                                              # noqa: BLE001
        pass
    L.append("Aksi: pindah (model, dari, ke), tambah (model dari cadangan, ke divisi), kurangi (model dari divisi ke cadangan). Maks 2 aksi; kosongkan bila struktur sudah baik. "
             "Alasan harus berdasar angka di atas (ok rendah, lambat, divisi kurang/berlebih). Dewan menolak usulan tanpa bukti.")
    return "\n".join(L)


def tinjau_ketua(tanya=None) -> list[int]:
    """Ketua meninjau struktur sendiri (tanpa rapat). Mengembalikan id usulan. Tidak melempar."""
    if not aktif():
        return []
    try:
        if tanya is None:                                          # klaim berbasis berkas: satu tinjauan per 20 jam walau banyak proses/utas
            try:
                if time.time() - TINJAU.stat().st_mtime < 20 * 3600:
                    return []
            except OSError:
                pass
            TINJAU.parent.mkdir(parents=True, exist_ok=True)
            TINJAU.write_text(str(time.time()), encoding="utf-8")
        o2 = _o2()
        if tanya is None:
            from core.brain import v2_office as vo
            tanya = vo._tanya_banyak
        prompt = (blok_struktur(o2) + '\n\nKamu Ketua. Nilai struktur tim berdasarkan angka di atas. Balas HANYA JSON: {"penilaian":"2 kalimat","reorg":[{"aksi":"pindah|tambah|kurangi",'
                  '"model":"nama persis","dari":"divisi","ke":"divisi","alasan":"berdasar angka"}]}')
        r = tanya([(o2.KETUA["name"], prompt)], "Kamu Ketua perusahaan trading AI yang mengelola karyawan. Balas HANYA JSON.", 90)[0]
        j = (r.get("json") or {}) if r.get("ok") else {}
        ids = ajukan(j.get("reorg") or [], "Ketua")
        _buku("tinjau", penilaian=str(j.get("penilaian") or "")[:300], n_usulan=len(ids))
        return ids
    except Exception:                                              # noqa: BLE001
        log.debug("[STRUKTUR] tinjau gagal", exc_info=True)
        return []


def tick(sekarang: float | None = None) -> list[str]:
    did: list[str] = []
    if not aktif():
        return did
    try:
        if pantau(sekarang):
            did.append("struktur_pantau")
        if putuskan(sekarang):
            did.append("struktur_putus")
    except Exception:                                              # noqa: BLE001
        log.error("[STRUKTUR] tick gagal", exc_info=True)
    return did


def status() -> dict:
    S = _baca(ROSTER, {})
    U = _usul()
    return {"aktif": aktif(), "versi": S.get("versi", 0), "ts_terapan": S.get("ts_terapan"), "usulan": U[-8:],
            "roster": S.get("divisi") or None, "beku": {k: v for k, v in (S.get("beku") or {}).items() if v > time.time()}}
