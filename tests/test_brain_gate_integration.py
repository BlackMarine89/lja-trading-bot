"""
Jembatan otak: source, sizing, gate — tahap 2, 25 Sep 2026.

YANG DIJAGA
════════════════════════════════════════════════════════════════════════
Tahap 1 membangun lapisan otak; tahap 2 memasangnya ke jalur entry nyata.
Titik integrasi adalah tempat cacat paling mahal lahir, karena di sinilah
keputusan berubah jadi uang.

Tiga sifat yang harus dijaga:

 1. Saat wewenang "rule", lapisan otak TIDAK mengubah apa pun. Bot harus
    berperilaku persis seperti sebelum semua ini ada.
 2. Saat wewenang "hermes", setiap kegagalan menghasilkan TIDAK MASUK —
    bukan masuk dengan nilai bawaan.
 3. Ukuran posisi hanya bisa MENGECIL. Posisi rugi yang membesar
    harus mustahil secara struktural.
"""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.brain import gate as GATE  # noqa: E402
from core.brain import sizing as SZ  # noqa: E402
from core.brain import source as SRC  # noqa: E402


# ══ SIZING: hanya boleh mengecil ════════════════════════════════════
def test_otak_mengecilkan_dipakai():
    h = SZ.terapkan(qty_lokal=10.0, size_pct=0.05, ekuitas=1000.0, harga=10.0)
    assert h.qty == pytest.approx(5.0) and h.diubah


def test_otak_membesarkan_DITOLAK():
    """
    Inti pertahanan sizing: otak tidak boleh memperbesar posisi.
    """
    h = SZ.terapkan(qty_lokal=5.0, size_pct=0.50, ekuitas=1000.0, harga=10.0)
    assert h.qty == pytest.approx(5.0), "otak berhasil membesarkan posisi"
    assert not h.diubah


@pytest.mark.parametrize("pct", [0.2, 0.5, 0.9, 1.0])
def test_berapa_pun_usulannya_tidak_melebihi_lokal(pct):
    h = SZ.terapkan(qty_lokal=3.0, size_pct=pct, ekuitas=100000.0, harga=10.0)
    assert h.qty <= 3.0 + 1e-9


def test_lokal_nol_memakai_ukuran_otak():
    """Di jalur live, engine menghitung sendiri — lokal 0 itu normal."""
    h = SZ.terapkan(qty_lokal=0.0, size_pct=0.09, ekuitas=10000.0, harga=100.0)
    assert h.qty == pytest.approx(9.0) and h.diubah


def test_notional_terlalu_kecil_membatalkan():
    h = SZ.terapkan(qty_lokal=10.0, size_pct=0.0001, ekuitas=1000.0, harga=10.0)
    assert h.dibatalkan


@pytest.mark.parametrize("kw", [
    {"harga": 0.0}, {"harga": -5.0}, {"ekuitas": 0.0}, {"size_pct": 0.0},
])
def test_input_cacat_membatalkan_bukan_memakai_lokal(kw):
    """
    Diam-diam memakai ukuran lokal berarti otak kehilangan wewenang tanpa
    jejak — itu kegagalan senyap, pola yang berulang di repo ini.
    """
    d = dict(qty_lokal=10.0, size_pct=0.09, ekuitas=1000.0, harga=10.0)
    d.update(kw)
    assert SZ.terapkan(**d).dibatalkan


# ══ SOURCE: anti-duplikat & maksud Hermes ═══════════════════════════
@pytest.fixture
def src(tmp_path, monkeypatch):
    d = tmp_path / "dec.jsonl"
    u = tmp_path / "used.json"
    monkeypatch.setattr(SRC, "_DECISIONS", str(d))
    monkeypatch.setattr(SRC, "_DIPAKAI", str(u))
    monkeypatch.setattr(SRC, "_cache", {"mtime": 0.0, "rows": []})
    return d


def _tulis(path, *recs):
    with open(path, "a", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    os.utime(path, None)


def _dec(pair="ZRO/USDT", cid="c1", aksi="enter", **kw):
    d = {"action": aksi, "pair": pair, "candidate_id": cid, "confidence": 0.7,
         "decided_at": time.time(), "stop_pct": 0.03, "target_pct": 0.06}
    d.update(kw)
    return d


def test_menemukan_keputusan_enter(src):
    _tulis(src, _dec())
    k = SRC.keputusan_untuk("ZRO/USDT")
    assert k and k.aksi == "enter"


def test_pair_lain_tidak_terambil(src):
    _tulis(src, _dec(pair="BTC/USDT"))
    assert SRC.keputusan_untuk("ZRO/USDT") is None


def test_skip_terbaru_mengalahkan_enter_lama(src):
    """
    Membiarkan 'enter' lama menang akan membalik maksud Hermes.
    """
    _tulis(src, _dec(cid="lama", aksi="enter"))
    _tulis(src, _dec(cid="baru", aksi="skip"))
    assert SRC.keputusan_untuk("ZRO/USDT") is None


def test_id_terpakai_tidak_diambil_lagi(src):
    """Tanpa ini, satu keputusan dieksekusi berulang tiap siklus."""
    _tulis(src, _dec(cid="x1"))
    assert SRC.keputusan_untuk("ZRO/USDT") is not None
    SRC.tandai_terpakai("x1")
    assert SRC.keputusan_untuk("ZRO/USDT") is None


def test_keputusan_basi_diabaikan(src):
    _tulis(src, _dec(decided_at=time.time() - 5000))
    assert SRC.keputusan_untuk("ZRO/USDT") is None


def test_baris_rusak_tidak_menjatuhkan_pembacaan(src):
    with open(src, "a", encoding="utf-8") as fh:
        fh.write("{bukan json\n")
    _tulis(src, _dec())
    assert SRC.keputusan_untuk("ZRO/USDT") is not None


def test_berkas_tidak_ada_mengembalikan_none(tmp_path, monkeypatch):
    monkeypatch.setattr(SRC, "_DECISIONS", str(tmp_path / "hilang.jsonl"))
    monkeypatch.setattr(SRC, "_cache", {"mtime": 0.0, "rows": []})
    assert SRC.keputusan_untuk("ZRO/USDT") is None


# ══ GATE: perilaku menyeluruh ═══════════════════════════════════════
@pytest.fixture
def gerbang(tmp_path, monkeypatch):
    from core.brain import router as R
    from core.brain import shadow as SH

    d = tmp_path / "dec.jsonl"
    d.write_text("", encoding="utf-8")
    monkeypatch.setattr(SRC, "_DECISIONS", str(d))
    monkeypatch.setattr(SRC, "_DIPAKAI", str(tmp_path / "used.json"))
    monkeypatch.setattr(SRC, "_cache", {"mtime": 0.0, "rows": []})
    monkeypatch.setattr(R, "_DECISIONS", str(d))
    monkeypatch.setattr(SH, "_PATH", str(tmp_path / "shadow.jsonl"))
    return d


def _periksa(**kw):
    d = dict(pair="ZRO/USDT", ekuitas=10000.0, eksposur_terpakai=0.0,
             jumlah_posisi=0, pair_sudah_dipegang=False)
    d.update(kw)
    return GATE.periksa(**d)


def test_mode_rule_tidak_mengubah_apa_pun(gerbang, monkeypatch):
    """
    Sifat paling penting: dengan wewenang 'rule', bot harus berperilaku
    persis seperti sebelum lapisan otak ada.
    """
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "rule", raising=False)
    izin = _periksa()
    assert izin.boleh
    assert izin.size_pct == 0.0, "mode rule tidak boleh menyentuh sizing"


def test_mode_off_menolak(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "off", raising=False)
    assert not _periksa().boleh


def test_hermes_tanpa_keputusan_menolak(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    izin = _periksa()
    assert not izin.boleh and "tidak menyuruh masuk" in izin.alasan


def test_hermes_dengan_keputusan_mengizinkan(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec())
    izin = _periksa()
    assert izin.boleh and izin.size_pct > 0
    assert izin.target_pct == pytest.approx(0.06)
    assert izin.stop_pct == pytest.approx(0.03)


def test_usulan_ekstrem_dijepit_bukan_ditolak(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec(size_pct=0.95))
    izin = _periksa()
    assert izin.boleh and izin.dijepit
    assert izin.size_pct <= 0.20


def test_pagar_menolak_saat_pair_dipegang(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec())
    izin = _periksa(pair_sudah_dipegang=True)
    assert not izin.boleh and "pagar" in izin.alasan


def test_otak_diam_menolak(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec())
    os.utime(gerbang, (time.time() - 9999, time.time() - 9999))
    assert not _periksa().boleh


def test_kegagalan_tak_terduga_menolak(gerbang, monkeypatch):
    """Satu bug di lapisan otak tidak boleh membuka posisi."""
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)

    def _meledak(*a, **k):
        raise RuntimeError("bug")

    monkeypatch.setattr(SRC, "keputusan_untuk", _meledak)
    izin = _periksa()
    assert not izin.boleh and "kesalahan gerbang" in izin.alasan


def test_bayangan_membedakan_blokir_pagar_dari_keputusan(gerbang, monkeypatch, tmp_path):
    """
    Tanpa field `yang_terjadi`, blokir pagar akan terlihat seperti
    keputusan Hermes saat data dianalisis nanti.
    """
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec())
    _periksa(pair_sudah_dipegang=True)

    p = tmp_path / "shadow.jsonl"
    baris = [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]
    assert baris and baris[-1]["yang_terjadi"].startswith("blocked:pagar")
    assert baris[-1]["hermes_aksi"] == "enter"


# ══ EXIT: R:R ditolak, stop dijepit ═════════════════════════════════
def test_rr_terlalu_rendah_ditolak(gerbang, monkeypatch):
    """
    Konfigurasi rule engine saat ini menghasilkan R:R 0,38 (SL 8%, TP 3%)
    lolos lewat jalur Hermes.
    """
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec(cid="rr-buruk", stop_pct=0.08, target_pct=0.09))
    izin = _periksa()
    assert not izin.boleh and "R:R" in izin.alasan


def test_stop_di_atas_plafon_dijepit(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec(cid="stop-lebar", stop_pct=0.20, target_pct=0.60))
    izin = _periksa()
    assert izin.boleh
    assert izin.stop_pct <= 0.08 + 1e-9, f"stop {izin.stop_pct} menembus plafon"


def test_rr_normal_hermes_lolos(gerbang, monkeypatch):
    """Hermes mengirim 3%/6% di 406 keputusan — ambang tidak boleh mengikatnya."""
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec(cid="normal", stop_pct=0.03, target_pct=0.06))
    izin = _periksa()
    assert izin.boleh
    assert izin.target_pct / izin.stop_pct == pytest.approx(2.0)


def test_main_py_menerapkan_exit_otak():
    """Angka exit tidak berguna kalau tidak pernah sampai ke posisi."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "main.py"
    isi = src.read_text(encoding="utf-8")
    assert "EXIT DARI OTAK" in isi
    assert "signal.stop_loss = _sl_baru" in isi
    assert "signal.take_profit = _tp_baru" in isi


def test_tandai_dipakai_hanya_saat_boleh(gerbang, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    _tulis(gerbang, _dec(cid="pakai1"))
    izin = _periksa()
    assert izin.boleh
    GATE.tandai_dipakai(izin)
    assert _periksa().boleh is False


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
