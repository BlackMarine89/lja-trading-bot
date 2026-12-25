"""v2_ide.py - Karyawan menghampiri Ketua menyampaikan ide; Ketua menanggapi, dan ide yang baik diteruskan ke jalur resmi.

Alur: (1) satu karyawan (bukan Ketua/Auditor) merumuskan SATU ide dari sudut unitnya, berdasar ingatan pribadinya dan angka nyata (akurasi keputusan,
bayangan, struktur). (2) Ia berjalan ke meja Ketua (peristiwa 'ide' di Kantor). (3) Ketua menanggapi: terima / tunda / tolak dengan alasan; bila ide berupa
perubahan parameter atau reorganisasi, Ketua mengisinya dan diteruskan ke dewan (yang tetap memeriksa bukti dan laju). (4) Semuanya jadi ingatan: karyawan
tahu ide-nya diterima atau ditolak dan mengapa; ide yang diterima/tertunda masuk agenda rapat berikutnya.
Ide bukan keputusan: tidak ada perubahan apa pun tanpa lewat usulan -> dewan -> pembuktian. Dibatasi 6 ide/hari dan hanya saat kantor tenang.
"""
from __future__ import annotations

import json
import logging
import os
import random
import re
import time
from pathlib import Path

log = logging.getLogger("v2_ide")

_REPO = Path(__file__).resolve().parents[2]
KLAIM = Path(os.environ.get("IDE_KLAIM", str(_REPO / "data/brain/v2_ide_klaim")))
LOG = Path(os.environ.get("IDE_LOG", str(_REPO / "data/brain/v2_ide.jsonl")))
MAKS_HARI = int(os.environ.get("IDE_MAKS_HARI", "6"))
JEDA_S = float(os.environ.get("IDE_JEDA_S", "5400"))
KATEGORI = ("parameter", "struktur", "data", "proses", "risiko", "lainnya")


def aktif() -> bool:
    return os.environ.get("IDE_MODE", "on").strip().lower() in ("on", "1", "true")


def _vo():
    from core.brain import v2_office as vo
    return vo


def _baca(n: int | None = None) -> list[dict]:
    out = []
    try:
        for ln in LOG.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out[-n:] if n else out


def terbaru(n: int = 8) -> list[dict]:
    return list(reversed(_baca(n)))


def _simpan(rec: dict) -> None:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _kata(t: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9/]{4,}", (t or "").lower())}


def mirip(teks: str, lama: list[dict], ambang: float = 0.6) -> bool:
    a = _kata(teks)
    if not a:
        return True
    for x in lama[-20:]:
        b = _kata(x.get("teks", ""))
        if b and len(a & b) / max(1, min(len(a), len(b))) >= ambang:
            return True
    return False


def _konteks_angka() -> str:
    """Angka nyata yang boleh dipakai karyawan merumuskan ide (tanpa mengarang)."""
    L = []
    try:
        from core.brain import v2_experience as vx
        d = vx.get()
        for k in ("entry/SKIP", "entry/VETO", "entry/ENTRY", "hold/HOLD", "exit/EXIT"):
            s = (d.get("stat") or {}).get(k)
            if s and s["n"] >= 8:
                L.append(f"{k}: n={s['n']}, tepat {s['benar_pct']}%")
    except Exception:                                              # noqa: BLE001
        pass
    try:
        b = json.loads((_REPO / "data/brain/v2_bayangan_ringkas.json").read_text(encoding="utf-8"))
        L.append("trade bayangan (kandidat tertolak, bersih): " + "; ".join(f"RR {k}: {v['rata_net']:+.1f}% (n={v['n']})" for k, v in (b.get("pita_net_rr") or {}).items()))
    except Exception:                                              # noqa: BLE001
        pass
    try:
        from core.brain import v2_struktur as vs
        r = vs.roster_sekarang()
        L.append("struktur: " + "; ".join(f"{d}={len(v)}" for d, v in r.items() if d != "cadangan"))
    except Exception:                                              # noqa: BLE001
        pass
    return "\n".join("- " + x for x in L) or "- (belum ada angka)"


def pilih_karyawan(sekarang: float | None = None) -> str | None:
    """Karyawan yang paling lama tidak bicara (adil), selain Ketua/Auditor/Pengawas."""
    vo = _vo()
    kunci = [k for k in vo.agen_keys() if not k.startswith(("ketua|", "auditor|"))]
    if not kunci:
        return None
    terakhir = {}
    for x in _baca(60):
        terakhir[x.get("agen")] = x.get("ts", 0)
    kunci.sort(key=lambda k: (terakhir.get(k, 0), random.random()))
    return kunci[0]


def rumuskan_ide(agen: str, tanya=None) -> dict | None:
    vo = _vo()
    info = vo._info_agen(agen)
    tanya = tanya or vo._tanya_banyak
    try:
        ing = vo.blok_ingatan(agen, "ide perbaikan") or ""
    except Exception:                                              # noqa: BLE001
        ing = ""
    prompt = (f"Kamu {info['model']} ({info['label']}) di LJA Trading Company. Tugasmu: {info['desc']}\n{ing}\n"
              f"ANGKA NYATA:\n{_konteks_angka()}\n\n"
              "Pikirkan SATU ide perbaikan yang menurutmu bernilai untuk tim, dari sudut pandang unitmu, berdasar angka di atas atau pengalamanmu. "
              "Jangan mengarang data. Jangan mengulang hal umum. Bila tidak ada ide yang kuat, kosongkan. "
              f'Balas HANYA JSON: {{"ide":"1-2 kalimat","kategori":"{"|".join(KATEGORI)}","alasan":"angka/pengalaman yang mendasari"}}')
    r = tanya([(info["model"], prompt)], "Kamu anggota tim trading AI yang ingin tim makin baik. Balas HANYA JSON.", 70, ringan=True)[0]
    j = (r.get("json") or {}) if r.get("ok") else {}
    teks = " ".join(str(j.get("ide") or "").split())[:300]
    if len(teks) < 15:
        return None
    kat = str(j.get("kategori") or "lainnya")
    return {"agen": agen, "teks": teks, "kategori": kat if kat in KATEGORI else "lainnya", "alasan": " ".join(str(j.get("alasan") or "").split())[:200]}


def tanggapi(ide: dict, tanya=None) -> dict:
    """Ketua menanggapi. Mengembalikan {putusan, balasan, usulan?, reorg?}."""
    vo = _vo()
    o2 = vo._o2()
    tanya = tanya or vo._tanya_banyak
    daftar = ", ".join(vo.PARAM)
    prompt = (f"Seorang karyawan ({ide['agen'].split('|')[0]}) datang ke mejamu membawa ide:\n\"{ide['teks']}\" (kategori {ide['kategori']}; dasar: {ide['alasan']})\n\n"
              f"ANGKA NYATA:\n{_konteks_angka()}\n\n"
              "Kamu Ketua yang bijak: hargai ide, tapi nilai dengan angka dan hindari membuat tim bingung. Putuskan: terima (layak diuji lewat jalur resmi), tunda (bawa ke rapat), "
              "atau tolak (beri alasan jelas). Bila ide berupa perubahan satu parameter, isi 'usulan' dengan param persis dari daftar: "
              f"{daftar}. Bila berupa reorganisasi, isi 'reorg'. Dewan akan tetap memeriksa bukti. "
              'Balas HANYA JSON: {"putusan":"terima|tunda|tolak","balasan":"1-2 kalimat kepada karyawan","usulan":{"param":"nama","nilai":angka,"judul":"...","alasan":"...","risiko":"..."} atau null,'
              '"reorg":[{"aksi":"pindah|tambah|kurangi","model":"...","dari":"...","ke":"...","alasan":"..."}] atau null}')
    r = tanya([(o2.KETUA["name"], prompt)], "Kamu Ketua perusahaan trading AI. Balas HANYA JSON.", 90)[0]
    j = (r.get("json") or {}) if r.get("ok") else {}
    put = str(j.get("putusan") or "").lower()
    if put not in ("terima", "tunda", "tolak"):
        put = "tunda"
    return {"putusan": put, "balasan": " ".join(str(j.get("balasan") or "Terima kasih, akan saya pertimbangkan di rapat.").split())[:300],
            "usulan": j.get("usulan") if isinstance(j.get("usulan"), dict) else None, "reorg": j.get("reorg") if isinstance(j.get("reorg"), list) else None}


def _teruskan(ide: dict, t: dict, uid: int) -> list[str]:
    """Ide yang diterima diteruskan ke jalur resmi (usulan parameter / reorganisasi). Dewan tetap memutus."""
    vo = _vo()
    hasil = []
    if t["putusan"] != "terima":
        return hasil
    u = t.get("usulan")
    if u:
        try:
            v = vo._validasi_usulan(u)
            if v:
                vo._w("INSERT INTO usulan(rapat_id,ts,param,nilai_lama,nilai_baru,judul,alasan,risiko,status) VALUES(?,?,?,?,?,?,?,?,?)",
                      (0, time.time(), v["param"], float(v["nilai_lama"]), float(v["nilai_baru"]), ("Ide karyawan: " + v["judul"])[:100], v["alasan"], v["risiko"], "menunggu"))
                hasil.append(f"usulan parameter {v['param']}")
        except Exception:                                          # noqa: BLE001
            log.debug("[IDE] usulan gagal", exc_info=True)
    if t.get("reorg"):
        try:
            from core.brain import v2_struktur as vs
            if vs.ajukan(t["reorg"], "Ketua (ide karyawan)", uid):
                hasil.append("usulan reorganisasi")
        except Exception:                                          # noqa: BLE001
            log.debug("[IDE] reorg gagal", exc_info=True)
    return hasil


def satu_ide(sekarang: float | None = None, tanya=None, pilih=None) -> int:
    """Satu siklus: rumuskan -> tampilkan di Kantor -> Ketua menanggapi -> teruskan -> ingatan. Mengembalikan id peristiwa / 0."""
    vo = _vo()
    now = sekarang or time.time()
    lama = _baca(200)
    hari_ini = [x for x in lama if now - x.get("ts", 0) < 86400]
    if len(hari_ini) >= MAKS_HARI or (lama and now - lama[-1].get("ts", 0) < JEDA_S):
        return 0
    agen = (pilih or pilih_karyawan)()
    if not agen:
        return 0
    if tanya is None:                                              # klaim berbasis berkas: cegah dua proses/utas merumuskan ide bersamaan
        try:
            if time.time() - KLAIM.stat().st_mtime < 600:
                return 0
        except OSError:
            pass
        KLAIM.parent.mkdir(parents=True, exist_ok=True)
        KLAIM.write_text(str(time.time()), encoding="utf-8")
    ide = rumuskan_ide(agen, tanya)
    if not ide or mirip(ide["teks"], lama):
        _simpan({"ts": now, "agen": agen, "teks": "", "status": "kosong"})
        return 0
    t = tanggapi(ide, tanya)
    uid = len(lama) + 1
    ket = f"ketua|{vo._o2().KETUA['name']}"
    teruskan = _teruskan(ide, t, uid)
    status = {"terima": "diterima", "tunda": "ditunda", "tolak": "ditolak"}[t["putusan"]]
    rec = {"id": uid, "ts": now, "agen": agen, "teks": ide["teks"], "kategori": ide["kategori"], "alasan": ide["alasan"], "status": status,
           "balasan": t["balasan"], "diteruskan": teruskan}
    _simpan(rec)
    eid = vo.catat_peristiwa("ide", agen, ket, ide["teks"], f"[{status.upper()}] {t['balasan']}", ide["kategori"], "belum_diverifikasi", uid,
                             {"status": status, "kategori": ide["kategori"], "diteruskan": teruskan})
    vo.ingat(agen, "ide", f"Ide saya ke Ketua ({ide['kategori']}): {ide['teks'][:140]} → {status}: {t['balasan'][:120]}", 6 if status == "diterima" else 4)
    vo.ingat(ket, "ide", f"Ide dari {agen.split('|')[-1]}: {ide['teks'][:140]} → saya {status}.", 4)
    return eid


def blok_agenda() -> str:
    """Ide yang diterima/ditunda 7 hari terakhir untuk agenda rapat."""
    now = time.time()
    L = [x for x in _baca(40) if x.get("status") in ("diterima", "ditunda") and now - x.get("ts", 0) < 7 * 86400][-6:]
    if not L:
        return "(belum ada ide karyawan)"
    return "\n".join(f"- [{x['status']}] {x['agen'].split('|')[-1]} ({x['kategori']}): {x['teks'][:160]}" for x in L)


def tick(sekarang: float | None = None) -> int:
    if not aktif():
        return 0
    try:
        return satu_ide(sekarang)
    except Exception:                                              # noqa: BLE001
        log.debug("[IDE] tick gagal", exc_info=True)
        return 0
