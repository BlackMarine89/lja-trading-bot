"""Tanpa AI: tidak ada panggilan AI. Dengan AI: modal dan batas rugi yang benar dipakai."""
from __future__ import annotations

from pathlib import Path

from core.brain import orchestrator_worker as w
from core.experiments import orchestrator_poll as op


def test_ai_mati_tidak_menjalankan_pekerja(monkeypatch):
    monkeypatch.setenv("AI_MODE", "off")
    assert w.submit({}, "entry") == "off"
    assert not w.status("entry")["busy"]


def test_ai_mati_tetap_memproses_perintah_pengguna(monkeypatch):
    monkeypatch.setenv("AI_MODE", "off")
    d = op.get_all_decisions()
    assert d["fresh"] is True and not d["entries"] and not d["exits"]


def test_ai_diam_tetap_memproses_perintah_pengguna(monkeypatch):
    monkeypatch.setenv("AI_MODE", "on")
    monkeypatch.setattr(op, "poll_decisions", lambda: None)
    monkeypatch.setattr(op, "_load_hold", lambda: None)
    d = op.get_all_decisions()
    assert d["fresh"] is True and not d["entries"]


def test_ekuitas_simulasi_bukan_10000():
    from execution import PaperExecutionEngine

    e = PaperExecutionEngine()
    e._dashboard_equity = 1500.0
    assert e.equity == 1500.0


def test_entry_ai_melewati_batas_risiko():
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")
    i = src.index("for _entry in _hermes_entries:")
    j = src.index("engine.open_position(_sig)", i)
    assert "risk.can_trade(_e_pair)" in src[i:j]


def test_ai_mati_tidak_menghubungi_layanan_apa_pun(monkeypatch):
    from core.brain import orchestrator as o

    monkeypatch.setenv("AI_MODE", "off")
    monkeypatch.setitem(o._avail_cache, "nilai", None)
    dipanggil = []
    monkeypatch.setattr(o.urllib.request, "urlopen", lambda *a, **k: dipanggil.append(a))
    assert o._call_llm("http://127.0.0.1:1", "m", "p", api_key="k") is None
    assert o._call_ollama_lokal("p") is None and o._call_local_openai("p") is None and o._call_vps_sync("p") is None
    assert o.is_available() is False
    assert not dipanggil


def test_ai_diam_mesin_aturan_tidak_membuka_posisi(monkeypatch):
    import config
    from core.brain import gate, router

    monkeypatch.setattr(config, "BRAIN_AUTHORITY", "hermes")
    monkeypatch.setattr(router, "_DETAK", "/tidak/ada")
    monkeypatch.setattr(router, "_DECISIONS", "/tidak/ada")
    monkeypatch.setattr(router, "_REPO", "/tidak/ada")
    izin = gate.periksa(pair="BTC/USDT", ekuitas=1500, eksposur_terpakai=0, jumlah_posisi=0, pair_sudah_dipegang=False)
    assert izin.boleh is False
