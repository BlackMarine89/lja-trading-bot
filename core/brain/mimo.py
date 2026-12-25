"""Xiaomi MiMo (Token Plan) sebagai cadangan SEBELUM model lokal (1 Nov 2026, Pemilik memasang kunci MiMo di PC Lucky;
arahan 25 Okt: "llm lokal benar-benar dijadikan cadangan terakhir").

API kompatibel OpenAI: POST {MIMO_BASE_URL}/chat/completions, header "Authorization: Bearer <MIMO_API_KEY>".
Kunci Token Plan (tp-...) hanya berlaku di server regionnya; kunci PC Lucky = Singapura (diuji 1 Nov: cn/ams/api -> 401).
Dipakai di:
  - orchestrator._call_with_fallback : tier "Ketua MiMo" (KETUA_MIMO_MODEL) setelah Ketua NVIDIA, sebelum Ketua lokal;
  - orchestrator_v2._call_gemini_atau_lokal : anggota tim -> Gemini -> MiMo -> lokal;
  - orchestrator_v2._call_pemeriksa : auditor/pengawas -> MiMo dulu, lokal hanya bila MiMo gagal (MIMO_PEMERIKSA=off mematikan).
Setelan (.env PC Lucky; kunci diisi Pemilik sendiri, tidak disalin antar mesin):
  MIMO_API_KEY, MIMO_BASE_URL (bawaan Singapura), MIMO_MODEL (bawaan mimo-v2.6-flash), KETUA_MIMO_MODEL (mis. mimo-v2.6-pro),
  MIMO_RPM (bawaan 30), MIMO_JEDA_S (bawaan 60, setelah 429), MIMO_MODE=off mematikan semuanya.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request

log = logging.getLogger("mimo")
_KUNCI = threading.Lock()
_JEJAK: list[float] = []
_MATI: dict = {"t": 0.0}                                          # "t" = semua model (401/403); "m:<id>" = satu model (429)


def _url() -> str:
    return os.environ.get("MIMO_BASE_URL", "https://token-plan-sgp.xiaomimimo.com/v1").strip().rstrip("/")


def _kunci_api() -> str:
    return os.environ.get("MIMO_API_KEY", "").strip().strip('"')


def model() -> str:
    return os.environ.get("MIMO_MODEL", "mimo-v2.6-flash").strip()


def aktif() -> bool:
    return bool(_kunci_api()) and os.environ.get("MIMO_MODE", "on").strip().lower() != "off"


def _boleh_panggil(mid: str) -> bool:
    now = time.time()
    if now < _MATI["t"] or now < _MATI.get("m:" + mid, 0.0):
        return False
    rpm = int(float(os.environ.get("MIMO_RPM", "30") or 30))
    with _KUNCI:
        _JEJAK[:] = [t for t in _JEJAK if now - t < 60]
        if len(_JEJAK) >= rpm:
            return False
        _JEJAK.append(now)
    return True


def _jeda(kode: int, mid: str) -> None:
    s = float(os.environ.get("MIMO_JEDA_S", "60") or 60)
    if kode in (401, 403):
        _MATI["t"] = time.time() + max(s, 900)
    else:
        _MATI["m:" + mid] = time.time() + s
    log.warning("[MIMO] HTTP %s %s -> dijeda %d detik", kode, mid if kode == 429 else "semua model", int(_MATI.get("m:" + mid, _MATI["t"]) - time.time()))


def panggil(prompt: str, system: str, timeout: float = 90.0, model_id: str | None = None, max_tokens: int | None = None) -> str:
    """Teks jawaban; '' bila tidak aktif / kena batas / gagal. Tidak melempar."""
    mid = model_id or model()
    if not aktif() or not _boleh_panggil(mid):
        return ""
    body = {"model": mid, "messages": ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}],
            "temperature": 0.3, "max_tokens": int(max_tokens or float(os.environ.get("MIMO_MAX_TOKENS", "4096") or 4096)), "stream": False}
    req = urllib.request.Request(_url() + "/chat/completions", data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": "Bearer " + _kunci_api(), "Accept": "application/json", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            d = json.loads(r.read().decode())
        return str((((d.get("choices") or [{}])[0].get("message") or {}).get("content")) or "").strip()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 429):
            _jeda(e.code, mid)
        else:
            log.debug("[MIMO] HTTP %s %s", e.code, mid)
        return ""
    except Exception:                                              # noqa: BLE001
        log.debug("[MIMO] panggilan gagal %s", mid, exc_info=True)
        return ""


async def panggil_async(prompt: str, system: str, timeout: float = 90.0, model_id: str | None = None) -> str:
    return await asyncio.to_thread(panggil, prompt, system, timeout, model_id)


if __name__ == "__main__":                                         # python -m core.brain.mimo  -> uji satu panggilan
    t = time.time()
    print(aktif(), repr(panggil("Balas JSON {\"ok\": true}", "Jawab HANYA JSON.", 60)[:120]), round(time.time() - t, 1), "dtk")
