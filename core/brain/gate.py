"""
Gerbang tunggal — satu fungsi yang dipanggil main.py.

KENAPA SATU FUNGSI, BUKAN LIMA PANGGILAN
════════════════════════════════════════════════════════════════════════
Tanpa ini, `main.py` harus memanggil router, source, guardrails, sizing,
dan shadow secara berurutan — lima titik integrasi di berkas 5.000 baris
yang sudah rumit, masing-masing dengan try/except sendiri.

Urutan pemeriksaan ADALAH logika keselamatannya. Kalau urutan itu
tersebar di main.py, ia akan tergeser cepat atau lambat oleh patch lain,
dan tidak ada tes yang bisa menangkapnya.

Di sini ia terkurung di satu tempat, bisa diuji utuh, dan `main.py` cukup
menanyakan satu hal: boleh masuk atau tidak, dan sebesar apa.

FAIL-CLOSED DI SETIAP LAPIS
────────────────────────────────────────────────────────────────────────
Setiap kegagalan tak terduga menghasilkan "jangan masuk", bukan "masuk
dengan nilai bawaan". Exception pun ditangkap dan diterjemahkan jadi
penolakan — karena satu bug di lapisan otak tidak boleh membuka posisi.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)


@dataclass
class Izin:
    boleh: bool
    alasan: str
    size_pct: float = 0.0
    keputusan: Any = None                   # contract.Keputusan | None
    target_pct: float | None = None
    stop_pct: float | None = None
    dijepit: list[str] = field(default_factory=list)

    @property
    def candidate_id(self) -> str:
        return getattr(self.keputusan, "candidate_id", "") or ""


def _shadow(pair: str, izin: Izin, rule_akan: str, terjadi: str) -> None:
    try:
        from core.brain import shadow

        k = izin.keputusan
        shadow.catat(
            pair=pair,
            candidate_id=izin.candidate_id,
            rule_akan=rule_akan,
            hermes_aksi=getattr(k, "aksi", "") if k else "",
            hermes_confidence=getattr(k, "confidence", None) if k else None,
            hermes_size_pct=getattr(k, "size_pct", None) if k else None,
            yang_terjadi=terjadi,
        )
    except Exception:
        log.debug("[BRAIN_GATE] gagal mencatat bayangan", exc_info=True)


def periksa(
    *,
    pair: str,
    ekuitas: float,
    eksposur_terpakai: float,
    jumlah_posisi: int,
    pair_sudah_dipegang: bool,
    rugi_hari_ini: float = 0.0,
    rule_akan: str = "enter",
) -> Izin:
    """
    Boleh membuka posisi untuk `pair`? Kalau ya, sebesar apa?

    `rule_akan` adalah apa yang AKAN diputuskan rule engine — dicatat
    sebagai bayangan, tidak memengaruhi hasil.

    Dipanggil SEKALI per kandidat, tepat sebelum commit.
    """
    try:
        from core.brain import guardrails as G
        from core.brain import router as R
        from core.brain import source as S
    except Exception as e:                                # noqa: BLE001
        # Lapisan otak tidak bisa dimuat sama sekali -> jangan tebak-tebak.
        return Izin(False, f"lapisan otak gagal dimuat: {type(e).__name__}: {e}")

    try:
        # 1. Siapa yang memegang kendali, dan apakah otaknya hidup?
        boleh, alasan = R.boleh_buka_posisi()
        if not boleh:
            izin = Izin(False, alasan)
            _shadow(pair, izin, rule_akan, f"blocked:{alasan[:60]}")
            return izin

        # Rule engine masih memegang kendali: lewatkan tanpa campur tangan.
        if not R.hermes_memegang_kendali():
            return Izin(True, "rule engine memegang kendali",
                        size_pct=0.0)          # 0 = jangan ubah sizing lokal

        # 2. Apa kata Hermes tentang pair ini?
        k = S.keputusan_untuk(pair)
        if k is None:
            izin = Izin(False, "Hermes tidak menyuruh masuk pair ini")
            _shadow(pair, izin, rule_akan, "none")
            return izin

        # 3. Pagar: usulan Hermes dijepit atau ditolak.
        p = G.periksa_entry(
            pair=pair,
            size_pct_usulan=k.size_pct,
            ekuitas=ekuitas,
            eksposur_terpakai=eksposur_terpakai,
            jumlah_posisi=jumlah_posisi,
            pair_sudah_dipegang=pair_sudah_dipegang,
            rugi_hari_ini=rugi_hari_ini,
            candidate_id=k.candidate_id,
        )
        if not p.boleh:
            izin = Izin(False, f"pagar: {p.alasan}", keputusan=k)
            _shadow(pair, izin, rule_akan, f"blocked:pagar:{p.alasan[:50]}")
            return izin

        # 4. Exit: stop dijepit ke plafon, R:R di bawah minimum ditolak.
        #
        # Menjepit R:R akan diam-diam mengubah maksud Hermes menjadi trade
        # yang berbeda dari yang ia putuskan — lebih jujur menolaknya.
        ok_exit, tgt, stp, alasan_exit = G.periksa_exit(
            target_pct=k.target_pct, stop_pct=k.stop_pct, pair=pair,
        )
        if not ok_exit:
            izin = Izin(False, f"exit: {alasan_exit}", keputusan=k)
            _shadow(pair, izin, rule_akan, f"blocked:exit:{alasan_exit[:50]}")
            return izin

        dijepit = list(p.dijepit)
        if alasan_exit and alasan_exit != "ok":
            dijepit.append(alasan_exit)

        izin = Izin(
            True, "ok", size_pct=p.size_pct, keputusan=k,
            target_pct=tgt, stop_pct=stp, dijepit=dijepit,
        )
        _shadow(pair, izin, rule_akan, "allowed")
        return izin

    except Exception as e:                                # noqa: BLE001
        # Satu bug di lapisan otak tidak boleh membuka posisi.
        log.warning("[BRAIN_GATE] %s: kesalahan tak terduga — menolak", pair,
                    exc_info=True)
        return Izin(False, f"kesalahan gerbang: {type(e).__name__}: {e}")


def tandai_dipakai(izin: Izin) -> None:
    """Panggil SETELAH posisi benar-benar terbuka."""
    try:
        if izin and izin.boleh and izin.candidate_id:
            from core.brain import source as S

            S.tandai_terpakai(izin.candidate_id)
    except Exception:
        log.debug("[BRAIN_GATE] gagal menandai id terpakai", exc_info=True)
