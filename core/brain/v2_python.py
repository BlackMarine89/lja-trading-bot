"""Karyawan Python (18 Okt 2026, permintaan Pemilik: "jadikan python seperti karyawan ... posisinya di bawah Ketua dan bisa disesuaikan oleh Ketua").

Python = karyawan aturan: bekerja tiap detik tanpa biaya LLM (gerbang biaya, penjaga posisi sehat, tangga keluar, lantai trailing,
trade belajar, bukti setup, karakter adaptif). Ketua adalah atasannya: Ketua boleh MENYETEL setelan kerja Python lewat field JSON
"setel_python" di jawabannya. Pagar Ketua atas Python (dicek di sini, bukan dipercayakan ke LLM):
  * hanya setelan di daftar SETELAN, dijepit ke batas min/maks; pagar inti (SL min/maks, batas tolak SL, gerbang otak) TIDAK ada di daftar;
  * satu perubahan maksimal 25% rentang; tiap setelan paling cepat diubah lagi PY_SETEL_JEDA_PARAM_JAM (6) jam;
  * maks 2 perubahan per jawaban, PY_SETEL_MAKS_HARI (6) per hari; alasan wajib (>= 15 huruf);
  * setelan yang juga diatur usulan rapat (persetujuan Pemilik, v2_office.PARAM) hanya ditampilkan, tidak disetel Ketua.
Nilai tersimpan di data/brain/python_setelan.json dan dipulihkan saat bot start; Pemilik bisa mengembalikan ke bawaan dari dashboard.
Ketua melihat blok setelan tiap PY_SETEL_BLOK_JAM (3) jam (hemat token), bersama ekspektasi 10 trade terakhir untuk menilai dampaknya.
PY_SETEL_MODE=off mematikan penyetelan oleh Ketua (Python tetap bekerja dengan setelan .env).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("v2_python")
_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("PY_SETELAN_BERKAS", str(_REPO / "data/brain/python_setelan.json")))
_KUNCI = threading.Lock()
_STATE: dict = {"terapan": False, "blok_ts": 0.0, "mtime": 0.0, "dipasang": set()}

TUGAS: list[dict] = [
    {"id": "gerbang_biaya", "nama": "Gerbang biaya", "kerja": "menghitung biaya putaran & net RR tiap kandidat; kandidat yang tak menutup biaya gugur sebelum ke tim"},
    {"id": "posisi_sehat", "nama": "Penjaga posisi sehat", "kerja": "posisi yang sehat (PnL, jarak SL, retrace, PQS) dijaga Python tanpa memanggil LLM; yang memburuk dinaikkan ke tim/Ketua"},
    {"id": "tangga", "nama": "Tangga keluar", "kerja": "mengunci untung bertahap mendekati target: jual tahap 1, tahap 2, sisa dikunci dekat puncak"},
    {"id": "trailing", "nama": "Lantai trailing", "kerja": "setelah untung mencapai sebagian jarak target, pasang lantai agar posisi hijau tidak berbalik rugi"},
    {"id": "disiplin_rugi", "nama": "Disiplin rugi", "kerja": "posisi rugi melewati batas wajib punya bukti pemulihan berangka atau dipotong"},
    {"id": "belajar", "nama": "Trade belajar & pola pemenang", "kerja": "membuka trade kecil untuk belajar dan mengulang setup yang terbukti menang (trading kontinu)"},
    {"id": "mufakat", "nama": "Mufakat tim", "kerja": "kandidat dengan skor juri tinggi & skenario searah dieksekusi walau Ketua tidak memilih"},
    {"id": "bukti", "nama": "Pengolah bukti & karakter", "kerja": "menghitung bukti setup (bobot kebaruan) dan faktor karakter adaptif dari 10 trade terakhir"},
]

# kunci env -> setelan. Semua dibaca modul pemakai SAAT dipakai, jadi perubahan langsung berlaku.
SETELAN: dict[str, dict] = {
    "COST_MIN_NET_RR_SHORT": {"tugas": "gerbang_biaya", "label": "net RR minimum short", "min": 0.6, "max": 2.0, "bawaan": 0.8},
    "TANGGA_JUAL_1": {"tugas": "tangga", "label": "jual tahap 1 (% posisi)", "min": 20.0, "max": 50.0, "bawaan": 30.0},
    "TANGGA_JUAL_2": {"tugas": "tangga", "label": "jual tahap 2 (% sisa)", "min": 25.0, "max": 60.0, "bawaan": 43.0},
    "TANGGA_KEEP_AKHIR": {"tugas": "tangga", "label": "sisa terakhir dikunci (pecahan puncak)", "min": 0.6, "max": 0.9, "bawaan": 0.75},
    "TRAIL_ARM_FRAC_TARGET": {"tugas": "trailing", "label": "lantai aktif setelah untung (pecahan jarak target)", "min": 0.25, "max": 0.7, "bawaan": 0.4},
    "TRAIL_MIN_LOCK_PCT": {"tugas": "trailing", "label": "lantai minimum (%)", "min": 1.5, "max": 4.0, "bawaan": 2.3},
    "TRAIL_IMPAS_PCT": {"tugas": "trailing", "label": "untung dikunci saat puncak >= 3% (%)", "min": 1.0, "max": 2.5, "bawaan": 1.5},
    "TRAIL_IMPAS_PICU_PCT": {"tugas": "trailing", "label": "pengaman impas aktif saat puncak (%)", "min": 1.0, "max": 3.0, "bawaan": 2.0},
    "TRAIL_IMPAS_KUNCI_PCT": {"tugas": "trailing", "label": "pengaman impas mengunci (%)", "min": 0.2, "max": 1.0, "bawaan": 0.5},
    "HOLD_MIN_RUGI_EXIT_PCT": {"tugas": "disiplin_rugi", "label": "rugi yang wajib berbukti pemulihan (%)", "min": 1.0, "max": 3.5, "bawaan": 2.0},
    "BELAJAR_MIN_JURY": {"tugas": "belajar", "label": "skor juri minimum trade belajar", "min": 15.0, "max": 45.0, "bawaan": 25.0},
    "BELAJAR_SIZE_PCT": {"tugas": "belajar", "label": "ukuran trade belajar (pecahan ekuitas, sebelum karakter)", "min": 0.02, "max": 0.06, "bawaan": 0.03},
    "POLA_MIN_JURY": {"tugas": "belajar", "label": "skor juri minimum pola pemenang", "min": 15.0, "max": 45.0, "bawaan": 25.0},
    "POLA_SIZE_PCT": {"tugas": "belajar", "label": "ukuran pola pemenang (sebelum karakter)", "min": 0.03, "max": 0.08, "bawaan": 0.05},
    "MUFAKAT_MIN_JURY": {"tugas": "mufakat", "label": "skor juri minimum mufakat", "min": 45.0, "max": 75.0, "bawaan": 55.0},
    "BUKTI_PARUH_HARI": {"tugas": "bukti", "label": "paruh waktu bukti (hari)", "min": 1.0, "max": 10.0, "bawaan": 3.0},
    "KARAKTER_MIN": {"tugas": "bukti", "label": "faktor karakter terendah", "min": 0.4, "max": 0.9, "bawaan": 0.6},
    "KARAKTER_MAKS": {"tugas": "bukti", "label": "faktor karakter tertinggi", "min": 1.1, "max": 1.6, "bawaan": 1.4},
}

# hanya ditampilkan (diatur usulan rapat yang disetujui Pemilik / pagar): tugas -> [(env, label, bawaan)]
LIHAT_SAJA: dict[str, list[tuple[str, str, float]]] = {
    "gerbang_biaya": [("COST_MIN_NET_RR", "net RR minimum long", 1.0), ("COST_HARD_SL_MIN_PCT", "SL minimum % (pagar inti)", 4.0)],
    "posisi_sehat": [("TIER_SEHAT_PNL_MIN", "PnL minimum sehat %", -1.0), ("TIER_SEHAT_DSL_MIN", "jarak minimum ke SL %", 3.0),
                     ("TIER_SEHAT_RETRACE_MAX", "retrace maksimum %", 40.0), ("TIER_KETUA_PNL_PCT", "PnL yang memanggil Ketua %", -3.0)],
}


def _envf(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, "") or d)
    except ValueError:
        return d


def aktif() -> bool:
    return os.environ.get("PY_SETEL_MODE", "on").strip().lower() != "off"


def _baca() -> dict:
    try:
        d = json.loads(BERKAS.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _simpan(d: dict) -> None:
    BERKAS.parent.mkdir(parents=True, exist_ok=True)
    tmp = BERKAS.with_suffix(".%d.tmp" % os.getpid())
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, BERKAS)


def _bawaan_env() -> dict:
    """Nilai .env saat pertama kali dimuat (sebelum disetel Ketua) — patokan 'kembalikan bawaan'."""
    d = _baca()
    b = d.get("bawaan_env") or {}
    ubah = False
    for k, s in SETELAN.items():
        if k not in b:
            b[k] = _envf(k, s["bawaan"])
            ubah = True
    if ubah:
        d["bawaan_env"] = b
        _simpan(d)
    return b


def sinkron(paksa: bool = False) -> int:
    """Samakan os.environ proses ini dengan berkas setelan (dipanggil tiap siklus; murah: hanya stat bila berkas tak berubah).
    Setelan yang dihapus dari berkas (dikembalikan Pemilik lewat dashboard, proses lain) dipulihkan ke bawaan .env. Tidak melempar."""
    try:
        mt = BERKAS.stat().st_mtime if BERKAS.exists() else 0.0
        if not paksa and mt == _STATE["mtime"]:
            return 0
        n = 0
        with _KUNCI:
            d = _baca()
            b = d.get("bawaan_env") or {}
            nil = d.get("nilai") or {}
            for k, v in nil.items():
                s = SETELAN.get(k)
                if s:
                    os.environ[k] = str(round(min(s["max"], max(s["min"], float(v))), 4))
                    _STATE["dipasang"].add(k)
                    n += 1
            for k in list(_STATE["dipasang"]):
                if k not in nil:
                    os.environ[k] = str(b.get(k, SETELAN[k]["bawaan"]))
                    _STATE["dipasang"].discard(k)
            _STATE["mtime"] = BERKAS.stat().st_mtime if BERKAS.exists() else 0.0
        return n
    except Exception:                                              # noqa: BLE001
        log.warning("[PYTHON] sinkron setelan gagal", exc_info=True)
        return 0


def terapkan_tersimpan() -> int:
    """Pulihkan setelan yang pernah disetel Ketua (sekali per proses; selanjutnya sinkron tiap siklus). Tidak melempar."""
    if _STATE["terapan"]:
        return sinkron()
    _STATE["terapan"] = True
    try:
        with _KUNCI:
            _bawaan_env()
    except Exception:                                              # noqa: BLE001
        log.warning("[PYTHON] bawaan setelan gagal dicatat", exc_info=True)
    n = sinkron(paksa=True)
    if n:
        log.info("[PYTHON] %d setelan dari Ketua dipulihkan", n)
    return n


def nilai(k: str) -> float:
    return _envf(k, SETELAN[k]["bawaan"]) if k in SETELAN else 0.0


def _eks() -> float | None:
    try:
        from core.brain import kurva_belajar as _kb
        return json.loads(_kb.BERKAS.read_text(encoding="utf-8")).get("ekspektasi_10_terakhir")
    except Exception:                                              # noqa: BLE001
        return None


def setel(daftar, oleh: str = "Ketua", sekarang: float | None = None) -> list[dict]:
    """Terapkan penyetelan dari Ketua. Kembalikan daftar hasil [{param, lama, baru, status, alasan}]. Tidak melempar."""
    hasil: list[dict] = []
    if not aktif() or not isinstance(daftar, list) or not daftar:
        return hasil
    terapkan_tersimpan()
    now = time.time() if sekarang is None else sekarang
    jeda = _envf("PY_SETEL_JEDA_PARAM_JAM", 6.0) * 3600
    maks_hari = int(_envf("PY_SETEL_MAKS_HARI", 6))
    with _KUNCI:
        d = _baca()
        riw = d.setdefault("riwayat", [])
        nil = d.setdefault("nilai", {})
        n_hari = sum(1 for r in riw if r.get("status") == "diterapkan" and now - float(r.get("ts", 0)) < 86400)
        for u in daftar[:4]:
            if not isinstance(u, dict):
                continue
            k = str(u.get("param") or "").strip().upper()
            alasan = " ".join(str(u.get("alasan") or "").split())[:240]
            r = {"ts": now, "oleh": oleh, "param": k, "alasan": alasan}
            try:
                s = SETELAN.get(k)
                if not s:
                    r["status"] = "ditolak: bukan setelan Python yang boleh disetel"
                elif len(alasan) < 15:
                    r["status"] = "ditolak: alasan kosong/terlalu pendek"
                elif sum(1 for x in hasil if x.get("status") == "diterapkan") >= 2:
                    r["status"] = "ditolak: maks 2 perubahan per keputusan"
                elif n_hari >= maks_hari:
                    r["status"] = f"ditolak: batas {maks_hari} perubahan/hari"
                elif any(x.get("param") == k and x.get("status") == "diterapkan" and now - float(x.get("ts", 0)) < jeda for x in riw):
                    r["status"] = f"ditolak: {k} baru disetel (< {jeda / 3600:.0f} jam)"
                else:
                    lama = nilai(k)
                    maju = 0.25 * (s["max"] - s["min"])
                    baru = min(s["max"], max(s["min"], float(u.get("nilai"))))
                    baru = round(min(lama + maju, max(lama - maju, baru)), 4)
                    r.update(lama=lama, baru=baru)
                    if abs(baru - lama) < 1e-9:
                        r["status"] = "ditolak: nilai sama"
                    else:
                        os.environ[k] = str(baru)
                        _STATE["dipasang"].add(k)
                        nil[k] = baru
                        r["status"] = "diterapkan"
                        r["eks_saat"] = _eks()
                        n_hari += 1
                        log.info("[PYTHON] %s menyetel %s %s -> %s (%s)", oleh, k, lama, baru, alasan[:80])
            except (TypeError, ValueError):
                r["status"] = "ditolak: nilai bukan angka"
            riw.append(r)
            hasil.append(r)
        d["riwayat"] = riw[-200:]
        _simpan(d)
        _STATE["mtime"] = BERKAS.stat().st_mtime
    return hasil


def kembalikan(k: str | None = None, oleh: str = "Pemilik") -> int:
    """Kembalikan satu setelan (atau semua bila k None) ke nilai .env awal."""
    terapkan_tersimpan()
    with _KUNCI:
        d = _baca()
        b = d.get("bawaan_env") or {}
        nil = d.setdefault("nilai", {})
        ks = [k] if k else list(nil)
        n = 0
        for x in ks:
            if x in nil and x in SETELAN:
                v = float(b.get(x, SETELAN[x]["bawaan"]))
                d.setdefault("riwayat", []).append({"ts": time.time(), "oleh": oleh, "param": x, "lama": nilai(x), "baru": v,
                                                    "status": "dikembalikan", "alasan": "dikembalikan ke bawaan .env"})
                os.environ[x] = str(v)
                _STATE["dipasang"].discard(x)
                nil.pop(x, None)
                n += 1
        _simpan(d)
        _STATE["mtime"] = BERKAS.stat().st_mtime
    return n


def blok_ketua(paksa: bool = False) -> str:
    """Blok prompt Ketua: tugas & setelan Python. Hanya tiap PY_SETEL_BLOK_JAM jam (hemat token) kecuali paksa; jatah dihitung lewat tandai_terkirim()."""
    if not aktif():
        return ""
    terapkan_tersimpan()
    now = time.time()
    if not paksa and now - _STATE["blok_ts"] < _envf("PY_SETEL_BLOK_JAM", 3.0) * 3600:
        return ""
    eks = _eks()
    L = ["\nKARYAWAN PYTHON (bawahanmu; bekerja tiap detik tanpa LLM). Kamu BOLEH menyetel cara kerjanya bila data mendukung — "
         f"ekspektasi 10 trade terakhir: {('%+.2f%%' % eks) if eks is not None else '?'}/trade. Setelan (nilai sekarang, batas):"]
    for k, s in SETELAN.items():
        L.append(f"- {k} = {nilai(k):g} ({s['min']:g}-{s['max']:g}) — {s['label']}")
    riw = [r for r in (_baca().get("riwayat") or []) if r.get("status") == "diterapkan"][-4:]
    if riw:
        L.append("Setelanmu sebelumnya: " + "; ".join(f"{time.strftime('%d/%m %H:%M', time.localtime(r['ts']))} {r['param']} {r.get('lama'):g}->{r.get('baru'):g}"
                                                      + (f" (eks saat itu {r['eks_saat']:+.2f}%)" if r.get("eks_saat") is not None else "") for r in riw))
    L.append('Untuk menyetel, tambahkan field JSON "setel_python":[{"param":"TANGGA_JUAL_1","nilai":35,"alasan":"bukti berangka"}] '
             "(maks 2, perubahan maks 25% rentang, tiap setelan sekali per 6 jam). Kosongkan bila setelan sudah pas. Pagar inti SL tidak bisa disetel.\n")
    return "\n".join(L)


def tandai_terkirim() -> None:
    """Dipanggil setelah Ketua BENAR-BENAR menerima blok (siklus rutin tanpa Ketua tidak menghabiskan jatah 3 jam)."""
    _STATE["blok_ts"] = time.time()


def _kerja_24j() -> dict:
    """Ringkas kerja 24 jam dari v2_runs.jsonl: siklus diputuskan Tim/Python vs Ketua."""
    out = {"python_tim": 0, "ketua": 0}
    try:
        for ln in (_REPO / "data/brain/v2_runs.jsonl").read_text(encoding="utf-8").splitlines()[-800:]:
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            if time.time() - float(r.get("ts") or 0) > 86400:
                continue
            if r.get("oleh") == "Ketua":
                out["ketua"] += 1
            elif r.get("oleh"):
                out["python_tim"] += 1
    except OSError:
        pass
    return out


def status() -> dict:
    """Untuk dashboard: jabatan, tugas beserta setelannya, riwayat penyetelan."""
    terapkan_tersimpan()
    d = _baca()
    b = d.get("bawaan_env") or {}
    tugas = []
    for t in TUGAS:
        st = [{"param": k, "label": s["label"], "nilai": nilai(k), "min": s["min"], "max": s["max"], "bawaan": b.get(k, s["bawaan"]),
               "disetel": k in (d.get("nilai") or {}), "boleh_ketua": True} for k, s in SETELAN.items() if s["tugas"] == t["id"]]
        st += [{"param": k, "label": lbl, "nilai": _envf(k, bw), "boleh_ketua": False} for k, lbl, bw in LIHAT_SAJA.get(t["id"], [])]
        tugas.append(dict(t, setelan=st))
    try:
        from core.brain import kurva_belajar as _kb
        fk = _kb.faktor_karakter()
    except Exception:                                              # noqa: BLE001
        fk = None
    return {"jabatan": "Karyawan aturan (di bawah Ketua)", "atasan": "Ketua", "aktif_setel": aktif(), "tugas": tugas,
            "riwayat": (d.get("riwayat") or [])[-12:][::-1], "kerja_24j": _kerja_24j(), "faktor_karakter": fk}
