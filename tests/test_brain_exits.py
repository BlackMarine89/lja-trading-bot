"""
Exit live otak + tumpang tindih buku simulasi — 25 Sep 2026.

DUA SIFAT YANG DIJAGA
════════════════════════════════════════════════════════════════════════
1. Hermes boleh MENUTUP posisi, tapi tidak bisa membatalkan, memperlebar,
   atau menunda stop-loss.

   Asimetrinya yang menentukan: menutup lebih awal maksimal kehilangan
   peluang; menunda stop bisa kehilangan akun.

2. Buku simulasi mati otomatis saat Hermes memegang jalur utama.

   Kalau tidak, satu keputusan dieksekusi DUA kali dan `hasil_saya`
   melaporkan n dua kali lipat dari pengamatan independen yang
   sebenarnya — pseudo-replikasi.
"""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.brain import exits as EX  # noqa: E402
from core.brain import source as SRC  # noqa: E402


class _Pos:
    def __init__(self, pair="ZRO/USDT"):
        self.pair = pair


def _dec(pair="ZRO/USDT", cid="e1", aksi="exit", **kw):
    d = {"action": aksi, "pair": pair, "candidate_id": cid, "confidence": 0.7,
         "decided_at": time.time(), "reason": "tesis batal"}
    if aksi == "enter":
        d.update({"stop_pct": 0.03, "target_pct": 0.06})
    d.update(kw)
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "dec.jsonl"
    d.write_text("", encoding="utf-8")
    monkeypatch.setattr(SRC, "_DECISIONS", str(d))
    monkeypatch.setattr(SRC, "_cache", {"mtime": 0.0, "rows": []})
    monkeypatch.setattr(EX, "_DIPAKAI_EXIT", str(tmp_path / "used_exit.json"))
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    return d


def _tulis(p, *recs):
    with open(p, "a", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    os.utime(p, None)
    SRC._cache = {"mtime": 0.0, "rows": []}


# ══ perintah exit ═══════════════════════════════════════════════════
def test_perintah_exit_terbaca(env):
    _tulis(env, _dec())
    p = EX.perintah_untuk("ZRO/USDT")
    assert p and p.pair == "ZRO/USDT"


def test_tanpa_perintah_mengembalikan_none(env):
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_keputusan_enter_bukan_perintah_exit(env):
    _tulis(env, _dec(aksi="enter"))
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_enter_terbaru_membatalkan_exit_lama(env):
    """
    Membiarkan exit lama menang akan menutup posisi yang baru saja Hermes
    putuskan untuk dipertahankan.
    """
    _tulis(env, _dec(cid="lama", aksi="exit"))
    _tulis(env, _dec(cid="baru", aksi="enter"))
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_perintah_hanya_sekali(env):
    """Tanpa penanda, satu perintah exit dieksekusi berulang tiap siklus."""
    _tulis(env, _dec(cid="x9"))
    assert EX.perintah_untuk("ZRO/USDT") is not None
    EX.tandai_terpakai("x9")
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_diabaikan_saat_wewenang_rule(env, monkeypatch):
    """
    Saat rule engine memegang kendali, Hermes tidak boleh menutup posisi
    yang bukan hasil keputusannya.
    """
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "rule", raising=False)
    _tulis(env, _dec())
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_pair_lain_tidak_terpengaruh(env):
    _tulis(env, _dec(pair="BTC/USDT"))
    assert EX.perintah_untuk("ZRO/USDT") is None


def test_periksa_posisi_tidak_pernah_melempar(env):
    class _Rusak:
        @property
        def pair(self):
            raise RuntimeError("rusak")

    assert EX.periksa_posisi(_Rusak()) is None
    assert EX.periksa_posisi(None) is None


# ══ batas: tidak bisa menyentuh stop ════════════════════════════════
def test_modul_tidak_punya_kemampuan_mengubah_stop():
    """
    Hermes boleh menutup, tidak boleh membatalkan/memperlebar stop.
    Kalau suatu hari kemampuan itu ditambahkan, tes ini gagal dan memaksa
    diskusi.
    """
    terlarang = {"set_stop", "ubah_stop", "perlebar_stop", "batalkan_stop",
                 "extend_stop", "cancel_stop"}
    assert not (terlarang & set(dir(EX)))


def test_execution_memanggil_setelah_pemeriksaan_lokal():
    """
    Stop lokal harus menang. Kalau exit otak diperiksa LEBIH DULU, ia bisa
    menunda perlindungan modal.
    """
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "execution.py"
    isi = src.read_text(encoding="utf-8")
    i_core = isi.find("reason = self._check_exit_core(")
    i_brain = isi.find("_brain_exits.periksa_posisi(")
    assert i_core > 0 and i_brain > 0
    assert i_core < i_brain, "exit otak diperiksa sebelum stop lokal"


def test_execution_menandai_id_setelah_tutup():
    from pathlib import Path

    isi = (Path(__file__).resolve().parents[1] / "execution.py").read_text(encoding="utf-8")
    assert isi.count("_be.tandai_terpakai") >= 2, (
        "jalur tutup kedua tidak menandai — perintah exit akan berulang"
    )
