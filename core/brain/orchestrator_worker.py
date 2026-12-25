"""
Orchestrator Worker — menjalankan keputusan Master (V2, cadangan V1) di THREAD LATAR.

Latar belakang (6 Okt 2026): panggilan master berjalan inline di loop utama dan menahan siklus
8–50 detik (pipeline V2 bisa lebih lama). Sekarang main.py hanya MENGIRIM konteks (submit) lalu
lanjut; hasil ditulis ke orchestrator_state.json oleh run_orchestrator dan dibaca orchestrator_poll
pada siklus berikutnya. Jadwal (cooldown exit/entry) tetap diputuskan main.py.

  * satu pekerjaan sekaligus (submit saat sibuk ditolak, tidak mengantre)
  * konteks di-deepcopy (loop utama terus mengubah dict aslinya)
  * pekerjaan tersangkut > ORCH_WORKER_HARD_S dianggap hilang (slot dibebaskan)
  * memori keputusan dicatat di sini, sekali per keputusan nyata (bukan tiap siklus)
"""
from __future__ import annotations

import copy
import logging
import os
import threading
import time

log = logging.getLogger("orch_worker")

HARD_S = float(os.environ.get("ORCH_WORKER_HARD_S", "420") or 420)
HARD_S_HOLD = float(os.environ.get("ORCH_WORKER_HARD_S_HOLD", "240") or 240)   # hold ringan: slot macet dibebaskan lebih cepat


def _hard(jalur: str) -> float:
    return HARD_S_HOLD if jalur == "hold" else HARD_S

JALUR = ("entry", "hold")      # dua jalur terpisah: entry (pipeline penuh) dan hold (tinjau posisi, ringan)
_lock = threading.Lock()
_states = {j: {"busy": False, "started": 0.0, "gen": 0, "last_done": 0.0, "last_ms": 0, "last_error": "",
               "n_done": 0} for j in JALUR}


def status(jalur: str = "entry") -> dict:
    with _lock:
        s = dict(_states[jalur])
    s["busy"] = bool(s["busy"] and time.time() - s["started"] <= _hard(jalur))
    return s


def submit(ctx: dict, jalur: str = "entry") -> str:
    """'started' | 'busy' | 'error' | 'off'. Tidak pernah memblokir. Tiap jalur punya slot sendiri."""
    if os.environ.get("AI_MODE", "on").strip().lower() == "off":      # pengguna memilih tanpa AI
        return "off"
    _state = _states[jalur]
    try:                                    # scheduler kantor (rapat, pantry, usulan) dimulai bersama worker pertama
        from core.brain import v2_office
        v2_office.ensure_started()
    except Exception:
        pass
    with _lock:
        if _state["busy"] and time.time() - _state["started"] <= _hard(jalur):
            return "busy"
        if _state["busy"]:
            log.warning("[ORCH_WORKER/%s] pekerjaan >%.0fs dianggap hilang; slot dibebaskan", jalur, _hard(jalur))
        try:
            snap = copy.deepcopy(ctx)
            snap["_jalur"] = jalur
        except Exception:
            log.warning("[ORCH_WORKER] deepcopy konteks gagal", exc_info=True)
            return "error"
        _state["busy"], _state["started"], _state["gen"] = True, time.time(), _state["gen"] + 1
        gen = _state["gen"]
    threading.Thread(target=_run, args=(snap, gen, jalur), name="orch-worker-" + jalur, daemon=True).start()
    return "started"


def _invalidate_poll() -> None:
    try:
        from core.experiments import orchestrator_poll as op
        op._cache["ts"] = 0.0
        op._cache["data"] = None
    except Exception:
        pass


def _run(ctx: dict, gen: int, jalur: str = "entry") -> None:
    _state = _states[jalur]
    t0 = time.time()
    err = ""
    result = None
    try:
        from core.brain.orchestrator import decide
        result = decide(ctx) or {}
    except Exception as e:                                        # noqa: BLE001
        err = f"{type(e).__name__}: {str(e)[:100]}"
        log.error("[ORCH_WORKER] decide gagal", exc_info=True)
    ms = int((time.time() - t0) * 1000)
    with _lock:
        stale = gen != _state["gen"]
        if not stale:
            _state.update(busy=False, last_done=time.time(), last_ms=ms, last_error=err,
                          n_done=_state["n_done"] + 1)
    _invalidate_poll()
    if result is not None and not err and not stale:
        try:
            from core.brain.llm_memory import record_decision
            record_decision(result, {
                "equity": float(ctx.get("equity", 0) or 0),
                "positions": ctx.get("positions", []),
                "fng": ctx.get("fng", {}),
            })
        except Exception as e:                                    # noqa: BLE001
            log.info("[ORCH_WORKER] catat memori gagal: %s", str(e)[:80])
    log.info("[ORCH_WORKER/%s] selesai %dms%s | entries=%d exits=%d holds=%d", jalur, ms,
             (" ERROR " + err) if err else "",
             len((result or {}).get("entries", [])), len((result or {}).get("exits", [])),
             len((result or {}).get("holds", [])))
