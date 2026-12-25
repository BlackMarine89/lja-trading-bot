"""
Pagar keras — batas yang TIDAK BISA ditembus Hermes.

KENAPA PAGAR INI ADA
════════════════════════════════════════════════════════════════════════
Hermes diberi wewenang penuh: entry, exit, dan ukuran posisi. Ukuran
posisi adalah yang paling berbahaya, dan itu bukan kekhawatiran abstrak:
kalau posisi yang rugi rata-rata lebih besar daripada posisi
yang menang, total uang bisa negatif walau total persennya positif.

Itu kelas kegagalan yang
tidak bisa diperbaiki dengan meminta LLM lebih hati-hati, karena LLM
tidak tahu mana yang akan rugi.

PRINSIPNYA
────────────────────────────────────────────────────────────────────────
Hermes MENGUSULKAN. Pagar MEMUTUSKAN.

Usulan di luar batas tidak ditolak — ia DIJEPIT ke batas, dan penjepitan
itu dicatat. Menolak akan membuat bot diam; menjepit membuatnya tetap
bekerja dalam batas aman, dan meninggalkan jejak kalau Hermes sering
mengusulkan hal ekstrem.

Satu pengecualian: kalau sebuah batas KERAS dilanggar (eksposur total,
rugi harian), entry ditolak sepenuhnya. Menjepit di sana berarti tetap
membuka posisi saat seharusnya berhenti.

SEMUA BATAS DIBACA DARI CONFIG, TAPI PUNYA DEFAULT AMAN DI KODE.
Salah setel di .env tidak boleh membuka pagar lebih lebar dari yang
dimaksud — karena itu ada `_MAKS_MUTLAK` yang tidak bisa dilewati config.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOG_PATH = os.path.join(_REPO, "data", "analytics", "brain_guardrails.jsonl")

# ── LANGIT-LANGIT MUTLAK ─────────────────────────────────────────────
# Config TIDAK BISA melewati ini. Ia ada supaya satu typo di .env
# (0.9 alih-alih 0.09) tidak berubah jadi posisi 90% ekuitas.
_MAKS_MUTLAK = {
    "size_pct": 0.20,          # 20% ekuitas per posisi
    "eksposur": 0.95,          # 95% ekuitas total
    "posisi": 20,
    "rugi_harian_pct": 0.10,   # 10% ekuitas
}


def _f(nama: str, default: float, batas: float | None = None) -> float:
    try:
        v = float(getattr(config, nama, default) or default)
    except (TypeError, ValueError):
        v = default
    if batas is not None and v > batas:
        log.warning("[GUARDRAIL] %s=%.4f melebihi langit-langit %.4f — dijepit",
                    nama, v, batas)
        return batas
    return v


def _i(nama: str, default: int, batas: int | None = None) -> int:
    try:
        v = int(getattr(config, nama, default) or default)
    except (TypeError, ValueError):
        v = default
    return min(v, batas) if batas is not None else v


def maks_size_pct() -> float:
    return _f("BRAIN_MAX_SIZE_PCT", 0.09, _MAKS_MUTLAK["size_pct"])


def maks_eksposur() -> float:
    return _f("BRAIN_MAX_EXPOSURE", 0.90, _MAKS_MUTLAK["eksposur"])


def maks_posisi() -> int:
    return _i("BRAIN_MAX_POSITIONS", 10, _MAKS_MUTLAK["posisi"])


def maks_rugi_harian_pct() -> float:
    return _f("BRAIN_MAX_DAILY_LOSS_PCT", 0.05, _MAKS_MUTLAK["rugi_harian_pct"])


def satu_posisi_per_pair() -> bool:
    return bool(getattr(config, "BRAIN_ONE_POSITION_PER_PAIR", True))


def maks_stop_pct() -> float:
    """Plafon stop-loss. Hermes tidak boleh mempertaruhkan lebih dari ini."""
    return _f("BRAIN_MAX_STOP_PCT", 0.08, 0.15)


def min_rr() -> float:
    """
    R:R minimum yang boleh dieksekusi.

    Bukan pembatasan gaya. Dengan R:R 0,38 (yang dihasilkan konfigurasi
    untuk impas — struktur yang rugi secara matematis berapa pun bagusnya
    pemilihan pair.

    1,5 dipilih karena Hermes secara konsisten mengirim 2,0 (stop 3%,
    target 6% di 406 keputusan), jadi ambang ini tidak mengikat perilaku
    normalnya — ia hanya menangkap penyimpangan.
    """
    return _f("BRAIN_MIN_RR", 1.5, 10.0)


def periksa_exit(
    *, target_pct: float | None, stop_pct: float | None, pair: str = "",
) -> tuple[bool, float, float, str]:
    """
    Periksa dan jepit parameter exit dari Hermes.

    Return (boleh, target_final, stop_final, alasan).

    Stop DIJEPIT ke plafon; R:R di bawah minimum DITOLAK — karena
    menjepit R:R berarti diam-diam mengubah maksud Hermes menjadi trade
    yang berbeda dari yang ia putuskan.
    """
    t = float(target_pct or 0)
    s = float(stop_pct or 0)
    if t <= 0 or s <= 0:
        return False, 0.0, 0.0, "target/stop tidak tersedia"

    catatan = []
    if s > maks_stop_pct():
        catatan.append(f"stop {s:.4f} -> {maks_stop_pct():.4f}")
        s = maks_stop_pct()

    rr = t / s if s > 0 else 0.0
    if rr < min_rr():
        alasan = f"R:R {rr:.2f} di bawah minimum {min_rr():.2f}"
        _catat({"jenis": "tolak_exit", "pair": pair, "alasan": alasan,
                "target": target_pct, "stop": stop_pct})
        return False, 0.0, 0.0, alasan

    if catatan:
        _catat({"jenis": "jepit_exit", "pair": pair, "sebab": catatan,
                "target": t, "stop": s, "rr": round(rr, 2)})
    return True, t, s, "; ".join(catatan) or "ok"


@dataclass
class Putusan:
    """Hasil pemeriksaan pagar."""

    boleh: bool
    size_pct: float = 0.0
    alasan: str = ""
    dijepit: list[str] = None          # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.dijepit is None:
            self.dijepit = []


def _catat(rec: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_LOG_PATH), exist_ok=True)
        rec["ts"] = round(time.time(), 3)
        with open(_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.debug("[GUARDRAIL] gagal mencatat", exc_info=True)


def periksa_entry(
    *,
    pair: str,
    size_pct_usulan: float | None,
    ekuitas: float,
    eksposur_terpakai: float,
    jumlah_posisi: int,
    pair_sudah_dipegang: bool,
    rugi_hari_ini: float = 0.0,
    candidate_id: str = "",
) -> Putusan:
    """
    Periksa satu usulan entry.

    `eksposur_terpakai` dan `rugi_hari_ini` dalam satuan quote.
    Return Putusan; kalau `boleh` False, JANGAN buka posisi.
    """
    dijepit: list[str] = []

    if ekuitas <= 0:
        return Putusan(False, 0.0, "ekuitas <= 0")

    # ── batas KERAS: tolak, jangan jepit ─────────────────────────────
    cap_rugi = maks_rugi_harian_pct() * ekuitas
    if rugi_hari_ini <= -abs(cap_rugi):
        p = Putusan(False, 0.0,
                    f"rugi harian {rugi_hari_ini:+.2f} mencapai batas {-cap_rugi:.2f}")
        _catat({"jenis": "tolak", "pair": pair, "alasan": p.alasan,
                "candidate_id": candidate_id})
        return p

    # Consec loss pause: DISABLED (user request)
    # _max_consec = int(__import__("os").environ.get("MAX_CONSECUTIVE_LOSSES", "4") or 4)
    # try:
    #     import json as _json
    #     _rs_path = os.path.join(os.getcwd(), "data", "risk_state.json")
    #     if os.path.exists(_rs_path):
    #         _rs = _json.loads(open(_rs_path).read())
    #         _consec = int(_rs.get("consecutive_losses", 0) or 0)
    #         if _consec >= _max_consec:
    #             return Putusan(False, 0.0, f"consec loss {_consec}x >= {_max_consec}x — pause entry")
    # except Exception:
    #     pass

    if jumlah_posisi >= maks_posisi():
        return Putusan(False, 0.0, f"posisi penuh ({jumlah_posisi}/{maks_posisi()})")

    if pair_sudah_dipegang and satu_posisi_per_pair():
        return Putusan(False, 0.0, f"{pair} sudah dipegang")

    # ENTRY-6: Cooldown per pair — 2 jam setelah exit
    _pair_cooldown_h = float(__import__("os").environ.get("PAIR_COOLDOWN_HOURS", "2") or 2)
    try:
        import json as _cd_json
        _rs_path = os.path.join(os.getcwd(), "data", "risk_state.json")
        if os.path.exists(_rs_path):
            _rs = _cd_json.loads(open(_rs_path).read())
            _pcd = _rs.get("pair_cooldowns", {})
            _cd_until = _pcd.get(pair, 0)
            if _cd_until > time.time():
                _cd_left = (_cd_until - time.time()) / 60
                return Putusan(False, 0.0, f"{pair} cooldown {_cd_left:.0f}m remaining")
    except Exception:
        pass

    # ── ukuran: JEPIT, jangan tolak ──────────────────────────────────
    size = size_pct_usulan if size_pct_usulan is not None else maks_size_pct()
    if size_pct_usulan is None:
        dijepit.append("size_pct tidak diusulkan -> pakai maksimum")
    elif size > maks_size_pct():
        dijepit.append(f"size {size:.4f} -> {maks_size_pct():.4f}")
        size = maks_size_pct()

    # Sisa ruang eksposur membatasi lebih lanjut.
    ruang = maks_eksposur() * ekuitas - eksposur_terpakai
    if ruang <= 0:
        p = Putusan(False, 0.0,
                    f"eksposur penuh ({eksposur_terpakai:.0f}/{maks_eksposur() * ekuitas:.0f})")
        _catat({"jenis": "tolak", "pair": pair, "alasan": p.alasan,
                "candidate_id": candidate_id})
        return p

    notional = size * ekuitas
    if notional > ruang:
        size = ruang / ekuitas
        dijepit.append(f"sisa eksposur -> size {size:.4f}")

    if size * ekuitas < 10.0:
        return Putusan(False, 0.0, f"notional {size * ekuitas:.2f} di bawah minimum 10")

    if dijepit:
        _catat({"jenis": "jepit", "pair": pair, "candidate_id": candidate_id,
                "usulan": size_pct_usulan, "final": size, "sebab": dijepit})

    return Putusan(True, size, "ok", dijepit)


def ringkas_batas() -> dict[str, Any]:
    """Untuk ditampilkan di dashboard / log startup."""
    return {
        "maks_size_pct": maks_size_pct(),
        "maks_eksposur": maks_eksposur(),
        "maks_posisi": maks_posisi(),
        "maks_rugi_harian_pct": maks_rugi_harian_pct(),
        "satu_posisi_per_pair": satu_posisi_per_pair(),
        "langit_langit_mutlak": dict(_MAKS_MUTLAK),
    }
