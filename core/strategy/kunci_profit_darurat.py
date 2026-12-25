"""
KUNCI PROFIT DARURAT — lapisan yang hanya menyala saat otak tidak ada.

═══════════════════════════════════════════════════════════════════════
MASALAH YANG DIPECAHKAN
═══════════════════════════════════════════════════════════════════════
H48 (25 Sep 2026) menyerahkan seluruh exit ke LLM. Yang tersisa hanya:
    1. hard stop loss
    2. LLM bilang EXIT

Itu desain yang benar SELAMA otaknya ada di sana. Masalahnya muncul saat
tidak:

  * Hermes pernah mati 12 jam penuh
  * Sepanjang riwayat, Hermes mengeluarkan NOL perintah exit
  * Pemilik bot ada di Indonesia (WIB); jam ramai kripto justru jatuh
    saat ia tidur

Akibatnya untung yang sudah terjadi bisa habis tanpa ada mekanisme
yang menahannya.

═══════════════════════════════════════════════════════════════════════
PRINSIP: TIDAK BERSAING DENGAN OTAK
═══════════════════════════════════════════════════════════════════════
Lapisan ini BUKAN pesaing LLM dan bukan pengembalian exit lama yang
ramai (BE_STOP dulu merusak: posisi keluar sebelum sempat bergerak).

Ia hanya menyala kalau SEMUA syarat ini benar:
    * LLM tidak memberi keputusan apa pun selama >= DIAM_MIN_S
    * posisi PERNAH naik >= PEMICU_PCT
    * harga lalu turun kembali menembus lantai kunci

Selama LLM benar-benar mengendalikan bot, fungsi ini tidak pernah
mengembalikan apa pun. Ia tidak menambah stop kedua di bawah entry —
ia hanya menahan keuntungan yang SUDAH terjadi.

═══════════════════════════════════════════════════════════════════════
DARI MANA ANGKANYA
═══════════════════════════════════════════════════════════════════════
Bukan tebakan. scripts/sapu_kunci_profit.py mengukur biaya mengunci pada
846 kandidat:

    pemicu +1%  -> -0,862%   (terlalu agresif, memotong pemenang)
    pemicu +4%  -> -0,617%
    pemicu +8%  -> -0,092%
    pemicu +10% -> -0,021%   (praktis gratis)

Di pemicu tinggi, biayanya runtuh mendekati nol DI PASAR NAIK. Manfaat di
pasar turun belum terukur (datanya baru terkumpul), jadi default dipasang
di +8% — titik di mana harganya sudah hampir nol tapi masih cukup rendah
untuk menangkap give-back seperti 28 Sep.

CATATAN JUJUR: pengukuran itu dari SATU jendela pasar naik. Kalau uji
rezim turun nanti menunjukkan pemicu lain lebih baik, ubah angkanya —
dan perbarui komentar ini berikut buktinya.
"""
from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger(__name__)

ALASAN = "KUNCI_PROFIT_DARURAT"

# Berapa lama LLM harus diam sebelum lapisan ini dianggap perlu.
# 20 menit: cukup lama untuk tidak mengganggu LLM yang sekadar lambat,
# cukup pendek untuk menangkap pembalikan semalam.
# ENABLED checked at runtime in periksa()
DIAM_MIN_S = float(os.getenv("KUNCI_DARURAT_DIAM_S", "1200") or 1200)

# Puncak minimum sebelum kunci berlaku. Lihat catatan sapu_kunci_profit.
PEMICU_PCT = float(os.getenv("KUNCI_DARURAT_PEMICU_PCT", "8.0") or 8.0)

# Lantai kunci = puncak x fraksi ini. 0.5 = pertahankan separuh puncak.
FRAKSI = float(os.getenv("KUNCI_DARURAT_FRAKSI", "0.5") or 0.5)


def _f(v: Any, d: float = 0.0) -> float:
    try:
        x = float(v)
        return x if x == x else d          # tolak NaN
    except Exception:
        return d


def periksa(pos: Any, current: float, *, llm_diam_s: float) -> str | None:
    """
    Apakah posisi ini harus ditutup untuk mengunci profit?

    Return ALASAN kalau ya, None kalau tidak. TIDAK PERNAH melempar —
    kegagalan apa pun berarti "jangan campur tangan", karena ini lapisan
    cadangan dan salah bertindak lebih buruk daripada tidak bertindak.

    `llm_diam_s` = berapa detik sejak LLM terakhir memberi keputusan.
    """
    try:
        if not getattr(__import__("config"), "KUNCI_DARURAT_ENABLED", True):
            return None
        # 1. Otak masih bekerja -> jangan ikut campur sama sekali.
        if _f(llm_diam_s, 0.0) < DIAM_MIN_S:
            return None

        entry = _f(getattr(pos, "entry_price", 0.0))
        cur = _f(current)
        if entry <= 0 or cur <= 0:
            return None

        untung_pct = (cur - entry) / entry * 100.0

        # 2. Lacak puncak pada posisi itu sendiri.
        puncak = max(_f(getattr(pos, "_puncak_darurat", 0.0)), untung_pct)
        try:
            pos._puncak_darurat = puncak
        except Exception:
            pass

        # 3. Belum pernah cukup tinggi -> tidak ada yang perlu dikunci.
        if puncak < PEMICU_PCT:
            return None

        # 4. Lantai kunci. Dijaga TIDAK PERNAH di bawah entry: ini kunci
        #    profit, bukan stop kedua. Kerugian tetap urusan hard stop.
        lantai_pct = max(0.0, puncak * FRAKSI)
        if untung_pct <= lantai_pct:
            log.info(
                "[KUNCI_DARURAT] %s puncak %.2f%% -> sekarang %.2f%% "
                "(lantai %.2f%%), LLM diam %.0f menit — dikunci",
                str(getattr(pos, "pair", "?")), puncak, untung_pct,
                lantai_pct, _f(llm_diam_s) / 60.0,
            )
            return ALASAN
        return None
    except Exception:
        log.debug("[KUNCI_DARURAT] dilewati", exc_info=True)
        return None


def status() -> dict[str, Any]:
    """Untuk dashboard / audit: setelan lapisan ini."""
    return {
        "aktif_setelah_diam_menit": round(DIAM_MIN_S / 60.0, 1),
        "pemicu_pct": PEMICU_PCT,
        "fraksi_kunci": FRAKSI,
        "catatan": (
            "Hanya menyala kalau LLM diam. Selama LLM memutuskan, lapisan "
            "ini tidak pernah aktif."
        ),
    }
