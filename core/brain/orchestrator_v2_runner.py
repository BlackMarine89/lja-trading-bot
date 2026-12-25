"""Orchestrator V2 Runner (LEGACY, DINONAKTIFKAN 6 Okt 2026).

Digantikan oleh core/brain/orchestrator_worker.py + orchestrator_v2.evaluate_master_decision_v2, yang
memakai data bot nyata (runner ini mengirim market_data kosong sehingga penantang memveto semuanya) dan
tidak menggandakan panggilan. start_runner() kini tidak melakukan apa pun kecuali ORCH_V2_RUNNER_LEGACY=1."""
import json
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parent.parent.parent
_STATE_DIR = _REPO / "data" / "brain"
_STATE_FILE = _STATE_DIR / "orchestrator_v2_state.json"

# Interval antar pipeline run (detik)
RUN_INTERVAL_S = int(os.environ.get("ORCH_V2_INTERVAL_S", "300") or 300)  # 5 menit default

_runner_thread = None
_running = False


def _build_context_from_bot() -> dict:
    """Bangun context dari state bot saat ini (baca dari file)."""
    context = {
        "shortlist": [],
        "market_data": [],
        "open_pairs": set(),
        "news_items": [],
        "fng": {},
        "equity": 10000,
        "action_type": "entry",
    }
    
    # Baca shortlist dari orchestrator state file v1
    try:
        v1_file = _REPO / "data" / "brain" / "orchestrator_state.json"
        if v1_file.exists():
            state = json.loads(v1_file.read_text(encoding="utf-8"))
            context["shortlist"] = state.get("shortlist", [])[:10]
            # Baca open pairs dari holds di state
            holds = state.get("holds", [])
            for h in holds:
                pair = h.get("pair", "")
                if pair:
                    context["open_pairs"].add(pair)
    except Exception:
        pass
    
    # Baca open pairs dari trades.jsonl (trade terakhir per pair = posisi aktif)
    try:
        trades_file = _REPO / "data" / "trades.jsonl"
        if trades_file.exists():
            open_pairs = set()
            for line in open(trades_file, encoding="utf-8", errors="replace").readlines()[-100:]:
                try:
                    t = json.loads(line)
                    pair = t.get("pair", "")
                    # Trade tanpa exit = posisi masih terbuka
                    if pair and not t.get("exit_reason") and not t.get("closed_at"):
                        open_pairs.add(pair)
                except Exception:
                    pass
            if open_pairs:
                context["open_pairs"] = open_pairs
    except Exception:
        pass
    
    # Baca equity
    try:
        cap_file = _REPO / "data" / "capital.json"
        if cap_file.exists():
            cap = json.loads(cap_file.read_text(encoding="utf-8"))
            context["equity"] = float(cap.get("equity", cap.get("last_known_equity", 10000)))
    except Exception:
        pass
    
    # Baca FNG
    try:
        fng_file = _REPO / "data" / "analysis" / "fng_cache.json"
        if fng_file.exists():
            context["fng"] = json.loads(fng_file.read_text(encoding="utf-8"))
    except Exception:
        pass
    
    # Baca news
    try:
        news_file = _REPO / "data" / "ops" / "news_intelligence_items.jsonl"
        if news_file.exists():
            lines = open(news_file, encoding="utf-8", errors="replace").readlines()[-20:]
            for line in lines:
                try:
                    context["news_items"].append(json.loads(line))
                except Exception:
                    pass
    except Exception:
        pass
    
    return context


def _run_pipeline_once():
    """Jalankan pipeline v2 sekali dan tulis hasil ke state file."""
    try:
        from core.brain.orchestrator_v2 import run_pipeline_sync
        
        context = _build_context_from_bot()
        
        # Jangan skip kalau shortlist kosong — masih perlu hold review
        if not context.get("shortlist") and not context.get("open_pairs"):
            log.debug("[ORCH_V2_RUNNER] no shortlist and no positions, skip")
            return
        
        # Kalau ada posisi tapi shortlist kosong, set action_type ke hold
        if not context.get("shortlist") and context.get("open_pairs"):
            context["action_type"] = "hold"
            # Ambil market data untuk posisi terbuka
            context["shortlist"] = list(context["open_pairs"])
        
        t0 = time.time()
        result = run_pipeline_sync(context)
        elapsed_ms = int((time.time() - t0) * 1000)
        
        # Tulis ke state file (format sama dengan v1 supaya poll bisa baca)
        _STATE_DIR.mkdir(parents=True, exist_ok=True)
        state = {
            "ts": time.time(),
            "n_market": len(context.get("market_data", [])),
            "n_shortlist": len(context.get("shortlist", [])),
            "shortlist": context.get("shortlist", [])[:10],
            "shortlist_ditahan": False,
            "pipeline_ms": elapsed_ms,
            "sentiment": {"score": 0, "label": "NEUTRAL", "summary": ""},
            "risk_ok": not result.get("veto_triggered", False),
            "entries_diblokir": result.get("veto_triggered", False),
            "alasan_blokir": result.get("analysis", "")[:200] if result.get("veto_triggered") else "",
            "analysis": result.get("analysis", "")[:1200],
            "model": result.get("model", "Orchestrator V2"),
            "n_entries": len(result.get("entries", [])),
            "n_exits": len(result.get("exits", [])),
            "n_holds": len(result.get("holds", [])),
            "entries": result.get("entries", [])[:5],
            "exits": result.get("exits", [])[:5],
            "holds": result.get("holds", [])[:8],
            # V2 specific
            "v2_stages": {k: {"models": v.get("models_responded", 0),
                              "latency_ms": v.get("latency_ms", 0)}
                          for k, v in result.get("stages", {}).items()},
            "v2_veto": result.get("veto_triggered", False),
            "v2_audit_pass": result.get("audit_pass", True),
        }
        
        tmp = str(_STATE_FILE) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, default=str)
        os.replace(tmp, str(_STATE_FILE))
        
        log.info("[ORCH_V2_RUNNER] pipeline %dms, entries=%d exits=%d holds=%d, veto=%s",
                 elapsed_ms, len(result.get("entries", [])),
                 len(result.get("exits", [])), len(result.get("holds", [])),
                 result.get("veto_triggered", False))
        
    except Exception as e:
        log.error("[ORCH_V2_RUNNER] error: %s", e, exc_info=True)


def _runner_loop():
    """Loop background yang menjalankan pipeline secara periodik."""
    global _running
    _running = True
    log.info("[ORCH_V2_RUNNER] started, interval=%ds", RUN_INTERVAL_S)
    
    cycle = 0
    while _running:
        cycle += 1
        log.info("[ORCH_V2_RUNNER] cycle %d starting...", cycle)
        try:
            _run_pipeline_once()
            log.info("[ORCH_V2_RUNNER] cycle %d done", cycle)
        except Exception as e:
            log.error("[ORCH_V2_RUNNER] cycle %d error: %s", cycle, e, exc_info=True)
        
        # Sleep dengan cek _running setiap detik
        for _ in range(RUN_INTERVAL_S):
            if not _running:
                break
            time.sleep(1)
    
    log.info("[ORCH_V2_RUNNER] stopped after %d cycles", cycle)


def start_runner():
    """Start background runner thread (hanya bila ORCH_V2_RUNNER_LEGACY=1)."""
    global _runner_thread, _running
    if os.environ.get("ORCH_V2_RUNNER_LEGACY", "0").strip() not in ("1", "true", "yes"):
        log.info("[ORCH_V2_RUNNER] legacy runner dinonaktifkan (lihat orchestrator_worker)")
        return
    if _runner_thread and _runner_thread.is_alive():
        log.info("[ORCH_V2_RUNNER] already running")
        return
    
    _running = True
    _runner_thread = threading.Thread(target=_runner_loop, daemon=True, name="orch-v2-runner")
    _runner_thread.start()
    log.info("[ORCH_V2_RUNNER] thread started")


def stop_runner():
    """Stop background runner thread."""
    global _running
    _running = False
    log.info("[ORCH_V2_RUNNER] stopping...")


def is_running() -> bool:
    """Cek apakah runner sedang berjalan."""
    return _running and _runner_thread is not None and _runner_thread.is_alive()