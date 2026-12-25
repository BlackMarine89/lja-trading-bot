"""
Trading Orchestrator — Multi-Agent Pipeline
=============================================
Pipeline: Python Gates → Sub-Agent Sentiment → Sub-Agent Risk → Master LLM → Execute

Arsitektur:
  79 pairs → [Python: 0ms] → 1-5 shortlist
                                │
                 ┌──────────────┤
                 ▼              ▼
  [Sentiment Agent ~1s]  [Risk Agent ~90ms]
  gemma4:31b / Qwen       Qwen 2.5B local
                 │              │
                 └──────┬───────┘
                        ▼
         [Master Agent: DeepSeek ~2-3s]
         HANYA dipanggil kalau ada shortlist
                        │
                        ▼
         [Execute: Python murni, 0ms]
         ATR SL/TP, sizing, ccxt order
"""

import json
import os
import sys
import time
import logging
import urllib.request
from typing import Any

log = logging.getLogger("orchestrator")

# ─── CONFIG ───────────────────────────────────────────────────────────
CACHE_TTL_S = int(os.environ.get("ORCH_CACHE_TTL", "30"))
MAX_SHORTLIST = int(os.environ.get("ORCH_MAX_SHORTLIST", "5"))
LLM_TIMEOUT_S = int(os.environ.get("ORCH_LLM_TIMEOUT", "15"))

# LLM endpoints
OLLAMA_CLOUD_URL = os.environ.get("OLLAMA_PRO_BASE_URL", "https://ollama.com")
OLLAMA_CLOUD_KEY = os.environ.get("OLLAMA_PRO_API_KEY", "")
OLLAMA_CLOUD_MODEL = os.environ.get("OLLAMA_PRO_MODEL", "deepseek-v4-pro:0813")
OLLAMA_FAST_MODEL = os.environ.get("OLLAMA_FAST_MODEL", "gemma4:31b")
VPS_LLM_URL = os.environ.get("VPS_LLM_URL", "")
VPS_LLM_MODEL = os.environ.get("VPS_LLM_MODEL", "ds/deepseek-v4-flash")
VPS_LLM_KEY = os.environ.get("VPS_LLM_API_KEY", "")
OLLAMA_FALLBACK_MODEL = os.environ.get("OLLAMA_FALLBACK_MODEL", "gpt-oss:120b")
LOCAL_LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://localhost:8789")

# Gate thresholds
RSI_OVERSOLD = float(os.environ.get("ORCH_RSI_OVERSOLD", "40"))
VOL_MIN_RATIO = float(os.environ.get("ORCH_VOL_MIN_RATIO", "0.7"))
ATR_MIN_PCT = float(os.environ.get("ORCH_ATR_MIN_PCT", "1.5"))

# ─── CACHE ────────────────────────────────────────────────────────────
_cache: dict[str, Any] = {}
_cache_ts: dict[str, float] = {}


def _cache_get(key: str) -> Any | None:
    if key in _cache and (time.time() - _cache_ts.get(key, 0)) < CACHE_TTL_S:
        return _cache[key]
    return None


def _cache_set(key: str, value: Any) -> None:
    _cache[key] = value
    _cache_ts[key] = time.time()


def _pro_think() -> bool:
    """Thinking untuk Cloud Pro. Bawaan MATI (LLM_PRO_THINK=1 untuk menyalakan kembali)."""
    return os.environ.get("LLM_PRO_THINK", "0").strip().lower() in ("1", "true", "yes", "on")


# ─── LLM CALLER ──────────────────────────────────────────────────────
def ai_mati() -> bool:
    """True bila pengguna memilih bot tanpa AI (AI_MODE=off): tidak satu pun layanan AI, lokal maupun cloud, boleh dihubungi."""
    return os.environ.get("AI_MODE", "on").strip().lower() == "off"


def _call_llm(url: str, model: str, prompt: str, system: str = "",
              timeout: int = LLM_TIMEOUT_S, api_key: str = "",
              think: bool | None = None) -> str | None:
    """Call LLM via Ollama API. Returns response text or None."""
    if ai_mati():
        return None
    if not api_key and "ollama.com" in url:      # layanan cloud tanpa kunci pasti ditolak: jangan mengirim apa pun
        return None
    _t0 = time.time()
    try:
        payload = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "options": {"temperature": 0.1, "num_predict": 2048},
        }
        if os.environ.get("LLM_NUM_CTX", "").strip():      # Ollama di PC: konteks bawaan bisa memotong prompt panjang
            payload["options"]["num_ctx"] = int(os.environ["LLM_NUM_CTX"])
        # 5 Okt 2026: model thinking (deepseek-v4.1-flash) menulis pikirannya dulu ke
        # field "thinking" dan bisa menghabiskan num_predict=2048 sebelum jawaban
        # ditulis (done_reason=length, content kosong). Terukur 12/12 panggilan Pro gagal
        # pada 5 Okt 12:49-14:50; uji langsung: think=false -> selalu JSON valid, 1-2 dtk.
        if think is not None:
            payload["think"] = bool(think)
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer " + api_key

        endpoint = url.rstrip("/") + "/api/chat"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
        resp = urllib.request.urlopen(req, timeout=timeout)
        result = json.loads(resp.read())
        msg = result.get("message", {})
        content = msg.get("content", "")
        # FIX: thinking mode — jawaban kadang di field "thinking" (DeepSeek, dsb)
        if not content and msg.get("thinking"):
            thinking = msg["thinking"]
            import re as _re
            # Cari JSON terakhir di thinking (paling lengkap)
            json_matches = _re.findall(r'\{[^{}]*\}', thinking)
            for jm in reversed(json_matches):
                try:
                    _test = json.loads(jm)
                    if isinstance(_test, dict) and ("entries" in _test or "holds" in _test or "exits" in _test):
                        content = jm
                        log.info("[LLM] extracted JSON from thinking field (%d chars)", len(content))
                        break
                except Exception:
                    pass
            # Fallback: cari JSON bersarang
            if not content:
                start = thinking.rfind("{")
                end = thinking.rfind("}") + 1
                if start >= 0 and end > start:
                    candidate = thinking[start:end]
                    try:
                        json.loads(candidate)
                        content = candidate
                        log.info("[LLM] extracted nested JSON from thinking (%d chars)", len(content))
                    except Exception:
                        pass
        if not content:
            log.info("[LLM_DIAG] %s tanpa content yang bisa dipakai dalam %.1fs "
                     "(done_reason=%s eval=%s thinking=%dc)", model, time.time() - _t0,
                     result.get("done_reason"), result.get("eval_count"),
                     len(msg.get("thinking") or ""))
        return content
    except Exception as e:
        # Diagnostik 5 Okt 2026: sebelumnya DEBUG sehingga penyebab Cloud Pro
        # "tidak menjawab" (timeout / HTTP / jaringan) tidak pernah terlihat.
        _code = getattr(e, "code", None)
        if _code in (429, 401, 402, 403) and url.startswith("https://ollama.com"):
            try:                                                 # kuota cloud habis -> mode ORCH_V2_LOKAL=auto menahan cloud
                from core.brain import orchestrator_v2 as _o2
                _o2._cloud_mati(_code)
            except Exception:                                    # noqa: BLE001
                pass
        log.info("[LLM_DIAG] %s gagal setelah %.1fs (batas %ss): %s%s %s",
                 model, time.time() - _t0, timeout, type(e).__name__,
                 (" HTTP %s" % _code) if _code else "", str(e)[:100])
        return None


def _lokal_aktif() -> bool:
    try:
        from core.brain import orchestrator_v2 as _o2
        return _o2._lokal()
    except Exception:                                            # noqa: BLE001
        return False


def _prio_hold() -> bool:
    try:
        from core.brain import llm_gate as _g
        return _g.prioritas() == "hold"
    except Exception:                                            # noqa: BLE001
        return False


def _vps_aktif() -> bool:
    try:
        from core.brain import orchestrator_v2 as _o2
        return _o2._vps_aktif()
    except Exception:                                            # noqa: BLE001
        return False


def _call_vps_sync(prompt: str, system: str = "", model: str = "glm-5.2", timeout: int = 90) -> str | None:
    """Ketua lewat VPS Hermes (OpenAI-kompatibel, cbcn/*). Gagal -> None dan VPS dilewati sementara."""
    if ai_mati():
        return None
    try:
        from core.brain import orchestrator_v2 as _o2
        url, key = _o2._vps_cfg()
        if not (url and key and _o2._vps_siap()):
            return None
        vm = _o2._VPS_MAP.get(model, "cbcn/deepseek-v4.1-flash")
        pl = {"model": vm, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}], "temperature": 0.1,
              "max_tokens": int(os.environ.get("ORCH_V2_VPS_TOK_KETUA", "3000") or 3000)}
        req = urllib.request.Request(url + "/chat/completions", data=json.dumps(pl).encode("utf-8"),
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + key}, method="POST")
        t0 = time.time()
        out = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
        c = (((out.get("choices") or [{}])[0]).get("message") or {}).get("content", "") or ""
        log.info("[LLM_DIAG] VPS %s %.1fs cuplikan: %s", vm, time.time() - t0, " ".join(c.split())[:300])
        return c or None
    except Exception as e:                                       # noqa: BLE001
        try:
            _o2._vps_mati(type(e).__name__)
        except Exception:                                        # noqa: BLE001
            pass
        log.info("[LLM_DIAG] VPS gagal: %s %s", type(e).__name__, str(e)[:100])
        return None


def _call_ollama_lokal(prompt: str, system: str = "", timeout: int | None = None) -> str | None:
    """9 Okt 2026: Ketua/master lewat model lokal (Ollama, qwen3:8b) saat kuota cloud habis. Antrean Ollama; batas waktu longgar."""
    lm = os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b").strip()
    if not lm or ai_mati():
        return None
    _t0 = time.time()
    try:
        prompt_asli = prompt
        prompt = prompt + ("\n\nCATATAN FORMAT (model lokal): contoh JSON di atas hanya bentuknya, JANGAN disalin. Untuk SETIAP pair di bagian POSISI TERBUKA "
                           "isi tepat satu entri di \"holds\" atau \"exits\" (atau \"partial_exits\") berdasarkan datanya; jangan mengosongkan semuanya. "
                           "Isi \"adjust_config\" dengan [] kecuali ada bukti data kuat. Pair yang menurutmu LAYAK masuk harus ditaruh di \"entries\" (bukan \"suggest_pair\"), dengan confidence dan size_pct. Bila tidak ada entry, WAJIB isi field \"pemantauan\":[{\"pair\":\"X/USDT\",\"pemicu\":\"RSI>45 dan vol_ratio>=1.3\"}]. Balas HANYA satu objek JSON.")
        pl = {"model": lm, "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}], "stream": False,
              "think": False, "keep_alive": os.environ.get("ORCH_V2_LOKAL_KEEPALIVE", "30m"),
              "options": {"temperature": 0.1, "num_predict": int(os.environ.get("ORCH_V2_LOKAL_TOK_HOLD", "900") or 900) if _prio_hold() else int(os.environ.get("ORCH_V2_LOKAL_TOK_KETUA", "1800") or 1800),
                          "num_ctx": int(os.environ.get("ORCH_V2_LOKAL_CTX", "12288") or 12288)}}
        try:
            from core.brain import llm_lucky as _lk
            if _lk.siap() and not _lk.terlalu_panjang(prompt, system):                      # PC Lucky (RTX 5070) dulu; gagal -> Ollama Mac
                _c = _lk.chat_sync([{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                                   int(os.environ.get("ORCH_V2_LOKAL_TOK_HOLD", "900") or 900) if _prio_hold() else int(os.environ.get("ORCH_V2_LOKAL_TOK_KETUA", "1800") or 1800),
                                   timeout or 180, besar=True)                                # Ketua cadangan: model besar di Lucky bila ada
                if _c:
                    log.info("[LLM_DIAG] %s (lucky) %.1fs cuplikan: %s", _lk.model(True), time.time() - _t0, " ".join(_c.split())[:420])
                    return _c
        except Exception:                                                                    # noqa: BLE001
            log.debug("[LUCKY] jalur Lucky gagal (pakai Mac)", exc_info=True)
        req = urllib.request.Request(os.environ.get("OLLAMA_LOCAL_URL", "http://localhost:11434").rstrip("/") + "/api/chat",
                                     data=json.dumps(pl).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        from core.brain import llm_gate as _gate
        with _gate.giliran():
            out = json.loads(urllib.request.urlopen(req, timeout=timeout or int(os.environ.get("ORCH_V2_LOKAL_T", "420") or 420)).read())
        import re as _re
        c = _re.sub(r"<think>.*?</think>", "", (out.get("message") or {}).get("content", "") or "", flags=_re.S).strip()
        if not c:
            log.info("[LLM_DIAG] %s (lokal) tanpa content dalam %.1fs", lm, time.time() - _t0)
        else:
            log.info("[LLM_DIAG] %s (lokal) %.1fs cuplikan: %s", lm, time.time() - _t0, " ".join(c.split())[:420])
        return c
    except Exception as e:                                       # noqa: BLE001
        log.info("[LLM_DIAG] %s (lokal) gagal setelah %.1fs: %s %s", lm, time.time() - _t0, type(e).__name__, str(e)[:100])
        return None


def _call_local_openai(prompt: str, system: str = "", timeout: int = 5) -> str | None:
    """Call local LLM via OpenAI-compatible API (/v1/chat/completions)."""
    if ai_mati():
        return None
    try:
        payload = {
            "model": "qwen2.5-7b-q4km",
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "max_tokens": 2048,
            "temperature": 0.1,
        }
        headers = {"Content-Type": "application/json"}
        endpoint = LOCAL_LLM_URL.rstrip("/") + "/v1/chat/completions"
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(endpoint, data=data, headers=headers, method="POST")
        resp = urllib.request.urlopen(req, timeout=timeout)
        result = json.loads(resp.read())
        msg = result.get("choices", [{}])[0].get("message", {})
        content = msg.get("content", "")
        # FIX: thinking mode support
        if not content and msg.get("thinking"):
            thinking = msg["thinking"]
            import re as _re
            json_matches = _re.findall(r'\{[^{}]*\}', thinking)
            for jm in reversed(json_matches):
                try:
                    _test = json.loads(jm)
                    if isinstance(_test, dict) and ("entries" in _test or "holds" in _test or "exits" in _test):
                        content = jm
                        log.info("[LLM] local: extracted JSON from thinking (%d chars)", len(content))
                        break
                except Exception:
                    pass
        return content
    except Exception as e:
        log.debug("[LLM] local openai failed: %s", e)
        return None


def ekstrak_json(resp: str | None) -> dict | None:
    """
    Coba dapatkan objek JSON dari balasan LLM. None kalau tidak bisa.

    Tiga strategi, dari paling ketat: langsung; potong dari '{' ke '}'
    terakhir; lalu bersihkan koma menggantung dan baris baru. Dipakai DUA
    tempat — rantai fallback dan pembacaan hasil — supaya keduanya sepakat
    apa yang disebut "balasan yang bisa dipakai". Kalau keduanya memakai
    definisi berbeda, sebuah balasan bisa dianggap sah oleh yang satu dan
    sampah oleh yang lain.
    """
    if not resp:
        return None
    try:
        d = json.loads(resp)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    start = resp.find("{")
    end = resp.rfind("}") + 1
    if start < 0 or end <= start:
        return None
    potong = resp[start:end]
    try:
        d = json.loads(potong)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    try:
        import re
        bersih = re.sub(r",\s*([}\]])", r"\1", potong)
        bersih = bersih.replace("\n", " ").replace("\r", "")
        d = json.loads(bersih)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return None


# Tier mana yang balasannya benar-benar dipakai pada panggilan terakhir.
# Dicatat supaya keputusan bisa diatribusikan ke model yang membuatnya.
_MODEL_TERPAKAI: dict[str, str] = {"nama": ""}


_QWEN_KUOTA = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "qwen_ketua_kuota.json")


def _qwen_ketua_aktif() -> bool:
    return bool(os.environ.get("QWEN_CLOUD_API_KEY") and os.environ.get("QWEN_CLOUD_URL")) and \
        os.environ.get("KETUA_QWEN", "on").strip().lower() not in ("off", "0", "false")


def _qwen_kuota() -> dict:
    try:
        d = json.load(open(_QWEN_KUOTA, encoding="utf-8"))
    except Exception:
        d = {}
    hari = time.strftime("%Y-%m-%d")
    if d.get("hari") != hari:
        d = {"hari": hari, "panggilan": 0, "token": 0, "jeda_sampai": d.get("jeda_sampai", 0), "total_token": d.get("total_token", 0)}
    return d


def _call_qwen_ketua(prompt: str, system: str = "") -> str | None:
    """KETUA = Qwen3.8-Max lewat QwenCloud Token Plan Lite (18 Okt 2026, permintaan Pemilik).

    Paket Lite: 11.500 credit/bulan, layanan BERHENTI (tidak menagih) saat habis. Pengaman di sini:
      - maks KETUA_QWEN_MAKS_HARI panggilan/hari (bawaan 90) agar kuota cukup sebulan;
      - galat kuota/izin (HTTP 401/402/403/429) -> jeda 6 jam, Ketua turun ke glm-5.2 (VPS) dst. tanpa menghentikan bot;
      - mode berpikir mati bawaan (KETUA_QWEN_THINK=0): lebih cepat & hemat credit.
    Pemakaian token dicatat di data/brain/qwen_ketua_kuota.json."""
    d = _qwen_kuota()
    if time.time() < float(d.get("jeda_sampai", 0) or 0):
        return None
    if int(d.get("panggilan", 0)) >= int(os.environ.get("KETUA_QWEN_MAKS_HARI", "90") or 90):
        log.info("[ORCH] Ketua Qwen: batas harian %s panggilan tercapai -> Ketua cadangan", d.get("panggilan"))
        return None
    url = os.environ.get("QWEN_CLOUD_URL", "").rstrip("/") + "/chat/completions"
    body = {"model": os.environ.get("QWEN_CLOUD_MODEL", "qwen3.8-max"),
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
            "temperature": 0.1, "max_tokens": int(os.environ.get("KETUA_QWEN_MAX_TOKENS", "2500") or 2500),
            "enable_thinking": os.environ.get("KETUA_QWEN_THINK", "0").strip().lower() in ("1", "true", "on")}
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST",
                                 headers={"Authorization": "Bearer " + os.environ.get("QWEN_CLOUD_API_KEY", ""), "Content-Type": "application/json"})
    t0 = time.time()
    try:
        r = json.loads(urllib.request.urlopen(req, timeout=int(os.environ.get("KETUA_QWEN_TIMEOUT_S", "90") or 90)).read())
    except urllib.error.HTTPError as e:
        if e.code in (401, 402, 403, 429):
            d["jeda_sampai"] = time.time() + 6 * 3600
            log.warning("[ORCH] Ketua Qwen: HTTP %s (kuota/izin) -> jeda 6 jam, Ketua cadangan dipakai", e.code)
        else:
            log.warning("[ORCH] Ketua Qwen: HTTP %s", e.code)
        _qwen_simpan(d)
        return None
    except Exception as e:                                         # noqa: BLE001
        log.warning("[ORCH] Ketua Qwen gagal (%.0fs): %s", time.time() - t0, str(e)[:120])
        return None
    u = r.get("usage") or {}
    n = int(u.get("total_tokens") or 0)
    d["panggilan"] = int(d.get("panggilan", 0)) + 1
    d["token"] = int(d.get("token", 0)) + n
    d["total_token"] = int(d.get("total_token", 0)) + n
    d["detik_terakhir"] = round(time.time() - t0, 1)
    _qwen_simpan(d)
    try:
        return r["choices"][0]["message"]["content"]
    except Exception:                                              # noqa: BLE001
        return None


def status_pemutus() -> dict:
    """Susunan pemutus untuk dashboard (18 Okt 2026): siapa Ketua utama & cadangan, plus kuota Ketua Qwen hari ini."""
    rantai = []
    try:
        from core.brain import jev as _jev
        if _jev.aktif():
            rantai.append({"peran": "Ketua utama", "model": _jev.model(), "jalur": "TypeSafe System One", "status": "jeda (kuota/izin)" if _jev.sedang_jeda() else "aktif"})
    except Exception:                                             # noqa: BLE001
        pass
    if _qwen_ketua_aktif():
        d = _qwen_kuota()
        batas = int(os.environ.get("KETUA_QWEN_MAKS_HARI", "90") or 90)
        st = "jeda (kuota/izin)" if time.time() < float(d.get("jeda_sampai", 0) or 0) else ("batas harian tercapai" if int(d.get("panggilan", 0)) >= batas else "aktif")
        rantai.append({"peran": "Ketua utama" if not rantai else "Ketua kedua", "model": os.environ.get("QWEN_CLOUD_MODEL", "qwen3.8-max"),
                       "jalur": "QwenCloud Token Plan" + (" (area abu-abu, posisi berisiko, pergantian arah)" if rantai else ""), "status": st,
                       "kuota": {"panggilan": int(d.get("panggilan", 0)), "batas": batas, "token": int(d.get("token", 0)), "detik": d.get("detik_terakhir")}})
    try:
        from core.brain import gemini_cadangan as _gem
        if _gem.aktif():
            g = _gem.status()
            k = g["ketua"]
            rantai.append({"peran": "Ketua utama" if not rantai else f"Cadangan {len(rantai)}", "model": "Gemini Flash (rotasi gratis)",
                           "jalur": f"Google AI Studio, {k['tersedia']}/{len(k['model'])} model tersedia", "status": ("siaga" if rantai else "aktif") if k["tersedia"] else "kuota hari ini habis",
                           "kuota": {"panggilan": k["dipakai"], "batas": k["kapasitas"], "token": 0, "detik": None}})
    except Exception:                                             # noqa: BLE001
        pass
    if _vps_aktif():
        rantai.append({"peran": "Ketua utama" if not rantai else f"Cadangan {len(rantai)}", "model": "glm-5.2", "jalur": "VPS", "status": "siaga" if rantai else "aktif"})
    cad = os.environ.get("ORCH_V2_KETUA_CADANGAN", "").strip()
    if cad:
        rantai.append({"peran": f"Cadangan {len(rantai)}", "model": cad, "jalur": "Ollama cloud", "status": "siaga"})
    rantai.append({"peran": f"Cadangan {len(rantai)}", "model": os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b"), "jalur": "lokal (exit dibatasi)", "status": "siaga"})
    n_cad = 0
    for x in rantai:                                              # nomor cadangan berurutan, Ketua kedua bukan cadangan
        if x["peran"].startswith("Cadangan"):
            n_cad += 1
            x["peran"] = f"Cadangan {n_cad}"
    return {"rantai": rantai, "terakhir": _MODEL_TERPAKAI.get("nama", "")}


def _qwen_simpan(d: dict) -> None:
    try:
        json.dump(d, open(_QWEN_KUOTA, "w", encoding="utf-8"))
    except Exception:
        pass


def _rekam_ketua(nama: str, system: str, prompt: str, resp: str) -> None:
    """Rekam prompt & jawaban Ketua apa adanya (18 Okt 2026) -> data/brain/ketua_rekam.jsonl.
    Dipakai untuk menguji model Ketua lain secara offline (scripts/uji_ketua.py) dengan prompt yang PERSIS sama, tanpa biaya trading.
    Ikut tersinkron ke pusat SSD (data/brain/*.jsonl). KETUA_REKAM=off mematikan."""
    if os.environ.get("KETUA_REKAM", "on").strip().lower() == "off":
        return
    try:
        p = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "brain", "ketua_rekam.jsonl")
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "model": nama, "system": system, "prompt": prompt, "jawaban": resp}, ensure_ascii=False) + "\n")
    except Exception:
        log.debug("[ORCH] rekam Ketua gagal", exc_info=True)


def _call_ketua_mimo(prompt: str, system: str, model_id: str) -> str | None:
    """Ketua lewat Xiaomi MiMo (core/brain/mimo.py); daftar dipisah koma, model berikutnya bila kena batas / bukan JSON."""
    try:
        from core.brain import mimo as _mm
        for mid in [m.strip() for m in model_id.split(",") if m.strip()]:
            r = _mm.panggil(prompt, system, float(os.environ.get("KETUA_MIMO_TIMEOUT_S", "90") or 90), model_id=mid)
            if r and ekstrak_json(r) is not None:
                _MODEL_TERPAKAI["mimo"] = mid
                return r
            log.info("[ORCH] Ketua MiMo %s tidak menjawab/bukan JSON -> berikutnya", mid)
    except Exception:                                             # noqa: BLE001
        log.debug("[ORCH] Ketua MiMo gagal", exc_info=True)
    return None


def _call_with_fallback(prompt: str, system: str = "", primary: str | None = None, jev_ctx: dict | None = None) -> str | None:
    """
    3-tier fallback: Cloud Pro → Cloud Fast → Local.

    ═══════════════════════════════════════════════════════════════════
    CACAT YANG DIPERBAIKI 30 Sep 2026
    ═══════════════════════════════════════════════════════════════════
    Versi sebelumnya turun tier hanya kalau sebuah tier TIDAK MENJAWAB.
    Balasan yang menjawab tapi tidak bisa dipakai (bukan JSON) tetap
    dikembalikan, dan siklus itu berakhir tanpa keputusan sama sekali —
    bukan turun ke tier berikutnya.

    Terukur di log 30 Sep: dari 30 keputusan master, 3 datang dari Cloud
    Pro dan KETIGANYA "not valid JSON" — 100% gagal di tier termahal.
    Ketiga siklus itu menghasilkan entries=0 exits=0 holds=0: tidak ada
    penilaian apa pun atas posisi terbuka, padahal tier murah di bawahnya
    hampir selalu berhasil (27/27).

    Dua akibatnya sama-sama buruk untuk pengukuran performa:
      1. ~10% siklus keputusan hilang tanpa jejak sebagai kegagalan
      2. otak yang SEBENARNYA memutuskan adalah gemma4:31b, bukan model
         Pro yang disangka — jadi angka performa mengukur otak yang lain

    Sekarang setiap tier divalidasi: balasan yang tidak bisa di-parse
    diperlakukan sama dengan tidak ada balasan, dan tier berikutnya
    dicoba. Log juga dibedakan — "OK" hanya untuk balasan yang terpakai.
    """
    _MODEL_TERPAKAI["nama"] = ""
    _tier: list[tuple[str, Any]] = []
    _lokal_dulu = _lokal_aktif()
    _vps_dulu = _vps_aktif()
    try:                                                          # 5 Nov 2026 (Pemilik): Ketua utama = Jev; Qwen jadi cadangan pertama
        from core.brain import jev as _jev
        if primary and jev_ctx is not None and _jev.aktif():
            _tier.append((f"Ketua Jev+Qwen ({_jev.model()})", lambda: _jev.ketua_ganda(
                system, prompt, jev_ctx.get("kandidat") or [], jev_ctx.get("posisi") or [],
                (lambda p_, s_: _call_qwen_ketua(p_, s_)) if _qwen_ketua_aktif() else (lambda p_, s_: None), ekstrak_json)))
    except Exception:                                             # noqa: BLE001
        log.debug("[ORCH] Ketua Jev tidak siap", exc_info=True)
    if primary and _qwen_ketua_aktif():                           # 18 Okt 2026: Ketua utama = Qwen3.8-Max (Token Plan); glm-5.2 dkk. jadi cadangan
        _tier.append((f"Ketua Qwen ({os.environ.get('QWEN_CLOUD_MODEL', 'qwen3.8-max')})", lambda: _call_qwen_ketua(prompt, system)))
    _mmk = os.environ.get("KETUA_MIMO_MODEL", "").strip()
    _mm_awal = bool(primary and _mmk and os.environ.get("KETUA_MIMO_POSISI", "akhir").strip().lower() == "awal")
    if _mm_awal:                                                  # 1 Nov 2026 (rute per peran): MiMo pro tepat setelah Ketua utama, sebelum Gemini/VPS
        _tier.append((f"Ketua MiMo ({_mmk.split(',')[0]})", lambda: _call_ketua_mimo(prompt, system, _mmk)))
    try:                                                          # 19 Okt 2026: Gemini tier gratis (rotasi model Flash) setelah Qwen, sebelum VPS/Ollama/lokal
        from core.brain import gemini_cadangan as _gem
        if primary and _gem.aktif():
            _tier.append(("Ketua Gemini (gratis, rotasi Flash)", lambda: _gem.panggil(prompt, system, "ketua",
                                                                                     float(os.environ.get("GEMINI_KETUA_TIMEOUT_S", "60") or 60))))
    except Exception:                                             # noqa: BLE001
        pass
    if primary and primary == os.environ.get("QWEN_CLOUD_MODEL", "qwen3.8-max"):
        primary = os.environ.get("KETUA_CADANGAN_MODEL", "glm-5.2")   # tier VPS/cloud memakai Ketua cadangan (VPS & Ollama tidak punya model Qwen)
    if _vps_dulu and primary:                                     # Ollama Pro tertahan, VPS siap: Ketua lewat VPS (cbcn/glm-5.2), lokal sebagai cadangan
        _tier.append((f"Ketua VPS ({primary})", lambda: _call_vps_sync(prompt, system, primary)))
    _cad = os.environ.get("ORCH_V2_KETUA_CADANGAN", "").strip()
    if _cad and OLLAMA_CLOUD_KEY and (_vps_dulu or _lokal_dulu):   # 15 Okt 2026: Ketua cadangan cloud yang kuat SEBELUM model lokal kecil (qwen3:8b salah logika short)
        _tier.append((f"Ketua cadangan ({_cad})", lambda: _call_llm(OLLAMA_CLOUD_URL, _cad, prompt, system, timeout=int(
            os.environ.get("ORCH_V2_KETUA_TIMEOUT_S", "45") or 45), api_key=OLLAMA_CLOUD_KEY, think=False)))
    if primary and _mmk and _lokal_dulu and not _mm_awal:          # 1 Nov 2026: Ketua MiMo tepat sebelum Ketua lokal (lokal = cadangan terakhir)
        _tier.append((f"Ketua MiMo ({_mmk.split(',')[0]})", lambda: _call_ketua_mimo(prompt, system, _mmk)))
    if _lokal_dulu:                                              # kuota cloud habis / mode lokal: Ketua lokal, tanpa membuang waktu ke tier cloud
        _tier.append((f"Ketua lokal ({os.environ.get('ORCH_V2_LOKAL_MODEL', 'qwen3:8b')})", lambda: _call_ollama_lokal(prompt, system)))
    if OLLAMA_CLOUD_KEY and primary and not (_lokal_dulu or _vps_dulu):
        # Orchestrator V2: Ketua (model utama pemutus) dicoba lebih dulu; tier lama tetap cadangan.
        _tier.append((
            f"Ketua ({primary})",
            lambda: _call_llm(OLLAMA_CLOUD_URL, primary, prompt, system, timeout=int(
                os.environ.get("ORCH_V2_KETUA_TIMEOUT_S", "45") or 45),
                api_key=OLLAMA_CLOUD_KEY, think=False),
        ))
    if OLLAMA_CLOUD_KEY and primary and not (_lokal_dulu or _vps_dulu) and os.environ.get("ORCH_V2_LOKAL", "0").strip().lower() == "auto":
        _tier.append((f"Ketua VPS cadangan ({primary})", lambda: _call_vps_sync(prompt, system, primary)))   # bila Ketua cloud kena 429
    if OLLAMA_CLOUD_KEY and not (_lokal_dulu or _vps_dulu):
        _tier.append((
            f"Cloud Pro ({OLLAMA_CLOUD_MODEL})",
            lambda: _call_llm(OLLAMA_CLOUD_URL, OLLAMA_CLOUD_MODEL, prompt,
                              system, timeout=int(os.environ.get("LLM_PRO_TIMEOUT_S", "30") or 30), api_key=OLLAMA_CLOUD_KEY,
                              think=_pro_think()),
        ))
        _tier.append((
            f"Cloud Fast ({OLLAMA_FAST_MODEL})",
            lambda: _call_llm(OLLAMA_CLOUD_URL, OLLAMA_FAST_MODEL, prompt,
                              system, timeout=15, api_key=OLLAMA_CLOUD_KEY),
        ))
    if OLLAMA_FALLBACK_MODEL and not (_lokal_dulu or _vps_dulu):
        _tier.append((
            f"Fallback ({OLLAMA_FALLBACK_MODEL})",
            lambda: _call_llm(OLLAMA_CLOUD_URL, OLLAMA_FALLBACK_MODEL, prompt,
                             system, timeout=15, api_key=OLLAMA_CLOUD_KEY),
        ))
    if VPS_LLM_URL and not (_lokal_dulu or _vps_dulu):
        _tier.append((
            f"VPS ({VPS_LLM_MODEL})",
            lambda: _call_llm(VPS_LLM_URL, VPS_LLM_MODEL, prompt, system,
                             timeout=15, api_key=VPS_LLM_KEY),
        ))
    if primary and _mmk and not _lokal_dulu and not _mm_awal:
        _tier.append((f"Ketua MiMo ({_mmk.split(',')[0]})", lambda: _call_ketua_mimo(prompt, system, _mmk)))
    if not _lokal_dulu and os.environ.get("ORCH_V2_LOKAL", "0").strip().lower() in ("auto", "1", "true", "on", "yes"):
        _tier.append((f"Ketua lokal cadangan ({os.environ.get('ORCH_V2_LOKAL_MODEL', 'qwen3:8b')})", lambda: _call_ollama_lokal(prompt, system)))
    _tier.append((
        "Local (Qwen)",
        lambda: _call_local_openai(prompt, system, timeout=5),
    ))

    for nama, panggil in _tier:
        try:
            resp = panggil()
        except Exception as e:                            # noqa: BLE001
            log.warning("[ORCH] Master: %s error: %s", nama, str(e)[:100])
            continue
        if not resp:
            log.info("[ORCH] Master: %s tidak menjawab, turun tier", nama)
            continue
        if ekstrak_json(resp) is None:
            # L3: retry sekali sebelum turun tier
            try:
                resp2 = panggil()
                if resp2 and ekstrak_json(resp2) is not None:
                    resp = resp2
                    log.info("[ORCH] Master: %s retry OK", nama)
                else:
                    log.warning("[ORCH] Master: %s menjawab tapi bukan JSON — "
                                "turun tier. Cuplikan: %s", nama, resp[:120])
                    continue
            except Exception:
                log.warning("[ORCH] Master: %s menjawab tapi bukan JSON — "
                            "turun tier. Cuplikan: %s", nama, resp[:120])
                continue
        # P2-8: Log token count
        _tok_est = len(resp) // 4  # rough estimate
        log.info("[ORCH] Master: %s OK (~%d tokens)", nama, _tok_est)
        _MODEL_TERPAKAI["nama"] = nama
        _MODEL_TERPAKAI["tier_index"] = _tier.index((nama, panggil)) if (nama, panggil) in _tier else 0
        _MODEL_TERPAKAI["tokens_est"] = _tok_est
        if primary:
            _MODEL_TERPAKAI["prompt"] = prompt                    # untuk validasi klaim angka Ketua (orchestrator_v2._validasi_klaim)
            _rekam_ketua(nama, system, prompt, resp)
            try:                                                  # 21 Okt 2026: calon Ketua lain menjawab prompt yang sama (bayangan, tidak dieksekusi)
                from core.brain import ketua_bayangan as _kb
                _kb.mulai(system, prompt, nama, resp)
            except Exception:                                     # noqa: BLE001
                log.debug("[KETUA_BAYANGAN] mulai gagal", exc_info=True)
        return resp

    log.warning("[ORCH] Master: ALL LLM FAILED (semua tier gagal atau "
                "balasannya tidak bisa dipakai)")
    return None


# ═══════════════════════════════════════════════════════════════════════
# STAGE 1: FAST FILTER (Python murni, 0ms)
# ═══════════════════════════════════════════════════════════════════════

def _calc_rsi_from_ohlcv(pair: str, period: int = 14) -> float:
    """Hitung RSI dari data OHLCV live. Return 50.0 kalau gagal."""
    try:
        from data import fetch_ohlcv
        df = fetch_ohlcv(pair, timeframe="1h", limit=period + 5)
        if df is None or len(df) < period + 1:
            return 50.0
        closes = [float(c) for c in df["close"].tolist()]
        deltas = [closes[i] - closes[i-1] for i in range(1, len(closes))]
        gains = [d if d > 0 else 0 for d in deltas[-period:]]
        losses = [-d if d < 0 else 0 for d in deltas[-period:]]
        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return round(100 - (100 / (1 + rs)), 1)
    except Exception:
        return 50.0


def _calc_vol_ratio(pair: str) -> float:
    """Rasio volume candle 1j TERAKHIR YANG SELESAI terhadap rata-rata (hingga 20) candle selesai sebelumnya. Return 1.0 bila data tidak cukup.

    Perbaikan 14 Okt 2026: dulu memakai candle yang sedang berjalan (volume parsial -> rasio ~0) dan mensyaratkan >= 21 baris, padahal fetch_ohlcv
    mengembalikan cache dengan baris lebih sedikit -> SEMUA kandidat mendapat vol_ratio 1.0 (konstan) dan tim memveto 'tanpa konfirmasi volume'."""
    try:
        from data import fetch_ohlcv
        df = fetch_ohlcv(pair, timeframe="1h", limit=30)
        if df is None or len(df) < 8:
            return 1.0
        vols = [float(v) for v in df["volume"].tolist()]
        selesai = vols[:-1]                                       # buang candle yang sedang berjalan
        terakhir, dasar = selesai[-1], selesai[-21:-1] or selesai[:-1]
        avg = sum(dasar) / len(dasar) if dasar else 0.0
        if avg <= 0:
            return 1.0
        return round(terakhir / avg, 2)
    except Exception:
        return 1.0


def _calc_atr_pct(pair: str, period: int = 14) -> float:
    """Hitung ATR sebagai % harga. Return 3.0 kalau gagal."""
    try:
        from data import fetch_ohlcv
        df = fetch_ohlcv(pair, timeframe="1h", limit=period + 5)
        if df is None or len(df) < period + 1:
            return 3.0
        highs = [float(h) for h in df["high"].tolist()]
        lows = [float(l) for l in df["low"].tolist()]
        closes = [float(c) for c in df["close"].tolist()]
        trs = []
        for i in range(1, len(closes)):
            tr = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
            trs.append(tr)
        atr = sum(trs[-period:]) / period
        price = closes[-1] if closes[-1] > 0 else 1
        return round(atr / price * 100, 2)
    except Exception:
        return 3.0


def _perlu_istirahat(pair: str) -> bool:
    """True bila 3 keputusan terakhir tim untuk pair ini semuanya bukan ENTRY dan yang terakhir < 45 menit lalu
    (pair dilewati beberapa siklus supaya tim melihat pair baru; setelah itu masuk lagi)."""
    try:
        from core.brain import v2_memory as _vm
        n = int(os.environ.get("ORCH_REST_AFTER", "3") or 3)
        menit = float(os.environ.get("ORCH_REST_MIN", "45") or 45)
        rs = _vm.riwayat(pair, limit=n, fungsi="entry")
        return (len(rs) >= n and all(r.get("aksi") != "ENTRY" for r in rs)
                and time.time() - float(rs[0].get("ts", 0)) < menit * 60)
    except Exception:
        return False


def filter_shortlist_pairs(market_data: list[dict],
                           open_pairs: set[str],
                           regime: str = "UNKNOWN") -> list[dict]:
    """
    Enrich SEMUA pair dengan data indikator → kirim ke LLM.
    LLM yang putuskan mana yang layak entry, BUKAN gate Python.

    Prinsip: indikator = INPUT untuk LLM, bukan PEMBLOKIR.
    Hanya filter yang benar-benar teknikal (sudah dibuka, data kosong).
    """
    shortlist = []

    for m in market_data:
        pair = m.get("pair", "")
        rsi = float(m.get("rsi", 50))
        vol_ratio = float(m.get("vol_ratio", 0))
        atr_pct = float(m.get("atr_pct", 0))

        # Filter teknikal murni: skip jika sudah dibuka
        if pair in open_pairs:
            continue

        # Enrich data (hitung kalau belum ada) — ini untuk LLM, bukan gate
        if rsi >= 49.9:  # default atau netral
            rsi = _calc_rsi_from_ohlcv(pair)
            m['rsi'] = rsi
        if vol_ratio <= 0 or abs(vol_ratio - 1.0) < 1e-9:           # 1.0 = nilai bawaan (tidak diketahui): hitung dari candle sungguhan
            vol_ratio = _calc_vol_ratio(pair)
            m['vol_ratio'] = vol_ratio
        if atr_pct <= 0 or abs(atr_pct - 3.0) < 1e-9:               # 3.0 = nilai bawaan pemindai: hitung ATR sungguhan per pair
            atr_pct = _calc_atr_pct(pair)
            m['atr_pct'] = atr_pct

        # Tambah label kualitas untuk LLM
        m['quality'] = 'HIGH' if rsi < 30 and vol_ratio > 1.5 else (
            'MEDIUM' if rsi < 40 else 'LOW')
        m['regime'] = regime

        shortlist.append(m)

    # 6 Okt 2026: SHORTLIST CAMPURAN. Dulu hanya RSI terendah (20 pair) -> di pasar bearish selalu "pisau jatuh"
    # yang sama (26 pair unik dalam 26 siklus, 0 entry). Sekarang: separuh REVERSAL (oversold) + separuh MOMENTUM
    # (naik dan belum terlalu panas), diselang-seling supaya 8 kandidat pertama yang dinilai tim memuat keduanya;
    # pair yang berulang kali ditolak diistirahatkan sementara agar tim melihat pair baru.
    n_total = int(os.environ.get("ORCH_SHORTLIST_N", "20") or 20)
    # SKENARIO (14 Okt 2026): RSI BUKAN penentu arah (RSI tinggi bisa lanjut naik atau berbalik; RSI rendah bisa memantul atau jatuh terus).
    # Pair yang "menarik" dinilai dari bukti (ADX/DI, volume candle selesai, struktur swing, divergensi, sumbu, jarak EMA) -> skenario
    # LONG_LANJUT / LONG_PANTUL / SHORT_LANJUT / SHORT_BALIK / TIDAK_JELAS. Hanya yang jelas didahulukan; sisanya diisi pemindaian lama.
    _skn_ada = False
    _ap = None
    try:                                                          # kecenderungan pasar (breadth + bias BTC) -> porsi long/short (masukan Pemilik 15 Okt 2026)
        from core.brain import arah_pasar as _apm
        if _apm.mode_aktif():
            _ap = _apm.hitung(market_data)
            log.info("[ORCH] %s", _ap["teks"])
    except Exception:
        log.warning("[ORCH] arah pasar gagal", exc_info=True)
    # 17 Okt 2026 (Pemilik): arah long/short ditentukan dari bukti TIAP PAIR, bukan kondisi pasar keseluruhan. Kecenderungan pasar hanya KONTEKS
    # (ditampilkan) kecuali ARAH_PASAR_MODE=bias: tidak lagi menambah bukti skenario, tidak mengatur porsi long/short, tidak mengubah ambang mufakat.
    _cd = (_ap or {}).get("condong") if os.environ.get("ARAH_PASAR_MODE", "info").lower() == "bias" else None
    try:
        from core.brain import skenario as _skn
        if _skn.mode_aktif():
            _tarik = [m for m in shortlist if (float(m.get("rsi", 50)) >= 62 or float(m.get("rsi", 50)) <= 38
                                               or abs(float(m.get("change_24h", 0) or 0)) >= 4 or float(m.get("vol_ratio", 0) or 0) >= 1.5)]
            _tarik.sort(key=lambda m: -abs(float(m.get("change_24h", 0) or 0)))
            for m in _tarik[:int(os.environ.get("SKENARIO_MAX_PAIR", "45") or 45)]:
                r_ = _skn.untuk_pair(str(m.get("pair")), condong=_cd)
                if r_.get("skenario") in (None, "TIDAK_ADA_DATA"):
                    continue
                _skn_ada = True
                m["skenario"] = r_["skenario"]; m["skenario_skor"] = r_["skor"]; m["skenario_fitur"] = r_.get("fitur")
                m["skenario_condong"] = r_.get("condong")
                m["skenario_teks"] = _skn.teks(r_)
    except Exception:
        log.warning("[ORCH] skenario gagal", exc_info=True)
    istirahat = [m for m in shortlist if _perlu_istirahat(m.get("pair", ""))]
    aktif = [m for m in shortlist if m not in istirahat]
    if len(aktif) < n_total // 2:            # jangan mengosongkan daftar: tambahkan yang beristirahat bila perlu
        aktif += istirahat[:n_total - len(aktif)]
    rev = sorted(aktif, key=lambda x: float(x.get("rsi", 50)))
    mom = sorted([m for m in aktif
                  if 45 <= float(m.get("rsi", 50)) <= 75 and abs(float(m.get("rsi", 50)) - 50.0) > 0.05   # 50.0 = RSI gagal dihitung
                  and 0 < float(m.get("change_24h", 0) or 0) <= 25                                     # >25% = pump, bukan tren sehat
                  and float(m.get("vol_ratio", 0) or 0) >= 0.7],
                 key=lambda x: float(x.get("change_24h", 0) or 0), reverse=True)
    result, pakai = [], set()
    if _skn_ada:                                                  # pair dengan skenario LONG yang jelas didahulukan (bukti terkuat dulu)
        _jelas = sorted([m for m in aktif if m.get("skenario") in ("LONG_LANJUT", "LONG_PANTUL")], key=lambda m: -float(m.get("skenario_skor", 0)))
        _porsi_long = {"LONG": 0.7, "SHORT": 0.35}.get(_cd, 0.6)
        for m in _jelas[:max(1, int(n_total * _porsi_long))]:
            m["setup"] = m["skenario"]
            result.append(m); pakai.add(m.get("pair"))
    if _skn_ada:                                                  # pair berskenario SHORT tidak boleh ikut dinilai sebagai LONG (kontradiksi; tim pasti menolak)
        rev = [m for m in rev if not str(m.get("skenario") or "").startswith("SHORT_")]
        mom = [m for m in mom if not str(m.get("skenario") or "").startswith("SHORT_")]
    # pasar condong SHORT: kandidat long pengisi (reversal/momentum tanpa skenario jelas) dibatasi separuh — jangan menumpuk "pisau jatuh"
    n_long = int(n_total * 0.5) if _cd == "SHORT" else n_total
    ri = mi = 0
    while len(result) < n_long and (ri < len(rev) or mi < len(mom)):
        for sumber in ("rev", "mom"):
            lst, idx = (rev, ri) if sumber == "rev" else (mom, mi)
            while idx < len(lst) and lst[idx].get("pair") in pakai:
                idx += 1
            if idx < len(lst) and len(result) < n_long:
                m = lst[idx]
                m["setup"] = "REVERSAL" if sumber == "rev" else "MOMENTUM"
                result.append(m)
                pakai.add(m.get("pair"))
                idx += 1
            if sumber == "rev":
                ri = idx
            else:
                mi = idx
        if ri >= len(rev) and mi >= len(mom):
            break
    log.info("[ORCH] Shortlist campuran: %d reversal + %d momentum, %d pair istirahat",
             sum(1 for m in result if m.get("setup") == "REVERSAL"),
             sum(1 for m in result if m.get("setup") == "MOMENTUM"), len(istirahat))

    # MODE SHORT (13 Okt 2026): kandidat jual-dulu ditambahkan sebagai pair BERBEDA (arah ditetapkan Python, LLM hanya menilai layak/tidak).
    #   SHORT_BREAKDOWN : turun 2-15% dalam 24 jam, RSI 28-48 (lemah tapi belum kapitulasi/oversold), volume jual >= rata-rata
    #   SHORT_EXHAUSTION: naik 6%-batas squeeze dalam 24 jam dan RSI >= 70 (jenuh beli); dibatasi 2 karena melawan momentum
    try:
        from core.short import shortlib as _shl
        if _shl.mode_aktif():
            _batas_sq = _shl.blok_squeeze_24j_pct()
            _bd, _ex = [], []
            for m in aktif:
                pr = m.get("pair")
                chg = float(m.get("change_24h", 0) or 0)
                rsi_ = float(m.get("rsi", 50) or 50)
                vr_ = float(m.get("vol_ratio", 0) or 0)
                if abs(rsi_ - 50.0) < 0.05:                                    # 50.0 = RSI gagal dihitung
                    continue
                try:                                                           # 21 Okt 2026: live tanpa perpetual Bybit (mis. PEPE = 1000PEPEUSDT) -> bukan kandidat short
                    from core.exchange import bybit_linear_short as _bls
                    if not _bls.ada_perpetual(str(pr)):
                        continue
                except Exception:
                    pass
                try:                                                           # SL rencana (dari ATR) yang melebihi batas tolak gerbang biaya pasti gugur: jangan jadikan kandidat
                    from core.risk import cost_profile as _cpf_s
                    if _cpf_s.aktif():
                        _sl_pred = calculate_sl_tp(float(m.get("price", 0) or 0), float(m.get("atr_pct", 3) or 3), pair=str(pr))[0]
                        if _sl_pred > float(_cpf_s.cfg()["hard_sl_reject_pct"]):
                            continue
                except Exception:
                    pass
                _sk = m.get("skenario")
                _skc = m.get("skenario_condong") if os.environ.get("SHORT_CONDONG", "on").strip().lower() != "off" else None
                if _skn_ada:                                                   # skenario menggantikan tebakan RSI: short hanya bila bukti jelas
                    if _sk == "SHORT_LANJUT" and chg > -25.0:
                        _bd.append((-float(m.get("skenario_skor", 0)), m))
                    elif _sk == "SHORT_BALIK" and chg <= _batas_sq:
                        _ex.append((-float(m.get("skenario_skor", 0)), m))
                    elif _sk == "TIDAK_JELAS" and _skc == "SHORT_LANJUT" and chg > -25.0:   # 19 Okt 2026: condong short (prioritas di bawah yang jelas)
                        _bd.append((10.0 - float(m.get("skenario_skor", 0)), m))
                    elif _sk == "TIDAK_JELAS" and _skc == "SHORT_BALIK" and chg <= _batas_sq:
                        _ex.append((10.0 - float(m.get("skenario_skor", 0)), m))
                elif -15.0 <= chg <= -2.0 and 28.0 <= rsi_ <= 48.0 and vr_ >= 0.8:
                    _bd.append((chg, m))
                elif 6.0 <= chg <= _batas_sq and rsi_ >= 70.0:
                    _ex.append((-rsi_, m))
            _bd.sort(key=lambda t: t[0])                                        # paling lemah dulu
            _ex.sort(key=lambda t: t[0])
            n_sh = int(os.environ.get("SHORT_SHORTLIST_N", "6") or 6)
            n_sh = {"SHORT": int(round(n_sh * 1.5)), "LONG": max(2, n_sh // 2)}.get(_cd, n_sh)   # condong short -> lebih banyak kandidat short
            _sel = [("SHORT_BREAKDOWN", m) for _, m in _bd[:max(0, n_sh - min(2, len(_ex)))]] + [("SHORT_EXHAUSTION", m) for _, m in _ex[:2]]
            _sel = _sel[:n_sh]
            _pair_sh = {m.get("pair") for _, m in _sel}
            result = [m for m in result if m.get("pair") not in _pair_sh]       # satu pair hanya satu arah: setup short menggantikan "pisau jatuh" long
            for k, (setup, m) in enumerate(_sel):
                mm = dict(m)
                mm["arah"] = "short"
                mm["setup"] = mm.get("skenario") or setup
                pos_ins = min(len(result), 2 + 3 * k)                          # sisip di antara kandidat long agar masuk batas MAX_CAND
                result.insert(pos_ins, mm)
            if _sel:
                log.info("[ORCH] Kandidat SHORT: %d (%s)", len(_sel), ", ".join(f"{m.get('pair')}:{st}" for st, m in _sel))
    except Exception:
        log.warning("[ORCH] kandidat short gagal dibuat", exc_info=True)

    if _ap:
        try:
            from core.brain import arah_pasar as _apm2
            for m in result:
                m["bias_searah"] = _apm2.searah(m.get("arah") or "long", _ap)
                m["condong_pasar"] = _ap.get("condong")
        except Exception:
            pass
    log.info("[ORCH] Enriched: %d pairs → %d candidates (regime=%s, top RSI=%.1f)",
             len(market_data), len(result), regime,
             float(result[0].get("rsi", 50)) if result else 0)
    return result


# ═══════════════════════════════════════════════════════════════════════
# STAGE 2A: SENTIMENT SUB-AGENT (gemma4:31b ~1s / Qwen ~90ms)
# ═══════════════════════════════════════════════════════════════════════

def get_sentiment_subagent(news_items: list[dict],
                           fng_value: int = 50,
                           fng_label: str = "Neutral") -> dict:
    """
    Analisa sentimen pasar dari berita + FNG.

    Returns:
        {score: float(-1..1), label: str, summary: str}
    """
    cached = _cache_get("sentiment")
    if cached:
        return cached

    # Siapkan ringkasan berita (max 10 item terbaru)
    news_text = ""
    for item in (news_items or [])[-10:]:
        title = str(item.get("title", ""))[:80]
        sentiment = item.get("sentiment", "NEUTRAL")
        news_text += f"- [{sentiment}] {title}\n"

    if not news_text:
        news_text = "(tidak ada berita)\n"

    system = "Kamu adalah analis sentimen pasar crypto. Jawab HANYA dengan JSON valid."
    prompt = f"""Analisa sentimen pasar crypto dari data berikut.

Fear & Greed Index: {fng_value} ({fng_label})

Berita terbaru:
{news_text}

Output JSON:
{{"score": 0.3, "label": "LEAN_BULLISH", "summary": "ringkasan 1 kalimat"}}

Score: -1.0=sangat bearish, 0=netral, +1.0=sangat bullish.
Label: EXTREME_FEAR, FEAR, LEAN_BEARISH, NEUTRAL, LEAN_BULLISH, BULLISH, EXTREME_GREED."""

    # Tier 1: Cloud fast (gemma4:31b)
    resp = None
    if OLLAMA_CLOUD_KEY:
        resp = _call_llm(OLLAMA_CLOUD_URL, OLLAMA_FAST_MODEL, prompt, system,
                         timeout=8, api_key=OLLAMA_CLOUD_KEY)

    # Tier 2: Fallback (gpt-oss:120b)
    if not resp and OLLAMA_FALLBACK_MODEL:
        resp = _call_llm(OLLAMA_CLOUD_URL, OLLAMA_FALLBACK_MODEL, prompt, system,
                         timeout=15, api_key=OLLAMA_CLOUD_KEY)
    # Tier 3: VPS LLM (9router deepseek-v4-flash)
    if not resp and VPS_LLM_URL:
        resp = _call_llm(VPS_LLM_URL, VPS_LLM_MODEL, prompt, system,
                         timeout=15, api_key=VPS_LLM_KEY)
    # Tier 4: Local (Qwen 2.5B via OpenAI API)
    if not resp:
        resp = _call_local_openai(prompt, system, timeout=5)

    # Parse
    result = {"score": 0.0, "label": "NEUTRAL", "summary": "analisa tidak tersedia"}
    if resp:
        try:
            # Extract JSON: try multiple strategies
            parsed = None
            # Strategy 1: direct parse
            try:
                parsed = json.loads(resp)
            except Exception:
                pass
            # Strategy 2: find first { to last }
            if not parsed:
                start = resp.find("{")
                end = resp.rfind("}") + 1
                if start >= 0 and end > start:
                    try:
                        parsed = json.loads(resp[start:end])
                    except Exception:
                        pass
            # Strategy 3: fix common LLM JSON errors
            if not parsed:
                start = resp.find("{")
                end = resp.rfind("}") + 1
                if start >= 0 and end > start:
                    raw = resp[start:end]
                    # Remove trailing commas before } or ]
                    import re
                    raw = re.sub(r",\s*([}\]])", r"\1", raw)
                    # Remove newlines inside strings
                    raw = raw.replace("\n", " ").replace("\r", "")
                    try:
                        parsed = json.loads(raw)
                    except Exception:
                        pass
            if parsed:
                result = {
                    "score": round(float(parsed.get("score", 0)), 2),
                    "label": str(parsed.get("label", "NEUTRAL")),
                    "summary": str(parsed.get("summary", ""))[:100],
                }
        except Exception:
            pass

    # Fallback: hitung dari FNG saja
    if result["score"] == 0.0 and fng_value:
        if fng_value >= 75:
            result = {"score": -0.5, "label": "EXTREME_GREED", "summary": "FNG tinggi, hati-hati"}
        elif fng_value >= 60:
            result = {"score": 0.2, "label": "LEAN_BULLISH", "summary": "FNG greed moderat"}
        elif fng_value <= 25:
            result = {"score": 0.5, "label": "EXTREME_FEAR", "summary": "FNG rendah, peluang beli"}
        elif fng_value <= 40:
            result = {"score": 0.3, "label": "FEAR", "summary": "FNG fear, potensi bounce"}

    _cache_set("sentiment", result)
    log.info("[ORCH] Sentiment: %s (%.2f) — %s", result["label"], result["score"], result["summary"])
    return result


# ═══════════════════════════════════════════════════════════════════════
# STAGE 2B: RISK & MEMORY SUB-AGENT (Qwen 2.5B ~90ms / Python fallback)
# ═══════════════════════════════════════════════════════════════════════

def get_memory_subagent(shortlist: list[dict],
                        memory_scores: dict,
                        risk_state: dict) -> dict:
    """
    Cek risk limits + skor historis per pair.

    Returns:
        {allowed: bool, reason: str, pair_scores: {pair: {wr, avg_pnl, trades}}}
    """
    consec_losses = risk_state.get("consec_losses", 0)
    cooldown = risk_state.get("in_cooldown", False)
    daily_dd = risk_state.get("daily_dd_pct", 0)
    _mem_key = f"memory|cl={consec_losses}|cd={cooldown}|dd={daily_dd:.1f}"
    cached = _cache_get(_mem_key)
    if cached:
        return cached

    # Risk gate
    if cooldown:
        result = {"allowed": False, "reason": "COOLDOWN aktif", "pair_scores": {}}
        _cache_set(_mem_key, result)
        return result

    # Consec loss check DISABLED (user request) — guardrails disabled too
    # if consec_losses >= 4:
    #     result = {"allowed": False, "reason": f"Consec losses {consec_losses}", "pair_scores": {}}
    #     _cache_set(_mem_key, result)
    #     return result

    if daily_dd >= 8.0:
        result = {"allowed": False, "reason": f"Daily DD {daily_dd:.1f}%", "pair_scores": {}}
        _cache_set(_mem_key, result)
        return result

    # Pair scores dari memory
    pair_scores = {}
    for item in shortlist:
        pair = item.get("pair", "")
        score = memory_scores.get(pair, {})
        pair_scores[pair] = {
            "trades": score.get("trades", 0),
            "wins": score.get("wins", 0),
            "wr": round(score.get("wins", 0) / max(score.get("trades", 1), 1) * 100, 0),
            "avg_pnl": round(score.get("total_pnl_pct", 0) / max(score.get("trades", 1), 1), 2),
            "total_pnl": round(score.get("total_pnl_pct", 0), 2),
        }

    result = {"allowed": True, "reason": "OK", "pair_scores": pair_scores}
    _cache_set(_mem_key, result)
    log.info("[ORCH] Risk: OK (consec=%d, dd=%.1f%%), %d pairs scored",
             consec_losses, daily_dd, len(pair_scores))
    return result


# ═══════════════════════════════════════════════════════════════════════
# STAGE 3: MASTER DECISION AGENT (DeepSeek V4 Pro ~2-3s)
# ═══════════════════════════════════════════════════════════════════════

def evaluate_master_decision(shortlist: list[dict],
                             sentiment: dict,
                             risk: dict,
                             positions: list[dict],
                             equity: float = 0,
                             gerbang_entry_tutup: str = "",
                             n_shortlist_ditahan: int = 0,
                             panel_ctx: str = "",
                             primary_model: str | None = None) -> dict:
    """
    Master LLM: putuskan entry/exit/hold berdasarkan shortlist + sentiment + risk.

    `panel_ctx` / `primary_model` (6 Okt 2026): dipakai Orchestrator V2. panel_ctx = ringkasan
    pendapat panel (analis, penantang, risk reviewer, juri) yang disisipkan ke prompt; primary_model
    = model Ketua yang dicoba lebih dulu (tier lama tetap cadangan).

    `gerbang_entry_tutup` — alasan entry ditutup (mis. "COOLDOWN aktif"). Kalau
    diisi, shortlist sengaja dikirim kosong supaya LLM tidak menilai entry yang
    pasti dibuang, DAN prompt menyatakan terus terang bahwa pair-nya ditahan.

    Kenapa itu perlu (30 Sep 2026): tanpa keterangan ini prompt berbunyi
    "(tidak ada pair lolos gate)" — dan LLM lalu menalar dari premis PALSU.
    Terbukti di produksi: ia menulis "Tidak ada kandidat pair yang lolos
    filter entry" padahal 20 pair lolos dan hanya ditahan. Penalaran itu
    dijurnal dan jadi bahan analisis, jadi premis palsu mencemari justru data
    yang sedang diukur.

    Returns:
        {entries: [...], exits: [...], holds: [...], analysis: str}
    """
    if not shortlist and not positions:
        return {"entries": [], "exits": [], "holds": [], "analysis": "Tidak ada shortlist, tidak ada posisi"}

    # Siapkan shortlist text (super compact)
    sl_text = ""
    for s in shortlist:
        pair = s.get("pair", "")
        ps = risk.get("pair_scores", {}).get(pair, {})
        # Technical indicators (MACD, EMA, ADX)
        _tech = ""
        try:
            from core.brain.tech_indicators import get_pair_technicals
            _tech = get_pair_technicals(pair)
        except Exception:
            pass
        _tech_str = f" {_tech}" if _tech else ""
        # Pair history (repeat loser warning)
        _hist = ""
        try:
            from core.brain.llm_memory import get_pair_history_context
            _hist = get_pair_history_context(pair)
        except Exception:
            pass
        _hist_str = "\n" + _hist if _hist else ""
        # P1-7: Compact numeric format
        _tech_short = ""
        if _tech:
            # EMA:STRONG_UPTREND 4H:DOWN | MACD:BEARISH/WEAKENING | ADX:20.0
            _parts = []
            for _t in _tech.split(" | "):
                if "EMA:" in _t: _parts.append(_t.split("EMA:")[1][:15])
                elif "MACD:" in _t: _parts.append(_t.split("MACD:")[1][:15])
                elif "ADX:" in _t: _parts.append(_t.split("ADX:")[1][:10])
            _tech_short = " " + "|".join(_parts) if _parts else ""
        sl_text += f"- {pair} [{s.get('setup','')}] ${s.get('price',0):.4f} RSI={s.get('rsi',0):.0f} vol={s.get('vol_ratio',0):.1f}x ATR={s.get('atr_pct',0):.1f}% mem={ps.get('wr',0)}%({ps.get('trades',0)}t){_tech_short}{_hist_str}\n"

    if sl_text and any(str(s.get("arah") or "").lower() == "short" for s in shortlist):
        sl_text = ("CATATAN ARAH: pair ber-setup SHORT_* adalah ENTRY SHORT (jual dulu): untung bila harga TURUN; stop-loss di ATAS harga, target di BAWAH. "
                   "Arah ditetapkan Python dari setup; tugasmu menilai layak atau tidak dengan standar bukti yang sama seperti long (jangan short hanya karena harga sudah turun jauh).\n") + sl_text
    if not sl_text:
        if gerbang_entry_tutup:
            # Katakan apa adanya: pair-nya ADA, tapi entry sedang ditutup.
            sl_text = (
                f"(ENTRY DITUTUP oleh gerbang risiko: {gerbang_entry_tutup}. "
                f"{n_shortlist_ditahan} pair lolos filter tapi DITAHAN dan tidak "
                f"disertakan. Jangan usulkan entry apa pun — putuskan HANYA untuk "
                f"posisi terbuka di bawah: exit atau hold.)\n"
            )
        else:
            sl_text = "(tidak ada pair lolos gate)\n"

    # Siapkan posisi text
    pos_text = ""
    for p in (positions or []):
        _peak = p.get('peak_pct', 0)
        _retrace = p.get('retrace_from_peak', 0)
        _armed = p.get('trailing_armed', False)
        _lock = p.get('trailing_lock_pct', 0)
        _extras = ""
        if _peak > 0.5:
            _extras += f" [peak=+{_peak:.2f}% retrace={_retrace:.1f}%]"
        if _armed:
            _extras += f" [TRAILING lock=+{_lock:.2f}%]"
        _reason = p.get('entry_reason', '') or p.get('reason', '')
        if not _reason:
            _reason = "tesis tidak tercatat, jangan exit karena itu"
        _thesis = f" tesis=[{_reason[:80]}]"
        _conf = p.get('confidence', 0)
        _strat = p.get('strategy_name', '')
        _mfe = p.get('mfe_pct', 0)
        _regime = p.get('regime', '')
        if _conf:
            _thesis += f" conf={_conf:.2f}"
        if _strat:
            _thesis += f" strat={_strat}"
        if _mfe:
            _thesis += f" peak=+{_mfe:.1f}%"
        if _regime:
            _thesis += f" regime={_regime}"
        # Per-pair news context
        _pair_news = ""
        try:
            from core.brain.news_intel import get_pair_news_context
            _pair_news = get_pair_news_context(p.get('pair', ''))
        except Exception:
            pass
        if _pair_news:
            _pair_news = "\n" + _pair_news

        _why = p.get('why_holding', '')
        _why_text = f" why=[{_why[:50]}]" if _why else ""
        _arah_tag = " [SHORT: untung bila harga turun]" if str(p.get("direction") or "long").lower() == "short" else ""
        pos_text += f"- {p.get('pair','')}{_arah_tag}: {p.get('pnl_pct',0):+.1f}% {p.get('hold_min',0)}m{_extras}{_thesis}{_why_text}{_pair_news}\n"

    if not pos_text:
        pos_text = "(tidak ada posisi terbuka)\n"

    # Exit review queue — recently exited pairs
    _exit_review_ctx = ""
    try:
        from core.brain.exit_review_queue import get_review_context
        _exit_review_ctx = get_review_context()
        if _exit_review_ctx:
            _exit_review_ctx = "\n" + _exit_review_ctx + "\n"
    except Exception:
        pass

    # Quarantine context
    _quarantine_ctx = ""
    try:
        from core.brain.pair_management import get_quarantine_context
        _quarantine_ctx = get_quarantine_context()
        if _quarantine_ctx:
            _quarantine_ctx = "\n" + _quarantine_ctx + "\n"
    except Exception:
        pass

    # New pair discovery
    _discovery_ctx = ""
    try:
        from core.brain.pair_management import get_discovery_context
        _discovery_ctx = get_discovery_context()
        if _discovery_ctx:
            _discovery_ctx = "\n" + _discovery_ctx + "\n"
    except Exception:
        pass

    system = """Kamu trader crypto profesional. Keputusan berdasarkan data.

APPROVE/REJECT RULES:
- Approve kalau: data mendukung (2+ konfirmasi), setup segar (bukan mengejar gerak 24 jam yang sudah jauh), tesis jelas, bukan repeat loser
- Reject kalau: data konflik, hanya 1 indikator, pair rugi berulang, tidak bisa jelaskan alasan
- SL/TP dihitung Python dari ATR (bukan kamu). Kamu MENENTUKAN porsi modal tiap entry lewat size_pct (lihat KAPASITAS MODAL di bawah); pagar Python memotong yang melampaui batas
- Kamu hanya VETO: approve atau reject setiap kandidat

EXIT EVALUATION COOLDOWN:
- Evaluasi exit HANYA setiap 2 jam untuk posisi yang sehat
- Kalau harga mendekati SL (< 1% dari SL) → evaluasi SEGERA
- Kalau ada berita sangat negatif → evaluasi SEGERA
- Selain itu → HOLD dan biarkan posisi bernapas

HOLD RULES:
- Tesis masih kuat + harga bergerak searah posisi (naik untuk LONG, turun untuk SHORT) → HOLD, biarkan profit tumbuh
- Tesis melemah tapi belum rusak → PARTIAL_EXIT (jual 50%)
- Tesis rusak / tren berbalik / berita sangat negatif → EXIT
- Retrace kecil dari peak (sampai 30%) adalah NORMAL — bukan alasan exit
- Jangan jual posisi sehat hanya karena profit sedikit turun
- Penguncian untung (lantai impas & trailing mengikuti jarak target) dikerjakan Python secara MEKANIS — jangan EXIT hanya untuk mengunci untung

EXIT RULES — TIMEFRAME AWARE:
- Posisi di kerangka 1D: JANGAN exit karena gerak <3% atau hold <4 jam, kecuali SL atau invalidasi tesis
- Posisi di kerangka 4H: JANGAN exit karena gerak <2% atau hold <2 jam, kecuali SL atau invalidasi tesis
- Posisi di kerangka 1H: JANGAN exit karena gerak <1% atau hold <1 jam, kecuali SL atau invalidasi tesis
- Retrace dari peak sampai 30% adalah NORMAL di crypto — bukan alasan exit
- EXIT hanya jika: (1) harga mendekati SL, (2) tesis rusak (bukti berangka), (3) berita sangat negatif, atau (4) blok DISIPLIN RUGI di bawah meminta EXIT dan tidak ada bukti pemulihan berangka
- Kalau tidak yakin → HOLD (default aman)

PARTIAL_EXIT hanya jika: profit >5% DAN mulai turun signifikan (>2% dari peak)

Jawab HANYA JSON valid. Tanpa markdown."""

    # Self-review: muat pelajaran dari review mandiri
    _review_ctx = ""
    try:
        from core.brain.llm_self_review import get_review_context, should_review, run_self_review_async
        _review_ctx = get_review_context()
        if should_review():
            # 5 Okt 2026: di thread latar (review kini memanggil LLM untuk merangkum pola);
            # tidak boleh menahan siklus utama.
            run_self_review_async()
    except Exception:
        pass

    # EXIT REVIEW: pelajaran dari trade yang sudah ditutup
    _exit_review_ctx = ""
    try:
        from core.brain.exit_review import get_review_context as _get_exit_review
        _exit_review_ctx = _get_exit_review()
    except Exception:
        pass

    # PENGALAMAN TERUKUR (5 Okt 2026): kecenderungan dari jurnal kandidat berlabel yang konsisten
    # antar hari (core/brain/experience.py; dihitung di proses terpisah, hanya dibaca di sini).
    _experience_ctx = ""
    try:
        from core.brain.experience import get_context as _get_experience
        _experience_ctx = _get_experience()
    except Exception:
        pass

    # Recent exits context — LLM tahu pair baru di-exit
    _recent_exits_ctx = ""
    try:
        _trades_path = os.path.join(os.getcwd(), "data", "trades.jsonl")
        if os.path.exists(_trades_path):
            import time as _t_re
            _cd = int(getattr(config, "RECENT_EXIT_COOLDOWN_S", 3600) or 3600)
            _recent = []
            for _line in open(_trades_path, encoding="utf-8"):
                try:
                    _tr = json.loads(_line)
                    _pair = str(_tr.get("pair", ""))
                    _closed = float(_tr.get("closed_at", 0) or 0)
                    _pnl = float(_tr.get("pnl_pct", 0) or 0)
                    _reason = str(_tr.get("exit_reason", ""))
                    if _pair and _closed > 0 and (_t_re.time() - _closed) < _cd:
                        _recent.append(f"- {_pair}: exit {int((_t_re.time() - _closed)/60)}m lalu, pnl={_pnl:.2f}%, reason={_reason}")
                except Exception:
                    pass
            if _recent:
                _recent_exits_ctx = "RECENTLY EXITED (jangan masuk lagi dalam " + str(_cd//60) + " menit):\n" + "\n".join(_recent) + "\n"
    except Exception:
        pass

    # Adaptive config context
    _adaptive_config_ctx = ""
    try:
        from core.brain.adaptive_config import get_context_for_llm
        _adaptive_config_ctx = "\n" + get_context_for_llm() + "\n"
    except Exception:
        pass

    # TRADE ANALYTICS: regime performance, time-of-day, entry timing
    _analytics_ctx = ""
    try:
        from core.brain.trade_analytics import get_analytics_context
        _analytics_ctx = get_analytics_context()
    except Exception:
        pass

    # P1-5: Random baseline shadow
    _shadow_ctx = ""
    try:
        from core.brain.random_baseline import get_shadow_context
        _shadow_ctx = get_shadow_context()
        if _shadow_ctx:
            _shadow_ctx = "\n" + _shadow_ctx + "\n"
    except Exception:
        pass

    # NEWS INTELLIGENCE: market-wide + per-pair context
    _market_news = ""
    try:
        from core.brain.news_intel import get_market_news_context, get_fed_macro_context
        _market_news = get_market_news_context()
        _fed_ctx = get_fed_macro_context()
        if _fed_ctx:
            _market_news = _market_news + "\n" + _fed_ctx if _market_news else _fed_ctx
        if _market_news:
            _market_news = _market_news + "\n"
    except Exception:
        pass

    # Trading style: sesuaikan SL/TP/hold berdasarkan kondisi pasar
    _style_ctx = ""
    try:
        from core.brain.trading_style import get_style_for_prompt, update_style
        _regime = regime if isinstance(regime, str) else "UNKNOWN"
        _atr_pct = 3.0  # default
        _adx = 25.0
        _rsi = 50.0
        # Ambil dari kandidat pertama kalau ada
        if shortlist:
            _first = shortlist[0] if isinstance(shortlist[0], dict) else {}
            _atr_pct = float(_first.get("atr_pct", 3.0) or 3.0)
            _adx = float(_first.get("adx", 25.0) or 25.0)
            _rsi = float(_first.get("rsi", 50.0) or 50.0)
        update_style(_atr_pct, _adx, _rsi, _regime)
        _style_ctx = get_style_for_prompt()
    except Exception:
        _style_ctx = ""

    # ── Market breadth + capital flow + FNG context ──
    _market_ctx = ""
    try:
        import json as _j
        _rt_path = pathlib.Path(__file__).resolve().parents[2] / "data" / "live" / "runtime_state.json"
        _rt = _j.loads(_rt_path.read_text(encoding="utf-8"))
        # Market breadth
        _cf = _rt.get("capital_flow") or {}
        _brief = _cf.get("brief") or {}
        _ranking = ((_cf.get("ranking") or {}).get("ranking") or [])
        if _ranking:
            _strong_sectors = [r["sector"] for r in _ranking if r.get("score", 0) >= 50]
            _weak_sectors = [r["sector"] for r in _ranking if r.get("score", 0) < 30]
            _market_ctx += f"SECTOR RANKING: strongest={','.join(_strong_sectors[:3]) or '—'} weakest={','.join(_weak_sectors[:3]) or '—'}\n"
        if _brief.get("market_bias"):
            _market_ctx += f"MARKET BIAS: {_brief['market_bias']}\n"
        # BTC bias
        _bb = _rt.get("btc_bias")
        if _bb:
            _market_ctx += f"BTC BIAS: {_bb}\n"
        # Risk exposure
        _re = _rt.get("risk_exposure") or {}
        if _re.get("exposure_pct") is not None:
            _market_ctx += f"EXPOSURE: {_re['exposure_pct']:.1f}% ({_re.get('active_positions',0)} posisi)\n"
        # Celah pasar
        _cp = _rt.get("celah_pasar") or {}
        _ms = _cp.get("market_stress") or {}
        if _ms.get("sentiment_score") is not None:
            _market_ctx += f"MARKET STRESS: score={_ms['sentiment_score']:.2f} extreme_fear={_ms.get('extreme_fear',False)}\n"
        # FNG
        _fng_val = context.get("fng") or {}
        if _fng_val.get("value") is not None:
            _market_ctx += f"FNG: {_fng_val['value']} ({_fng_val.get('label','?')})\n"
    except Exception:
        pass

    prompt = f"""EQUITY: ${equity:.2f}
{_market_ctx}SENTIMENT: {sentiment.get('label','?')} ({sentiment.get('score',0):.2f}) — {sentiment.get('summary','')}
RISK: consec_loss={risk.get('consec_losses',0)} daily_dd={risk.get('daily_dd_pct',0):.1f}%
{_style_ctx}
{_market_news}
KANDIDAT PAIR (diurut RSI terendah, semua data sudah tersedia):
{sl_text}
POSISI TERBUKA:
{pos_text}{_exit_review_ctx}{_quarantine_ctx}{_discovery_ctx}
{_review_ctx}{_experience_ctx}
{_recent_exits_ctx}
{_adaptive_config_ctx}
{_analytics_ctx}{_shadow_ctx}{panel_ctx}
Buat keputusan. JSON:
{{"entries":[{{"pair":"X/USDT","confidence":0.7,"approve":true,"size_pct":0.12,"reason":"alasan (sebut juga alasan porsi size_pct)","invalidation_level":61200}}],
  "exits":[{{"pair":"Y/USDT","action":"EXIT","reason":"..."}}],
  "partial_exits":[{{"pair":"Y/USDT","action":"PARTIAL_EXIT","pct":50,"reason":"..."}}],
  "holds":[{{"pair":"Z/USDT","reason":"..."}}],
  "quarantine":[{{"pair":"X/USDT","reason":"..."}}],
  "release":[{{"pair":"Y/USDT"}}],
  "suggest_pair":[{{"pair":"W/USDT","reason":"..."}}],
  "adjust_config":[{{"action":"adjust_config","params":{{"profit_floor_pct":0.02}},"pair":"","reason":"alasan","confidence":0.7}}],
  "analysis":"ringkasan 1-2 kalimat"}}"""

    # Call dengan fallback
    # primary hanya diteruskan bila diisi (V2) — pemanggil/stub lama tanpa parameter itu tetap bekerja
    resp = (_call_with_fallback(prompt, system, primary=primary_model,
                                jev_ctx={"kandidat": [] if gerbang_entry_tutup else list(shortlist or []), "posisi": list(positions or [])}) if primary_model
            else _call_with_fallback(prompt, system))

    # Parse
    result = {"entries": [], "exits": [], "holds": [], "analysis": "LLM tidak tersedia",
              "model": _MODEL_TERPAKAI.get("nama", ""),
              "tier_index": _MODEL_TERPAKAI.get("tier_index", 0),
              "tokens_est": _MODEL_TERPAKAI.get("tokens_est", 0)}
    if resp:
        try:
            # Tiga strategi parse dipindah ke ekstrak_json() supaya rantai
            # fallback memakai definisi "bisa dipakai" yang SAMA. Kalau resp
            # sampai di sini, ia sudah lolos validasi di _call_with_fallback —
            # jadi cabang gagal di bawah seharusnya tidak pernah tercapai.
            parsed = ekstrak_json(resp)
            if parsed:
                        # P0-4: Only Tier 1 (index 0) can make entry decisions
                _tier_idx = _MODEL_TERPAKAI.get("tier_index", 0)
                _entries = parsed.get("entries", [])

                # ENTRY-5: Rate limit — max 3 entries per call
                if len(_entries) > 3:
                    log.info("[ORCH] ENTRY-5: %d entries capped to 3", len(_entries))
                    _entries = _entries[:3]

                # ENTRY-7: NO_TRADE as default — entries=[] is normal
                # (already the case, just document it)

                # P0-4 v2: Izinkan entry dari tier manapun yang BERHASIL menjawab.
                # Rantai tier mencoba Tier 0 dulu; kalau gagal baru turun.
                # _tier_idx > 0 berarti semua tier sebelumnya gagal — tier yang
                # menjawab adalah satu-satunya otak yang tersisa, jadi jangan
                # di-stripped. Log tier yang memutuskan untuk tracking performa.
                if _entries and _tier_idx > 0:
                    log.info("[ORCH] P0-4 v2: Tier %d (%s) — backup tier approving %d entries",
                             _tier_idx, _MODEL_TERPAKAI.get("nama", ""), len(_entries))

                # ADAPTIVE CONFIG: process LLM parameter recommendations
                _adjust_config = parsed.get("adjust_config", [])
                if _adjust_config:
                    try:
                        from core.brain.adaptive_config import apply_override, save_rollback_point
                        save_rollback_point()
                        for rec in _adjust_config:
                            if rec.get("action") != "adjust_config":
                                continue
                            params = rec.get("params", {})
                            pair = rec.get("pair", "")
                            reason = rec.get("reason", "LLM orchestrator")
                            confidence = float(rec.get("confidence", 0.5))
                            if confidence >= 0.5:
                                changed = apply_override(params, pair=pair, reason=reason, confidence=confidence)
                                if changed:
                                    log.info("[ORCH] ADAPTIVE_CONFIG applied: %s %s (conf=%.2f)",
                                             pair or "GLOBAL", params, confidence)
                    except Exception as _ac_err:
                        log.debug("[ORCH] adjust_config error: %s", _ac_err)

                result = {
                    "entries": _entries,
                    "exits": parsed.get("exits", []),
                    "holds": parsed.get("holds", []),
                    "analysis": str(parsed.get("analysis", ""))[:700],
                    "pemantauan": [x for x in (parsed.get("pemantauan") or []) if isinstance(x, dict)][:3],
                    "setel_python": [x for x in (parsed.get("setel_python") or []) if isinstance(x, dict)][:4] if isinstance(parsed.get("setel_python"), list) else [],
                    # Model mana yang benar-benar memutuskan. Tanpa ini,
                    # analisis performa tidak bisa memisahkan keputusan Pro
                    # dari keputusan model murah — padahal keduanya otak
                    # yang berbeda dan hasilnya tidak boleh dicampur.
                    "model": _MODEL_TERPAKAI.get("nama", ""),
                }
            else:
                log.warning("[ORCH] Master parse failed SETELAH validasi "
                            "(tidak seharusnya terjadi): %s", resp[:120])
                result["analysis"] = "LLM response not valid JSON"
        except Exception as e:
            log.warning("[ORCH] Master parse error: %s", e)
            result["analysis"] = f"Parse error: {e}"

    log.info("[ORCH] Master: entries=%d exits=%d holds=%d — %s",
             len(result["entries"]), len(result["exits"]),
             len(result["holds"]), result["analysis"][:60])
    return result


# ═══════════════════════════════════════════════════════════════════════
# STAGE 4: EXECUTE (Python murni, 0ms)
# ═══════════════════════════════════════════════════════════════════════

def calculate_sl_tp(entry_price: float, atr_pct: float,
                    sl_mult: float = 1.3, rr: float = 2.0,
                    pair: str = "") -> tuple[float, float]:
    """Hitung SL/TP — gunakan adaptive cache kalau tersedia, fallback ke ATR."""
    # Coba adaptive cache dulu
    if pair:
        try:
            from core.analysis.adaptive_sltp_by_range import get_sltp
            sl, tp, src = get_sltp(pair)
            if src == "cache" and sl and tp:
                return round(sl * 100, 2), round(tp * 100, 2)
        except Exception:
            pass

    # Fallback: hitung dari ATR
    sl_pct = max(atr_pct * sl_mult / 100, 0.03)  # min 3%
    tp_pct = sl_pct * rr
    return round(sl_pct * 100, 2), round(tp_pct * 100, 2)


def calculate_position_size(equity: float, sl_pct: float,
                            max_pct: float = 0.125,
                            max_positions: int = 8) -> float:
    """Hitung ukuran posisi berdasarkan risk."""
    per_slot = equity * max_pct
    return round(per_slot, 2)


# ═══════════════════════════════════════════════════════════════════════
# MAIN ORCHESTRATOR FUNCTION
# ═══════════════════════════════════════════════════════════════════════

_STATE_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "data", "brain",
)
_STATE_FILE = os.path.join(_STATE_DIR, "orchestrator_state.json")
_HOLD_STATE_FILE = os.path.join(_STATE_DIR, "orchestrator_hold_state.json")   # jalur HOLD (tinjau posisi)


def _v2_state_fields(v2) -> dict:
    if not isinstance(v2, dict):
        return {}
    return {
        "v2_stages": v2.get("stages") or {},
        "v2_veto": bool(v2.get("veto_pairs")),
        "v2_audit_pass": bool(v2.get("audit_pass", True)),
        "v2_trace": {k: v2.get(k) for k in ("per_model", "veto_pairs", "jury", "covered", "audit_dropped",
                                             "fallback", "entry_diblokir_panel", "posisi", "analis", "penantang",
                                             "audit_lokal", "biaya", "keuangan", "bendahara", "bayangan") if k in v2},
    }


def _simpan_state_orch(result: dict, market_data: list, jalur: str = "entry") -> None:
    """
    Catat apa yang baru saja diputuskan orchestrator, untuk dashboard.

    KENAPA ADA (30 Sep 2026). Panel Brain punya lima elemen orch_* yang
    membaca /api/orchestrator_status, dan endpoint itu MENGAIS TEKS LOG
    untuk mendapat angkanya. Hasilnya nol semua: formatnya tidak cocok,
    dan `os.getcwd()` belum tentu akar repo. Angka yang benar sudah ada di
    tangan fungsi ini — jadi ditulis langsung, bukan ditebak dari log.

    `analysis` adalah satu-satunya jendela ke ALASAN LLM memutuskan.
    Pemilik bot ada di WIB dan jam ramai kripto jatuh saat ia tidur, jadi
    bagian ini adalah caranya tahu apa yang dipikirkan otak semalam.

    Ditulis atomik (tmp lalu replace) supaya dashboard tidak pernah membaca
    berkas separuh. Tidak pernah melempar: ini pencatatan, bukan jalur
    keputusan — kegagalan mencatat tidak boleh menjatuhkan trading loop.
    """
    try:
        os.makedirs(_STATE_DIR, exist_ok=True)
        target = _HOLD_STATE_FILE if jalur == "hold" else _STATE_FILE
        tmp = target + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({
                "ts": time.time(),
                "jalur": jalur,
                "n_market": len(market_data or []),
                # Dihitung dari result, bukan dari argumen `shortlist`: saat
                # gerbang menahan entry, argumen itu sudah dikosongkan
                # sedangkan result memuat daftar aslinya.
                "n_shortlist": len(result.get("shortlist") or []),
                "shortlist": list(result.get("shortlist") or [])[:10],
                "shortlist_ditahan": bool(result.get("shortlist_ditahan")),
                "pipeline_ms": result.get("pipeline_ms", 0),
                "sentiment": result.get("sentiment") or {},
                "risk_ok": bool(result.get("risk_ok", True)),
                "entries_diblokir": bool(result.get("entries_diblokir", False)),
                "alasan_blokir": str(result.get("alasan_blokir") or ""),
                "analysis": str(result.get("analysis") or "")[:1200],
                # Model yang memutuskan. Wajib ikut: 30 Sep terukur bahwa
                # 27/30 keputusan datang dari gemma4:31b, bukan model Pro.
                # Angka performa yang tidak bisa dipisah per model akan
                # mencampur dua otak yang berbeda jadi satu kesimpulan.
                "model": str(result.get("model") or ""),
                "n_entries": len(result.get("entries") or []),
                "n_exits": len(result.get("exits") or []),
                "n_holds": len(result.get("holds") or []),
                "entries": list(result.get("entries") or [])[:5],
                "exits": list(result.get("exits") or [])[:5],
                "holds": list(result.get("holds") or [])[:8],
                # Rincian Orchestrator V2 (None bila Master V1 yang memutuskan)
                **_v2_state_fields(result.get("v2")),
            }, f, default=str)   # default=str: satu nilai aneh dari LLM tidak
                                 # boleh membuat SELURUH state gagal ditulis
                                 # (except di bawah akan menelannya, dan panel
                                 # jadi kosong tanpa sebab yang terlihat)
        os.replace(tmp, target)
    except Exception:
        log.debug("[ORCH] gagal menulis state dashboard", exc_info=True)


def _hold_sehat() -> bool:
    """True bila jalur hold menulis keputusan baru-baru ini (default <10 menit)."""
    try:
        return time.time() - os.path.getmtime(_HOLD_STATE_FILE) < float(os.environ.get("ORCH_HOLD_SEHAT_S", "600") or 600)
    except OSError:
        return False


def _master_dispatch(shortlist, sentiment, risk, positions, equity, *, gerbang="", n_ditahan=0,
                     context=None) -> dict:
    """Pemutus utama: Orchestrator V2 (panel multi-model) bila ORCH_MASTER=v2 (bawaan), jatuh ke
    Master V1 bila V2 tidak menghasilkan keputusan atau melempar galat."""
    if os.environ.get("ORCH_MASTER", "v2").strip().lower() == "v2":
        try:
            from core.brain.orchestrator_v2 import evaluate_master_decision_v2
            d = evaluate_master_decision_v2(
                shortlist, sentiment, risk, positions, equity,
                gerbang_entry_tutup=gerbang, n_shortlist_ditahan=n_ditahan, context=context or {},
            )
            if isinstance(d, dict):
                return d
        except Exception:
            log.error("[ORCH_V2] gagal, memakai Master V1", exc_info=True)
    return evaluate_master_decision(
        shortlist, sentiment, risk, positions, equity,
        gerbang_entry_tutup=gerbang, n_shortlist_ditahan=n_ditahan,
    )


def run_orchestrator(context: dict) -> dict:
    """
    Jalankan pipeline Orchestrator lengkap.

    Args:
        context: {
            "market_data": [{pair, price, rsi, vol_ratio, atr_pct, ...}],
            "open_pairs": set[str],
            "positions": [{pair, pnl_pct, hold_min, entry_price, current_price, stop_loss, take_profit}],
            "news_items": [{title, sentiment}],
            "fng": {value, label},
            "memory_scores": {pair: {trades, wins, total_pnl_pct}},
            "risk_state": {consec_losses, in_cooldown, daily_dd_pct},
            "equity": float,
            "regime": str,
        }

    Returns:
        {
            "entries": [...],
            "exits": [...],
            "holds": [...],
            "analysis": str,
            "sentiment": {score, label, summary},
            "shortlist": [pair...],
            "risk_ok": bool,
            "pipeline_ms": int,
        }
    """
    t0 = time.time()

    market_data = context.get("market_data", [])
    log.info("[ORCH_DEBUG] called: market_data=%d positions=%d slots_full=%s cash_low=%s",
             len(market_data), len(context.get("positions", [])),
             context.get("_slots_full"), context.get("_cash_low"))
    open_pairs = context.get("open_pairs", set())
    positions = context.get("positions", [])
    news_items = context.get("news_items", [])
    fng = context.get("fng", {})
    memory_scores = context.get("memory_scores", {})
    risk_state = context.get("risk_state", {})
    equity = context.get("equity", 0)
    regime = context.get("regime", "UNKNOWN")
    _slots_full = context.get("_slots_full", False)
    _cash_low = context.get("_cash_low", False)
    # Jalur: "entry" = pipeline penuh (kandidat baru); "hold" = hanya tinjau posisi terbuka (ringan, sering).
    jalur = "hold" if context.get("_jalur") == "hold" else "entry"
    if jalur == "hold":
        _slots_full = True          # jalur hold tidak pernah mencari entry: pakai jalur "hanya exit/hold"

    # ── SLOT PENUH: skip shortlist + entry, hanya proses exit/hold ──
    if _slots_full and positions:
        shortlist = []
        # Masih jalankan master untuk exit/hold saja
    elif _slots_full and not positions:
        # Slot penuh tanpa posisi = tidak perlu apa-apa
        return {
            "entries": [], "exits": [], "holds": [],
            "analysis": "slots full, no positions",
            "pipeline_ms": 0,
        }
    else:
        # ── STAGE 1: Fast Filter (Python, ~0ms) ──
        shortlist = filter_shortlist_pairs(market_data, open_pairs, regime)
        log.info("[ORCH_DEBUG] shortlist=%d positions=%d",
                 len(shortlist), len(positions))

    # ── STAGE 2A: Sentiment (~1s) ──
    sentiment = get_sentiment_subagent(
        news_items,
        fng_value=int(fng.get("value", 50) or 50),
        fng_label=str(fng.get("label", "Neutral")),
    )

    # ── STAGE 2B: Risk & Memory (~90ms) ──
    risk = get_memory_subagent(shortlist, memory_scores, risk_state)

    # ── RISK GATE ────────────────────────────────────────────────────
    # 30 Sep 2026 — CACAT YANG DIPERBAIKI DI SINI.
    #
    # Versi sebelumnya melakukan `return` di titik ini, sebelum STAGE 3.
    # Akibatnya, selama cooldown aktif:
    #     * master decision TIDAK PERNAH dipanggil (master_calls = 0)
    #     * exits SELALU kosong  <-- ini bagian yang berbahaya
    #     * seluruh posisi dicap "hold" oleh aturan, bukan oleh otak
    #
    # Terukur di /api/orchestrator_status pada 30 Sep 08:24:
    #     entries=0 exits=0 holds=6  analysis="Risk gate: COOLDOWN aktif"
    #
    # Jadi 6 posisi terbuka ditahan oleh cooldown tanpa satu pun panggilan
    # LLM. Itu menjelaskan `llm_last_decision_ts = null`: memang tidak ada
    # keputusan nyata yang pernah terjadi.
    #
    # KENAPA INI SALAH, BUKAN CUMA KETAT:
    # Cooldown ada untuk berhenti MENAMBAH risiko setelah rangkaian rugi.
    # Ia tidak punya alasan untuk membungkam exit — justru sebaliknya,
    # keadaan yang memicu cooldown adalah keadaan yang paling butuh exit
    # diperhatikan. Menahan posisi karena "keadaan sedang buruk" adalah
    # fail-OPEN yang berkostum fail-safe: posisi dibiarkan terbuka persis
    # saat tidak ada yang mengawasinya.
    #
    # Akibatnya laba bisa diserahkan kembali tanpa satu tindakan.
    # Mekanismenya ada di sini.
    #
    # PERBAIKANNYA: gerbang ini sekarang hanya menutup ENTRIES. Kalau ada
    # posisi terbuka, master tetap dipanggil supaya LLM bisa memutuskan
    # exit; hasil entries-nya dibuang setelahnya. Guardrail tetap utuh —
    # tidak ada risiko baru yang bisa masuk — tapi otak tidak lagi dibisukan
    # atas posisi yang sudah ada.
    _entries_diblokir = not risk.get("allowed", True)
    _alasan_blokir = str(risk.get("reason", ""))
    _shortlist_dilapor: list[str] | None = None      # diisi hanya saat diblokir

    if _entries_diblokir:
        # Tidak ada posisi -> tidak ada yang perlu diputuskan. Return di
        # sini menghemat panggilan LLM tanpa kehilangan apa pun.
        if not positions:
            result = {
                "entries": [], "exits": [], "holds": [],
                "analysis": f"Risk gate: {_alasan_blokir} (tidak ada posisi)",
                "sentiment": sentiment,
                "shortlist": [s.get("pair", "") for s in shortlist],
                "shortlist_ditahan": True,
                "risk_ok": False,
                # Kunci ini WAJIB ada di sini juga. Tanpanya dashboard
                # membaca entries_diblokir=False padahal risk_ok=False —
                # dua angka yang saling membantah di satu panel.
                "entries_diblokir": True,
                "alasan_blokir": _alasan_blokir,
                "pipeline_ms": int((time.time() - t0) * 1000),
            }
            log.info("[ORCH] Risk gate blocked, tanpa posisi: %s", _alasan_blokir)
            _simpan_state_orch(result, market_data, jalur)
            return result

        # Ada posisi -> lanjut ke master HANYA untuk exit.
        log.info("[ORCH] Risk gate: entries diblokir (%s), master tetap "
                 "dipanggil untuk %d posisi (jalur exit)",
                 _alasan_blokir, len(positions))
        # Shortlist dikosongkan supaya LLM tidak diminta menilai entry yang
        # memang tidak akan dipakai — menghemat token dan menghilangkan
        # kebingungan di prompt.
        #
        # Nama-namanya disimpan dulu untuk PELAPORAN. Kalau tidak, dashboard
        # akan menampilkan "Shortlist 0" dan itu bohong: filter mungkin
        # menemukan 12 pair, hanya saja tidak ditawarkan ke LLM. Angka nol
        # yang sebabnya berbeda harus bisa dibedakan.
        _shortlist_dilapor = [str(s.get("pair", "")) for s in shortlist]
        shortlist = []

    # ── STAGE 3: Master Decision (~2-3s) ──
    # HANYA dipanggil kalau ada shortlist ATAU ada posisi
    #
    # CACHE (30 Sep 2026). Sentiment dan memory sudah di-cache 30 detik,
    # tapi master tidak — padahal ia yang paling mahal (~2-3 detik, model
    # cloud terbesar). Dan syaratnya `shortlist or positions` praktis
    # selalu benar selama ada posisi terbuka, jadi ia jalan TIAP siklus.
    #
    # Kuncinya memuat komposisi shortlist + pair yang dipegang: begitu
    # salah satunya berubah, cache otomatis meleset dan master dipanggil
    # ulang. Jadi keputusan tidak pernah basi terhadap perubahan yang
    # penting — yang dihemat hanya pengulangan pada keadaan yang sama.
    #
    # KUNCI IKUT HARGA (30 Sep 2026). Versi pertama kunci ini hanya memuat
    # komposisi pair. Di pasar yang bergerak keras, daftar pair bisa tetap
    # sama selama berjam-jam sementara harganya berubah drastis — dan LLM
    # tidak akan pernah dipanggil ulang. Untuk bot yang harus mengambil
    # keputusan sendiri saat pemiliknya tidur, itu cacat, bukan penghematan.
    #
    # PnL tiap posisi dibulatkan ke 0,5% dan masuk ke kunci. Gerakan kecil
    # (derau) tidak memicu panggilan ulang; gerakan yang berarti langsung
    # memicunya. Jadi frekuensi panggilan mengikuti VOLATILITAS, bukan jam.
    def _ember_pnl(p):
        try:
            return int(round(float(p.get("pnl_pct") or 0.0) / 0.1))  # 0.1% resolution
        except Exception:
            return 0

    if shortlist or positions:
        # Keadaan gerbang IKUT dalam kunci. Tanpa itu: shortlist yang memang
        # kosong + posisi yang sama menghasilkan kunci identik baik saat entry
        # diblokir maupun tidak — jadi keputusan (beserta alasannya) bisa
        # dipakai ulang lintas keadaan gerbang, dan jurnal mencatat alasan
        # yang tidak sesuai keadaan saat itu.
        _kunci_master = (
            f"master|G:{_alasan_blokir if _entries_diblokir else '-'}|"
            + "|".join(sorted(
                [str(s.get("pair", "")) for s in shortlist]
                + [f"P:{p.get('pair','')}:{_ember_pnl(p)}" for p in positions]
            ))
        )
        decision = _cache_get(_kunci_master)
        if decision is None:
            decision = _master_dispatch(
                shortlist, sentiment, risk, positions, equity,
                gerbang=(_alasan_blokir if _entries_diblokir else ""),
                n_ditahan=len(_shortlist_dilapor or []),
                context=context,
            )
            _cache_set(_kunci_master, decision)
        else:
            log.debug("[ORCH] Master: cache hit")
    else:
        log.info("[ORCH_DEBUG] NO SHORTLIST AND NO POSITIONS — returning empty")
        decision = {"entries": [], "exits": [], "holds": [],
                    "analysis": "Tidak ada shortlist dan tidak ada posisi"}

    # ── STAGE 4: Compile result ──
    # Inject SL/TP dari ATR untuk entries yang tidak punya
    for entry in decision.get("entries", []):
        # P1-6: ALWAYS calculate SL/TP from ATR (ignore LLM values)
        pair = entry.get("pair", "")
        for s in shortlist:
            if s.get("pair") == pair:
                sl, tp = calculate_sl_tp(
                    float(s.get("price", 0)),
                    float(s.get("atr_pct", 3)),
                    pair=pair,
                )
                entry["sl_pct"] = sl  # Override, not default
                entry["tp_pct"] = tp
                break

        # TRAP-3: Validate invalidation level
        _inv = entry.get("invalidation_level")
        if _inv:
            _inv = float(_inv)
            _entry_price = float(entry.get("price", 0) or 0)
            _sl_pct = float(entry.get("sl_pct", 3.0) or 3.0)
            _sl_price = _entry_price * (1 - _sl_pct / 100) if _entry_price > 0 else 0
            if _entry_price > 0:
                if _inv >= _entry_price:
                    log.warning("[ORCH] TRAP-3: invalidation %.4f >= entry %.4f — rejected", _inv, _entry_price)
                    entry["invalidation_level"] = None
                elif _inv <= _sl_price:
                    log.info("[ORCH] TRAP-3: invalidation %.4f <= SL %.4f — using SL instead", _inv, _sl_price)
                    entry["invalidation_level"] = None

    pipeline_ms = int((time.time() - t0) * 1000)

    # Kalau gerbang risiko menutup entries, buang entries di sini. Exit dan
    # hold dari LLM tetap dipakai. Dibuang SETELAH master, bukan sebelum,
    # supaya otak tetap punya kesempatan memutuskan exit.
    _entries = decision.get("entries", [])
    if _entries_diblokir and _entries:
        log.info("[ORCH] %d entry dibuang oleh gerbang risiko (%s)",
                 len(_entries), _alasan_blokir)
        _entries = []

    _exits_out, _holds_out = decision.get("exits", []), decision.get("holds", [])
    if jalur == "hold":
        _entries = []                                  # jalur hold tidak pernah membuka posisi
    elif positions and _hold_sehat():
        # Jalur hold sedang hidup dan menjadi satu-satunya pemutus posisi; entry tidak menimpa/menggandakan.
        _exits_out, _holds_out = [], []
    result = {
        "entries": _entries,
        "exits": _exits_out,
        "holds": _holds_out,
        "analysis": (f"[entries diblokir: {_alasan_blokir}] "
                     + str(decision.get("analysis", ""))) if _entries_diblokir
                    else decision.get("analysis", ""),
        "model": decision.get("model", ""),
        "v2": decision.get("v2"),
        "sentiment": sentiment,
        # Saat diblokir, `shortlist` sudah dikosongkan agar tidak dikirim ke
        # LLM — jadi yang dilaporkan adalah daftar aslinya, supaya "0" karena
        # filter tidak menemukan apa pun bisa dibedakan dari "ditahan gerbang".
        "shortlist": (_shortlist_dilapor if _shortlist_dilapor is not None
                      else [s.get("pair", "") for s in shortlist]),
        # `is not None`, BUKAN bool(). Shortlist asli yang kosong tetap
        # berarti "ditahan" — [] falsy akan melaporkan sebaliknya. Ini persis
        # kekeliruan kosong-vs-tidak-ada yang sudah berkali-kali muncul di
        # proyek ini.
        "shortlist_ditahan": _shortlist_dilapor is not None,
        "risk_ok": not _entries_diblokir,
        "entries_diblokir": _entries_diblokir,
        "alasan_blokir": _alasan_blokir if _entries_diblokir else "",
        "pipeline_ms": pipeline_ms,
    }

    log.info("[ORCH] Pipeline: %d shortlist, %dms, sentiment=%s, entries=%d exits=%d holds=%d",
             len(shortlist), pipeline_ms, sentiment.get("label", "?"),
             len(result["entries"]), len(result["exits"]), len(result["holds"]))

    _simpan_state_orch(result, market_data, jalur)
    return result


# ═══════════════════════════════════════════════════════════════════════
# COMPATIBILITY LAYER: format output sama dengan llm_brain_v2.decide()
# ═══════════════════════════════════════════════════════════════════════

def decide(context: dict) -> dict | None:
    """
    Drop-in replacement untuk llm_brain_v2.decide().
    Menulis orchestrator_state.json (lewat run_orchestrator) untuk dibaca orchestrator_poll.
    Pemutus utama dipilih di _master_dispatch (V2 bawaan, V1 sebagai cadangan).
    """
    try:
        result = run_orchestrator(context)
        return {
            "entries": result.get("entries", []),
            "exits": result.get("exits", []),
            "holds": result.get("holds", []),
            "partial_exits": result.get("partial_exits", []),
            "analysis": result.get("analysis", ""),
        }
    except Exception as e:
        log.error("[ORCH] decide() failed: %s", e, exc_info=True)
        return None


AVAIL_TTL_S = int(os.environ.get("ORCH_AVAIL_TTL", "120") or 120)
_avail_cache: dict[str, Any] = {"ts": 0.0, "nilai": None}


def is_available() -> bool:
    """
    Cek apakah LLM tersedia.

    ═══════════════════════════════════════════════════════════════════
    KENAPA DI-CACHE (30 Sep 2026)
    ═══════════════════════════════════════════════════════════════════
    Versi sebelumnya melakukan panggilan LLM cloud SUNGGUHAN setiap kali
    dipanggil — prompt "test" ke deepseek-v4-pro, timeout 5 detik, tanpa
    cache. Dan main.py memanggilnya DUA KALI per siklus (baris 2316 dan
    2911).

    Terukur akibatnya: siklus bot melambat dari ~2 detik jadi 11,16 detik
    (cycle 205 dalam 38,1 menit), padahal LOOP_INTERVAL_SEC=1. Loop
    trading menunggu jaringan, dua kali, tiap putaran.

    Itu bukan cuma soal biaya. Pemeriksaan exit realtime ikut melambat 5x:
    posisi yang dulu diperiksa tiap 2 detik kini tiap 11 detik. Di
    penurunan cepat, selisih 9 detik itu dibayar dengan slippage di bawah
    stop.

    Ketersediaan LLM tidak berubah dari detik ke detik. Cache 2 menit
    memberi informasi yang sama praktis dengan biaya ~1/120.
    """
    if ai_mati():
        return False
    now = time.time()
    if (_avail_cache["nilai"] is not None
            and (now - float(_avail_cache["ts"] or 0)) < AVAIL_TTL_S):
        return bool(_avail_cache["nilai"])

    hasil = False
    # 2a: Cek /health dulu (murah, tanpa prompt)
    try:
        if not OLLAMA_CLOUD_KEY and "ollama.com" in OLLAMA_CLOUD_URL:
            raise RuntimeError("tanpa kunci AI")
        import urllib.request as _urllib
        _health_url = OLLAMA_CLOUD_URL.replace("/v1/chat/completions", "/health")
        _req = _urllib.Request(_health_url, method="GET")
        _req.add_header("Authorization", f"Bearer {OLLAMA_CLOUD_KEY}")
        with _urllib.urlopen(_req, timeout=5) as _resp:
            if _resp.status == 200:
                hasil = True
                log.info("[ORCH] is_available: /health OK (cloud)")
    except Exception as _health_e:
        log.info("[ORCH] is_available: /health failed: %s", str(_health_e)[:60])
    
    # 2b: Fallback ke prompt test (hanya kalau /health gagal)
    if not hasil:
        try:
            resp = _call_llm(OLLAMA_CLOUD_URL, OLLAMA_CLOUD_MODEL, "test",
                             timeout=10, api_key=OLLAMA_CLOUD_KEY)
            hasil = resp is not None
            if hasil:
                log.info("[ORCH] is_available: prompt test OK (cloud)")
        except Exception:
            hasil = False
    if not hasil:
        try:
            resp = _call_local_openai("test", timeout=10)
            hasil = resp is not None
        except Exception:
            hasil = False

    _avail_cache["ts"] = now
    _avail_cache["nilai"] = hasil
    return hasil


if __name__ == "__main__":
    # Test mode
    logging.basicConfig(level=logging.INFO)
    print("=== Orchestrator Test ===")
    test_ctx = {
        "market_data": [
            {"pair": "BTC/USDT", "price": 83000, "rsi": 35, "vol_ratio": 1.2, "atr_pct": 2.5},
            {"pair": "ETH/USDT", "price": 2650, "rsi": 28, "vol_ratio": 1.5, "atr_pct": 3.8},
            {"pair": "SOL/USDT", "price": 118, "rsi": 45, "vol_ratio": 0.8, "atr_pct": 4.1},
        ],
        "open_pairs": set(),
        "positions": [],
        "news_items": [{"title": "Bitcoin ETF inflow record", "sentiment": "BULLISH"}],
        "fng": {"value": 65, "label": "Greed"},
        "memory_scores": {"ETH/USDT": {"trades": 3, "wins": 2, "total_pnl_pct": 3.5}},
        "risk_state": {"consec_losses": 0, "in_cooldown": False, "daily_dd_pct": 1.2},
        "equity": 10140.0,
        "regime": "TRENDING",
    }
    result = run_orchestrator(test_ctx)
    print(json.dumps(result, indent=2))
