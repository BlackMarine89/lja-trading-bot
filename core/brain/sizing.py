"""
Penerapan ukuran posisi dari otak ke qty nyata.

KEPUTUSAN DESAIN YANG PALING PENTING DI BERKAS INI
════════════════════════════════════════════════════════════════════════
Otak boleh MENGECILKAN posisi. Otak TIDAK BISA MEMBESARKANNYA melebihi
apa yang diizinkan manajer risiko lokal.

    qty_final = min(qty_lokal, qty_otak)

Kenapa bukan "otak yang menentukan sepenuhnya", padahal wewenangnya
disebut penuh:

 1. Manajer risiko lokal menghitung ukuran dari JARAK STOP — makin jauh
    stopnya, makin kecil posisinya, supaya rugi per trade tetap setara.
    Itu model risiko yang berbeda dari "sekian persen ekuitas", dan
    keduanya berguna. Mengambil yang lebih kecil menghormati keduanya.

 2. Kegagalan yang dijaga adalah posisi yang TERLALU BESAR: kalau posisi rugi
    lebih besar daripada posisi menang, total uang bisa negatif walau total
    persennya positif.

 3. Dengan min(), satu keputusan Hermes yang ngawur besar tidak bisa
    menembus batas lokal — bahkan seandainya pagar di guardrails.py
    punya celah. Dua lapis pertahanan yang saling bebas.

Efeknya tetap nyata, bukan formalitas: batas otak 9% ekuitas sementara
MAX_POSITION_PCT lokal 12,5%, jadi otaklah yang mengikat dalam kondisi
normal.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass
class HasilUkuran:
    qty: float
    diubah: bool
    alasan: str
    qty_lokal: float = 0.0
    qty_otak: float = 0.0

    @property
    def dibatalkan(self) -> bool:
        return self.qty <= 0


def terapkan(
    *,
    qty_lokal: float,
    size_pct: float,
    ekuitas: float,
    harga: float,
    min_notional: float = 10.0,
) -> HasilUkuran:
    """
    Gabungkan ukuran lokal dengan ukuran dari otak.

    `size_pct` adalah hasil AKHIR dari guardrails.periksa_entry — sudah
    dijepit, bukan usulan mentah Hermes.
    """
    try:
        qty_lokal = float(qty_lokal or 0)
        size_pct = float(size_pct or 0)
        ekuitas = float(ekuitas or 0)
        harga = float(harga or 0)
    except (TypeError, ValueError):
        return HasilUkuran(0.0, True, "input tidak valid")

    if harga <= 0:
        return HasilUkuran(0.0, True, "harga <= 0")
    if ekuitas <= 0 or size_pct <= 0:
        # Tanpa dasar menghitung ukuran otak, JANGAN diam-diam memakai
        # ukuran lokal — itu berarti otak kehilangan wewenang tanpa jejak.
        return HasilUkuran(0.0, True, "ekuitas atau size_pct tidak tersedia")

    qty_otak = (size_pct * ekuitas) / harga
    if qty_otak * harga < min_notional:
        return HasilUkuran(
            0.0, True,
            f"notional otak {qty_otak * harga:.2f} di bawah minimum {min_notional:.0f}",
            qty_lokal, qty_otak,
        )

    # Lokal 0 berarti mesin lokal tidak bisa/tidak mau menghitung ukuran.
    # Di jalur live itu normal (engine menghitung sendiri dari quote pool),
    # jadi ukuran otak dipakai apa adanya.
    if qty_lokal <= 0:
        return HasilUkuran(qty_otak, True, "ukuran lokal tidak tersedia; pakai otak",
                           qty_lokal, qty_otak)

    if qty_otak < qty_lokal:
        return HasilUkuran(
            qty_otak, True,
            f"otak mengecilkan {qty_lokal:.8f} -> {qty_otak:.8f}",
            qty_lokal, qty_otak,
        )

    # Otak ingin lebih besar: TOLAK kenaikannya, pakai lokal.
    return HasilUkuran(
        qty_lokal, False,
        f"otak ingin {qty_otak:.8f} (> lokal {qty_lokal:.8f}); dibatasi lokal",
        qty_lokal, qty_otak,
    )
