"""
core/experiments/llm_lane_ask.py
================================
Implementasi _ask_llm() untuk core/experiments/llm_lane.py.

Memenuhi kontrak laporan/06_integrasi_catatan/LLM_LANE_CONTRACT.md:
  1. Timeout keras        -> lewat batas, kembalikan None
  2. Tidak melempar       -> tangkap semuanya, kembalikan None
  3. Tidak import terlarang (execution.py, main.py, core.risk, core.execution)
  4. Kredensial dari ENV saja, tidak pernah di-log

RANCANGAN — kenapa konteksnya begini:

  Rule engine sudah diuji banyak hipotesis atas fitur teknikal turunan
  harga; 0 lolos. Kalau LLM menerima fitur yang sama, hasilnya kemungkinan
  sama. Karena itu konteks di sini membawa informasi yang PUNYA tapi TIDAK
  DIKIRIM ke pengambil keputusan:

    - agregat berita (macro risk, institutional flow, narrative momentum,
      sector heatmap)  -> dari news_cache, sudah teragregasi
    - headline berita terbaru (10 terakhir, ~203 token)
    - stres pasar (klasifikasi Greed/Fear + skor)
    - memori pair (expectancy historis per pair)
    - konteks lintas-aset (btc_bias, regime, breadth)

  Satu panggilan per kandidat (anggaran 40/hari mengikat).

Semua pembacaan file memakai tail-read (0,3 ms terukur) supaya tidak
menyentuh timeout.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# ── batas ────────────────────────────────────────────────────────────
_TIMEOUT_S = float(os.getenv("LLM_LANE_TIMEOUT_S", "20") or 20)
_MAX_HEADLINES = int(os.getenv("LLM_LANE_MAX_HEADLINES", "10") or 10)
_TAIL_BYTES = int(os.getenv("LLM_LANE_NEWS_TAIL_BYTES", "400000") or 400000)

_REPO = Path(__file__).resolve().parents[2]
_NEWS_ITEMS = _REPO / "data" / "ops" / "news_intelligence_items.jsonl"
_DECISIONS = _REPO / "data" / "experiments" / "llm_lane_decisions.jsonl"

# ── prompt ───────────────────────────────────────────────────────────
_SYSTEM = """You are a discretionary crypto trader making ONE decision: open a \
long position in this pair now, or skip it.

Context is deliberately broader than what a rules-based bot uses: news flow, \
market stress, institutional positioning, narrative heat, and this pair's own \
history. Weigh them. The technical scores shown have already been tested and \
found non-predictive on their own — do not anchor on them.

Reply with EXACTLY ONE JSON object, no prose, no markdown fences:

{
  "action": "enter" | "skip",
  "confidence": <float 0.0-1.0>,
  "stop_pct": <float>,
  "target_pct": <float>,
  "reason": "<max 200 chars>"
}

Rules:
- "confidence" is your calibrated belief THIS trade wins. Use the full range.
  A score you give 0.9 should win far more often than one you give 0.5.
- "skip" is a valid and expected answer. If the setup is mediocre, skip it.
  There is no penalty for skipping and no reward for entering.
- stop_pct 0.005-0.10, target_pct 0.005-0.30. They are clamped downstream.
- If the context is genuinely uninformative, reply action="skip" with a
  low confidence and say so in "reason". Do not invent conviction."""


def _read_news_headlines(limit: int) -> list[dict]:
    """Baca N headline terbaru dengan tail-read. Return [] kalau gagal."""
    try:
        if not _NEWS_ITEMS.exists():
            return []
        size = _NEWS_ITEMS.stat().st_size
        block = min(size, _TAIL_BYTES)
        with _NEWS_ITEMS.open("rb") as fh:
            fh.seek(size - block)
            raw = fh.read().decode("utf-8", errors="replace")
        lines = raw.splitlines()
        if block < size and lines:
            lines = lines[1:]  # baris pertama mungkin terpotong
        recs = []
        for ln in lines:
            ln = ln.strip()
            if not ln:
                continue
            try:
                recs.append(json.loads(ln))
            except Exception:
                continue
        recs.sort(key=lambda d: -float(d.get("collected_at") or d.get("ts") or 0))
        out = []
        for r in recs[:limit]:
            out.append({
                "title": str(r.get("title") or "")[:140],
                "sentiment": str(r.get("sentiment") or ""),
                "impact": str(r.get("impact") or ""),
                "sectors": list(r.get("sectors") or [])[:3],
                "tier": str(r.get("source_tier") or ""),
            })
        return out
    except Exception:
        log.debug("[LLM_LANE] baca headline gagal", exc_info=True)
        return []


def _read_news_aggregate() -> dict:
    """Ambil agregat dari news_cache (sudah dihitung bot). {} kalau gagal."""
    try:
        from core.news_intelligence import news_cache

        st = news_cache.load_state()
        if not isinstance(st, dict):
            return {}
        out = {}
        br = st.get("brief")
        if isinstance(br, dict):
            out["brief"] = {
                "macro": br.get("macro"),
                "institutional_flow": br.get("institutional_flow"),
                "strongest_sector": br.get("strongest_sector"),
                "weakest_sector": br.get("weakest_sector"),
            }
        for k in ("macro_risk", "institutional_flow", "narrative_momentum"):
            v = st.get(k)
            if isinstance(v, dict):
                out[k] = {kk: v[kk] for kk in list(v)[:6]}
            elif v is not None:
                out[k] = v
        sh = st.get("sector_scores")
        if isinstance(sh, dict):
            top = sorted(sh.items(), key=lambda x: -float(x[1] or 0))[:5]
            out["sector_scores_top5"] = {k: round(float(v or 0), 3) for k, v in top}
        return out
    except Exception:
        log.debug("[LLM_LANE] news_cache gagal", exc_info=True)
        return {}


def _build_payload(features: dict) -> dict:
    """
    Rakit payload untuk model. `features` SUDAH disaring _scrub() pemanggil.
    Kita hanya menambah konteks eksternal di sini.
    """
    payload: dict[str, Any] = {}

    # 1. apa pun yang pemanggil kirim (sudah bersih)
    for k, v in (features or {}).items():
        if isinstance(v, (int, float, str, bool)) or v is None:
            payload[k] = v
    payload["pair"] = features.get("pair")

    # 2. agregat berita
    agg = _read_news_aggregate()
    if agg:
        payload["news_aggregate"] = agg

    # 3. headline terbaru
    heads = _read_news_headlines(_MAX_HEADLINES)
    if heads:
        payload["recent_headlines"] = heads

    # 4. waktu (model perlu tahu "sekarang")
    payload["utc_now"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

    return payload


def _get_api_key() -> str:
    """Kredensial dari ENV saja. Tidak pernah di-log."""
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_API_KEY"):
        v = os.getenv(name, "")
        if v and str(v).strip():
            return str(v).strip()
    return ""


def _ask_llm_impl(features: dict[str, Any]) -> dict[str, Any] | None:
    """
    Panggilan LLM sesungguhnya. Timeout keras, tidak melempar.
    """
    key = _get_api_key()
    if not key:
        return None

    base = (os.getenv("LLM_LANE_BASE_URL", "") or "").strip() or \
        "https://api.anthropic.com"
    model = (os.getenv("LLM_LANE_MODEL", "") or "").strip() or \
        os.getenv("LLM_LANE_MODEL_NAME", "claude-sonnet-5")
    api_version = (os.getenv("LLM_LANE_API_VERSION", "") or "").strip() or \
        "2023-06-01"

    payload = _build_payload(features)
    user_msg = (
        "Decide on this candidate. Context is JSON:\n\n"
        + json.dumps(payload, ensure_ascii=False, default=str, indent=1)
        + "\n\nReply with the JSON object now."
    )

    try:
        import requests
    except Exception:
        return None

    url = base.rstrip("/") + "/v1/messages"
    headers = {
        "content-type": "application/json",
        "x-api-key": key,
        "anthropic-version": api_version,
    }
    body = {
        "model": model,
        "max_tokens": 500,
        "temperature": 0.0,
        "system": _SYSTEM,
        "messages": [{"role": "user", "content": user_msg}],
    }

    try:
        resp = requests.post(url, headers=headers, json=body,
                             timeout=float(_TIMEOUT_S))
    except Exception as exc:
        log.debug("[LLM_LANE] request gagal: %s", type(exc).__name__)
        return None

    if resp.status_code != 200:
        log.debug("[LLM_LANE] http %s", resp.status_code)
        return None

    try:
        data = resp.json()
    except Exception:
        return None

    text = ""
    try:
        for blk in data.get("content", []) or []:
            if blk.get("type") == "text":
                text += blk.get("text", "")
    except Exception:
        return None

    return _parse_verdict(text)


def _parse_verdict(text: str) -> dict[str, Any] | None:
    """Parse output model jadi verdict. Ketat tapi toleran terhadap fence."""
    if not text:
        return None
    raw = text.strip()
    # buang markdown fence kalau ada
    if raw.startswith("```"):
        parts = raw.split("```")
        if len(parts) >= 2:
            raw = parts[1]
            if raw.lower().startswith("json"):
                raw = raw[4:]
            raw = raw.strip()

    obj = None
    try:
        obj = json.loads(raw)
    except Exception:
        # ambil objek pertama yang seimbang
        s = raw.find("{")
        if s >= 0:
            depth = 0
            in_str = False
            esc = False
            for i in range(s, len(raw)):
                ch = raw[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(raw[s:i + 1])
                        except Exception:
                            obj = None
                        break

    if not isinstance(obj, dict):
        return None

    action = str(obj.get("action") or "").strip().lower()
    if action not in ("enter", "skip"):
        return None

    def _clamp(v, lo, hi):
        try:
            f = float(v)
        except Exception:
            return None
        if f != f:
            return None
        return max(lo, min(hi, f))

    conf = _clamp(obj.get("confidence"), 0.0, 1.0)
    stop = _clamp(obj.get("stop_pct"), 0.005, 0.10)
    targ = _clamp(obj.get("target_pct"), 0.005, 0.30)

    if action == "enter":
        if conf is None or stop is None or targ is None:
            return None          # enter tanpa angka lengkap = tidak sah
        return {
            "action": "enter",
            "confidence": round(conf, 4),
            "stop_pct": round(stop, 5),
            "target_pct": round(targ, 5),
            "reason": str(obj.get("reason") or "")[:200],
        }

    return {
        "action": "skip",
        "confidence": round(conf, 4) if conf is not None else 0.0,
        "stop_pct": 0.0,
        "target_pct": 0.0,
        "reason": str(obj.get("reason") or "")[:200],
    }


# ── titik masuk yang dipanggil llm_lane ──────────────────────────────
def ask_llm(features: dict[str, Any]) -> dict[str, Any] | None:
    """
    Dibungkus try/except menyeluruh. TIDAK PERNAH melempar.
    Kalau apa pun gagal -> None, dan jalur LLM melewatkan kandidat.
    """
    try:
        return _ask_llm_impl(features)
    except Exception as exc:
        log.debug("[LLM_LANE] ask_llm gagal: %s", type(exc).__name__)
        return None


# ── diagnosa (dipakai skrip uji, bukan jalur produksi) ───────────────
def dry_run(features: dict[str, Any]) -> dict[str, Any]:
    """Rakit payload TANPA memanggil LLM. Untuk memeriksa apa yang dikirim."""
    try:
        payload = _build_payload(features)
        return {
            "ok": True,
            "payload": payload,
            "payload_chars": len(json.dumps(payload, default=str)),
            "est_tokens": len(json.dumps(payload, default=str)) // 4,
            "has_api_key": bool(_get_api_key()),
            "timeout_s": _TIMEOUT_S,
            "model": os.getenv("LLM_LANE_MODEL", "claude-sonnet-5"),
        }
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
