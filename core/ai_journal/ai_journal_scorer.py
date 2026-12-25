"""
core/ai_journal/ai_journal_scorer.py
====================================
Rakit prompt, panggil LLM, kembalikan SKOR.

INVARIAN YANG DIPAKSA DI SINI:
  1. Fungsi publik HANYA mengembalikan dict skor. Tidak ada yang bisa
     mengubah signal/qty/SL/TP. Tidak ada jalur balik ke keputusan.
  2. Semua panggilan LLM berjalan di THREAD TERPISAH. Tidak ada panggilan
     jaringan di jalur siklus utama bot.
  3. Gagal -> return None. Pemanggil lanjut. Tidak pernah menahan entry.

Skema output yang diminta ke LLM (JSON ketat):
  {
    "score": <0.0-1.0>,          # keyakinan arah setup ini menguntungkan
    "confidence": <0.0-1.0>,     # seberapa yakin AI atas skornya sendiri
    "reason": "<kalimat pendek, maks 240 char>",
    "red_flags": ["...", ...]    # maks 4 item, boleh kosong
  }
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any, Optional

log = logging.getLogger(__name__)

# ── Prompt ────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """You are a trading setup analyst producing a calibrated score \
for a systematic crypto bot. You are NOT making the decision. Your score will \
be recorded and evaluated later against real outcomes. Being well-calibrated \
matters far more than being confident.

Reply with EXACTLY ONE JSON object and nothing else. No prose, no markdown.

Schema:
{
  "score": <float 0.0 to 1.0>,
  "confidence": <float 0.0 to 1.0>,
  "reason": "<one short sentence, max 240 chars>",
  "red_flags": ["<max 4 short strings, may be empty>"]
}

Interpretation of "score": the probability-like judgement that this setup, \
taken as-is with the given stop and target, will resolve profitably BEFORE \
the stop is hit. 0.5 = coin flip. Use the FULL range; do not cluster near 0.6.

Rules:
- If the provided information is insufficient to judge, set a low "confidence" \
and score near 0.5. Do not invent facts.
- Do not suggest alternative entries, position sizes, or stop levels. Those \
are not yours to change.
- Output JSON only. Any extra text makes the response unusable."""


def _fmt(x: Any, nd: int = 4) -> str:
    if x is None:
        return "n/a"
    try:
        return f"{float(x):.{nd}f}"
    except Exception:
        return str(x)


def build_features_block(features: dict) -> str:
    """Rakit blok fitur pre-entry secara stabil (urut alfabetis)."""
    if not features:
        return "(no features provided)"
    lines = []
    for k in sorted(features.keys()):
        v = features[k]
        if isinstance(v, float):
            lines.append(f"- {k}: {_fmt(v)}")
        elif isinstance(v, (int, str, bool)) or v is None:
            lines.append(f"- {k}: {v}")
        else:
            lines.append(f"- {k}: {str(v)[:120]}")
    return "\n".join(lines)


def build_user_prompt(
    *, pair: str, direction: str, features: dict, bot_scores: dict,
    entry: Any, sl: Any, tp: Any, strategy_name: str, regime: str,
) -> str:
    rr = "n/a"
    try:
        e, s, t = float(entry), float(sl), float(tp)
        risk = abs(e - s)
        reward = abs(t - e)
        if risk > 0:
            rr = f"{reward / risk:.2f}"
    except Exception:
        pass

    return f"""Evaluate this candidate trade setup.

PAIR: {pair}
DIRECTION: {direction or "n/a"}
STRATEGY: {strategy_name or "n/a"}
REGIME: {regime or "n/a"}

PRICE LEVELS
- entry: {_fmt(entry, 6)}
- stop loss: {_fmt(sl, 6)}
- take profit: {_fmt(tp, 6)}
- reward:risk ratio: {rr}

PRE-ENTRY FEATURES
{build_features_block(features)}

EXISTING BOT SCORES (informational only; these have NOT been shown to be \
predictive, so do not anchor on them)
{build_features_block(bot_scores)}

Return the JSON object now."""


class AIScorer:
    """
    Skorer. Semua panggilan jaringan terjadi di worker thread.
    submit() tidak pernah memblokir; hasil diambil lewat poll_result().
    """

    def __init__(self, cfg, client) -> None:
        self.cfg = cfg
        self.client = client
        self._q: "queue.Queue[tuple[str, str, str]]" = queue.Queue(maxsize=256)
        self._results: dict[str, dict] = {}
        self._results_lock = threading.Lock()
        self._stop = threading.Event()
        self._worker: Optional[threading.Thread] = None
        self._counters = {
            "submitted": 0,
            "completed": 0,
            "failed": 0,
            "dropped_queue_full": 0,
        }

    # ── worker ────────────────────────────────────────────────────────
    def start(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(
            target=self._run, name="ai_journal_worker", daemon=True
        )
        self._worker.start()
        log.info("ai_journal worker started")

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        w = self._worker
        if w and w.is_alive():
            w.join(timeout=timeout)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                cid, system, user = self._q.get(timeout=1.0)
            except queue.Empty:
                continue
            try:
                out = self.client.ask_json(system, user)
                if out is None:
                    with self._results_lock:
                        self._counters["failed"] += 1
                        self._results[cid] = {"ok": False, "ts": time.time()}
                else:
                    norm = self._normalize(out)
                    with self._results_lock:
                        self._counters["completed"] += 1
                        self._results[cid] = {"ok": True, "ts": time.time(), **norm}
            except Exception as exc:
                log.debug("ai_journal worker exc: %s", type(exc).__name__)
                with self._results_lock:
                    self._counters["failed"] += 1
                    self._results[cid] = {"ok": False, "ts": time.time()}
            finally:
                try:
                    self._q.task_done()
                except Exception:
                    pass

    @staticmethod
    def _normalize(out: dict) -> dict:
        """Paksa skema. Nilai di luar rentang dipotong, bukan ditolak."""
        def _clamp01(v):
            try:
                f = float(v)
            except Exception:
                return None
            if f != f:  # NaN
                return None
            return max(0.0, min(1.0, f))

        flags = out.get("red_flags") or []
        if isinstance(flags, str):
            flags = [flags]
        flags = [str(x)[:80] for x in list(flags)[:4]]

        return {
            "score": _clamp01(out.get("score")),
            "confidence": _clamp01(out.get("confidence")),
            "reason": str(out.get("reason", ""))[:240],
            "red_flags": flags,
        }

    # ── API publik ────────────────────────────────────────────────────
    def submit(self, candidate_id: str, system: str, user: str) -> bool:
        """
        Antrikan permintaan skor. TIDAK memblokir. Return False kalau antrian
        penuh (bot tetap lanjut; ini bukan jalur kritis).
        """
        try:
            self._q.put_nowait((candidate_id, system, user))
        except queue.Full:
            self._counters["dropped_queue_full"] += 1
            return False
        self._counters["submitted"] += 1
        return True

    def poll_result(self, candidate_id: str) -> Optional[dict]:
        """Ambil hasil kalau sudah siap. Menghapusnya dari memori."""
        with self._results_lock:
            return self._results.pop(candidate_id, None)

    def collect_ready(self, max_items: int = 50) -> dict[str, dict]:
        """Ambil semua hasil yang siap sekaligus (untuk flush ke jurnal)."""
        with self._results_lock:
            if not self._results:
                return {}
            keys = list(self._results.keys())[:max_items]
            return {k: self._results.pop(k) for k in keys}

    def counters(self) -> dict:
        with self._results_lock:
            return {
                **dict(self._counters),
                "pending_results": len(self._results),
                "queue_size": self._q.qsize(),
                "circuit_open": self.client.is_circuit_open(),
                "worker_alive": bool(self._worker and self._worker.is_alive()),
            }

    def build_prompt(self, **kw) -> tuple[str, str]:
        """Helper: kembalikan (system, user)."""
        return SYSTEM_PROMPT, build_user_prompt(**kw)
