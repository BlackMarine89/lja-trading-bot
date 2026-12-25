"""Pusat data pembelajaran di SSD (17 Okt 2026, permintaan Pemilik: "jadikan pusat data pembelajaran bot ... tidak ada data yang hilang
dan bot selalu ingat pembelajarannya (yang tersimpan di SSD)").

Masalah yang ditutup:
  - backup harian 03:30 (scripts/backup_memori.sh) -> data belajar bisa hilang hingga 24 jam;
  - pemangkas data (scripts/trim_data_logs.py) memotong berkas besar (mis. jurnal kandidat 345 -> 89 MB): riwayat lama terbuang;
  - tidak ada pemulihan otomatis bila berkas belajar lokal hilang.

Cara kerja:
  ARSIP (jsonl, tambah-saja): baris baru disalin ke <SSD>/pusat/arsip/<path>; TIDAK pernah dihapus/ditimpa. Bila berkas lokal dipangkas/diputar,
    posisi lanjut dicari lewat baris terakhir yang sudah tersalin (tanpa duplikat).
  KEADAAN (json / sqlite): salinan terbaru <SSD>/pusat/keadaan/<path> + salinan harian <SSD>/pusat/harian/YYYYMMDD/<path> (tidak dirotasi).
  PULIHKAN: saat bot mulai, berkas belajar lokal yang HILANG/KOSONG dipulihkan dari SSD (arsip besar: ekor PULIHKAN_MAKS_BARIS baris).
Sinkron tiap 30 menit dari dewan otonom (v2_otonom.tick) dan saat bot mulai. SSD tidak terpasang -> dilewati, dikejar di putaran berikutnya.
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]

ARSIP = ["data/trades.jsonl", "data/live/trade_ledger.jsonl", "data/analytics/gate_bayangan.jsonl", "data/analytics/cost_gate_log.jsonl",
         "data/ai_journal/candidates.jsonl", "data/ml_trade_learning.jsonl", "data/experiments/experiment_outcomes.jsonl",
         "data/ml/win_lessons.jsonl", "data/ml/lose_lessons.jsonl", "data/analytics/entry_context_log.jsonl", "data/rekan/rekan_trades.jsonl",
         "data/analytics/tier_shadow.jsonl", "data/brain/*.jsonl"]
KEADAAN = ["data/brain/*.json", "data/paper_baseline.json", "data/trade_quality_memory.json", "data/pair_affinity_memory.json",
           "data/pair_execution_intelligence.json", "data/setup_clusters.json", "data/adaptive_feedback_state.json", "data/ml_adaptive_weights.json",
           "data/rekan/*.json"]
SQLITE = ["data/brain/v2_memory.db"]
PULIH_PENUH = {"data/trades.jsonl", "data/live/trade_ledger.jsonl", "data/analytics/gate_bayangan.jsonl", "data/brain/trade_belajar.jsonl",
               "data/brain/aturan_buku.jsonl", "data/brain/memory_outcomes.jsonl"}


def akar() -> Path:
    return Path(os.environ.get("PUSAT_MEMORI_DIR", str(Path(__file__).resolve().parents[2] / "data" / "pusat_memori")))


def aktif() -> bool:
    return os.environ.get("PUSAT_MEMORI_MODE", "on").strip().lower() not in ("off", "0", "false")


def terpasang() -> bool:
    return akar().parent.is_dir()


def _repo() -> Path:
    return Path(os.environ.get("PUSAT_MEMORI_REPO", str(_REPO)))


def _daftar(pola: list[str]) -> list[str]:
    out: list[str] = []
    r = _repo()
    for p in pola:
        for f in sorted(glob.glob(str(r / p))):
            rel = os.path.relpath(f, r)
            if rel not in out and os.path.isfile(f):
                out.append(rel)
    return out


def _h(b: bytes) -> str:
    return hashlib.sha1(b).hexdigest()


def _katalog_path() -> Path:
    return akar() / "katalog.json"


def _muat_katalog() -> dict:
    try:
        return json.loads(_katalog_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"arsip": {}, "keadaan": {}}


def _simpan_katalog(k: dict) -> None:
    p = _katalog_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(k, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _sinkron_arsip(rel: str, st: dict) -> int:
    """Salin baris lengkap yang belum tersalin. Mengembalikan jumlah byte ditambahkan."""
    src = _repo() / rel
    dst = akar() / "arsip" / rel
    try:
        size = src.stat().st_size
    except OSError:
        return 0
    if size == 0:
        return 0
    with src.open("rb") as f:
        kepala = f.readline()
        mulai = None
        if st.get("kepala") == _h(kepala) and size >= int(st.get("offset", 0)):
            mulai = int(st.get("offset", 0))
        elif st.get("ekor"):
            # berkas dipangkas/diputar: cari baris terakhir yang sudah tersalin
            f.seek(0)
            pos = 0
            for ln in f:
                pos += len(ln)
                if _h(ln.rstrip(b"\n")) == st["ekor"]:
                    mulai = pos
            if mulai is None:
                mulai = 0
                st["lompat"] = int(st.get("lompat", 0)) + 1
        else:
            mulai = 0
        if mulai >= size:
            st.update(kepala=_h(kepala), offset=size)
            return 0
        # salin bertahap (8 MB) sampai baris lengkap terakhir; tidak memuat berkas besar ke memori
        f.seek(max(mulai, size - 1048576))
        sisa = f.read(size - max(mulai, size - 1048576))
        nl = sisa.rfind(b"\n")
        if nl < 0 and max(mulai, size - 1048576) == mulai:
            return 0                                               # baris belum lengkap: tunggu putaran berikutnya
        batas = max(mulai, size - 1048576) + nl + 1 if nl >= 0 else mulai
        if batas <= mulai:
            return 0
        ekor = sisa[: nl].rsplit(b"\n", 1)[-1] if nl >= 0 else b""
        dst.parent.mkdir(parents=True, exist_ok=True)
        f.seek(mulai)
        n = 0
        with dst.open("ab") as g:
            while n < batas - mulai:
                blok = f.read(min(8 * 1048576, batas - mulai - n))
                if not blok:
                    break
                g.write(blok)
                n += len(blok)
            g.flush()
            os.fsync(g.fileno())
    st.update(kepala=_h(kepala), offset=mulai + n, ekor=_h(ekor), ts=time.time(), total_byte=int(st.get("total_byte", 0)) + n)
    return n


def _sinkron_keadaan(rel: str, st: dict, hari: str) -> bool:
    src = _repo() / rel
    try:
        b = src.read_bytes()
    except OSError:
        return False
    h = _h(b)
    if st.get("hash") == h:
        return False
    for dst in (akar() / "keadaan" / rel, akar() / "harian" / hari / rel):
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        tmp.write_bytes(b)
        os.replace(tmp, dst)
    st.update(hash=h, ts=time.time(), byte=len(b))
    return True


def _sinkron_sqlite(rel: str, st: dict, hari: str) -> bool:
    src = _repo() / rel
    if not src.is_file():
        return False
    if time.time() - float(st.get("ts", 0)) < float(os.environ.get("PUSAT_SQLITE_JEDA_S", "3600") or 3600):
        return False
    for dst in (akar() / "keadaan" / rel, akar() / "harian" / hari / rel):
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        a = sqlite3.connect(str(src))
        b = sqlite3.connect(str(tmp))
        try:
            a.backup(b)
        finally:
            b.close()                                              # wajib ditutup sebelum os.replace (Windows: WinError 32 bila masih terbuka)
            a.close()
        os.replace(tmp, dst)
    st.update(ts=time.time())
    return True


def _rahasia(rel: str) -> bool:
    n = os.path.basename(rel).lower()
    return "env" in n or n.endswith((".key", ".pem")) or "secret" in n or "token" in n


def _sinkron_riwayat() -> int:
    """Salin berkas data/archive yang belum ada (atau berbeda ukuran) di SSD. Berkas rahasia (.env & sejenisnya) dilewati."""
    src = _repo() / "data/archive"
    n = 0
    for f in glob.glob(str(src / "**" / "*"), recursive=True):
        if not os.path.isfile(f):
            continue
        rel = os.path.relpath(f, _repo())
        if _rahasia(rel):
            continue
        dst = akar() / "riwayat" / rel
        try:
            if dst.is_file() and dst.stat().st_size == os.path.getsize(f):
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            n += 1
        except OSError:
            continue
    return n


def sinkron() -> dict:
    """Satu putaran sinkron. Tidak melempar. Mengembalikan ringkasan (juga ditulis ke data/brain/pusat_status.json)."""
    hasil = {"ts": time.time(), "terpasang": False, "arsip_byte": 0, "arsip_berkas": 0, "keadaan_berubah": 0, "galat": []}
    if not aktif():
        hasil["galat"].append("mati")
        return hasil
    if not terpasang():
        hasil["galat"].append(f"SSD tidak terpasang ({akar().parent})")
        _status(hasil)
        return hasil
    hasil["terpasang"] = True
    try:
        akar().mkdir(parents=True, exist_ok=True)
        k = _muat_katalog()
        hari = time.strftime("%Y%m%d")
        for rel in _daftar(ARSIP):
            try:
                n = _sinkron_arsip(rel, k["arsip"].setdefault(rel, {}))
                if n:
                    hasil["arsip_byte"] += n
                    hasil["arsip_berkas"] += 1
            except Exception as e:                                 # noqa: BLE001
                hasil["galat"].append(f"{rel}: {e}")
        for rel in _daftar(KEADAAN):
            try:
                if _sinkron_keadaan(rel, k["keadaan"].setdefault(rel, {}), hari):
                    hasil["keadaan_berubah"] += 1
            except Exception as e:                                 # noqa: BLE001
                hasil["galat"].append(f"{rel}: {e}")
        for rel in _daftar(SQLITE):
            try:
                _sinkron_sqlite(rel, k.setdefault("sqlite", {}).setdefault(rel, {}), hari)
            except Exception as e:                                 # noqa: BLE001
                hasil["galat"].append(f"{rel}: {e}")
        try:                                                       # riwayat (data/archive: arsip reset & trade lama) disalin sekali, tanpa berkas rahasia
            hasil["riwayat_baru"] = _sinkron_riwayat()
        except Exception as e:                                     # noqa: BLE001
            hasil["galat"].append(f"riwayat: {e}")
        k["terakhir"] = time.time()
        _simpan_katalog(k)
        hasil["total_arsip_byte"] = sum(int(v.get("total_byte", 0)) for v in k["arsip"].values())
        hasil["n_arsip"], hasil["n_keadaan"] = len(k["arsip"]), len(k["keadaan"])
    except Exception as e:                                         # noqa: BLE001
        hasil["galat"].append(str(e))
        log.warning("[PUSAT] sinkron gagal", exc_info=True)
    _status(hasil)
    if hasil["arsip_byte"] or hasil["keadaan_berubah"]:
        log.info("[PUSAT] sinkron: +%d byte arsip (%d berkas), %d keadaan berubah, galat=%d",
                 hasil["arsip_byte"], hasil["arsip_berkas"], hasil["keadaan_berubah"], len(hasil["galat"]))
    return hasil


def _status(h: dict) -> None:
    try:
        p = _repo() / "data/brain/pusat_status.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(h, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def pulihkan() -> list[str]:
    """Pulihkan berkas belajar lokal yang HILANG atau KOSONG dari SSD. Tidak menimpa berkas lokal yang berisi."""
    out: list[str] = []
    if not (aktif() and terpasang()):
        return out
    maks = int(os.environ.get("PULIHKAN_MAKS_BARIS", "60000") or 60000)
    r = _repo()
    # 19 Okt 2026: reset ekuitas yang DISENGAJA mengosongkan riwayat trade; tanpa penanda ini berkas kosong itu dipulihkan dari SSD
    # dan reset batal (PC Lucky: trade_ledger.jsonl kembali penuh). Riwayat lama tetap utuh di arsip SSD (tambah-saja).
    try:
        sengaja = {str(x).replace("\\", "/") for x in json.loads((r / "data" / "reset_ekuitas.json").read_text(encoding="utf-8")).get("dikosongkan", [])}
    except (OSError, ValueError):
        sengaja = set()
    try:
        for f in glob.glob(str(akar() / "arsip" / "**" / "*.jsonl"), recursive=True):
            rel = os.path.relpath(f, akar() / "arsip")
            lok = r / rel
            if lok.exists() and lok.stat().st_size > 0:
                continue
            if rel.replace("\\", "/") in sengaja:
                log.info("[PUSAT] %s sengaja dikosongkan (reset ekuitas) — tidak dipulihkan", rel)
                continue
            lok.parent.mkdir(parents=True, exist_ok=True)
            if rel in PULIH_PENUH or os.path.getsize(f) < 50 * 1024 * 1024:
                shutil.copyfile(f, lok)
            else:
                with open(f, "rb") as a:
                    baris = a.read().splitlines(keepends=True)[-maks:]
                lok.write_bytes(b"".join(baris))
            out.append(rel)
        for base in ("keadaan",):
            for f in glob.glob(str(akar() / base / "**" / "*"), recursive=True):
                if not os.path.isfile(f) or f.endswith(".tmp"):
                    continue
                rel = os.path.relpath(f, akar() / base)
                lok = r / rel
                if lok.exists() and lok.stat().st_size > 0:
                    continue
                lok.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(f, lok)
                out.append(rel)
        # katalog mengikuti berkas yang dipulihkan (offset dihitung ulang dari baris terakhir)
        if out:
            k = _muat_katalog()
            for rel in out:
                k["arsip"].pop(rel, None)
                ar = akar() / "arsip" / rel
                if ar.is_file():
                    with ar.open("rb") as a:
                        a.seek(max(0, ar.stat().st_size - 65536))
                        ekor = a.read().rstrip(b"\n").rsplit(b"\n", 1)[-1]
                    k["arsip"][rel] = {"ekor": _h(ekor), "kepala": None, "offset": 0, "total_byte": ar.stat().st_size}
            _simpan_katalog(k)
            log.warning("[PUSAT] %d berkas belajar dipulihkan dari SSD: %s", len(out), ", ".join(out[:8]))
    except Exception:                                              # noqa: BLE001
        log.warning("[PUSAT] pulihkan gagal", exc_info=True)
    return out
