"""
core/ai_journal/ai_journal_client.py
====================================
Klien HTTP untuk backbone LLM. Satu tujuan: kirim prompt, terima JSON.

INVARIAN:
  1. TIDAK PERNAH raise ke pemanggil. Semua galat -> return None.
  2. TIDAK PERNAH menulis ke stop_loss / signal / posisi.
  3. TIDAK PERNAH mencatat kredensial ke log.
  4. Circuit breaker: setelah N galat berturut-turut, berhenti mencoba
     sampai jendela cooldown lewat. (Fail-open: pemanggil lanjut saja.)
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

try:
    import requests  # type: ignore
except Exception:  # pragma: no cover
    requests = None  # type: ignore


# ── Parser JSON yang tahan banting ────────────────────────────────────
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def extract_json(text: str) -> Optional[dict]:
    """
    Ambil dict JSON dari output LLM. Tangani tiga bentuk umum:
      - JSON polos
      - JSON di dalam ```json ... ```
      - JSON dengan teks pengantar/penutup
    Return None kalau tidak ketemu.
    """
    if not text:
        return None
    raw = text.strip()

    # 1) fenced block
    m = _FENCE_RE.search(raw)
    if m:
        raw = m.group(1).strip()

    # 2) langsung
    try:
        val = json.loads(raw)
        return val if isinstance(val, dict) else None
    except Exception:
        pass

    # 3) ambil objek pertama yang seimbang
    start = raw.find("{")
    if start < 0:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)):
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
                    val = json.loads(raw[start : i + 1])
                    return val if isinstance(val, dict) else None
                except Exception:
                    return None
    return None


class LLMClient:
    """
    Klien minimalis. Tidak peduli SDK; pakai HTTP langsung supaya perilakunya
    bisa diaudit baris per baris.
    """

    def __init__(self, cfg) -> None:
        self.cfg = cfg
        self._consecutive_errors = 0
        self._cooldown_until = 0.0

    # ── circuit breaker ───────────────────────────────────────────────
    def is_circuit_open(self) -> bool:
        return time.time() < self._cooldown_until

    def _on_error(self, reason: str) -> None:
        self._consecutive_errors += 1
        log.warning("ai_journal client error #%s: %s", self._consecutive_errors, reason)
        if self._consecutive_errors >= max(1, int(self.cfg.max_consecutive_errors)):
            cd = float(self.cfg.backoff_base_s) * (2 ** min(self._consecutive_errors, 6))
            self._cooldown_until = time.time() + cd
            log.warning("ai_journal circuit OPEN for %.0fs", cd)

    def _on_success(self) -> None:
        self._consecutive_errors = 0
        self._cooldown_until = 0.0

    # ── panggilan utama ───────────────────────────────────────────────
    def ask_json(self, system: str, user: str) -> Optional[dict]:
        """
        Kirim prompt, kembalikan dict atau None. TIDAK PERNAH raise.
        """
        if requests is None:
            return None
        if self.is_circuit_open():
            return None

        key = self.cfg.api_key()
        if not key:
            log.debug("ai_journal: tidak ada API key, dilewati")
            return None

        url = self.cfg.base_url.rstrip("/") + "/v1/messages"
        headers = {
            "content-type": "application/json",
            "x-api-key": key,
            "anthropic-version": self.cfg.api_version,
        }
        payload: dict[str, Any] = {
            "model": self.cfg.model,
            "max_tokens": int(self.cfg.max_tokens),
            "temperature": float(self.cfg.temperature),
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }

        try:
            resp = requests.post(
                url, headers=headers, json=payload, timeout=float(self.cfg.timeout_s)
            )
        except Exception as exc:
            self._on_error(f"network:{type(exc).__name__}")
            return None

        if resp.status_code != 200:
            # Jangan pernah catat body penuh (bisa memuat informasi sensitif)
            self._on_error(f"http_{resp.status_code}")
            return None

        try:
            data = resp.json()
        except Exception:
            self._on_error("bad_response_json")
            return None

        text = ""
        try:
            for block in data.get("content", []) or []:
                if block.get("type") == "text":
                    text += block.get("text", "")
        except Exception:
            self._on_error("bad_content_shape")
            return None

        parsed = extract_json(text)
        if parsed is None:
            self._on_error("unparseable_llm_json")
            return None

        self._on_success()
        return parsed

    def healthcheck(self) -> dict:
        """
        Uji koneksi: hidup atau tidak, dan apakah JSON valid.
        Dipakai oleh CLI doctor. Tidak menyentuh jurnal.
        """
        probe_system = (
            "You are a JSON-only responder. Reply with exactly one JSON object, "
            "no prose, no markdown fences."
        )
        probe_user = (
            'Return this JSON: {"ok": true, "echo": "ping", "n": 7}'
        )
        t0 = time.time()
        out = self.ask_json(probe_system, probe_user)
        dt = time.time() - t0
        return {
            "reachable": out is not None,
            "latency_s": round(dt, 3),
            "json_ok": bool(out and out.get("ok") is True),
            "sample": out,
            "circuit_open": self.is_circuit_open(),
            "model": self.cfg.model,
            "base_url": self.cfg.base_url,
            "has_api_key": bool(self.cfg.api_key()),
        }
