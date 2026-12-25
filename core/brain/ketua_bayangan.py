"""Uji BAYANGAN calon Ketua (21 Okt 2026, Pemilik: "model paling kuat untuk jadi ketua?" -> "ya pasang").

Setiap kali Ketua asli dipanggil, prompt & system yang PERSIS sama dikirim (di utas latar, tidak menunda siklus) ke calon Ketua lain.
Keputusan mereka hanya DICATAT (data/brain/ketua_bayangan.jsonl), tidak pernah dieksekusi. Penilaian: scripts/nilai_ketua_bayangan.py
(harga sesudah keputusan dari candle publik) — Ketua asli ikut dinilai dari ketua_rekam.jsonl dengan cara yang sama.

Calon (KETUA_BAYANGAN_MODEL, dipisah koma, awalan = jalur):
  vps:glm-5.2                               VPS Hermes (Ketua cadangan sekarang)
  nvidia:nvidia/nemotron-3-ultra-550b-a55b  NVIDIA NIM (kunci Pemilik)
  ollama:kimi-k3 / ollama:deepseek-v4-pro:0813   Ollama cloud (langganan yang sudah ada)
Qwen tidak dijadikan bayangan: berbayar per credit & berbagi kuota dengan Ketua utama; keputusannya sudah tercatat saat ia Ketua.
Calon yang sama dengan Ketua asli siklus itu dilewati. KETUA_BAYANGAN=off mematikan. Maks KETUA_BAYANGAN_MAKS_HARI (60) siklus/hari.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("ketua_bayangan")
_REPO = Path(__file__).resolve().parents[2]
BERKAS = _REPO / "data" / "brain" / "ketua_bayangan.jsonl"
_KUNCI = threading.Lock()
_HARI = {"hari": "", "n": 0}
_JALAN = {"n": 0}
CALON_BAWAAN = "vps:glm-5.2,nvidia:nvidia/nemotron-3-ultra-550b-a55b,ollama:kimi-k3,ollama:deepseek-v4-pro:0813"


def aktif() -> bool:
    return os.environ.get("KETUA_BAYANGAN", "on").strip().lower() != "off"


def calon() -> list[tuple[str, str]]:
    out = []
    for x in os.environ.get("KETUA_BAYANGAN_MODEL", CALON_BAWAAN).split(","):
        jalur, _, m = x.strip().partition(":")
        if jalur and m:
            out.append((jalur.strip().lower(), m.strip()))
    return out


def _sama_dengan_ketua(model: str, ketua: str) -> bool:
    k = (ketua or "").lower()
    return model.lower() in k or model.split("/")[-1].lower() in k


def _panggil(jalur: str, model: str, prompt: str, system: str) -> str | None:
    t = int(float(os.environ.get("KETUA_BAYANGAN_TIMEOUT_S", "120") or 120))
    if jalur == "vps":
        from core.brain import orchestrator as _o1
        return _o1._call_vps_sync(prompt, system, model, timeout=t)
    if jalur == "ollama":
        from core.brain import orchestrator as _o1
        from core.brain import orchestrator_v2 as _o2
        if _o2._CLOUD_MATI.get("t", 0) > time.time() or not _o1.OLLAMA_CLOUD_KEY:
            return None                                            # kuota cloud sedang habis: jangan menambah beban
        return _o1._call_llm(_o1.OLLAMA_CLOUD_URL, model, prompt, system, timeout=t, api_key=_o1.OLLAMA_CLOUD_KEY, think=False)
    if jalur == "nvidia":
        import asyncio

        import aiohttp

        from core.brain import nvidia_nim as _nv

        async def _a():
            async with aiohttp.ClientSession() as s:
                teks, _ = await _nv.panggil_async(s, prompt, system, t, model_id=model, max_tokens=4096)
                return teks
        return asyncio.run(_a()) or None
    return None


def _ringkas(resp: str | None) -> dict:
    from core.brain import orchestrator as _o1
    d = _o1.ekstrak_json(resp) if resp else None
    if not isinstance(d, dict):
        return {"ok": False}

    def _pairs(k):
        out = []
        for x in d.get(k) or []:
            if isinstance(x, dict) and x.get("pair"):
                out.append({"pair": str(x["pair"]), "confidence": x.get("confidence")})
            elif isinstance(x, str):
                out.append({"pair": x})
        return out
    return {"ok": True, "entries": _pairs("entries"), "exits": _pairs("exits"), "holds": [h["pair"] for h in _pairs("holds")],
            "analysis": str(d.get("analysis") or "")[:300]}


def _kerja(system: str, prompt: str, ketua: str, resp_ketua: str) -> None:
    try:
        rec = {"ts": time.time(), "ketua": ketua, "ketua_keputusan": _ringkas(resp_ketua), "calon": {}}
        for jalur, m in calon():
            if _sama_dengan_ketua(m, ketua):
                continue
            t0 = time.time()
            try:
                r = _panggil(jalur, m, prompt, system)
            except Exception as e:                                 # noqa: BLE001
                r = None
                log.debug("[KETUA_BAYANGAN] %s:%s gagal %s", jalur, m, e)
            rec["calon"][f"{jalur}:{m}"] = {**_ringkas(r), "ms": int((time.time() - t0) * 1000)}
        with _KUNCI:
            BERKAS.parent.mkdir(parents=True, exist_ok=True)
            with open(BERKAS, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        log.info("[KETUA_BAYANGAN] %s | %s", ketua, ", ".join(
            f"{k.split(':', 1)[1].split('/')[-1]}={'x' if not v.get('ok') else len(v.get('entries') or [])}e/{len(v.get('exits') or [])}x" for k, v in rec["calon"].items()))
    except Exception:                                              # noqa: BLE001
        log.warning("[KETUA_BAYANGAN] gagal", exc_info=True)
    finally:
        with _KUNCI:
            _JALAN["n"] -= 1


def mulai(system: str, prompt: str, ketua: str, resp_ketua: str) -> None:
    """Dipanggil setelah Ketua asli menjawab (orchestrator._rekam_ketua). Tidak melempar, tidak menunggu."""
    if not aktif():
        return
    hari = time.strftime("%Y-%m-%d")
    with _KUNCI:
        if _HARI["hari"] != hari:
            _HARI.update(hari=hari, n=0)
        if _HARI["n"] >= int(float(os.environ.get("KETUA_BAYANGAN_MAKS_HARI", "60") or 60)) or _JALAN["n"] >= 1:
            return                                                 # satu putaran bayangan sekaligus: tidak menumpuk saat model lambat
        _HARI["n"] += 1
        _JALAN["n"] += 1
    threading.Thread(target=_kerja, args=(system, prompt, ketua, resp_ketua), name="ketua_bayangan", daemon=True).start()
