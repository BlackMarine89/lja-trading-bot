"""NVIDIA NIM (build.nvidia.com) sebagai analis BAYANGAN (21 Okt 2026, Pemilik: "masukkan api nvidia ke dalam bot").

API NVIDIA kompatibel OpenAI: POST {NVIDIA_BASE_URL}/chat/completions, header "Authorization: Bearer <NVIDIA_API_KEY>".
Pola sama dengan Gemini: ikut dinilai bayangan di kartu skor tiap siklus bayangan (tidak memengaruhi keputusan);
dipromosikan ke tim hanya bila kartu skor membuktikan.
Setelan (.env Mac saja, kunci tidak disalin ke PC Lucky):
  NVIDIA_API_KEY   kunci dari build.nvidia.com (diisi Pemilik sendiri)
  NVIDIA_MODEL     id model NIM (bawaan di bawah; daftar: python -m core.brain.nvidia_nim --model)
  NVIDIA_BASE_URL  bawaan https://integrate.api.nvidia.com/v1
  NVIDIA_RPM       batas panggilan per menit (bawaan 30; tier gratis NVIDIA ~40/menit)
  NVIDIA_MODE=off  mematikan
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("nvidia_nim")
_KUNCI = threading.Lock()
_JEJAK: list[float] = []
_MATI: dict = {"t": 0.0}                                          # "t" = semua model (401/403); "m:<id>" = satu model (429)


def _url() -> str:
    return os.environ.get("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").strip().rstrip("/")


def _kunci_api() -> str:
    return os.environ.get("NVIDIA_API_KEY", "").strip()


def model() -> str:
    return os.environ.get("NVIDIA_MODEL", "nvidia/llama-3.3-nemotron-super-49b-v1.5").strip()


def aktif() -> bool:
    return bool(_kunci_api()) and os.environ.get("NVIDIA_MODE", "on").strip().lower() != "off"


def _boleh_panggil(mid: str = "") -> bool:
    """Batas per menit (geser 60 dtk) + jeda setelah 401/403 (semua model) atau 429 (model itu saja)."""
    now = time.time()
    if now < _MATI["t"] or now < _MATI.get("m:" + mid, 0.0):
        return False
    rpm = int(float(os.environ.get("NVIDIA_RPM", "30") or 30))
    with _KUNCI:
        _JEJAK[:] = [t for t in _JEJAK if now - t < 60]
        if len(_JEJAK) >= rpm:
            return False
        _JEJAK.append(now)
    return True


def _jeda(alasan: str, mid: str = "") -> None:
    """25 Okt 2026 (PC Lucky): 429 = batas satu model -> hanya model itu dijeda (tim lain tetap lewat NVIDIA); 401/403 = semua."""
    k = ("m:" + mid) if (mid and "429" in alasan) else "t"
    s = float(os.environ.get("NVIDIA_JEDA_S", "300") or 300)
    if _MATI.get(k, 0.0) <= time.time():
        log.warning("[NVIDIA] %s%s -> dilewati %d detik", alasan, f" ({mid})" if k != "t" else "", int(s))
    _MATI[k] = time.time() + s


async def panggil_async(session, prompt: str, system: str, timeout: float = 45.0, model_id: str | None = None,
                       max_tokens: int | None = None) -> tuple[str, str]:
    """(teks, model). Teks kosong bila mati/kuota/galat — pemanggil menganggapnya tidak menjawab.
    model_id: model NIM lain (mis. cadangan nemotron-3-ultra tim); bawaan NVIDIA_MODEL (analis bayangan)."""
    mid = model_id or model()
    if not aktif() or not _boleh_panggil(mid):
        return "", mid
    import aiohttp
    body = {"model": mid, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}],
            "temperature": 0.3, "max_tokens": int(max_tokens or float(os.environ.get("NVIDIA_MAX_TOKENS", "2048") or 2048)), "stream": False}
    if "nemotron" in mid and os.environ.get("NVIDIA_THINKING", "off").strip().lower() != "on":
        # 21 Okt 2026: nemotron di NIM berpikir dulu dan kehabisan token sebelum JSON ("The user wants a JSON output...") ->
        # panel analis PC Lucky selalu kurang responden. Tanpa berpikir: JSON langsung, ~3x lebih cepat (uji 4,8 vs 13 dtk).
        body["chat_template_kwargs"] = {"enable_thinking": False}
    try:
        async with session.post(_url() + "/chat/completions", json=body, timeout=aiohttp.ClientTimeout(total=timeout),
                                headers={"Authorization": "Bearer " + _kunci_api(), "Accept": "application/json"}) as r:
            if r.status in (401, 403, 429):
                _jeda(f"HTTP {r.status}", mid)
                return "", mid
            if r.status != 200:
                log.debug("[NVIDIA] HTTP %s %s: %s", r.status, mid, (await r.text())[:200])
                return "", mid
            d = await r.json()
        msg = ((d.get("choices") or [{}])[0].get("message") or {})
        return str(msg.get("content") or "").strip(), mid
    except Exception:                                              # noqa: BLE001
        log.debug("[NVIDIA] panggilan gagal %s", mid, exc_info=True)
        return "", mid


def panggil(prompt: str, system: str, timeout: float = 90.0, model_id: str | None = None, max_tokens: int | None = None) -> str:
    """Versi sinkron panggil_async (25 Okt 2026, PC Lucky: tier Ketua NVIDIA di orchestrator._call_with_fallback). Teks kosong bila gagal."""
    mid = model_id or model()
    if not aktif() or not _boleh_panggil(mid):
        return ""
    body = {"model": mid, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}],
            "temperature": 0.3, "max_tokens": int(max_tokens or float(os.environ.get("NVIDIA_MAX_TOKENS", "2048") or 2048)), "stream": False}
    if "nemotron" in mid and os.environ.get("NVIDIA_THINKING", "off").strip().lower() != "on":
        body["chat_template_kwargs"] = {"enable_thinking": False}
    req = urllib.request.Request(_url() + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + _kunci_api(), "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
        return str((((d.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            _jeda(f"HTTP {e.code}", mid)
        else:
            log.debug("[NVIDIA] HTTP %s %s", e.code, mid)
        return ""
    except Exception:                                              # noqa: BLE001
        log.debug("[NVIDIA] panggilan sinkron gagal %s", mid, exc_info=True)
        return ""


def _get(path: str) -> dict:
    req = urllib.request.Request(_url() + path, headers={"Authorization": "Bearer " + _kunci_api(), "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def uji() -> None:
    """Cek koneksi: python -m core.brain.nvidia_nim [--model]. Tidak pernah mencetak kunci."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except Exception:                                              # noqa: BLE001
        pass
    if not _kunci_api():
        print("NVIDIA_API_KEY belum diisi di .env")
        return
    if "--model" in sys.argv:
        ids = sorted(m.get("id", "") for m in _get("/models").get("data", []))
        print(f"{len(ids)} model:")
        print("\n".join(ids))
        return
    import asyncio

    import aiohttp

    async def _u():
        async with aiohttp.ClientSession() as s:
            t0 = time.time()
            teks, m = await panggil_async(s, "Jawab satu kata: siap", "", 60)
            print(f"model={m} ok={bool(teks)} {int((time.time() - t0) * 1000)}ms jawaban={teks[:80]!r}")
    asyncio.run(_u())


if __name__ == "__main__":
    uji()
