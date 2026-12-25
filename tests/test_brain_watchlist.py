"""
Penyisipan pair Hermes ke watchlist — 25 Sep 2026.

CACAT YANG DITUTUP
════════════════════════════════════════════════════════════════════════
Beberapa jam setelah wewenang berpindah, bot berhenti membuka posisi:

    dievaluasi bot : CHIP, FET, ONDO, SEI, SUI, VIRTUAL
    diusulkan Hermes: DOGE, ENA, JUP, LINK
    irisan          : KOSONG

Gerbang menolak 126 kali dengan alasan yang BENAR ("Hermes tidak
menyuruh masuk pair ini") — tapi hasilnya bot lumpuh.

Akarnya salah asumsi arsitektur: lapisan otak dibangun sebagai PENYARING
atas kandidat scanner, padahal wewenang penuh berarti Hermes adalah
PEMILIH.
"""

from __future__ import annotations

import json
import os
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.brain import source as SRC  # noqa: E402
from core.brain import watchlist as W  # noqa: E402

SCANNER = ["CHIP/USDT", "FET/USDT", "ONDO/USDT"]


def _dec(pair, cid, aksi="enter", **kw):
    d = {"action": aksi, "pair": pair, "candidate_id": cid, "confidence": 0.6,
         "decided_at": time.time(), "stop_pct": 0.03, "target_pct": 0.06}
    d.update(kw)
    return d


@pytest.fixture
def env(tmp_path, monkeypatch):
    d = tmp_path / "dec.jsonl"
    d.write_text("", encoding="utf-8")
    monkeypatch.setattr(SRC, "_DECISIONS", str(d))
    monkeypatch.setattr(SRC, "_cache", {"mtime": 0.0, "rows": []})
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "hermes", raising=False)
    return d


def _tulis(p, *recs):
    with open(p, "a", encoding="utf-8") as fh:
        for r in recs:
            fh.write(json.dumps(r) + "\n")
    os.utime(p, None)
    SRC._cache = {"mtime": 0.0, "rows": []}


# ══ inti cacatnya ═══════════════════════════════════════════════════
def test_pair_hermes_masuk_watchlist(env):
    """Irisan tidak boleh kosong — itu yang melumpuhkan bot."""
    _tulis(env, _dec("DOGE/USDT", "d1"), _dec("LINK/USDT", "d2"))
    baru, sisip = W.sisipkan(list(SCANNER))
    assert set(sisip) == {"DOGE/USDT", "LINK/USDT"}
    assert set(SCANNER) & set(baru), "pair scanner ikut hilang"


def test_pair_hermes_di_DEPAN(env):
    """
    Kalau ada batas evaluasi per siklus, pilihan Hermes harus sampai
    lebih dulu — bukan yang kebetulan di urutan atas scanner.
    """
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, _ = W.sisipkan(list(SCANNER))
    assert baru[0] == "DOGE/USDT"


def test_scanner_tidak_dibuang(env):
    """
    Pair scanner tetap dievaluasi lalu ditolak gerbang, dan penolakan itu
    tercatat sebagai bayangan — bahan pembanding Hermes vs rule engine.
    """
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, _ = W.sisipkan(list(SCANNER))
    for p in SCANNER:
        assert p in baru


# ══ hanya saat Hermes memegang kendali ══════════════════════════════
def test_mode_rule_tidak_menyisipkan(env, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "rule", raising=False)
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, sisip = W.sisipkan(list(SCANNER))
    assert sisip == [] and baru == SCANNER


# ══ tidak boleh melumpuhkan bot ═════════════════════════════════════
def test_tanpa_keputusan_watchlist_utuh(env):
    baru, sisip = W.sisipkan(list(SCANNER))
    assert baru == SCANNER and sisip == []


def test_kegagalan_mengembalikan_watchlist_asli(env, monkeypatch):
    """Watchlist kosong akan menghentikan bot sepenuhnya."""
    def _meledak(*a, **k):
        raise RuntimeError("rusak")

    monkeypatch.setattr(SRC, "_baca_ekor", _meledak)
    baru, sisip = W.sisipkan(list(SCANNER))
    assert baru == SCANNER and sisip == []


def test_watchlist_kosong_tetap_dapat_pair_hermes(env):
    """Scanner gagal bukan alasan bot diam kalau Hermes punya pendapat."""
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, sisip = W.sisipkan([])
    assert baru == ["DOGE/USDT"]


# ══ perilaku detail ═════════════════════════════════════════════════
def test_duplikat_tidak_ditambahkan(env):
    _tulis(env, _dec("CHIP/USDT", "d1"))
    baru, sisip = W.sisipkan(list(SCANNER))
    assert sisip == [] and baru.count("CHIP/USDT") == 1


def test_skip_tidak_disisipkan(env):
    _tulis(env, _dec("DOGE/USDT", "d1", aksi="skip"))
    _, sisip = W.sisipkan(list(SCANNER))
    assert sisip == []


def test_keputusan_basi_tidak_disisipkan(env):
    _tulis(env, _dec("DOGE/USDT", "d1", decided_at=time.time() - 99999))
    _, sisip = W.sisipkan(list(SCANNER))
    assert sisip == []


def test_batas_penyisipan_dihormati(env):
    _tulis(env, *[_dec(f"P{i}/USDT", f"d{i}") for i in range(60)])
    _, sisip = W.sisipkan(list(SCANNER))
    assert len(sisip) <= W._MAKS_SISIP


# ══ penyisipan SETELAH penyaring rule engine — yang menentukan ══════
def test_pair_hermes_melewati_penyaring(env):
    """
    Menyisipkan ke watchlist saja TIDAK CUKUP. Terukur di produksi:
    61 pair di watchlist -> 6 sampai SCREEN_BATCH. 55 dibuang penyaring
    rule engine sebelum satu baris pun keputusan Hermes dibaca.
    """
    _tulis(env, _dec("DOGE/USDT", "d1"), _dec("JUP/USDT", "d2"))
    hasil_penyaring = ["CHIP/USDT", "JTO/USDT", "SUI/USDT"]
    baru, sisip = W.sisipkan_screening(list(hasil_penyaring))
    assert set(sisip) == {"DOGE/USDT", "JUP/USDT"}
    assert len(baru) == 5


def test_pair_hermes_di_depan_antrean_screening(env):
    """Batch screening punya anggaran waktu; pilihan Hermes harus sampai dulu."""
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, _ = W.sisipkan_screening(["CHIP/USDT", "JTO/USDT"])
    assert baru[0] == "DOGE/USDT"


def test_pair_rule_engine_tidak_dibuang(env):
    """
    Mereka tetap dievaluasi lalu ditolak gerbang, dan penolakan itu jadi
    bayangan pembanding — bahan untuk menjawab "Hermes lebih baik, atau
    pasarnya yang sedang bagus?".
    """
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, _ = W.sisipkan_screening(["CHIP/USDT", "JTO/USDT"])
    assert "CHIP/USDT" in baru and "JTO/USDT" in baru


def test_mode_rule_tidak_menembus_penyaring(env, monkeypatch):
    monkeypatch.setattr("config.BRAIN_AUTHORITY", "rule", raising=False)
    _tulis(env, _dec("DOGE/USDT", "d1"))
    baru, sisip = W.sisipkan_screening(["CHIP/USDT"])
    assert sisip == [] and baru == ["CHIP/USDT"]


def test_kegagalan_tidak_mengosongkan_antrean(env, monkeypatch):
    def _meledak(*a, **k):
        raise RuntimeError("rusak")

    monkeypatch.setattr(W, "pair_usulan", _meledak)
    baru, sisip = W.sisipkan_screening(["CHIP/USDT"])
    assert baru == ["CHIP/USDT"] and sisip == []


def test_main_py_menyisipkan_di_KEDUA_jalur():
    """
    Ada dua jalur screening (ranked dan direct). Melewatkan salah satunya
    berarti Hermes kehilangan kendali di separuh siklus.
    """
    from pathlib import Path

    isi = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert isi.count("_bwl2.sisipkan_screening(") == 2, (
        "penyisipan screening harus ada di jalur ranked DAN direct"
    )


def test_penyisipan_screening_sesudah_penyaring():
    """
    Urutan menentukan. Kalau disisipkan SEBELUM resolve_screening,
    penyaring rule engine akan membuangnya lagi.
    """
    from pathlib import Path

    isi = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    i_saring = isi.find("prepare_screen_watchlist(tiered_pairs")
    i_sisip = isi.find("_bwl2.sisipkan_screening(")
    assert 0 < i_saring < i_sisip, "penyisipan terjadi sebelum penyaring"


def test_main_py_memanggil_penyisipan():
    """Modul tanpa pemanggil tidak memperbaiki apa pun."""
    from pathlib import Path

    isi = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    assert "_bwl.sisipkan(" in isi
    assert "_active_pairs" in isi


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
