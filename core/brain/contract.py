"""
Kontrak keputusan Hermes — satu-satunya bentuk yang diterima bot.

FILOSOFI
════════════════════════════════════════════════════════════════════════
Hermes adalah OTAK, bukan OPERATOR. Ia mengirim NIAT — "masuk ZRO, target
6%, stop 3%, ukuran 9%" — dan bot yang menerjemahkannya jadi tindakan,
setelah memeriksa niat itu masuk akal.

Pemisahan ini penting karena LLM bisa salah dengan cara yang tidak bisa
diprediksi: angka ngawur, field hilang, format berubah, halusinasi pair
yang tidak ada. Yang tidak boleh terjadi adalah salah satu dari itu
berubah jadi order.

ATURAN YANG TIDAK BISA DITAWAR
────────────────────────────────────────────────────────────────────────
KEPUTUSAN TIDAK VALID = TIDAK ADA KEPUTUSAN.

Bukan keputusan default, bukan nilai terdekat, bukan "coba tebak
maksudnya". Field hilang -> tolak. Angka di luar akal -> tolak. Ini
bukan kekakuan; ini satu-satunya cara memastikan kesalahan LLM berhenti
di pintu, bukan di bursa.

Setiap penolakan DICATAT dengan alasannya. Tanpa itu, kita tidak akan
pernah tahu apakah Hermes mengirim sampah — kita hanya akan melihat bot
yang anehnya jarang masuk posisi, persis seperti gerbang stochastic yang
menolak 43x/24 jam tanpa meninggalkan satu jejak pun.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_TOLAK_PATH = os.path.join(_REPO, "data", "analytics", "brain_rejects.jsonl")

# Batas akal sehat. Ini BUKAN pagar risiko (itu di guardrails.py) —
# ini hanya menolak nilai yang mustahil benar.
_STOP_MIN, _STOP_MAX = 0.002, 0.25          # 0,2% – 25%
_TARGET_MIN, _TARGET_MAX = 0.002, 2.00      # 0,2% – 200%
_SIZE_MIN, _SIZE_MAX = 0.001, 1.00          # 0,1% – 100% ekuitas
_CONF_MIN, _CONF_MAX = 0.0, 1.0

# ══════════════════════════════════════════════════════════════════════
#  MASA BERLAKU KEPUTUSAN — harus LEBIH LAMA dari periode kirim Hermes
#
#  Cacat yang ditemukan 25 Sep 2026, beberapa jam setelah wewenang
#  berpindah: bot berhenti membuka posisi sama sekali.
#
#      Hermes menulis : setiap 15 menit (median 15, min 15, maks 15)
#      TTL lama       : 15 menit
#      jeda > TTL     : 165 dari 165 batch (100%)
#
#  Periode penulis PERSIS SAMA dengan masa berlaku, jadi tiap keputusan
#  kedaluwarsa tepat saat batch berikutnya tiba. Bot hanya melihat
#  jendela valid beberapa detik tiap 15 menit, dan kalau siklusnya
#  meleset — dan biasanya meleset — tidak ada satu pun keputusan yang
#  bisa dipakai. Hasilnya: 297 dari 300 keputusan terakhir ditolak
#  "basi", dan hanya 1 keputusan yang pernah jadi posisi.
#
#  Ini kelaparan struktural, bukan kesalahan kirim Hermes. Formatnya
#  benar; waktunya yang tidak pernah bisa bertemu.
#
#  ATURANNYA: TTL harus MELEBIHI periode kirim, dengan margin. 20 menit
#  memberi 5 menit tumpang tindih terhadap kadens 15 menit.
#
#  Kalau kadens Hermes diubah, ANGKA INI HARUS IKUT. Hubungan keduanya
#  bukan kebetulan — ia menentukan apakah bot melihat keputusan sama
#  sekali.
# ══════════════════════════════════════════════════════════════════════
def _umur_maks() -> float:
    try:
        import config

        v = float(getattr(config, "BRAIN_DECISION_TTL_S", 1200.0) or 1200.0)
        return v if v > 0 else 1200.0
    except Exception:
        return 1200.0


_UMUR_MAKS_S = 1200.0                       # dibaca ulang lewat _umur_maks()

AKSI_SAH = ("enter", "exit", "partial_exit", "skip")


@dataclass
class Keputusan:
    """Keputusan Hermes yang SUDAH divalidasi. Tidak pernah dibuat langsung."""

    aksi: str
    pair: str
    candidate_id: str
    confidence: float = 0.0
    # entry
    target_pct: float | None = None
    stop_pct: float | None = None
    size_pct: float | None = None           # usulan; guardrails yang memutuskan
    price_hint: float | None = None
    # umum
    decided_at: float = 0.0
    alasan: str = ""
    mentah: dict[str, Any] = field(default_factory=dict)

    @property
    def rr(self) -> float | None:
        """Risk:reward seperti yang DIUSULKAN Hermes."""
        if not self.target_pct or not self.stop_pct:
            return None
        return self.target_pct / self.stop_pct if self.stop_pct > 0 else None


class Tolak(Exception):
    """Keputusan ditolak. Pesannya adalah alasan yang dicatat."""


def _angka(v: Any) -> float | None:
    """None kalau bukan angka berhingga. NaN/inf ditolak, bukan dibulatkan."""
    try:
        if v is None:
            return None
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _wajib_dalam(nilai: float | None, lo: float, hi: float, nama: str) -> float:
    if nilai is None:
        raise Tolak(f"{nama}: hilang atau bukan angka")
    if not (lo <= nilai <= hi):
        raise Tolak(f"{nama}={nilai:g} di luar akal ({lo:g}..{hi:g})")
    return nilai


def parse(rec: dict[str, Any], *, sekarang: float | None = None) -> Keputusan:
    """
    Ubah satu baris mentah jadi Keputusan tervalidasi.

    Melempar `Tolak` dengan alasan spesifik. Pemanggil WAJIB mencatatnya
    lewat `catat_tolak()` — penolakan senyap adalah cacat, bukan fitur.
    """
    if not isinstance(rec, dict):
        raise Tolak("bukan objek JSON")

    sekarang = time.time() if sekarang is None else sekarang

    aksi = str(rec.get("action") or rec.get("aksi") or "").strip().lower()
    if aksi not in AKSI_SAH:
        raise Tolak(f"action={aksi!r} tidak dikenal (sah: {', '.join(AKSI_SAH)})")

    pair = str(rec.get("pair") or "").strip().upper()
    if not pair or "/" not in pair:
        raise Tolak(f"pair={pair!r} tidak berbentuk BASE/QUOTE")

    cid = str(rec.get("candidate_id") or "").strip()
    if not cid:
        # Tanpa id, anti-duplikat mustahil — satu keputusan bisa dieksekusi
        # berkali-kali tiap siklus.
        raise Tolak("candidate_id kosong — anti-duplikat mustahil")

    dec_at = _angka(rec.get("decided_at")) or 0.0
    if dec_at <= 0:
        raise Tolak("decided_at hilang — umur keputusan tidak bisa dinilai")
    umur = sekarang - dec_at
    _ttl = _umur_maks()
    if umur > _ttl:
        raise Tolak(f"basi: {umur:.0f}s > {_ttl:.0f}s")
    if umur < -60:
        # Jam VPS di depan jam bot. Selisih kecil wajar; besar berarti
        # salah satu jamnya rusak dan umur keputusan tidak bisa dipercaya.
        raise Tolak(f"decided_at di masa depan ({-umur:.0f}s)")

    conf = _angka(rec.get("confidence"))
    conf = _wajib_dalam(conf, _CONF_MIN, _CONF_MAX, "confidence")

    k = Keputusan(
        aksi=aksi, pair=pair, candidate_id=cid, confidence=conf,
        decided_at=dec_at, alasan=str(rec.get("reason") or "")[:200],
        mentah=dict(rec),
    )

    if aksi == "skip":
        return k                     # skip tidak butuh angka apa pun

    if aksi == "exit":
        k.price_hint = _angka(rec.get("price_hint"))
        return k

    # ── entry: butuh lengkap ─────────────────────────────────────────
    k.stop_pct = _wajib_dalam(_angka(rec.get("stop_pct")),
                              _STOP_MIN, _STOP_MAX, "stop_pct")
    k.target_pct = _wajib_dalam(_angka(rec.get("target_pct")),
                                _TARGET_MIN, _TARGET_MAX, "target_pct")

    # size_pct OPSIONAL. Tidak dikirim = serahkan ke pagar. Yang dilarang
    # adalah mengirim nilai yang tidak masuk akal.
    sz = _angka(rec.get("size_pct"))
    if sz is not None:
        k.size_pct = _wajib_dalam(sz, _SIZE_MIN, _SIZE_MAX, "size_pct")

    if k.target_pct <= k.stop_pct:
        # R:R <= 1 berarti harus menang >50% sekadar untuk impas. Struktur
        # yang membuat Hermes bertahan sejauh ini justru R:R 1,81:1.
        raise Tolak(
            f"target {k.target_pct:.3f} <= stop {k.stop_pct:.3f} — R:R <= 1"
        )

    ph = _angka(rec.get("price_hint"))
    if ph is not None and ph <= 0:
        raise Tolak(f"price_hint={ph:g} tidak positif")
    k.price_hint = ph
    return k


def catat_tolak(rec: Any, alasan: str) -> None:
    """
    Catat penolakan ke data/analytics/brain_rejects.jsonl.

    WAJIB dipanggil pada setiap penolakan. Pelajaran dari gerbang
    stochastic: ia menolak 43 kandidat per 24 jam dan tidak meninggalkan
    satu jejak pun, sehingga sempat terbaca sebagai "kandidat tidak pernah
    sampai" padahal sampai lalu dibuang.
    """
    try:
        os.makedirs(os.path.dirname(_TOLAK_PATH), exist_ok=True)
        baris = {
            "ts": round(time.time(), 3),
            "alasan": str(alasan)[:200],
            "pair": (rec or {}).get("pair") if isinstance(rec, dict) else None,
            "candidate_id": (rec or {}).get("candidate_id") if isinstance(rec, dict) else None,
        }
        with open(_TOLAK_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(baris, ensure_ascii=False, default=str) + "\n")
    except Exception:
        log.debug("[BRAIN] gagal mencatat penolakan", exc_info=True)


def parse_banyak(rows: list[dict], *, sekarang: float | None = None) -> tuple[list[Keputusan], int]:
    """Return (keputusan_valid, jumlah_ditolak). Penolakan sudah dicatat."""
    sah: list[Keputusan] = []
    tolak = 0
    for r in rows or []:
        try:
            sah.append(parse(r, sekarang=sekarang))
        except Tolak as e:
            catat_tolak(r, str(e))
            tolak += 1
        except Exception as e:                       # noqa: BLE001
            catat_tolak(r, f"kesalahan tak terduga: {type(e).__name__}: {e}")
            tolak += 1
    return sah, tolak
