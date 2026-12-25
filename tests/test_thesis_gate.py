"""
Uji gerbang tesis (Marcus #3) — 2026-09-21.

Yang ditegakkan di sini bukan "apakah funding memprediksi harga" — itu
dijawab data, bukan tes. Yang ditegakkan: gerbang ini berperilaku sesuai
disiplin yang kami bayar mahal untuk pelajari.

 1. Default MATI.
 2. FAIL-OPEN: data tidak ada -> izinkan.
 3. None != 0.0 — funding tidak tersedia tidak boleh jadi nol.
 4. SETIAP penolakan dicatat (gerbang stochastic menolak 43x/24 jam tanpa
    jejak; kami buta di tempat keputusan terjadi).
"""

from __future__ import annotations

import json
import os

import pytest


def test_default_kode_adalah_mati():
    """
    Default DI KODE harus mati, terlepas dari isi .env saat tes jalan.

    Versi awal tes ini membaca config apa adanya, jadi ia gagal begitu
    gerbangnya dinyalakan di produksi — menguji lingkungan, bukan kode.
    """
    import os

    assert os.getenv("THESIS_GATE_ENABLED", "0") is not None
    src = open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "config.py"), encoding="utf-8").read()
    assert 'os.getenv("THESIS_GATE_ENABLED", "0")' in src, "default kode bukan '0'"


def test_saat_mati_selalu_izinkan(monkeypatch):
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", False, raising=False)
    ok, d = G.should_allow_entry("BTC/USDT", "long")
    assert ok is True and d["gate"] == "disabled"


def test_long_padat_ditolak(monkeypatch):
    """Funding 0,08%/8j = long sangat padat -> tesis long buruk."""
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "funding_for", lambda p: 0.0008)
    r = G.evaluate("BTC/USDT", "long")
    assert r["thesis_ok"] is False
    assert "long_padat" in r["reason"]


def test_funding_netral_diizinkan(monkeypatch):
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "funding_for", lambda p: 0.00005)
    assert G.evaluate("BTC/USDT", "long")["thesis_ok"] is True


def test_funding_negatif_diizinkan_untuk_long(monkeypatch):
    """Short padat = bahan bakar short-squeeze = tesis long BOLEH."""
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "funding_for", lambda p: -0.0009)
    assert G.evaluate("BTC/USDT", "long")["thesis_ok"] is True


def test_fail_open_saat_data_tidak_ada(monkeypatch):
    """Masalah jaringan tidak boleh menghentikan bot."""
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "funding_for", lambda p: None)
    r = G.evaluate("BTC/USDT", "long")
    assert r["thesis_ok"] is True
    assert r["funding"] is None          # None, BUKAN 0.0
    assert r["reason"] == "funding_tidak_tersedia"


def test_setiap_penolakan_dicatat(monkeypatch, tmp_path):
    """
    Gerbang stochastic menolak 43x dalam 24 jam tanpa satu baris pun di
    entry_funnel_aborts.jsonl. Tidak boleh terulang.
    """
    import config
    from core.analysis import thesis_gate as G

    logp = tmp_path / "thesis_gate.jsonl"
    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "_LOG_PATH", str(logp))
    monkeypatch.setattr(G, "funding_for", lambda p: 0.0008)   # ditolak

    ok, _ = G.should_allow_entry("BTC/USDT", "long")
    assert ok is False
    assert logp.exists(), "penolakan tidak dicatat"
    rec = json.loads(logp.read_text(encoding="utf-8").strip())
    assert rec["pair"] == "BTC/USDT"
    assert rec["allow"] is False
    assert "long_padat" in rec["reason"]


def test_yang_lolos_juga_dicatat(monkeypatch, tmp_path):
    """Tanpa baris 'lolos', kita tidak bisa menghitung rasio penolakan."""
    import config
    from core.analysis import thesis_gate as G

    logp = tmp_path / "t.jsonl"
    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "_LOG_PATH", str(logp))
    monkeypatch.setattr(G, "funding_for", lambda p: 0.0001)

    ok, _ = G.should_allow_entry("ETH/USDT", "long")
    assert ok is True
    assert json.loads(logp.read_text(encoding="utf-8").strip())["allow"] is True


def test_short_adalah_cermin(monkeypatch):
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)
    monkeypatch.setattr(G, "funding_for", lambda p: -0.0009)
    assert G.evaluate("BTC/USDT", "short")["thesis_ok"] is False


def test_exception_tidak_menghentikan_bot(monkeypatch):
    import config
    from core.analysis import thesis_gate as G

    monkeypatch.setattr(config, "THESIS_GATE_ENABLED", True, raising=False)

    def boom(_p):
        raise RuntimeError("jaringan mati")

    monkeypatch.setattr(G, "funding_for", boom)
    ok, d = G.should_allow_entry("BTC/USDT", "long")
    assert ok is True and d["gate"] == "error"


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
