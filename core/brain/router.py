"""
Router wewenang — siapa yang memutuskan, dan apa yang terjadi saat otak diam.

SATU SAKLAR
════════════════════════════════════════════════════════════════════════
`BRAIN_AUTHORITY` menentukan siapa pemegang keputusan:

    "rule"    rule engine memutuskan (perilaku lama)
    "hermes"  Hermes memutuskan; rule engine hanya mencatat bayangan
    "off"     tidak ada yang membuka posisi (untuk pemeliharaan)

Satu saklar, bukan sepuluh, supaya pengembalian ke keadaan lama adalah
satu baris — bukan perburuan flag di sepuluh berkas.

FAIL-CLOSED SAAT LLM DIAM
────────────────────────────────────────────────────────────────────────
VPS pasti akan down suatu saat. Saat itu terjadi:

    MASUK POSISI  : berhenti total
    POSISI TERBUKA: tetap dikelola SL/TP lokal

Itu pilihan sadar. Alternatifnya — jatuh ke rule engine — akan membuat
populasi trade jadi campuran dua strategi, dan populasi campuran itulah
yang dulu membuat banyak hipotesis nol lolos: kita menganalisis sesuatu
yang bukan satu strategi.

Yang TIDAK boleh terjadi: posisi terbuka ditinggalkan tanpa stop karena
otaknya diam. Exit lokal berjalan terus, apa pun keadaan LLM.

KENAPA "DIAM" HARUS DIUKUR, BUKAN DIASUMSIKAN
────────────────────────────────────────────────────────────────────────
LLM mati jarang berupa error yang rapi. Yang lebih sering: berkas
keputusan berhenti diperbarui, tanpa satu pun exception. Maka kesehatan
diukur dari UMUR keputusan terakhir, bukan dari ada/tidaknya error.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_DECISIONS = os.path.join(_REPO, "data", "experiments", "hermes_brain_decisions.jsonl")
# Ditulis tiap kali otak berjalan, termasuk saat ia memutuskan "tidak ada
# yang perlu dilakukan". Memisahkan 'prosesnya hidup' dari 'ia memutuskan
# sesuatu' — lihat kesehatan_otak().
_DETAK = os.path.join(_REPO, "data", "experiments", "hermes_brain_heartbeat.json")

# Lebih lama dari ini tanpa keputusan baru = otak dianggap diam.
_DIAM_S = 1800.0


def wewenang() -> str:
    v = str(getattr(config, "BRAIN_AUTHORITY", "rule") or "rule").strip().lower()
    return v if v in ("rule", "hermes", "off") else "rule"


def hermes_memegang_kendali() -> bool:
    return wewenang() == "hermes"


@dataclass
class Kesehatan:
    hidup: bool
    umur_s: float | None
    alasan: str

    @property
    def boleh_masuk(self) -> bool:
        return self.hidup


def kesehatan_otak(*, sekarang: float | None = None) -> Kesehatan:
    """
    Apakah Hermes masih mengirim keputusan?

    Diukur dari mtime berkas keputusan. Sengaja TIDAK memeriksa isinya —
    berkas yang diperbarui tapi isinya sampah adalah urusan `contract.py`,
    dan memisahkan keduanya membuat masing-masing bisa dipercaya.
    """
    sekarang = time.time() if sekarang is None else sekarang
    try:
        umur_kep = None
        if os.path.isfile(_DECISIONS):
            umur_kep = sekarang - os.path.getmtime(_DECISIONS)

        # DIAM BUKAN MATI (28 Sep 2026).
        #
        # Dulu kesehatan diukur HANYA dari mtime berkas keputusan. Itu benar
        # selama otak selalu punya sesuatu untuk ditulis. Tapi otak yang
        # berjalan sempurna dan menyimpulkan "tidak ada yang perlu dilakukan"
        # tidak menulis apa pun.
        #
        # Terukur 28 Sep: otak jalan tiap 15 menit dengan rapi (log utuh,
        # 0 error), tapi kandidatnya 0 sehingga 0 keputusan ditulis. Router
        # melaporkan 'otak diam' dan gerbang menolak SEMUA entry.
        #
        # Detak memisahkan "prosesnya hidup" dari "ia memutuskan sesuatu".
        # Sifat fail-closed tetap utuh: detak basi = mati = tidak masuk.
        umur_detak = None
        if os.path.isfile(_DETAK):
            umur_detak = sekarang - os.path.getmtime(_DETAK)
        # 5 Okt 2026: otak aturan dipensiunkan, jadi detaknya berhenti. Tanda hidup
        # sekarang juga diambil dari state orchestrator (Master LLM), yang diperbarui
        # tiap keputusan. Tanpa ini banner/gate melaporkan "otak mati" padahal LLM jalan.
        _orch_state = os.path.join(_REPO, "data", "brain", "orchestrator_state.json")
        if os.path.isfile(_orch_state):
            _u = sekarang - os.path.getmtime(_orch_state)
            umur_detak = _u if umur_detak is None else min(umur_detak, _u)

        kandidat = [u for u in (umur_kep, umur_detak) if u is not None]
        if not kandidat:
            return Kesehatan(False, None, "berkas keputusan & detak tidak ada")

        umur = min(kandidat)          # sinyal hidup yang PALING BARU
        if umur > _DIAM_S:
            if umur_detak is not None and umur_detak <= _DIAM_S:
                return Kesehatan(True, umur, "ok (detak segar)")
            return Kesehatan(
                False, umur,
                f"tidak ada tanda hidup selama {umur / 60:.0f} menit",
            )
        # Hidup. Kalau yang segar cuma detak, katakan apa adanya — supaya
        # "hidup tapi tak memutuskan apa pun" tetap terlihat, bukan tersamar.
        if umur_detak is not None and (umur_kep is None or umur_detak < umur_kep):
            diam = f"{umur_kep / 60:.0f}" if umur_kep is not None else "?"
            return Kesehatan(True, umur, f"hidup, tanpa keputusan baru {diam} menit")
        return Kesehatan(True, umur, "ok")
    except Exception as e:                            # noqa: BLE001
        # Gagal MEMERIKSA kesehatan diperlakukan sebagai TIDAK sehat.
        # Fail-closed: kalau kita tidak tahu otaknya hidup, jangan masuk.
        return Kesehatan(False, None, f"gagal memeriksa: {type(e).__name__}")


def boleh_buka_posisi() -> tuple[bool, str]:
    """
    Gerbang tunggal untuk SEMUA pembukaan posisi.

    Return (boleh, alasan). Alasan selalu diisi supaya penolakan tidak
    pernah senyap.
    """
    w = wewenang()
    if w == "off":
        return False, "BRAIN_AUTHORITY=off"
    if w == "rule":
        return True, "rule engine memegang kendali"

    h = kesehatan_otak()
    if not h.boleh_masuk:
        return False, f"otak diam: {h.alasan}"
    return True, "hermes memegang kendali"


def boleh_kelola_exit() -> bool:
    """
    SELALU True.

    Exit tidak pernah bergantung pada kesehatan LLM. Posisi yang sudah
    terbuka punya uang di dalamnya; meninggalkannya tanpa stop karena
    otaknya diam adalah kegagalan yang jauh lebih mahal daripada
    kehilangan beberapa peluang masuk.
    """
    return True


def status() -> dict[str, Any]:
    """
    Ringkasan untuk dashboard dan log startup.

    DUA UMUR, DILAPORKAN TERPISAH (28 Sep 2026).
    Setelah detak diperkenalkan, sempat ada satu field `umur_keputusan_s`
    yang diisi sinyal hidup TERBARU — jadi dashboard menulis "Keputusan
    terakhir 2 menit" padahal keputusan sungguhan berumur 7,7 jam. Labelnya
    bilang satu hal, angkanya hal lain.
    Sekarang keduanya berdiri sendiri dan tidak bisa saling menyamar:
      umur_keputusan_s -> kapan otak terakhir MEMUTUSKAN sesuatu
      umur_detak_s     -> kapan otak terakhir BERJALAN
    """
    sekarang = time.time()
    h = kesehatan_otak(sekarang=sekarang)
    boleh, alasan = boleh_buka_posisi()

    def _umur(p):
        try:
            return round(sekarang - os.path.getmtime(p), 1) if os.path.isfile(p) else None
        except Exception:
            return None

    u_kep = _umur(_DECISIONS)
    u_det = _umur(_DETAK)
    return {
        "wewenang": wewenang(),
        "otak_hidup": h.hidup,
        "umur_keputusan_s": u_kep,
        "umur_detak_s": u_det,
        # Otak bisa hidup (detak segar) tapi lama tidak memutuskan apa pun.
        # Itu sah — tapi harus TERLIHAT, bukan tersamar di balik "hidup".
        "diam_tanpa_keputusan": (
            bool(u_kep is not None and u_kep > _DIAM_S and h.hidup)
        ),
        "kesehatan": h.alasan,
        "boleh_buka_posisi": boleh,
        "alasan": alasan,
        "exit_selalu_dikelola": True,
    }
