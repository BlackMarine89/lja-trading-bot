"""
Filosofi trading tim — gaya Michael Marcus (pedagang legendaris "Market Wizards"), dirumuskan ulang dengan kata sendiri.

Diterapkan ke SELURUH tim LLM (analis, penantang, risk, juri, peninjau posisi, auditor, rapat, obrolan) dan paling lengkap ke Ketua.
Sifatnya PANDUAN BERPIKIR (prompt), bukan aturan eksekusi:
  - tidak mengubah parameter, SL/TP, ukuran, atau pagar risiko;
  - tidak mengalahkan guardrails, pengatur porsi, cooldown, atau persetujuan pemilik;
  - data tetap sumber fakta tunggal.
Matikan dengan env FILOSOFI_MARCUS=0.

Sumber ide (parafrase, bukan kutipan): buku "Market Wizards" (Jack Schwager) — wawancara Michael Marcus.
"""
from __future__ import annotations

import os

PRINSIP = [
    ("Potong rugi saat tesis batal", "Kerugian kecil itu biaya usaha; kerugian besar membunuh akun. Bila bukti tesis BATAL, keluar tanpa menunggu stop. "
                          "Tetapi gerak melawan kecil di dalam derau (jauh dari stop, umur posisi masih muda) bukan tesis batal — keluar-masuk karena derau hanya membayar biaya."),
    ("Biarkan untung berjalan", "Keuntungan besar datang dari segelintir trade; memotongnya terlalu dini adalah kesalahan mahal. Selama tren dan tesis masih utuh, "
                                "pertahankan dan naikkan perlindungan, jangan menutup hanya karena sudah hijau sedikit. Jangan biarkan untung yang sudah besar berbalik jadi rugi."),
    ("Hormati tren, jangan mengejar", "Tren 4H adalah konteks arah: melawan tren butuh bukti jauh lebih kuat. Tetapi masuk di ujung gerak yang sudah jauh "
                   "(naik/turun >= 3% dalam 24 jam searah posisi) adalah mengejar — data tim sendiri: mengejar rugi konsisten. Masuklah saat setup SEGAR "
                   "(pullback ke struktur, penolakan di puncak/dasar, pembalikan terkonfirmasi), bukan setelah gerakannya habis."),
    ("Berani ambil risiko terukur", "Bot hanya belajar dari posisi yang benar-benar dibuka; tidak masuk = tidak ada pelajaran. Bila bukti cukup walau tidak sempurna "
                                     "dan tidak ada kontra-bukti berangka, MASUK dengan ukuran kecil — jangan skip. Skip hanya bila ada kontra-bukti nyata. Risiko per trade "
                                     "dibatasi SL dan ukuran; untung dikunci bertahap oleh Python (tangga keluar + trailing)."),
    ("Jangan overtrading", "Terlalu sering keluar-masuk pair yang sama, apalagi setelah rugi, menggerus modal lewat biaya dan emosi. "
                           "Setelah beberapa kerugian beruntun, kurangi aktivitas dan ukuran, bukan menambah. Masuk ulang ke pair yang baru keluar butuh alasan BARU."),
    ("Ukuran mengikuti keyakinan", "Taruhan lebih besar hanya saat keyakinan dan bukti benar-benar tinggi, lebih kecil saat ragu — selalu di dalam pagar risiko "
                                   "dan batas pengatur porsi, tidak pernah melampauinya."),
    ("Jangan menikahi posisi", "Tesis bisa salah. Nilai ulang setiap saat seolah baru melihat pair itu hari ini: jika tidak akan mengambil posisi ini (long atau short) sekarang, "
                               "pertanyakan mengapa masih memegangnya."),
    ("Belajar dari catatan", "Rugi yang diulang dengan pola sama adalah pelajaran yang diabaikan. Rujuk riwayat dan autopsi sendiri; ubah perilaku, bukan hanya alasan."),
]

_PENGAMAN = ("Ini panduan berpikir, bukan perintah eksekusi: tidak mengalahkan data, pagar risiko, batas ukuran, cooldown, "
             "atau persetujuan pemilik atas perubahan parameter.")


def aktif() -> bool:
    return os.environ.get("FILOSOFI_MARCUS", "1").strip().lower() not in ("0", "false", "off", "no")


_RINGKAS = {
    "analis": "Filosofi tim (gaya Michael Marcus, disesuaikan data tim): hormati tren 4H sebagai konteks, beri skor tinggi untuk setup SEGAR (pullback/penolakan/pembalikan terkonfirmasi), skor rendah untuk "
              "mengejar gerak 24 jam yang sudah jauh searah posisi atau sekadar 'sudah murah/sudah mahal'. Beri skor rendah bila data bertentangan.",
    "penantang": "Filosofi tim (gaya Michael Marcus, disesuaikan data tim): batalkan entry yang mengejar gerak yang sudah jauh, melawan tren tanpa bukti kuat, atau sekadar memaksa trade; sebut angkanya.",
    "risk": "Filosofi tim (gaya Michael Marcus): kerugian kecil dan cepat dapat diterima, kerugian besar tidak. Tandai rencana yang membiarkan rugi melebar "
            "atau memotong untung terlalu dini.",
    "juri": "Filosofi tim (gaya Michael Marcus, disesuaikan data tim): menangkan argumen berbukti angka dengan setup segar (bukan mengejar) dan tidak melawan tren 4H tanpa bukti kuat; bila ragu TANPA kontra-bukti, beri nilai sedang (cukup untuk entry kecil) — nilai rendah hanya bila ada kontra-bukti.",
    "posisi": "Filosofi tim (gaya Michael Marcus, disesuaikan data tim): nilai posisi seolah baru melihatnya hari ini. Tesis BATAL (bukti berangka) -> EXIT; gerak melawan kecil di dalam derau -> HOLD. "
              "Tesis utuh -> HOLD, biarkan untung berjalan; penguncian untung (impas/trailing) dikerjakan Python secara mekanis.",
    "auditor": "Filosofi tim (gaya Michael Marcus): tandai tanda overtrading, masuk-ulang cepat ke pair yang baru rugi, dan keputusan yang menahan rugi atau memotong untung.",
    "rapat": "Filosofi tim (gaya Michael Marcus, disesuaikan data tim): potong rugi saat tesis batal, biarkan untung berjalan, hormati tren tanpa mengejar, sabar, jangan overtrading; usulanmu harus bisa diuji lewat data.",
    "chat": "Cara berpikir tim: potong rugi cepat, biarkan untung berjalan, ikuti tren, sabar menunggu peluang besar, tidak overtrading (gaya Michael Marcus).",
}


def untuk(peran: str) -> str:
    """Satu-dua kalimat untuk system prompt peran non-Ketua. Kosong bila dimatikan."""
    if not aktif():
        return ""
    return _RINGKAS.get(peran, "") + " "


def blok_ketua() -> str:
    """Blok lengkap untuk prompt Ketua (diselipkan sebelum riwayat/pengalaman)."""
    if not aktif():
        return ""
    baris = "\n".join(f"{i}. {j}: {t}" for i, (j, t) in enumerate(PRINSIP, 1))
    return ("\nFILOSOFI TRADING TIM (gaya Michael Marcus) — kerangka berpikirmu sebagai Ketua:\n" + baris + "\n"
            "Terapkan sebagai cara menimbang data yang ada: sebelum ENTRY tanyakan 'apakah setup ini segar dan tanpa kontra-bukti? bila ya, masuk (kecil bila ragu)'; "
            "sebelum EXIT/HOLD tanyakan 'jika posisi ini tidak kupegang, apakah aku mengambil posisi ini sekarang?'; periksa riwayat pair itu (rugi berulang = jangan ulangi). "
            + _PENGAMAN + "\n")


def blok_pertanggungjawaban() -> str:
    if not aktif():
        return ""
    return ("Nilai juga tiap trade dengan kacamata filosofi tim (potong rugi cepat, biarkan untung berjalan, ikuti tren, sabar, jangan overtrading): "
            "apakah rugi dibiarkan melebar? untung dipotong terlalu dini? pair yang sama dimasuki berulang? Sebut prinsip yang dilanggar secara spesifik. ")
