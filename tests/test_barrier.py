"""Tiap divisi menunggu SEMUA anggota (tidak ada yang terpotong kuorum), balasan tidak valid diulang sekali, dan prioritas 'rendah' di gerbang lokal."""
import asyncio
import importlib
import threading
import time

import pytest


@pytest.fixture()
def o2(monkeypatch):
    monkeypatch.setenv("ORCH_V2_LOKAL", "0")
    import core.brain.orchestrator_v2 as m
    return importlib.reload(m)


def _jalan(o2, panggil, models, **kw):
    async def go():
        o2._call_cloud = panggil
        return await o2._stage_calls(None, asyncio.Semaphore(4), models, lambda m: "p", "s", 5, **kw)
    return asyncio.run(go())


def test_tunggu_semua_tidak_membatalkan_yang_lambat(o2, monkeypatch):
    monkeypatch.setenv("ORCH_V2_TUNGGU_SEMUA", "1")

    async def panggil(sess, sem, model, prompt, system, timeout=40):
        await asyncio.sleep(0.05 if model == "cepat" else 0.6)
        return {"model": model, "ok": True, "response": "{}", "latency_ms": 10}
    res = _jalan(o2, panggil, [{"name": "cepat"}, {"name": "lambat"}], quorum=1, grace=0.1)
    assert [r["ok"] for r in res] == [True, True]                       # kuorum 1 + grace 0,1 dtk dulu akan membatalkan 'lambat'


def test_kuorum_lama_bisa_dinyalakan_kembali(o2, monkeypatch):
    monkeypatch.setenv("ORCH_V2_TUNGGU_SEMUA", "0")

    async def panggil(sess, sem, model, prompt, system, timeout=40):
        await asyncio.sleep(0.05 if model == "cepat" else 0.6)
        return {"model": model, "ok": True, "response": "{}", "latency_ms": 10}
    res = _jalan(o2, panggil, [{"name": "cepat"}, {"name": "lambat"}], quorum=1, grace=0.1)
    assert res[1]["ok"] is False and "dibatalkan" in res[1]["error"]


def test_ulang_sekali_bila_tidak_valid(o2, monkeypatch):
    monkeypatch.setenv("ORCH_V2_ULANG_SEKALI", "1")
    n = {"x": 0}
    prompts = []

    async def panggil(sess, sem, model, prompt, system, timeout=40):
        n["x"] += 1
        prompts.append(prompt)
        return {"model": model, "ok": True, "response": "sampah" if n["x"] == 1 else '{"pairs":[{"pair":"A/USDT"}]}', "latency_ms": 5}
    res = _jalan(o2, panggil, [{"name": "m"}], valid=lambda r: '"pairs"' in r["response"])
    assert n["x"] == 2 and res[0]["ok"] and res[0].get("diulang") and "TIDAK VALID" in prompts[1]


def test_tidak_diulang_bila_timeout(o2):
    n = {"x": 0}

    async def panggil(sess, sem, model, prompt, system, timeout=40):
        n["x"] += 1
        return {"model": model, "ok": False, "error": "TimeoutError", "latency_ms": 5000}
    res = _jalan(o2, panggil, [{"name": "m"}])
    assert n["x"] == 1 and not res[0]["ok"]


def test_gerbang_prioritas_rendah_menunggu_entry(monkeypatch):
    import core.brain.llm_gate as g
    importlib.reload(g)
    urutan = []

    def kerja(prio, nama, tahan):
        assert g._ambil(prio, 5)
        urutan.append(nama)
        time.sleep(tahan)
        g._lepas()
    assert g._ambil("entry", 1)                                         # satu entry sedang berjalan
    t_rendah = threading.Thread(target=kerja, args=("rendah", "rendah", 0.05))
    t_entry = threading.Thread(target=kerja, args=("entry", "entry", 0.05))
    t_rendah.start(); time.sleep(0.1); t_entry.start(); time.sleep(0.1)
    g._lepas()
    t_rendah.join(); t_entry.join()
    assert urutan == ["entry", "rendah"]                                # entry yang datang belakangan tetap mendahului bayangan/tugas ringan


def test_jalur_hold_tetap_cepat(o2, monkeypatch):
    """Jalur hold memakai kuorum+grace (tidak menunggu semua) agar keputusan atas posisi tidak terlambat."""
    monkeypatch.setenv("ORCH_V2_TUNGGU_SEMUA", "1")
    from core.brain import v2_live as live
    tok = live._jalur_var.set("hold")
    try:
        async def panggil(sess, sem, model, prompt, system, timeout=40):
            await asyncio.sleep(0.05 if model == "cepat" else 0.8)
            return {"model": model, "ok": True, "response": "{}", "latency_ms": 10}
        t0 = time.time()
        res = _jalan(o2, panggil, [{"name": "cepat"}, {"name": "lambat"}], quorum=1, grace=0.1)
        assert res[1]["ok"] is False and "dibatalkan" in res[1]["error"] and time.time() - t0 < 0.6
    finally:
        live._jalur_var.reset(tok)
