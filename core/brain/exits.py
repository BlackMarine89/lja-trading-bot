"""
Exit live — Hermes menutup posisi di tengah jalan.

DUA BENTUK KENDALI EXIT, DAN KEDUANYA PERLU
════════════════════════════════════════════════════════════════════════
 1. SAAT ENTRY   Hermes menetapkan target & stop; mesin lokal menegakkan.
                 Sudah terpasang di main.py.
 2. DI TENGAH    Hermes mengirim `action: "exit"` untuk pair yang sedang
    JALAN        dipegang — mis. karena berita, atau tesisnya batal.
                 Itu yang dibangun di sini.

Tanpa (2), "wewenang exit" sebenarnya hanya "wewenang menetapkan
parameter exit di muka". Kontrak sudah menerima `action: "exit"` sejak
tahap 1, tapi tidak ada yang mengonsumsinya — niat tanpa jalur.

BATAS YANG TIDAK BISA DILANGGAR
────────────────────────────────────────────────────────────────────────
Hermes boleh MENUTUP posisi. Ia TIDAK BISA:

  * membatalkan stop-loss           -> kerugian jadi tak terbatas
  * memperlebar stop yang berjalan  -> bentuk lain dari hal yang sama
  * menahan posisi melewati stop    -> "tunggu sebentar lagi" adalah
                                       cara akun dihabiskan

Menutup lebih awal maksimal kehilangan peluang. Membatalkan stop bisa
kehilangan akun. Asimetri itu yang menentukan apa yang diizinkan di sini.

KENAPA STOP LOKAL TETAP BERJALAN
────────────────────────────────────────────────────────────────────────
Exit lokal tidak pernah bergantung pada LLM. Kalau VPS mati sementara
posisi terbuka, stop/target tetap ditegakkan mesin lokal. Modul ini
hanya MENAMBAH alasan keluar, tidak pernah MENGGANTIKAN yang sudah ada.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DIPAKAI_EXIT = os.path.join(_REPO, "data", "analytics", "brain_used_exits.json")

ALASAN_EXIT = "BRAIN_EXIT"


@dataclass
class PerintahExit:
    pair: str
    candidate_id: str
    alasan: str
    confidence: float = 0.0
    decided_at: float = 0.0


def _muat_dipakai() -> set[str]:
    import json

    try:
        if os.path.isfile(_DIPAKAI_EXIT):
            d = json.loads(open(_DIPAKAI_EXIT, encoding="utf-8").read())
            if isinstance(d, list):
                return set(d)
    except Exception:
        log.debug("[BRAIN_EXIT] gagal membaca daftar terpakai", exc_info=True)
    return set()


def _simpan_dipakai(ids: set[str]) -> None:
    import json

    try:
        os.makedirs(os.path.dirname(_DIPAKAI_EXIT), exist_ok=True)
        tmp = _DIPAKAI_EXIT + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(list(ids)[-2000:], fh)
        os.replace(tmp, _DIPAKAI_EXIT)
    except Exception:
        log.debug("[BRAIN_EXIT] gagal menyimpan daftar terpakai", exc_info=True)


def perintah_untuk(pair: str, *, sekarang: float | None = None) -> PerintahExit | None:
    """
    Apakah Hermes menyuruh MENUTUP `pair` sekarang?

    None = tidak ada perintah. Itu jawaban normal, bukan kegagalan.

    Hanya berlaku saat Hermes memegang kendali. Saat wewenang "rule",
    perintah exit-nya diabaikan — kalau tidak, Hermes bisa menutup posisi
    yang bukan hasil keputusannya.
    """
    try:
        from core.brain import contract as C
        from core.brain import router as R
        from core.brain import source as S
    except Exception:
        return None

    if not R.hermes_memegang_kendali():
        return None

    pair = str(pair or "").strip().upper()
    if not pair:
        return None

    sekarang = time.time() if sekarang is None else sekarang
    dipakai = _muat_dipakai()

    try:
        for rec in reversed(S._baca_ekor()):
            if str(rec.get("pair") or "").strip().upper() != pair:
                continue
            cid = str(rec.get("candidate_id") or "")
            if cid in dipakai:
                continue
            try:
                k = C.parse(rec, sekarang=sekarang)
            except C.Tolak as e:
                C.catat_tolak(rec, str(e))
                continue
            except Exception:
                continue
            if k.aksi == "exit":
                return PerintahExit(
                    pair=pair, candidate_id=k.candidate_id,
                    alasan=k.alasan or "hermes exit",
                    confidence=k.confidence, decided_at=k.decided_at,
                )
            # Keputusan TERBARU untuk pair ini bukan exit -> tidak ada perintah.
            # Membiarkan exit lama menang akan menutup posisi yang baru saja
            # Hermes putuskan untuk dipertahankan.
            return None
    except Exception:
        log.debug("[BRAIN_EXIT] gagal membaca perintah", exc_info=True)
    return None


def tandai_terpakai(candidate_id: str) -> None:
    """Panggil SETELAH posisi benar-benar ditutup."""
    cid = str(candidate_id or "").strip()
    if not cid:
        return
    ids = _muat_dipakai()
    ids.add(cid)
    _simpan_dipakai(ids)


def periksa_posisi(pos: Any) -> PerintahExit | None:
    """
    Bungkus aman untuk dipanggil dari loop pengelolaan posisi.

    Tidak pernah melempar. Kegagalan apa pun = tidak ada perintah exit,
    sehingga stop/target lokal tetap yang berlaku.
    """
    try:
        pair = str(getattr(pos, "pair", "") or "")
        if not pair:
            return None
        return perintah_untuk(pair)
    except Exception:
        log.debug("[BRAIN_EXIT] periksa_posisi gagal", exc_info=True)
        return None
