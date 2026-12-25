"""PC Lucky sebagai sumber LLM lokal: deteksi siap, jatuh balik ke Mac, batas panjang prompt."""
import asyncio
import importlib
import json
import time

import pytest


@pytest.fixture()
def lk(monkeypatch):
    monkeypatch.setenv("ORCH_V2_LUCKY", "on")
    monkeypatch.setenv("ORCH_V2_LUCKY_URL", "http://127.0.0.1:1")      # tidak ada yang mendengar
    import core.brain.llm_lucky as m
    m = importlib.reload(m)
    m._ST.update(t=0.0, ok=False, mati=0.0)
    return m


def test_mati_bila_dimatikan_atau_tidak_terjangkau(lk, monkeypatch):
    assert lk.siap() is False                                           # port tertutup
    monkeypatch.setenv("ORCH_V2_LUCKY", "off")
    lk._ST.update(t=0.0, ok=False, mati=0.0)
    assert lk.siap() is False and lk.aktif() is False


def test_siap_bila_model_ada(lk, monkeypatch):
    class R:
        def read(self): return json.dumps({"models": [{"name": "qwen3:8b"}]}).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: R())
    assert lk.siap() is True
    lk._ST.update(t=0.0)
    class R2:
        def read(self): return json.dumps({"models": [{"name": "lain"}]}).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: R2())
    assert lk.siap() is False                                           # model tidak ada di Lucky


def test_terlalu_panjang(lk):
    assert not lk.terlalu_panjang("a" * 1000, "b" * 100)
    assert lk.terlalu_panjang("a" * 25000)


def test_chat_sync_dan_penundaan_setelah_gagal(lk, monkeypatch):
    class R:
        def read(self): return json.dumps({"message": {"content": "<think>x</think>{\"ok\":1}"}}).encode()
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: R())
    assert lk.chat_sync([{"role": "user", "content": "hai"}], 50, 10) == '{"ok":1}'
    def boom(*a, **k): raise OSError("putus")
    monkeypatch.setattr("urllib.request.urlopen", boom)
    assert lk.chat_sync([{"role": "user", "content": "hai"}], 50, 10) is None
    assert lk._ST["mati"] > time.time()                                 # setelah gagal ditunda
    lk._ST.update(t=0.0)
    assert lk.siap() is False


def test_call_local_jatuh_ke_mac_bila_lucky_mati(monkeypatch, lk):
    monkeypatch.setenv("ORCH_V2_LOKAL", "0")
    import core.brain.orchestrator_v2 as o2
    o2 = importlib.reload(o2)
    called = {"lucky": 0}

    async def fake_chat(*a, **k):
        called["lucky"] += 1
        return None                                                     # Lucky tidak bisa dipakai
    monkeypatch.setattr("core.brain.llm_lucky.siap", lambda: True)
    monkeypatch.setattr("core.brain.llm_lucky.chat", fake_chat)
    monkeypatch.setattr(o2, "OLLAMA_LOCAL_URL", "http://127.0.0.1:1")   # jalur Mac juga gagal -> hasil galat, tetapi Lucky sudah dicoba
    r = asyncio.run(o2._call_local(None, "qwen3:8b", "p", "s", 2))
    assert called["lucky"] == 1 and r["ok"] is False


def test_call_local_memakai_lucky_dan_menjaga_nama_model(monkeypatch, lk):
    import core.brain.orchestrator_v2 as o2
    o2 = importlib.reload(o2)

    async def fake_chat(session, msgs, n, t):
        return {"ok": True, "response": "{}", "latency_ms": 5, "via": "lucky:qwen3:8b", "error": ""}
    monkeypatch.setattr("core.brain.llm_lucky.siap", lambda: True)
    monkeypatch.setattr("core.brain.llm_lucky.chat", fake_chat)
    r = asyncio.run(o2._call_local(None, "qwen2.5-coder:3b", "p", "s", 5))
    assert r["ok"] and r["model"] == "qwen2.5-coder:3b" and r["via"].startswith("lucky")


def test_model_besar_hanya_bila_sudah_diunduh(lk, monkeypatch):
    monkeypatch.setenv("ORCH_V2_LUCKY_MODEL", "qwen3:8b")
    monkeypatch.setenv("ORCH_V2_LUCKY_MODEL_BESAR", "qwen3:14b")
    lk._ST["tags"] = {"qwen3:8b"}
    assert lk.model() == "qwen3:8b" and lk.model(True) == "qwen3:8b"      # 14b belum ada -> model kerja
    lk._ST["tags"] = {"qwen3:8b", "qwen3:14b"}
    assert lk.model() == "qwen3:8b" and lk.model(True) == "qwen3:14b"
    assert lk._payload([{"role": "user", "content": "x"}], 10, True)["model"] == "qwen3:14b"
    assert lk._payload([{"role": "user", "content": "x"}], 10)["model"] == "qwen3:8b"
