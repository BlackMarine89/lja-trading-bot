"""
Sumber keputusan Hermes untuk jalur utama.

TUGASNYA SEMPIT DENGAN SENGAJA
════════════════════════════════════════════════════════════════════════
Menjawab satu pertanyaan: "apakah Hermes menyuruh masuk pair ini
SEKARANG, dan dengan parameter apa?"

Tidak memutuskan, tidak membuka posisi, tidak menyentuh uang. Ia membaca,
memvalidasi lewat `contract.py`, dan mengembalikan Keputusan atau None.

ANTI-DUPLIKAT ADALAH BAGIAN DARI KEBENARAN, BUKAN OPTIMASI
────────────────────────────────────────────────────────────────────────
Jalur entry berjalan tiap siklus. Tanpa penanda "sudah dipakai", satu
keputusan Hermes akan dieksekusi berulang kali — pair yang sama dibuka
lagi dan lagi sampai kuota habis.

`hermes_brain` sudah punya masalah ini dan menyelesaikannya dengan daftar
`seen_ids`. Di sini dipakai berkas terpisah supaya buku simulasi dan
jalur utama tidak saling menghapus jejak: satu keputusan boleh dipakai
SEKALI oleh masing-masing, dan itu memang yang diinginkan selama
keduanya berjalan berdampingan.

MEMBACA DARI EKOR, BUKAN SELURUH BERKAS
────────────────────────────────────────────────────────────────────────
Berkas keputusan tumbuh terus. Membacanya utuh tiap siklus akan makin
lambat seiring waktu — jenis pembusukan yang tidak terlihat di hari
pertama dan menyakitkan di minggu keempat.
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from core.brain import contract as C

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DECISIONS = os.path.join(_REPO, "data", "experiments", "hermes_brain_decisions.jsonl")
_DIPAKAI = os.path.join(_REPO, "data", "analytics", "brain_used_ids.json")

_EKOR_BYTE = 2_000_000          # ~2 MB terakhir sudah jauh lebih dari cukup
_SIMPAN_ID = 2000

_cache: dict[str, Any] = {"mtime": 0.0, "rows": []}


def _muat_dipakai() -> set[str]:
    try:
        if os.path.isfile(_DIPAKAI):
            d = json.loads(open(_DIPAKAI, encoding="utf-8").read())
            if isinstance(d, list):
                return set(d)
    except Exception:
        log.debug("[BRAIN_SRC] gagal membaca daftar id terpakai", exc_info=True)
    return set()


def _simpan_dipakai(ids: set[str]) -> None:
    try:
        os.makedirs(os.path.dirname(_DIPAKAI), exist_ok=True)
        potong = list(ids)[-_SIMPAN_ID:]
        tmp = _DIPAKAI + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(potong, fh)
        os.replace(tmp, _DIPAKAI)
    except Exception:
        log.debug("[BRAIN_SRC] gagal menyimpan daftar id terpakai", exc_info=True)


def _input_otak_aturan_aktif() -> bool:
    """Otak aturan (job com.jarvis.hermesbrain) SUDAH DIPENSIUNKAN 5 Okt 2026.

    Satu-satunya otak adalah Master LLM (orchestrator), yang masuk lewat blok H46 di
    main.py dan menolak semua pagar lama. Rekaman otak aturan di berkas ini tidak boleh
    lagi menjadi perintah exit, usulan watchlist, atau izin gate. Set RULE_BRAIN_INPUT=1
    hanya bila job itu sengaja dihidupkan kembali.
    """
    return os.environ.get("RULE_BRAIN_INPUT", "0").strip().lower() in ("1", "true", "yes", "on")


def _baca_ekor() -> list[dict]:
    """Baca ekor berkas keputusan, dengan cache berbasis mtime."""
    if not _input_otak_aturan_aktif():
        return []
    try:
        if not os.path.isfile(_DECISIONS):
            return []
        mt = os.path.getmtime(_DECISIONS)
        if mt == _cache["mtime"]:
            return _cache["rows"]

        ukuran = os.path.getsize(_DECISIONS)
        rows: list[dict] = []
        with open(_DECISIONS, "rb") as fh:
            if ukuran > _EKOR_BYTE:
                fh.seek(ukuran - _EKOR_BYTE)
                fh.readline()          # buang baris yang terpotong
            for baris in fh:
                try:
                    rows.append(json.loads(baris.decode("utf-8")))
                except Exception:
                    continue
        _cache["mtime"] = mt
        _cache["rows"] = rows
        return rows
    except Exception:
        log.debug("[BRAIN_SRC] gagal membaca keputusan", exc_info=True)
        return []


def keputusan_untuk(pair: str, *, sekarang: float | None = None) -> C.Keputusan | None:
    """
    Keputusan `enter` TERBARU yang masih berlaku untuk `pair`, atau None.

    None berarti "Hermes tidak menyuruh masuk pair ini" — itu jawaban yang
    sah, bukan kegagalan. Saat otak memegang kendali, None = tidak masuk.

    Keputusan yang dikembalikan BELUM ditandai terpakai; pemanggil harus
    memanggil `tandai_terpakai()` setelah benar-benar membuka posisi.
    Memisahkan keduanya mencegah satu keputusan hangus karena ditolak
    pagar — ia masih bisa dipakai siklus berikutnya kalau kondisinya
    berubah.
    """
    pair = str(pair or "").strip().upper()
    if not pair:
        return None

    sekarang = time.time() if sekarang is None else sekarang
    dipakai = _muat_dipakai()

    kandidat: C.Keputusan | None = None
    for rec in reversed(_baca_ekor()):          # terbaru dulu
        try:
            if str(rec.get("pair") or "").strip().upper() != pair:
                continue
            if str(rec.get("candidate_id") or "") in dipakai:
                continue
            k = C.parse(rec, sekarang=sekarang)
        except C.Tolak as e:
            C.catat_tolak(rec, str(e))
            continue
        except Exception:
            continue
        if k.aksi == "enter":
            kandidat = k
            break
        if k.aksi == "skip":
            # Skip TERBARU untuk pair ini adalah jawaban: jangan masuk.
            # Membiarkan keputusan 'enter' yang lebih lama menang akan
            # membalik maksud Hermes.
            return None
    return kandidat


def tandai_terpakai(candidate_id: str) -> None:
    """Tandai setelah posisi BENAR-BENAR dibuka, bukan saat dibaca."""
    cid = str(candidate_id or "").strip()
    if not cid:
        return
    ids = _muat_dipakai()
    ids.add(cid)
    _simpan_dipakai(ids)


def ringkas(sekarang: float | None = None) -> dict[str, Any]:
    """Ringkasan untuk dashboard / diagnostik."""
    sekarang = time.time() if sekarang is None else sekarang
    rows = _baca_ekor()
    sah, tolak = C.parse_banyak(rows[-300:], sekarang=sekarang)
    masuk = [k for k in sah if k.aksi == "enter"]
    return {
        "baris_terbaca": len(rows),
        "valid_300_terakhir": len(sah),
        "ditolak_300_terakhir": tolak,
        "usulan_masuk_berlaku": len(masuk),
        "pair_diusulkan": sorted({k.pair for k in masuk})[:12],
        "id_terpakai": len(_muat_dipakai()),
    }
