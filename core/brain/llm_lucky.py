"""LLM lokal di PC Lucky (RTX 5070) sebagai sumber model lokal untuk Mac, lewat terowongan SSH (127.0.0.1:11435 -> Ollama Lucky 11434).

Mengapa: Mac mini 16 GB berat memuat qwen3:8b (swap tinggi, 50-90 dtk per panggilan); RTX 5070 menjawab prompt 7 ribu token dalam ~4 dtk.
Tidak ada port yang dibuka di Windows: Ollama Lucky tetap hanya mendengar di localhost, Mac menjangkaunya lewat SSH (kunci yang sudah ada).
Dipakai untuk: auditor/pengawas, Ketua lokal, tugas ringan, dan bayangan analis. Gagal/penuh/terlalu panjang -> jalur Mac seperti biasa.
Matikan: ORCH_V2_LUCKY=off.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
import urllib.request

log = logging.getLogger(__name__)
_ST = {"t": 0.0, "ok": False, "mati": 0.0, "tags": set()}
_SEM = threading.BoundedSemaphore(int(os.environ.get("ORCH_V2_LUCKY_PARALEL", "2") or 2))


def url() -> str:
    return os.environ.get("ORCH_V2_LUCKY_URL", "http://127.0.0.1:11435").rstrip("/")


def model(besar: bool = False) -> str:
    """Model kerja cepat (qwen3:8b); besar=True -> model besar (qwen3:14b) bila sudah diunduh di Lucky, kalau belum jatuh ke model kerja."""
    kecil = os.environ.get("ORCH_V2_LUCKY_MODEL", "qwen3:8b").strip()
    if besar:
        b = os.environ.get("ORCH_V2_LUCKY_MODEL_BESAR", "qwen3:14b").strip()
        if b and b in _ST.get("tags", set()):
            return b
    return kecil


def aktif() -> bool:
    return os.environ.get("ORCH_V2_LUCKY", "off").strip().lower() in ("1", "on", "true", "yes")


def terlalu_panjang(*teks: str) -> bool:
    """Prompt melebihi konteks model di Lucky (bawaan 8192 token ~ 24 rb karakter): pakai jalur Mac."""
    return sum(len(t or "") for t in teks) > int(os.environ.get("ORCH_V2_LUCKY_MAKS_CHAR", "24000") or 24000)


def siap() -> bool:
    """Lucky terjangkau dan model tersedia (cache 20 dtk; setelah gagal ditunda 60 dtk)."""
    if not aktif():
        return False
    now = time.time()
    if now < _ST["mati"]:
        return False
    if now - _ST["t"] < 20:
        return _ST["ok"]
    ok = False
    try:
        d = json.loads(urllib.request.urlopen(url() + "/api/tags", timeout=2).read())
        _ST["tags"] = {m.get("name") for m in d.get("models", [])}
        ok = model() in _ST["tags"]
    except Exception:                                                  # noqa: BLE001
        ok = False
    _ST["t"], _ST["ok"] = now, ok
    return ok


def tandai_mati(detik: float = 60.0) -> None:
    _ST["mati"], _ST["ok"] = time.time() + detik, False


def _payload(msgs: list[dict], num_predict: int, besar: bool = False) -> dict:
    return {"model": model(besar), "messages": msgs, "stream": False, "think": False, "keep_alive": os.environ.get("ORCH_V2_LUCKY_KEEPALIVE", "30m"),
            "options": {"num_ctx": int(os.environ.get("ORCH_V2_LUCKY_CTX", "8192") or 8192), "temperature": 0.2, "num_predict": int(num_predict)}}


def _bersih(c: str) -> str:
    return re.sub(r"<think>.*?</think>", "", c or "", flags=re.S).strip()


async def chat(session, msgs: list[dict], num_predict: int, timeout: float, besar: bool = False) -> dict | None:
    """Panggilan async. Mengembalikan {'ok','response','latency_ms'} atau None bila Lucky tidak bisa dipakai (pemanggil jatuh ke Mac)."""
    import asyncio

    import aiohttp
    t0 = time.time()
    ok_sem = await asyncio.get_running_loop().run_in_executor(None, lambda: _SEM.acquire(timeout=min(timeout, 60)))
    if not ok_sem:
        return None
    try:
        async with session.post(url() + "/api/chat", json=_payload(msgs, num_predict, besar), timeout=aiohttp.ClientTimeout(total=max(30.0, timeout))) as resp:
            if resp.status != 200:
                tandai_mati(60.0 if resp.status >= 500 else 20.0)
                return None
            data = await resp.json()
        c = _bersih((data.get("message") or {}).get("content", ""))
        return {"ok": bool(c), "response": c, "latency_ms": int((time.time() - t0) * 1000), "via": "lucky:" + model(besar), "error": "" if c else "kosong"}
    except asyncio.TimeoutError:
        return {"ok": False, "response": "", "latency_ms": int((time.time() - t0) * 1000), "via": "lucky", "error": "timeout lucky"}
    except Exception:                                                  # noqa: BLE001
        tandai_mati(60.0)
        return None
    finally:
        _SEM.release()


def chat_sync(msgs: list[dict], num_predict: int, timeout: float, besar: bool = False) -> str | None:
    """Versi sinkron (Ketua V1). None bila Lucky tidak bisa dipakai."""
    if not _SEM.acquire(timeout=min(timeout, 60)):
        return None
    try:
        req = urllib.request.Request(url() + "/api/chat", data=json.dumps(_payload(msgs, num_predict, besar)).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        out = json.loads(urllib.request.urlopen(req, timeout=max(30.0, timeout)).read())
        return _bersih((out.get("message") or {}).get("content", "")) or None
    except Exception:                                                  # noqa: BLE001
        tandai_mati(60.0)
        return None
    finally:
        _SEM.release()
