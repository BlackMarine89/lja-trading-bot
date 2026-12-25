"""
LLM Brain v2 — Otak penuh untuk bot trading
=============================================
LLM melakukan SEMUA: scan pasar, entry, hold, exit.
Tidak bergantung VPS cron. Semua proses di Mac Mini.

Arsitektur:
  Bot siklus (2 detik) -> LLM Brain -> keputusan
  Tier 1: deepseek-v4-pro:0813 (Ollama Pro, ~6s)
  Tier 2: gemma4:31b (Ollama Pro fast, ~1s)
  Tier 3: Qwen 2.5B lokal (~90ms)

  Cache: 30 detik (hemat API, LLM tidak dipanggil tiap siklus)
  Fallback: kalau semua LLM gagal -> return None -> bot pakai safety net
"""

import json, time, os, urllib.request, logging
from core.brain.llm_memory import get_memory_summary, record_decision

log = logging.getLogger("llm_brain")

_cache = {}
_cache_ts = 0.0


def _cfg():
    return {
        "cloud_url": os.environ.get("OLLAMA_PRO_BASE_URL", "https://ollama.com"),
        "cloud_model": os.environ.get("OLLAMA_PRO_MODEL", "deepseek-v4-pro:0813"),
        "cloud_fast": "gemma4:31b",
        "cloud_key": os.environ.get("OLLAMA_PRO_API_KEY", ""),
        "local_url": os.environ.get("LOCAL_LLM_URL", "http://localhost:8789/v1/chat/completions"),
        "local_timeout": int(os.environ.get("LOCAL_LLM_TIMEOUT", "5")),
        "timeout": int(os.environ.get("LOCAL_LLM_TIMEOUT", "30")),
        "cache_ttl": int(os.environ.get("LOCAL_LLM_CACHE_TTL", "30")),
    }


def _ollama_chat(model, messages, key, url, timeout):
    payload = json.dumps({"model": model, "messages": messages, "stream": False, "options": {"temperature": 0.1}}).encode()
    req = urllib.request.Request(url + "/api/chat", data=payload,
                                 headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
                                 method="POST")
    resp = urllib.request.urlopen(req, timeout=timeout)
    return json.loads(resp.read())["message"]["content"]


def _local_chat(messages, local_url, timeout):
    payload = json.dumps({"messages": messages, "max_tokens": 800, "temperature": 0.1}).encode()
    req = urllib.request.Request(local_url, data=payload,
                                 headers={"Content-Type": "application/json"}, method="POST")
    resp = urllib.request.urlopen(req, timeout=timeout)
    return json.loads(resp.read())["choices"][0]["message"]["content"]


def _call_llm(messages):
    c = _cfg()
    # Tier 1: Pro
    if c["cloud_key"]:
        try:
            r = _ollama_chat(c["cloud_model"], messages, c["cloud_key"], c["cloud_url"], c["timeout"])
            if r:
                log.info("[BRAIN] Cloud OK (%s)", c["cloud_model"])
                return r
        except Exception as e:
            log.debug("[BRAIN] Cloud gagal: %s", e)
        # Tier 2: Fast
        try:
            r = _ollama_chat(c["cloud_fast"], messages, c["cloud_key"], c["cloud_url"], c["timeout"])
            if r:
                log.info("[BRAIN] Cloud-fast OK (%s)", c["cloud_fast"])
                return r
        except Exception as e:
            log.debug("[BRAIN] Cloud-fast gagal: %s", e)
    # Tier 3: Local
    try:
        r = _local_chat(messages, c["local_url"], c["local_timeout"])
        if r:
            log.info("[BRAIN] Local OK (Qwen 2.5B)")
            return r
    except Exception as e:
        log.debug("[BRAIN] Local gagal: %s", e)
    return None


def _parse_json(text):
    clean = text.strip()
    if clean.startswith("```"):
        clean = clean.split("\n", 1)[1] if "\n" in clean else clean[3:]
    if clean.endswith("```"):
        clean = clean[:-3]
    try:
        return json.loads(clean.strip())
    except json.JSONDecodeError:
        return None


def decide(context: dict) -> dict | None:
    """
    LLM membuat keputusan trading LENGKAP.

    Args:
        context: {
            "equity": float,
            "positions": [{"pair", "pnl_pct", "hold_min", "entry_price", "current_price", "sl", "tp"}],
            "market": [{"pair", "price", "change_24h", "volume", "rsi", "atr_pct"}],
            "news_summary": str,
            "fng": {"fng_value", "fng_label"},
        }

    Returns:
        {
            "entries": [{"pair", "confidence", "sl_pct", "tp_pct", "reason"}],
            "exits": [{"pair", "action", "reason"}],
            "holds": [{"pair", "reason"}],
            "analysis": str
        }
    """
    global _cache, _cache_ts
    now = time.time()
    c = _cfg()
    if _cache and (now - _cache_ts) < c["cache_ttl"]:
        return _cache

    equity = context.get("equity", 0)
    positions = context.get("positions", [])
    market = context.get("market", [])
    news = context.get("news_summary", "")
    fng = context.get("fng", {})

    # Format posisi
    pos_lines = []
    for p in positions:
        pos_lines.append("- %s: entry=%.6f current=%.6f pnl=%.2f%% hold=%dmin SL=%.6f TP=%.6f" % (
            p.get("pair"), p.get("entry_price", 0), p.get("current_price", 0),
            p.get("pnl_pct", 0), p.get("hold_min", 0), p.get("sl", 0), p.get("tp", 0)))
    pos_text = "\n".join(pos_lines) if pos_lines else "(tidak ada posisi terbuka)"

    # Format market (top 20 by volume)
    mkt_lines = []
    for m in market[:20]:
        mkt_lines.append("- %s: $%.6f 24h=%.2f%% vol=%.0f RSI=%.1f ATR=%.2f%%" % (
            m.get("pair"), m.get("price", 0), m.get("change_24h", 0),
            m.get("volume", 0), m.get("rsi", 50), m.get("atr_pct", 0)))
    mkt_text = "\n".join(mkt_lines) if mkt_lines else "(tidak ada data pasar)"

    _mem = get_memory_summary()

    system = """Kamu adalah trader crypto profesional. Analisa pasar dan buat keputusan trading.

ATURAN KETAT:
1. Hanya ENTRY kalau ada SINYAL KUAT (RSI<30 oversold + volume naik + trend support)
2. Hanya EXIT kalau posisi sudah profit cukup ATAU rugi melewati SL
3. HOLD kalau posisi masih dalam toleransi
4. JANGAN entry kalau sudah 8 posisi penuh
5. SELALU tentukan SL (1-8%) dan TP (2-16%) untuk entry baru
6. Pertimbangkan FNG: kalau Extreme Greed (>75) = hati-hati, kalau Extreme Fear (<25) = peluang beli

Jawab HANYA dengan JSON valid, tanpa markdown.\n\nPENGALAMAN TRADING:\n""" + _mem

    prompt = """DATA PASAR:
- Equity: $%.2f
- Fear & Greed: %s (%s)
- Berita: %s

POSISI TERBUKA (%d):
%s

PASAR (top 20 volume):
%s

Buat keputusan. Format JSON:
{
  "entries": [{"pair":"X/USDT","confidence":0.7,"sl_pct":3.0,"tp_pct":6.0,"reason":"..."}],
  "exits": [{"pair":"Y/USDT","action":"EXIT","reason":"..."}],
  "holds": [{"pair":"Z/USDT","reason":"..."}],
  "analysis": "ringkasan analisa pasar dalam 1-2 kalimat"
}""" % (equity, fng.get("fng_value", "?"), fng.get("fng_label", "?"),
        news, len(positions), pos_text, mkt_text)

    raw = _call_llm([
        {"role": "system", "content": system},
        {"role": "user", "content": prompt},
    ])

    if not raw:
        return None

    parsed = _parse_json(raw)
    if not parsed:
        log.warning("[BRAIN] Parse gagal: %s", raw[:200])
        return None

    parsed["raw"] = raw
    _cache = parsed
    _cache_ts = now

    # Record keputusan untuk pembelajaran
    try:
        record_decision(parsed, context)
    except Exception:
        pass

    n_e = len(parsed.get("entries", []))
    n_x = len(parsed.get("exits", []))
    n_h = len(parsed.get("holds", []))
    log.info("[BRAIN] OK - entries=%d exits=%d holds=%d", n_e, n_x, n_h)
    return parsed


def invalidate_cache():
    global _cache, _cache_ts
    _cache = {}
    _cache_ts = 0.0


def is_available():
    c = _cfg()
    if c["cloud_key"]:
        try:
            req = urllib.request.Request(c["cloud_url"] + "/v1/models",
                                        headers={"Authorization": "Bearer " + c["cloud_key"]})
            urllib.request.urlopen(req, timeout=3)
            return True
        except Exception:
            pass
    try:
        health_url = c["local_url"].replace("/v1/chat/completions", "/health")
        urllib.request.urlopen(urllib.request.Request(health_url), timeout=3)
        return True
    except Exception:
        return False