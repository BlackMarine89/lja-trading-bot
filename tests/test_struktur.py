"""Ketua mengelola karyawan: usulan reorganisasi, bukti, batas jumlah, penerapan in-place, rollback KPI."""
import importlib
import json
import time

import pytest

from core.brain import orchestrator_v2 as o2
from core.brain import v2_otonom as ot
from core.brain import v2_struktur as st

LISTS = ("ANALIS_PASAR", "ANALIS_KONTEKS", "PENANTANG", "RISK_REVIEWER", "KEUANGAN", "PANEL_POSISI_ANALIS", "CADANGAN")


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("ORCH_V2_STRUKTUR", "v31")
    monkeypatch.setenv("STRUKTUR_ROSTER", str(tmp_path / "tidak_ada.json"))
    importlib.reload(o2)
    simpan = {k: list(getattr(o2, k)) for k in LISTS}
    pp = o2.PANEL_POSISI_PENANTANG
    monkeypatch.setattr(st, "ROSTER", tmp_path / "roster.json")
    monkeypatch.setattr(st, "USUL", tmp_path / "usul.json")
    monkeypatch.setattr(st, "RUNS", tmp_path / "runs.jsonl")
    monkeypatch.setattr(ot, "BUKU", tmp_path / "buku.jsonl")
    monkeypatch.setattr(ot, "TRADES", tmp_path / "trades.jsonl")
    monkeypatch.setattr(ot, "STATE", tmp_path / "otst.json")
    monkeypatch.setenv("STRUKTUR_MODE", "on")
    yield
    for k, v in simpan.items():
        getattr(o2, k)[:] = v
    o2.PANEL_POSISI_PENANTANG = pp
    monkeypatch.setenv("ORCH_V2_STRUKTUR", "lama")
    importlib.reload(o2)


def _runs(model_ok: dict, n=10, ms=3000):
    now = time.time()
    rows = []
    for i in range(n):
        rows.append({"ts": now - i * 60, "per_model": [{"stage": "x", "model": m, "ok": (i < n * p), "ms": ms} for m, p in model_ok.items()]})
    st.RUNS.write_text("\n".join(json.dumps(r) for r in rows))


def test_tambah_dari_cadangan_dengan_bukti_dan_diterapkan_in_place():
    _runs({"gpt-oss:120b": 1.0})
    ids = st.ajukan([{"aksi": "tambah", "model": "gpt-oss:120b", "ke": "analis_pasar", "alasan": "ok 100%"}])
    assert ids == [1]
    ref = o2.ANALIS_PASAR                                              # referensi yang sama harus ikut berubah (in-place)
    assert st.putuskan() == [1]
    assert [m["name"] for m in ref] == ["deepseek-v4-pro:0813", "nemotron-3-ultra", "gpt-oss:120b"]
    assert "gpt-oss:120b" not in [m["name"] for m in o2.CADANGAN]
    assert json.loads(st.ROSTER.read_text())["versi"] == 1


def test_kurangi_hanya_bila_model_bermasalah():
    _runs({"nemotron-3-ultra": 0.9})                                   # ok 90%: tidak bermasalah
    st.ajukan([{"aksi": "kurangi", "model": "nemotron-3-ultra", "dari": "analis_pasar", "alasan": "tidak suka"}])
    assert st.putuskan() == []
    assert [u["status"] for u in st._usul()] == ["ditolak"]
    _runs({"nemotron-3-ultra": 0.3})                                   # ok 30%: bermasalah
    st.ajukan([{"aksi": "kurangi", "model": "nemotron-3-ultra", "dari": "analis_pasar", "alasan": "sering gagal"}])
    assert st.putuskan() == [2]
    assert [m["name"] for m in o2.ANALIS_PASAR] == ["deepseek-v4-pro:0813"]
    assert "nemotron-3-ultra" in [m["name"] for m in o2.CADANGAN]


def test_batas_jumlah_divisi_dan_ketua_tak_bisa_diubah():
    assert st.ajukan([{"aksi": "kurangi", "model": "glm-5.3", "dari": "analis_konteks"}]) == []       # divisi akan kosong (< min 1)
    assert st.ajukan([{"aksi": "kurangi", "model": "glm-5.2", "dari": "analis_pasar"}]) == []         # Ketua tak ada di divisi
    assert st.ajukan([{"aksi": "tambah", "model": "qwen3:8b", "ke": "analis_pasar"}]) == []           # model lokal tak boleh aktif
    assert st.ajukan([{"aksi": "tambah", "model": "tidak-ada", "ke": "analis_pasar"}]) == []


def test_laju_satu_reorganisasi_per_tiga_hari():
    _runs({"gpt-oss:120b": 1.0, "kimi-k3": 1.0})
    st.ajukan([{"aksi": "tambah", "model": "gpt-oss:120b", "ke": "analis_pasar"}])
    assert st.putuskan() == [1]
    st.ajukan([{"aksi": "tambah", "model": "kimi-k3", "ke": "analis_konteks"}])
    assert st.putuskan() == []                                         # terlalu cepat / masih diamati
    assert st.putuskan(time.time() + 4 * 86400) == []                  # masih berstatus diamati (belum dinilai pantau)


def test_rollback_bila_kpi_memburuk_dan_dibekukan():
    now = time.time()
    _runs({"gpt-oss:120b": 1.0})
    ot.TRADES.write_text("\n".join(json.dumps({"closed_at": now - 3600 * 5, "pnl_quote": 2.0}) for _ in range(6)))
    st.ajukan([{"aksi": "tambah", "model": "gpt-oss:120b", "ke": "analis_pasar"}])
    assert st.putuskan(now) == [1]
    ts_t = st._usul()[0]["ts_terapan"]
    ot.TRADES.write_text("\n".join(json.dumps({"closed_at": ts_t + 60 * (i + 1), "pnl_quote": -4.0}) for i in range(9)))
    assert st.pantau(ts_t + 80 * 3600) == [(1, "rollback")]
    assert [m["name"] for m in o2.ANALIS_PASAR] == ["deepseek-v4-pro:0813", "nemotron-3-ultra"]
    assert st.status()["beku"]


def test_tinjau_ketua_mengajukan_dan_blok_struktur_memuat_bayangan():
    _runs({"gpt-oss:120b": 1.0})
    tanya = lambda d, s, t=70, **kw: [{"ok": True, "json": {"penilaian": "baik", "reorg": [{"aksi": "tambah", "model": "gpt-oss:120b", "ke": "analis_pasar", "alasan": "ok 100%"}]}}]
    assert st.tinjau_ketua(tanya) == [1]
    assert "STRUKTUR TIM" in st.blok_struktur()
