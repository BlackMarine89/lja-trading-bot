"""
Menyisipkan pair usulan Hermes ke watchlist.

CACAT YANG DITUTUP — 25 Sep 2026
════════════════════════════════════════════════════════════════════════
Beberapa jam setelah wewenang berpindah ke Hermes, bot berhenti membuka
posisi sama sekali. Penyebabnya bukan kerusakan:

    pair yang DIEVALUASI bot : CHIP, FET, ONDO, SEI, SUI, VIRTUAL
    pair yang DIUSULKAN Hermes: DOGE, ENA, JUP, LINK
    irisan                    : KOSONG

Scanner memilih kandidatnya sendiri; Hermes memilih pair-nya sendiri;
keduanya tidak pernah bertemu. Gerbang bekerja persis seperti seharusnya
— ia menolak karena Hermes memang tidak punya pendapat tentang pair yang
sedang dinilai.

Akar masalahnya salah asumsi arsitektur: lapisan otak dibangun sebagai
PENYARING atas kandidat scanner, padahal wewenang penuh berarti Hermes
adalah PEMILIH.

YANG DILAKUKAN MODUL INI
────────────────────────────────────────────────────────────────────────
Menyisipkan pair usulan Hermes ke DEPAN watchlist, tanpa membuang pair
scanner.

Kenapa menyisipkan, bukan mengganti:

  * pair scanner tetap dievaluasi lalu ditolak gerbang, dan penolakan itu
    tercatat sebagai BAYANGAN — itulah yang nanti menjawab "apakah Hermes
    lebih baik, atau pasarnya saja yang bagus"
  * mengganti watchlist akan memutus banyak hal lain yang membacanya
    (proteksi dompet, rotasi, pemantauan), dan tidak satu pun dari itu
    perlu ikut berubah untuk memperbaiki cacat ini

Hanya aktif saat Hermes memegang kendali. Saat wewenang "rule", modul ini
mengembalikan watchlist apa adanya.
"""

from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

# Batas atas penyisipan. Hermes mengirim 3-5 pair per batch; angka ini
# hanya penjaga kalau suatu hari ia mengirim ratusan.
_MAKS_SISIP = 25


def pair_usulan(*, normalisasi: Any = None, batas: int = _MAKS_SISIP) -> list[str]:
    """
    Daftar pair yang sedang diusulkan Hermes untuk MASUK.

    Kosong kalau wewenang bukan 'hermes', atau tidak ada usulan berlaku.
    Tidak pernah melempar.
    """
    try:
        from core.brain import router as R

        if not R.hermes_memegang_kendali():
            return []

        from core.brain import contract as C
        from core.brain import source as S

        rows = S._baca_ekor()
        if not rows:
            return []

        sah, _ = C.parse_banyak(rows[-200:])
        out: list[str] = []
        for k in reversed(sah):                 # terbaru dulu
            if k.aksi != "enter":
                continue
            p = k.pair
            if normalisasi is not None:
                try:
                    p = normalisasi(p)
                except Exception:
                    pass
            if p and p not in out:
                out.append(p)
            if len(out) >= max(1, int(batas)):
                break
        return out
    except Exception:
        log.debug("[BRAIN_WL] gagal membaca usulan", exc_info=True)
        return []


def sisipkan_screening(
    screen_pairs: list[str], *, normalisasi: Any = None
) -> tuple[list[str], list[str]]:
    """
    Sisipkan pair Hermes SETELAH penyaring rule engine — ini yang menentukan.

    CACAT YANG DITUTUP — 25 Sep 2026
    ════════════════════════════════════════════════════════════════════
    Menyisipkan ke watchlist saja TIDAK CUKUP. Terukur di produksi:

        watchlist                 61 pair  (DOGE, JUP, FET, LINK ada semua)
          apply_wallet_screen_tiers()
          resolve_screening()
        SCREEN_BATCH               6 pair  <- 55 mati DI SINI
        dievaluasi                 4 pair
        GERBANG OTAK                       <- Hermes baru ditanya di sini

    55 dari 61 pair dibuang sebelum satu baris pun kode Hermes berjalan.
    Yang membuang adalah `wallet_screen_tiers` dan `resolve_screening` —
    keduanya mekanisme RULE ENGINE.

    Akibatnya pertanyaan yang sampai ke Hermes bukan "pair mana yang
    harus dibeli?" melainkan "dari 4 pair yang sudah dipilih rule engine,
    mana yang kamu setujui?". Itu peran penyaring, bukan pemilih —
    kebalikan dari wewenang penuh.

    Fungsi ini menambahkan pair usulan Hermes ke daftar screening
    SETELAH kedua penyaring itu, sehingga pilihannya sampai ke evaluasi
    apa pun pendapat rule engine tentangnya.

    Pair rule engine TIDAK dibuang: mereka tetap dievaluasi lalu ditolak
    gerbang, dan penolakan itu tercatat sebagai bayangan — bahan
    pembanding yang nanti menjawab "Hermes lebih baik, atau pasarnya
    yang sedang bagus?".
    """
    asli = list(screen_pairs or [])
    try:
        usulan = pair_usulan(normalisasi=normalisasi)
        if not usulan:
            return asli, []
        sudah = set(asli)
        baru = [p for p in usulan if p not in sudah]
        if not baru:
            return asli, []
        # Di DEPAN: batch screening punya anggaran waktu, dan pilihan
        # Hermes harus sampai lebih dulu kalau anggarannya habis.
        return baru + asli, baru
    except Exception:
        log.debug("[BRAIN_WL] penyisipan screening gagal", exc_info=True)
        return asli, []


def sisipkan(pairs: list[str], *, normalisasi: Any = None) -> tuple[list[str], list[str]]:
    """
    Return (watchlist_baru, pair_yang_disisipkan).

    Tidak pernah melempar: kegagalan apa pun mengembalikan watchlist asli,
    karena watchlist kosong akan menghentikan bot sepenuhnya.
    """
    asli = list(pairs or [])
    try:
        from core.brain import router as R

        if not R.hermes_memegang_kendali():
            return asli, []

        from core.brain import source as S

        rows = S._baca_ekor()
        if not rows:
            return asli, []

        from core.brain import contract as C

        sah, _ = C.parse_banyak(rows[-200:])
        usulan: list[str] = []
        for k in reversed(sah):                 # terbaru dulu
            if k.aksi != "enter":
                continue
            p = k.pair
            if normalisasi is not None:
                try:
                    p = normalisasi(p)
                except Exception:
                    pass
            if p and p not in usulan:
                usulan.append(p)
            if len(usulan) >= _MAKS_SISIP:
                break

        if not usulan:
            return asli, []

        # Di DEPAN: kalau ada batas jumlah evaluasi per siklus, pair
        # pilihan Hermes yang harus sampai lebih dulu — bukan yang
        # kebetulan berada di urutan atas scanner.
        sudah = set(asli)
        baru = [p for p in usulan if p not in sudah]
        return baru + asli, baru
    except Exception:
        log.debug("[BRAIN_WL] penyisipan gagal — watchlist asli dipakai", exc_info=True)
        return asli, []
