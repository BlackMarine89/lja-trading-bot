"""Gemini API tier GRATIS sebagai cadangan (19 Okt 2026, Pemilik: "gemini hanya untuk di Mac, efisienkan penggunaan free secara maksimal").

Fakta terukur (kunci Pemilik, 19 Okt): Google Search grounding TIDAK tersedia di tier gratis (selalu 429), model Pro juga tidak; model
Flash / Flash-Lite / Gemma tersedia, MASING-MASING punya kuota harian sendiri (Gemini 3.8 Flash: 5/menit, 20/hari). Maka:
  * cadangan KETUA  (setelah Qwen, sebelum VPS glm-5.2/Ollama/lokal): kumpulan model Flash terkuat (GEMINI_POOL_KETUA);
  * cadangan TIM    (saat Ollama cloud kena batas, sebelum Qwen berbayar & model lokal): kumpulan Flash-Lite/Gemma (GEMINI_POOL_TIM),
    supaya model kuat tetap tersisa untuk Ketua;
  * rotasi: model yang mencapai GEMINI_MAKS_PER_MODEL (20) panggilan hari ini atau menjawab 429 ditandai habis sampai kuota Google
    reset (tengah malam waktu Pasifik); jeda >= 60/GEMINI_RPM (5) detik antar panggilan per model.
Tanpa billing di proyek Google, panggilan di luar kuota hanya ditolak (429) -> tidak ada tagihan. Penghitung: data/brain/gemini_kuota.json.
GEMINI_MODE=off mematikan. Kunci: GEMINI_API_KEY (.env Mac saja).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

log = logging.getLogger("gemini_cadangan")
_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("GEMINI_KUOTA_BERKAS", str(_REPO / "data/brain/gemini_kuota.json")))
_URL = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
_KUNCI = threading.Lock()
_JEJAK: dict[str, float] = {}                                       # model -> waktu panggilan terakhir (batas per menit)
_TERAKHIR: dict = {"model": ""}

# kumpulan per peran TIDAK tumpang tindih (tiap model punya kuota harian sendiri) -> peran tidak saling menghabiskan kuota
# Batas resmi tier gratis (halaman Rate limits AI Studio Pemilik, 19 Okt 2026): Flash 5/menit 20/hari; Flash-Lite 15/menit 500/hari;
# Gemma 4 30/menit 14.400/hari (TPM 16 ribu). Alias *-latest tidak dipakai (berbagi kuota dengan model aslinya -> hitungan kacau).
POOL = {"ketua": "gemini-3.6-flash,gemini-3-flash-preview,gemini-3.7-flash,gemini-3.8-flash",   # 22 Okt 2026: urut tercepat (uji 3x: 8,6/11,7/24,6/29,1 dtk)
        "bayangan": "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
        "berita": "gemini-3.1-flash-lite,gemini-3.5-flash-lite",
        "tim": "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemma-4-26b-a4b-it"}                  # gemma-4-31b-it dikeluarkan (0/3, timeout)


def batas(m: str) -> tuple[int, float]:
    """(maks panggilan per hari, maks per menit) per model; GEMINI_MAKS_PER_MODEL (bila diisi) menimpa batas harian semua model."""
    if "gemma" in m:
        rpd, rpm = 14400, 30.0
    elif "lite" in m:
        rpd, rpm = 500, 15.0
    else:
        rpd, rpm = 20, 5.0
    o = os.environ.get("GEMINI_MAKS_PER_MODEL", "").strip()
    return (int(o) if o.isdigit() else rpd), rpm


def _kunci_api() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def aktif() -> bool:
    return bool(_kunci_api()) and os.environ.get("GEMINI_MODE", "on").strip().lower() != "off"


def _tanggal_pt() -> str:
    try:
        from zoneinfo import ZoneInfo
        import datetime as _dt
        return _dt.datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d")
    except Exception:                                              # noqa: BLE001
        return time.strftime("%Y-%m-%d", time.gmtime(time.time() - 8 * 3600))


def _baca() -> dict:
    try:
        d = json.loads(BERKAS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = {}
    if d.get("tanggal_pt") != _tanggal_pt():
        d = {"tanggal_pt": _tanggal_pt(), "model": {}}
    return d


def _simpan(d: dict) -> None:
    try:
        tmp = BERKAS.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, BERKAS)
    except OSError:
        pass


def _pool(peran: str) -> list[str]:
    raw = os.environ.get(f"GEMINI_POOL_{peran.upper()}", POOL.get(peran, POOL["tim"]))
    return [m.strip() for m in raw.split(",") if m.strip()]


def pilih_model(peran: str) -> str | None:
    """Model pertama di kumpulan peran yang belum habis kuota hari ini (lalu jeda per menit dihormati oleh pemanggil)."""
    d = _baca()
    now = time.time()
    for m in _pool(peran):
        x = d["model"].get(m, {})
        if not x.get("habis") and int(x.get("n", 0)) < batas(m)[0] and float(x.get("jeda_sampai", 0)) < now:
            return m
    return None


def _catat(m: str, ok: bool, status: int | None = None, token: int = 0, harian: bool = True) -> None:
    with _KUNCI:
        d = _baca()
        x = d["model"].setdefault(m, {"n": 0, "gagal": 0, "token": 0})
        x["n"] = int(x.get("n", 0)) + 1
        x["token"] = int(x.get("token", 0)) + int(token or 0)
        if not ok:
            x["gagal"] = int(x.get("gagal", 0)) + 1
        if status == 429 and harian:
            x["habis"] = True
            log.warning("[GEMINI] %s kena batas harian (429) -> ditandai habis sampai reset Pasifik", m)
        elif status == 429:
            x["jeda_sampai"] = time.time() + 65
            log.info("[GEMINI] %s kena batas per menit (429) -> jeda 65 dtk", m)
        _simpan(d)


def _tunggu_rpm(m: str) -> None:
    jeda = 60.0 / max(1.0, float(os.environ.get("GEMINI_RPM", "") or batas(m)[1])) + 0.5
    with _KUNCI:
        t = _JEJAK.get(m, 0.0)
        tunggu = t + jeda - time.time()
        _JEJAK[m] = max(time.time(), t + jeda)
    if tunggu > 0:
        time.sleep(min(tunggu, 15.0))


def _harian(badan: str) -> bool:
    """429 karena kuota HARIAN (bukan per menit/token per menit)?"""
    b = badan or ""
    return "PerDay" in b or "per day" in b.lower() or ("PerMinute" not in b and "per minute" not in b.lower())


def _badan(m: str, prompt: str, system: str) -> dict:
    b: dict = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
               "generationConfig": {"temperature": 0.2, "maxOutputTokens": 4096}}
    if system:
        if m.startswith("gemma"):                                  # Gemma tidak menerima systemInstruction
            b["contents"][0]["parts"][0]["text"] = system + "\n\n" + prompt
        else:
            b["systemInstruction"] = {"parts": [{"text": system}]}
    if not m.startswith("gemma"):
        b["generationConfig"]["responseMimeType"] = "application/json"
    return b


def _isi(d: dict) -> tuple[str, int]:
    c = (d.get("candidates") or [{}])[0]
    teks = "".join(p.get("text", "") for p in (c.get("content") or {}).get("parts", []) if not p.get("thought"))
    return teks, int((d.get("usageMetadata") or {}).get("totalTokenCount", 0) or 0)


def panggil(prompt: str, system: str = "", peran: str = "ketua", timeout: float = 60.0) -> str | None:
    """Panggilan sinkron dengan rotasi model. None bila semua model habis/gagal."""
    if not aktif():
        return None
    for _ in range(len(_pool(peran))):
        m = pilih_model(peran)
        if not m:
            return None
        _tunggu_rpm(m)
        req = urllib.request.Request(_URL.format(m=m), data=json.dumps(_badan(m, prompt, system)).encode(),
                                     headers={"x-goog-api-key": _kunci_api(), "Content-Type": "application/json"})
        t0 = time.time()
        try:
            d = json.load(urllib.request.urlopen(req, timeout=timeout))
            teks, tok = _isi(d)
            _catat(m, bool(teks.strip()), 200, tok)
            if teks.strip():
                _TERAKHIR["model"] = m
                log.info("[GEMINI] %s (%s) %.1fs %d token", m, peran, time.time() - t0, tok)
                return teks
        except urllib.error.HTTPError as e:
            try:
                _bd = e.read().decode("utf-8", "ignore")
            except Exception:                                      # noqa: BLE001
                _bd = ""
            _catat(m, False, e.code, harian=_harian(_bd))
            log.warning("[GEMINI] %s HTTP %s (%s)", m, e.code, peran)
            if e.code not in (429, 404, 500, 503):
                return None
        except Exception as e:                                     # noqa: BLE001
            _catat(m, False)
            log.warning("[GEMINI] %s gagal: %s", m, type(e).__name__)
    return None


async def panggil_async(session, prompt: str, system: str = "", peran: str = "tim", timeout: float = 45.0) -> tuple[str | None, str]:
    """Versi aiohttp untuk panel tim. (teks|None, model)."""
    import asyncio
    import aiohttp
    if not aktif():
        return None, ""
    for _ in range(len(_pool(peran))):
        m = pilih_model(peran)
        if not m:
            return None, ""
        jeda = 60.0 / max(1.0, float(os.environ.get("GEMINI_RPM", "") or batas(m)[1])) + 0.5
        with _KUNCI:
            t = _JEJAK.get(m, 0.0)
            tunggu = t + jeda - time.time()
            _JEJAK[m] = max(time.time(), t + jeda)
        if tunggu > 0:
            await asyncio.sleep(min(tunggu, 15.0))
        try:
            async with session.post(_URL.format(m=m), json=_badan(m, prompt, system),
                                    headers={"x-goog-api-key": _kunci_api(), "Content-Type": "application/json"},
                                    timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                if resp.status != 200:
                    try:
                        _bd = await resp.text()
                    except Exception:                              # noqa: BLE001
                        _bd = ""
                    _catat(m, False, resp.status, harian=_harian(_bd))
                    if resp.status not in (429, 404, 500, 503):
                        return None, m
                    continue
                teks, tok = _isi(await resp.json())
                _catat(m, bool(teks.strip()), 200, tok)
                if teks.strip():
                    return teks, m
        except Exception as e:                                     # noqa: BLE001
            _catat(m, False)
            log.warning("[GEMINI] %s gagal: %s", m, type(e).__name__)
    return None, ""


def status() -> dict:
    """Untuk dashboard: pemakaian hari ini per model & sisa kapasitas per peran."""
    d = _baca()
    out = {"aktif": aktif(), "tanggal_pt": d["tanggal_pt"], "terakhir": _TERAKHIR.get("model", "")}
    for peran in POOL:
        mod = []
        for m in _pool(peran):
            x = d["model"].get(m, {})
            mod.append({"model": m, "n": int(x.get("n", 0)), "batas": batas(m)[0], "habis": bool(x.get("habis")) or int(x.get("n", 0)) >= batas(m)[0]})
        out[peran] = {"model": mod, "dipakai": sum(x["n"] for x in mod), "kapasitas": sum(x["batas"] for x in mod),
                      "tersedia": sum(1 for x in mod if not x["habis"])}
    return out
