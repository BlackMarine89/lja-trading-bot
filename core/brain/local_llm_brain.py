"""
LLM Brain — Bot panggil LLM langsung (Ollama Pro cloud + local fallback)
"""
import json, time, os, urllib.request, urllib.error, logging

log = logging.getLogger("local_llm_brain")

_cache = {}
_cache_ts = 0.0


def _cfg():
    return {
        "cloud_url": os.environ.get("OLLAMA_PRO_BASE_URL", "https://ollama.com"),
        "cloud_model": os.environ.get("OLLAMA_PRO_MODEL", "deepseek-v4-pro:0813"),
        "cloud_key": os.environ.get("OLLAMA_PRO_API_KEY", ""),
        "local_url": os.environ.get("LOCAL_LLM_URL", "http://localhost:8789/v1/chat/completions"),
        "local_timeout": int(os.environ.get("LOCAL_LLM_TIMEOUT", "5")),
        "timeout": int(os.environ.get("LOCAL_LLM_TIMEOUT", "15")),
        "cache_ttl": int(os.environ.get("LOCAL_LLM_CACHE_TTL", "30")),
    }


def _call_cloud(messages, max_tokens=500):
    c = _cfg()
    if not c["cloud_key"]:
        return None
    try:
        payload = json.dumps({
            "model": c["cloud_model"], "messages": messages,
            "stream": False, "options": {"temperature": 0.1},
        }).encode()
        req = urllib.request.Request(
            c["cloud_url"] + "/api/chat", data=payload,
            headers={"Authorization": "Bearer " + c["cloud_key"], "Content-Type": "application/json"},
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=c["timeout"])
        return json.loads(resp.read())["message"]["content"]
    except Exception as e:
        log.debug("[LOCAL_LLM] Cloud gagal: %s", e)
        return None


def _call_cloud_fast(messages, max_tokens=500):
    """Fallback cloud: gemma4:31b (995ms, lebih cepat)."""
    c = _cfg()
    if not c["cloud_key"]:
        return None
    try:
        payload = json.dumps({
            "model": "gemma4:31b", "messages": messages,
            "stream": False, "options": {"temperature": 0.1},
        }).encode()
        req = urllib.request.Request(
            c["cloud_url"] + "/api/chat", data=payload,
            headers={"Authorization": "Bearer " + c["cloud_key"], "Content-Type": "application/json"},
            method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=c["timeout"])
        return json.loads(resp.read())["message"]["content"]
    except Exception as e:
        log.debug("[LOCAL_LLM] Cloud fast gagal: %s", e)
        return None


def _call_local(messages, max_tokens=500):
    c = _cfg()
    try:
        payload = json.dumps({
            "messages": messages, "max_tokens": max_tokens, "temperature": 0.1,
        }).encode()
        req = urllib.request.Request(
            c["local_url"], data=payload,
            headers={"Content-Type": "application/json"}, method="POST",
        )
        resp = urllib.request.urlopen(req, timeout=c["local_timeout"])
        return json.loads(resp.read())["choices"][0]["message"]["content"]
    except Exception as e:
        log.debug("[LOCAL_LLM] Local gagal: %s", e)
        return None


def _call_llm(messages, max_tokens=500):
    # Tier 1: Ollama Pro (deepseek-v4-pro, paling cerdas)
    result = _call_cloud(messages, max_tokens)
    if result:
        log.info("[LOCAL_LLM] Cloud OK (%s)", _cfg()["cloud_model"])
        return result
    # Tier 2: Ollama Pro fast (gemma4:31b, 995ms)
    result = _call_cloud_fast(messages, max_tokens)
    if result:
        log.info("[LOCAL_LLM] Cloud-fast OK (gemma4:31b)")
        return result
    # Tier 3: Local (Qwen 2.5B, 90ms)
    result = _call_local(messages, max_tokens)
    if result:
        log.info("[LOCAL_LLM] Local OK (Qwen 2.5B)")
        return result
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


def ask_brain(context):
    global _cache, _cache_ts
    now = time.time()
    c = _cfg()
    if _cache and (now - _cache_ts) < c["cache_ttl"]:
        return _cache

    equity = context.get("equity", 0)
    positions = context.get("positions", [])
    candidates = context.get("candidates", [])
    news = context.get("news_summary", "")
    fng = context.get("fng", {})
    recent = context.get("recent_trades_summary", "")

    pos_text = ""
    for p in positions:
        pos_text += "- %s: pnl=%.2f%%, hold=%dmin\n" % (p.get("pair"), p.get("pnl_pct", 0), p.get("hold_min", 0))
    if not pos_text:
        pos_text = "(tidak ada posisi terbuka)\n"

    cand_text = ""
    for c_item in candidates[:5]:
        cand_text += "- %s: %s, conf=%s, SL=%s%%, TP=%s%%\n" % (
            c_item.get("pair"), c_item.get("strategy"), c_item.get("confidence"),
            c_item.get("sl_pct"), c_item.get("tp_pct"))
    if not cand_text:
        cand_text = "(tidak ada kandidat)\n"

    prompt = """Kamu adalah analis trading crypto. Buat keputusan trading.

KONDISI:
- Equity: $%.2f
- Fear & Greed: %s (%s)
- %s

POSISI TERBUKA:
%s

KANDIDAT ENTRY:
%s

RIWAYAT:
%s

Jawab HANYA dalam format JSON:
{"entries": [{"pair": "X/USDT", "action": "APPROVE", "confidence": 0.7, "note": "..."}],
  "exits": [{"pair": "Y/USDT", "action": "EXIT", "note": "..."}],
  "holds": [{"pair": "Z/USDT", "note": "..."}]}""" % (
        equity, fng.get("fng_value", "?"), fng.get("fng_label", "?"),
        news, pos_text, cand_text, recent)

    raw = _call_llm([
        {"role": "system", "content": "Kamu adalah trading analyst. Jawab HANYA dengan JSON valid."},
        {"role": "user", "content": prompt},
    ])

    if not raw:
        return None

    parsed = _parse_json(raw)
    if not parsed:
        log.warning("[LOCAL_LLM] Parse gagal: %s", raw[:200])
        return None

    parsed["raw"] = raw
    _cache = parsed
    _cache_ts = now
    log.info("[LOCAL_LLM] OK - entries=%d exits=%d holds=%d",
             len(parsed.get("entries", [])), len(parsed.get("exits", [])), len(parsed.get("holds", [])))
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
        req = urllib.request.Request(health_url)
        urllib.request.urlopen(req, timeout=3)
        return True
    except Exception:
        return False