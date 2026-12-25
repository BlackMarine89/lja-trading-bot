#!/usr/bin/env python3
"""
Standalone Jarvis dashboard server — ZERO exchange API.

Serves:
  /           — Layer D Internal Command Center (existing 16-tab dashboard)
  /intel/*    — Intelligence Platform (Layers A/B/C) — monetization layer
  /api/*      — Operational JSON APIs (unchanged)
  /api/dashboard/bundle — Multi-section JSON bundle (lazy tab polling)

Run:  python3 dashboard/server.py        → http://127.0.0.1:8600
Port: DASHBOARD_HTTP_PORT env (default 8600).
Bind: DASHBOARD_BIND_HOST env (default 127.0.0.1). Use 0.0.0.0 or "tailscale"
      for iPad/remote access via Tailscale (e.g. http://100.x.x.x:8600).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time


_V2_URUTAN_LAMA = [
    ("analis_pasar", 1, "Analis Pasar", "ANALIS_PASAR"),
    ("analis_konteks", 2, "Analis Konteks", "ANALIS_KONTEKS"),
    ("panel_posisi", "P", "Panel Posisi (exit/hold)", "PANEL_POSISI_ANALIS,PANEL_POSISI_PENANTANG,PANEL_POSISI_RISK"),
    ("penantang", 3, "Penantang (veto)", "PENANTANG"),
    ("risk_reviewer", 4, "Risk Reviewer", "RISK_REVIEWER"),
    ("juri", 5, "Juri", "JURI"),
    ("ketua", 6, "Ketua / Pemutus", "KETUA"),
    ("auditor", 7, "Pemeriksa Keputusan: Auditor + Pengawas (lokal)", "AUDITOR,PENGAWAS"),
]


class _UrutanLazy(list):
    """Urutan stage mengikuti struktur aktif orkestra (v3.1: juri diganti Keuangan, ada Staf Cadangan)."""
    def _hitung(self):
        try:
            from core.brain import orchestrator_v2 as _o
            v31 = getattr(_o, "STRUKTUR", "lama") == "v31"
        except Exception:
            v31 = False
        if not v31:
            return list(_V2_URUTAN_LAMA)
        out = []
        for k, no, label, attr in _V2_URUTAN_LAMA:
            if k == "juri":
                out.append(("keuangan", 5, "Keuangan (Direktur Keuangan, Komite Target, Bendahara, Akuntan)", "KEUANGAN,BENDAHARA,AKUNTAN"))
            else:
                out.append((k, no, "Direktur Risiko" if k == "risk_reviewer" else label, attr))
        out.append(("cadangan", "C", "Staf Cadangan (dinilai bayangan)", "CADANGAN"))
        return out

    def __iter__(self):
        return iter(self._hitung())


_V2_URUTAN = _UrutanLazy()


def _orch_state_terbaru():
    """(state, sumber) dari orchestrator_state.json (v1) atau orchestrator_v2_state.json (v2),
    mana yang lebih baru. 6 Okt 2026: runner V2 menulis ke berkas sendiri, jadi dashboard yang
    hanya membaca v1 menampilkan state basi."""
    bd = _REPO / "data" / "brain"
    cand = []
    for nama, sumber in (("orchestrator_v2_state.json", "v2"), ("orchestrator_state.json", "v1")):
        try:
            d = json.loads((bd / nama).read_text(encoding="utf-8"))
            cand.append((float(d.get("ts") or 0), sumber, d))
        except Exception:
            continue
    if not cand:
        return {}, None
    cand.sort(key=lambda x: x[0], reverse=True)
    return cand[0][2], cand[0][1]


def _orch_v2_state() -> dict:
    """State terakhir runner V2 (berkas terpisah), {} bila tidak ada."""
    try:
        return json.loads((_REPO / "data" / "brain" / "orchestrator_v2_state.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _orch_v2_tata_letak(state: dict) -> dict:
    """Susunan 7 stage (model yang dirancang) digabung hasil terakhir dari state. Hanya fakta dari
    konfigurasi modul dan state; tidak ada angka karangan."""
    try:
        from core.brain import orchestrator_v2 as _o2
    except Exception:
        _o2 = None
    ran = state.get("v2_stages") or {}
    stages = []
    for key, no, label, attr in _V2_URUTAN:
        cfg = []
        for _a in attr.split(","):
            _c = getattr(_o2, _a, None) if _o2 else None
            if isinstance(_c, dict):
                cfg.append(_c)
            elif isinstance(_c, list):
                cfg.extend(_c)
        models = [{"name": m.get("name"), "role": m.get("role"), "lokal": bool(m.get("local"))} for m in (cfg or [])]
        r = ran.get(key)
        stages.append({
            "stage": no, "key": key, "label": label, "models": models, "models_total": len(models),
            "dijalankan": r is not None, "merespons": (r or {}).get("models"),
            "dikirim": (r or {}).get("dikirim"), "latency_ms": (r or {}).get("latency_ms"),
        })
    return {"stages": stages}


def _orch_peringatan(state: dict, sumber) -> list:
    """Peringatan yang dapat dibuktikan dari isi state (bukan tebakan)."""
    w = []
    if not state:
        return ["Tidak ada state orkestra."]
    ran = state.get("v2_stages") or {}
    tr = state.get("v2_trace") or {}
    if not ran:
        w.append("Keputusan terakhir datang dari Master V1 (panel V2 tidak berjalan atau gagal total).")
        return w
    for key, no, label, _ in _V2_URUTAN:
        r = ran.get(key)
        if r is not None and int(r.get("dikirim") or 0) > 0 and int(r.get("models") or 0) == 0:
            w.append("Stage %s (%s): tidak ada model yang menjawab dengan benar." % (no, label))
    if tr.get("fallback"):
        w.append("Keputusan diambil oleh %s." % tr["fallback"])
    if tr.get("entry_diblokir_panel"):
        w.append("Entry ditutup pada siklus ini: %s." % tr["entry_diblokir_panel"])
    vp = tr.get("veto_pairs") or {}
    if vp:
        w.append("Veto penantang: %s." % ", ".join(sorted(vp)))
    for d in (tr.get("audit_dropped") or [])[:4]:
        w.append("Auditor membuang %s %s: %s." % (d.get("jenis"), d.get("pair"), d.get("alasan")))
    gagal = [m for m in (tr.get("per_model") or []) if not m.get("ok")]
    if gagal:
        w.append("%d dari %d panggilan model gagal/dibatalkan (lihat tabel model)." % (len(gagal), len(tr.get("per_model") or [])))
    if int(state.get("pipeline_ms") or 0) > 120000:
        w.append("Pipeline memakan %d detik." % (int(state["pipeline_ms"]) // 1000))
    return w


_LINECOUNT_CACHE: dict = {}
_LLM_TEAM_CACHE: dict = {"ts": 0.0, "body": None}


def _hitung_baris_cached(path) -> int:
    """Jumlah baris berkas, di-cache menurut (mtime, ukuran) supaya berkas puluhan MB
    tidak dibaca ulang tiap request panel."""
    try:
        st = os.stat(path)
    except OSError:
        return 0
    key = str(path)
    c = _LINECOUNT_CACHE.get(key)
    if c and c[0] == (st.st_mtime, st.st_size):
        return c[1]
    n = 0
    with open(path, "rb") as fh:
        for _ in fh:
            n += 1
    _LINECOUNT_CACHE[key] = ((st.st_mtime, st.st_size), n)
    return n


def _keputusan_master_hari_ini(path) -> int:
    """Jumlah keputusan Master sejak 00:00 lokal (membaca ekor berkas saja)."""
    try:
        size = os.path.getsize(path)
        awal = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
        n = 0
        with open(path, "rb") as fh:
            if size > 3_000_000:
                fh.seek(size - 3_000_000)
                fh.readline()
            for ln in fh:
                try:
                    if float(json.loads(ln).get("ts") or 0) >= awal:
                        n += 1
                except Exception:
                    continue
        return n
    except OSError:
        return 0


def _orch_batas_segar() -> tuple[float, float]:
    """(batas_basi_s, batas_tersedia_s) untuk state orchestrator.

    5 Okt 2026: batas lama tetap 300/600 detik, padahal Master dipanggil tiap
    LLM_EXIT_COOLDOWN_S (=600) ditambah durasi panggilan (sampai 30-50 dtk). Akibatnya
    dashboard menampilkan 'Cloud MATI / basi' hampir di setiap sela panggilan, seolah
    orkestra tidak bekerja. Batas kini diturunkan dari cooldown yang sebenarnya.
    """
    cd = None
    try:
        cd = float(os.environ.get("LLM_EXIT_COOLDOWN_S") or 0) or None
    except ValueError:
        cd = None
    if cd is None:
        try:
            for ln in open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"), encoding="utf-8"):
                if ln.startswith("LLM_EXIT_COOLDOWN_S="):
                    cd = float(ln.split("=", 1)[1].strip().strip('"').strip("'") or 0) or None
                    break
        except Exception:
            cd = None
    cd = cd or 600.0
    return cd + 180.0, 2 * cd + 120.0
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

_REPO = Path(__file__).resolve().parents[1]

# ── Tail CSV besar (2026-08-22) ──────────────────────────────────────────────
# equity_curve.csv tumbuh tanpa batas (402k baris / 13,6 MB pada Ags 2026) dan
# dulu dikirim utuh tiap request -> menu dashboard berat. Batas bisa diubah lewat
# DASHBOARD_CSV_MAX_ROWS; 0 = kirim utuh (perilaku lama).
_CSV_MAX_ROWS = int(os.getenv("DASHBOARD_CSV_MAX_ROWS", "4000") or 4000)


def _tail_csv_bytes(path: Path, max_rows: int | None = None) -> bytes:
    """Header + `max_rows` baris terakhir. Baca dari ekor, tidak memuat seluruh file."""
    limit = _CSV_MAX_ROWS if max_rows is None else max_rows
    if limit <= 0:
        return path.read_bytes()
    size = path.stat().st_size
    # perkiraan lebar baris ~64 byte; ambil margin 4x lalu potong presisi
    approx = min(size, max(65536, limit * 64 * 4))
    with path.open("rb") as fh:
        header = fh.readline()
        if size <= approx:
            body = fh.read()
        else:
            fh.seek(-approx, os.SEEK_END)
            fh.readline()  # buang baris pertama yang kemungkinan terpotong
            body = fh.read()
    lines = body.splitlines()
    if len(lines) > limit:
        lines = lines[-limit:]
    return header + b"\n".join(lines) + b"\n"
_DASH = Path(__file__).resolve().parent
_HTML = _DASH / "index.html"
_OFFICE_CHART_CACHE: dict = {}

# `python dashboard/server.py` prepends dashboard/ to sys.path, which shadows stdlib
# `platform` via dashboard/platform/ and breaks pandas/yfinance (market overview, etc.).
_dash = str(_DASH)
sys.path = [p for p in sys.path if p not in ("", _dash)]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
_platform_mod = sys.modules.get("platform")
if _platform_mod is not None and not hasattr(_platform_mod, "python_implementation"):
    del sys.modules["platform"]

# LaunchAgent may invoke framework Python while project deps live in .venv.
_venv_site = _REPO / ".venv" / "lib" / f"python{sys.version_info.major}.{sys.version_info.minor}" / "site-packages"
if _venv_site.is_dir() and str(_venv_site) not in sys.path:
    sys.path.insert(0, str(_venv_site))

from dashboard.data_bridge import (  # noqa: E402
    FILE_ROUTES,
    build_audit_snapshot,
    build_market_overview,
    build_bybit_rankings,
    build_cockpit,
    build_daily_summary,
    build_exit_analytics,
    build_phase1_audit,
    build_portfolio_intelligence,
    build_sector_rotation,
    build_trades_enriched,
    build_exit_enriched,
    build_exit_experiment_dashboard,
    build_forensic_hub,
    build_hard_stop_forensic,
    build_sector_commander_panel,
    build_market_conviction_panel,
    build_entry_quality_panel,
    build_cross_sectional_alpha_panel,
    build_protection_market,
    build_scanner_snapshot,
    build_shadow_summary,
    build_state_enriched,
    build_trade_history,
    build_trade_history_csv,
    ensure_logo_cache,
    fetch_token_icon_bytes,
    _read_json as _bridge_read_json,
)
from dashboard.snapshot_cache import (  # noqa: E402
    load_snapshot,
    maybe_refresh_snapshot,
    resolve_cockpit,
    resolve_state,
    runtime_is_dashboard_ready,
)

_STATIC = Path(__file__).resolve().parent / "static"

_PORT = int(os.getenv("DASHBOARD_HTTP_PORT", "8600") or 8600)


def _resolve_bind_host() -> str:
    """
    Resolusi alamat bind.

    GAGAL-TERTUTUP (diubah 2026-09-16). Sebelumnya, bila `tailscale ip -4`
    gagal — Tailscale mati, sedang update, atau sesi logout — kode ini bind ke
    0.0.0.0, yang membuka dashboard ke SETIAP jaringan yang sedang dipakai
    laptop, termasuk WiFi publik. Itu kebalikan dari yang diinginkan saat
    Tailscale justru sedang bermasalah.

    Sekarang fallback-nya 127.0.0.1: Hermes kehilangan akses sementara (bisa
    dipulihkan) alih-alih port terbuka ke jaringan asing (tidak bisa ditarik
    kembali). IP juga diverifikasi berada di rentang Tailscale (100.64.0.0/10)
    supaya keluaran tak terduga tidak lolos jadi alamat bind.
    """
    raw = (os.getenv("DASHBOARD_BIND_HOST") or "127.0.0.1").strip().lower()
    if raw in ("tailscale", "ts"):
        try:
            out = subprocess.check_output(
                ["tailscale", "ip", "-4"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
            ip = out.strip().splitlines()[0].strip()
            parts = ip.split(".")
            if len(parts) == 4 and parts[0] == "100" and 64 <= int(parts[1]) <= 127:
                return ip
            print(f"WARNING: '{ip}' bukan alamat Tailscale (100.64/10) — bind ke localhost")
        except Exception:
            print("WARNING: tailscale IP tidak ditemukan — bind ke localhost")
        return "127.0.0.1"
    if raw in ("0.0.0.0", "*", "all"):
        print("WARNING: bind 0.0.0.0 mengekspos dashboard ke semua jaringan "
              "(tidak ada auth di GET /api/* selain /api/hermes/*)")
    return raw or "127.0.0.1"


_BIND_HOST = _resolve_bind_host()

# Computed JSON endpoints (not raw files)
_COMPUTED: dict[str, str] = {
    "/api/state": "state_enriched",
    "/api/trades": "trades_enriched",
    "/api/exit": "exit_enriched",
    "/api/cockpit": "cockpit",
    "/api/daily": "daily",
    "/api/dashboard/snapshot": "dashboard_snapshot",
    "/api/audit": "audit",
    "/api/scanner": "scanner",
    "/api/event_radar": "event_radar",
    "/api/shadow": "shadow",
    "/api/bybit_rankings": "bybit_rankings",
    "/api/market_overview": "market_overview",
    "/api/ops/status": "ops_status",
    "/api/protection": "protection",
    "/api/exit_analytics": "exit_analytics",
    "/api/exit_analytics_live": "exit_analytics",
    "/api/phase1": "phase1_audit",
    "/api/portfolio_intelligence": "portfolio_intelligence",
    "/api/sector_rotation": "sector_rotation",
    "/api/news_intel": "news_intel",
    "/api/capital_flow": "capital_flow",
    "/api/exit_experiment": "exit_experiment",
    "/api/forensic_hub": "forensic_hub",
    "/api/hard_stop_forensic": "hard_stop_forensic",
    "/api/sector_commander": "sector_commander",
    "/api/market_conviction": "market_conviction",
    "/api/entry_quality": "entry_quality",
    "/api/cross_sectional_alpha": "cross_sectional_alpha",
    "/api/experiment_center": "experiment_center",
}

_cockpit_cache: dict[str, object] = {"ts": 0.0, "payload": {}}
_state_cache: dict[str, object] = {"ts": 0.0, "payload": {}}
_trade_history_cache: dict[str, object] = {"ts": 0.0, "payloads": {}}
_panel_cache: dict[str, dict[str, object]] = {}
_text_cache: dict[str, dict[str, object]] = {}
_snapshot_last_refresh_ts: float = 0.0
_SNAPSHOT_REFRESH_INTERVAL_S = 30.0

_PANEL_TTL: dict[str, float] = {
    "trades_enriched": 5.0,
    "exit_enriched": 5.0,
    "audit": 30.0,
    "scanner": 10.0,
    "shadow": 15.0,
    "market_overview": 60.0,
    "ops_status": 10.0,
    "protection": 15.0,
    "exit_analytics": 15.0,
    "phase1_audit": 30.0,
    "portfolio_intelligence": 20.0,
    "sector_rotation": 20.0,
    "news_intel": 300.0,
    "capital_flow": 300.0,
    "exit_experiment": 30.0,
    "forensic_hub": 30.0,
    "hard_stop_forensic": 30.0,
    "sector_commander": 20.0,
    "market_conviction": 20.0,
    "entry_quality": 20.0,
    "experiment_center": 30.0,
    "analytics": 10.0,
    "daily": 10.0,
    "event_radar": 15.0,
    "mlmeta": 30.0,
    "win_playbook": 60.0,
    "lose_playbook": 60.0,
    "entry_edge": 60.0,
    "risk": 15.0,
    "experiment": 15.0,
    "equity_csv": 15.0,
}

# ══════════════════════════════════════════════════════════════════════
#  SECTION AKTIF — dirombak 25 Sep 2026 untuk memantau Hermes
#
#  Bot kini memakai Hermes sebagai pengambil keputusan (entry, exit,
#  ukuran posisi). Panel yang menjelaskan proses keputusan RULE ENGINE
#  dicabut dari daftar ini.
#
#  Alasannya bukan kerapian. Panel `signals`, `conviction`, dan
#  `entryquality` menjelaskan penilaian yang SUDAH TIDAK MEMUTUSKAN —
#  membacanya akan membuat orang mengira angka itu menjelaskan kenapa
#  sebuah trade terjadi, padahal Hermes yang memutuskan. Angka yang tidak
#  bisa ditindaklanjuti menciptakan ilusi pemahaman.
#
#  Efek samping yang disengaja: `shadow` (2,6 MB) dan `experiments`
#  (470 ms) keluar dari bundel, jadi dashboard jauh lebih ringan.
#
#  CARA MENGEMBALIKAN: tambahkan namanya kembali ke daftar ini. Kode
#  panel, rute, dan fungsi render-nya TIDAK dihapus — hanya tidak lagi
#  disertakan di bundel.
#
#  Peringatan yang sudah pernah menggigit (17 Sep): section yang tidak
#  ada di daftar ini pulang KOSONG tanpa error apa pun. Dari sisi UI
#  terlihat seperti "belum ada data", padahal panelnya berfungsi penuh.
#  Jadi kalau sebuah tab tiba-tiba kosong, periksa daftar ini lebih dulu.
# ══════════════════════════════════════════════════════════════════════
_BUNDLE_SECTIONS = frozenset(
    {
        # ── inti ──────────────────────────────────────────────────────
        "core",
        "overview",
        "history",
        "perf",
        # ── otak: siapa memutuskan, kenapa ditolak, hasilnya ─────────
        "otak",
        "brain",
        # ── exit: Hermes kini mengendalikannya, jadi ini penting ─────
        "exitan",
        # ── keselamatan: tidak pernah dicabut ────────────────────────
        "risk",
        "protection",
        "hardstop",
    }
)

# Dicabut 25 Sep 2026 — kode panelnya masih ada, hanya tidak dibundel.
# Tambahkan kembali ke _BUNDLE_SECTIONS untuk memulihkan.
_SECTIONS_DICABUT = (
    "signals",       # skor sinyal rule engine — tidak lagi memutuskan
    "conviction",    # skor keyakinan rule engine — idem
    "entryquality",  # penilaian kualitas entry rule engine — idem
    "ml",            # jalur ML — dilewati saat Hermes memegang kendali
    "sectorcmd",     # rotasi sektor — fitur rule engine
    "experiments",   # eksperimen lama (470 ms per muat)
    "shadow",        # shadow policy lama (2,6 MB) — beda dari bayangan otak
    "shortlane",     # eksperimen short terpisah
    "audit",         # audit forensik — dipakai lewat berkas, bukan dashboard
    "reports",       # laporan lama
)


def _cached_panel(key: str, builder: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    ttl = _PANEL_TTL.get(key, 15.0)
    now = time.time()
    entry = _panel_cache.get(key)
    if isinstance(entry, dict):
        age = now - float(entry.get("ts") or 0)
        payload = entry.get("payload")
        if age < ttl and isinstance(payload, dict):
            return payload
    try:
        payload = builder()
    except Exception:
        payload = entry.get("payload") if isinstance(entry, dict) else {}
        if not isinstance(payload, dict):
            payload = {}
    _panel_cache[key] = {"ts": now, "payload": payload}
    return payload


def _cached_text(key: str, builder: Callable[[], str], ttl: float | None = None) -> str:
    max_age = ttl if ttl is not None else _PANEL_TTL.get(key, 15.0)
    now = time.time()
    entry = _text_cache.get(key)
    if isinstance(entry, dict):
        age = now - float(entry.get("ts") or 0)
        text = entry.get("text")
        if age < max_age and isinstance(text, str):
            return text
    try:
        text = builder()
    except Exception:
        text = entry.get("text") if isinstance(entry, dict) else ""
        if not isinstance(text, str):
            text = ""
    _text_cache[key] = {"ts": now, "text": text}
    return text


def _read_file_route(path_key: str) -> dict[str, Any]:
    target = FILE_ROUTES.get(path_key)
    if target is None:
        return {}
    return _bridge_read_json(target)


def _read_equity_csv() -> str:
    target = FILE_ROUTES.get("/api/equity")
    if target is None:
        return ""
    try:
        return target.read_text(encoding="utf-8")
    except OSError:
        return ""


def _get_state_payload() -> dict[str, Any]:
    payload = _state_cache.get("payload")
    if isinstance(payload, dict) and payload:
        return payload
    live = build_state_enriched()
    return resolve_state(live)


def _get_cockpit_payload() -> dict[str, Any]:
    payload = _cockpit_cache.get("payload")
    if isinstance(payload, dict) and payload:
        return payload
    live = build_cockpit()
    return resolve_cockpit(live)


def _build_bundle_section(name: str, period: str) -> dict[str, Any]:
    if name == "core":
        return {
            "state": _get_state_payload(),
            "cockpit": _get_cockpit_payload(),
            "exit": _cached_panel("exit_enriched", build_exit_enriched),
            "trades": _cached_panel("trades_enriched", build_trades_enriched),
        }
    if name == "overview":
        from dashboard.data_bridge import build_event_radar

        return {
            "daily": _cached_panel("daily", build_daily_summary),
            "analytics": _cached_panel("analytics", lambda: _read_file_route("/api/analytics")),
            "event_radar": _cached_panel("event_radar", build_event_radar),
            "market_overview": _cached_panel("market_overview", build_market_overview),
        }
    if name == "history":
        return {"trade_history": _trade_history_cached(period)}
    if name == "exitan":
        return {"exit_analytics": _cached_panel("exit_analytics", build_exit_analytics)}
    if name == "perf":
        return {
            "equity_csv": _cached_text("equity_csv", _read_equity_csv),
            "analytics": _cached_panel("analytics", lambda: _read_file_route("/api/analytics")),
            "daily": _cached_panel("daily", build_daily_summary),
        }
    if name == "signals":
        return {"scanner": _cached_panel("scanner", build_scanner_snapshot)}
    if name == "audit":
        return {
            "audit": _cached_panel("audit", build_audit_snapshot),
            "phase1": _cached_panel("phase1_audit", build_phase1_audit),
        }
    if name == "reports":
        return {"forensic_hub": _cached_panel("forensic_hub", build_forensic_hub)}
    if name == "experiments":
        from core.experiments.experiment_dashboard import build_experiment_center_panel

        return {
            "experiment_center": _cached_panel("experiment_center", build_experiment_center_panel),
            "exit_experiment": _cached_panel("exit_experiment", build_exit_experiment_dashboard),
        }
    if name == "shadow":
        return {"shadow": _cached_panel("shadow", build_shadow_summary)}
    if name == "risk":
        from dashboard.ops_triggers import build_ops_status

        return {
            "risk": _cached_panel("risk", lambda: _read_file_route("/api/risk")),
            "experiment": _cached_panel("experiment", lambda: _read_file_route("/api/experiment")),
            "ops": _cached_panel("ops_status", build_ops_status),
        }
    if name == "ml":
        return {
            "mlmeta": _cached_panel("mlmeta", lambda: _read_file_route("/api/mlmeta")),
            "win_playbook": _cached_panel("win_playbook", lambda: _read_file_route("/api/win_playbook")),
            "lose_playbook": _cached_panel("lose_playbook", lambda: _read_file_route("/api/lose_playbook")),
            "entry_edge": _cached_panel("entry_edge", lambda: _read_file_route("/api/entry_edge")),
        }
    if name == "protection":
        from dashboard.data_bridge import build_capital_flow_panel, build_news_intel_panel

        return {
            "protection": _cached_panel("protection", build_protection_market),
            "portfolio_intelligence": _cached_panel("portfolio_intelligence", build_portfolio_intelligence),
            "sector_rotation": _cached_panel("sector_rotation", build_sector_rotation),
            "news_intel": _cached_panel("news_intel", build_news_intel_panel),
            "capital_flow": _cached_panel("capital_flow", build_capital_flow_panel),
        }
    if name == "hardstop":
        return {"hard_stop_forensic": _cached_panel("hard_stop_forensic", build_hard_stop_forensic)}
    if name == "sectorcmd":
        return {"sector_commander": _cached_panel("sector_commander", build_sector_commander_panel)}
    if name == "conviction":
        return {"market_conviction": _cached_panel("market_conviction", build_market_conviction_panel)}
    if name == "entryquality":
        return {"entry_quality": _cached_panel("entry_quality", build_entry_quality_panel)}
    if name == "otak":
        # Panel wewenang keputusan (25 Sep 2026): siapa yang memutuskan,
        # kenapa keputusan ditolak, apa bedanya dengan rule engine, dan
        # hasil dari keputusan Hermes sendiri.
        from dashboard.brain_panel import build_brain_authority_panel

        return {"otak": _cached_panel("otak", build_brain_authority_panel)}

    if name == "brain":
        from dashboard.hermes_brain_panel import build_hermes_brain_panel

        return {"hermes_brain": _cached_panel("hermes_brain", build_hermes_brain_panel)}
    if name == "shortlane":
        from dashboard.short_lane_panel import build_short_lane_panel

        return {"short_lane": _cached_panel("short_lane", build_short_lane_panel)}
    return {}


def _bundle_body(sections: list[str], period: str) -> dict[str, Any]:
    out: dict[str, Any] = {"sections": {}, "ts": time.time(), "period": period}
    for raw in sections:
        name = str(raw or "").strip().lower()
        if name not in _BUNDLE_SECTIONS:
            continue
        out["sections"][name] = _build_bundle_section(name, period)
    return out


def _snapshot_extra_builders() -> dict:
    exit_path = _REPO / "data" / "realtime_exit_state.json"
    trades_path = FILE_ROUTES.get("/api/trades") or (_REPO / "data" / "trade_history.json")
    return {
        "trades": lambda: _bridge_read_json(trades_path) if trades_path else {},
        "exit": lambda: _bridge_read_json(exit_path),
    }


def _refresh_dashboard_snapshot() -> None:
    try:
        maybe_refresh_snapshot(
            state=build_state_enriched,
            cockpit=build_cockpit,
            extra=_snapshot_extra_builders(),
        )
    except Exception:
        pass


def _dashboard_cache_cookies(payload: dict) -> list[str]:
    meta = payload.get("_dashboard") if isinstance(payload, dict) else None
    if not isinstance(meta, dict):
        return []
    source = str(meta.get("source") or "")
    if source not in ("live", "cached"):
        return []
    ts = int(float(meta.get("ts") or meta.get("cached_at") or time.time()))
    cycle = int(meta.get("live_cycle") or meta.get("cached_cycle") or 0)
    max_age = 7 * 86400
    return [
        f"jv_dash={source}; Max-Age={max_age}; Path=/; SameSite=Lax",
        f"jv_ts={ts}; Max-Age={max_age}; Path=/; SameSite=Lax",
        f"jv_cycle={cycle}; Max-Age={max_age}; Path=/; SameSite=Lax",
    ]

_STATIC_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".css": "text/css; charset=utf-8",
    ".woff2": "font/woff2",
    ".js": "text/javascript; charset=utf-8",   # modul ES kantor 3D (Three.js lokal) — butuh MIME JavaScript
    ".mjs": "text/javascript; charset=utf-8",
}


def _static_file_body(path: str) -> tuple[int, bytes, str] | None:
    rel = path[len("/static/") :].lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    fp = (_STATIC / rel).resolve()
    try:
        fp.relative_to(_STATIC.resolve())
    except ValueError:
        return None
    if not fp.is_file():
        return None
    ctype = _STATIC_TYPES.get(fp.suffix.lower(), "application/octet-stream")
    return 200, fp.read_bytes(), ctype


def _refresh_dashboard_snapshot_throttled() -> None:
    """Persist last-known-good bundle — at most once per interval (avoid disk/fsync spam)."""
    global _snapshot_last_refresh_ts
    now = time.time()
    if now - _snapshot_last_refresh_ts < _SNAPSHOT_REFRESH_INTERVAL_S:
        return
    _refresh_dashboard_snapshot()
    _snapshot_last_refresh_ts = now


def _cockpit_writer_loop() -> None:
    while True:
        try:
            live = build_cockpit()
            _cockpit_cache["payload"] = resolve_cockpit(live)
            _cockpit_cache["ts"] = time.time()
            _refresh_dashboard_snapshot_throttled()
        except Exception:
            pass
        time.sleep(2.0)


def _state_writer_loop() -> None:
    while True:
        try:
            live = build_state_enriched()
            _state_cache["payload"] = resolve_state(live)
            _state_cache["ts"] = time.time()
        except Exception:
            pass
        time.sleep(2.0)


def _panel_warm_loop() -> None:
    """Pre-build slow dashboard panels so first HTTP request is not multi-second."""
    from dashboard.data_bridge import build_event_radar, build_news_intel_panel, build_capital_flow_panel, build_trade_history
    from dashboard.ops_triggers import build_ops_status
    from core.experiments.experiment_dashboard import build_experiment_center_panel

    while True:
        try:
            _cached_panel("protection", build_protection_market)
            _cached_panel("audit", build_audit_snapshot)
            _cached_panel("forensic_hub", build_forensic_hub)
            _cached_panel("exit_analytics", build_exit_analytics)
            _cached_panel("scanner", build_scanner_snapshot)
            _cached_panel("shadow", build_shadow_summary)
            _cached_panel("market_overview", build_market_overview)
            _cached_panel("ops_status", build_ops_status)
            _cached_panel("portfolio_intelligence", build_portfolio_intelligence)
            _cached_panel("sector_rotation", build_sector_rotation)
            _cached_panel("news_intel", build_news_intel_panel)
            _cached_panel("capital_flow", build_capital_flow_panel)
            _cached_panel("experiment_center", build_experiment_center_panel)
            _cached_panel("event_radar", build_event_radar)
            _cached_text("equity_csv", _read_equity_csv)
            payloads: dict[str, object] = {}
            for period in ("24h", "7d", "30d"):
                payloads[period] = build_trade_history(period)
            _trade_history_cache["payloads"] = payloads
            _trade_history_cache["ts"] = time.time()
        except Exception:
            pass
        time.sleep(12.0)


def _trade_history_cached(period: str) -> dict:
    from dashboard.data_bridge import build_trade_history

    key = str(period or "7d").strip().lower()
    if key not in ("24h", "7d", "30d"):
        key = "7d"
    payloads = _trade_history_cache.get("payloads")
    if isinstance(payloads, dict) and isinstance(payloads.get(key), dict):
        body = dict(payloads[key])  # type: ignore[arg-type]
        body["ts"] = time.time()
        return body
    return build_trade_history(key)


def _computed_body(kind: str) -> bytes:
    if kind == "state_enriched":
        payload = _state_cache.get("payload")
        if not isinstance(payload, dict) or not payload:
            live = build_state_enriched()
            body = resolve_state(live)
        else:
            body = payload
    elif kind == "trades_enriched":
        body = _cached_panel("trades_enriched", build_trades_enriched)
    elif kind == "exit_enriched":
        body = _cached_panel("exit_enriched", build_exit_enriched)
    elif kind == "cockpit":
        payload = _cockpit_cache.get("payload")
        if not isinstance(payload, dict) or not payload:
            live = build_cockpit()
            _refresh_dashboard_snapshot_throttled()
            body = resolve_cockpit(live)
        else:
            body = payload
    elif kind == "daily":
        body = _cached_panel("daily", build_daily_summary)
    elif kind == "dashboard_snapshot":
        _refresh_dashboard_snapshot()
        cached = load_snapshot()
        bundle = cached.get("bundle") if isinstance(cached.get("bundle"), dict) else {}
        from dashboard.data_bridge import _read_json as _rj

        runtime = _rj(_REPO / "data" / "live" / "runtime_state.json")
        ready = runtime_is_dashboard_ready(runtime)
        body = {
            "ready": ready,
            "bundle": bundle,
            "saved_at": cached.get("saved_at"),
            "runtime_cycle": int(runtime.get("cycle") or 0),
            "_dashboard": {
                "source": "live" if ready else ("cached" if bundle else "transient"),
                "ts": time.time(),
            },
        }
    elif kind == "audit":
        body = _cached_panel("audit", build_audit_snapshot)
    elif kind == "scanner":
        body = _cached_panel("scanner", build_scanner_snapshot)
    elif kind == "event_radar":
        from dashboard.data_bridge import build_event_radar

        body = _cached_panel("event_radar", build_event_radar)
    elif kind == "shadow":
        body = _cached_panel("shadow", build_shadow_summary)
    elif kind in ("bybit_rankings", "market_overview"):
        body = _cached_panel("market_overview", build_market_overview)
    elif kind == "ops_status":
        from dashboard.ops_triggers import build_ops_status

        body = _cached_panel("ops_status", build_ops_status)
    elif kind == "protection":
        body = _cached_panel("protection", build_protection_market)
    elif kind == "exit_analytics":
        body = _cached_panel("exit_analytics", build_exit_analytics)
    elif kind == "phase1_audit":
        body = _cached_panel("phase1_audit", build_phase1_audit)
    elif kind == "portfolio_intelligence":
        body = _cached_panel("portfolio_intelligence", build_portfolio_intelligence)
    elif kind == "sector_rotation":
        body = _cached_panel("sector_rotation", build_sector_rotation)
    elif kind == "news_intel":
        from dashboard.data_bridge import build_news_intel_panel

        body = _cached_panel("news_intel", build_news_intel_panel)
    elif kind == "capital_flow":
        from dashboard.data_bridge import build_capital_flow_panel

        body = _cached_panel("capital_flow", build_capital_flow_panel)
    elif kind == "exit_experiment":
        body = _cached_panel("exit_experiment", build_exit_experiment_dashboard)
    elif kind == "forensic_hub":
        body = _cached_panel("forensic_hub", build_forensic_hub)
    elif kind == "hard_stop_forensic":
        body = _cached_panel("hard_stop_forensic", build_hard_stop_forensic)
    elif kind == "sector_commander":
        body = _cached_panel("sector_commander", build_sector_commander_panel)
    elif kind == "market_conviction":
        body = _cached_panel("market_conviction", build_market_conviction_panel)
    elif kind == "entry_quality":
        body = _cached_panel("entry_quality", build_entry_quality_panel)
    elif kind == "cross_sectional_alpha":
        body = build_cross_sectional_alpha_panel()
    elif kind == "experiment_center":
        from core.experiments.experiment_dashboard import build_experiment_center_panel

        body = _cached_panel("experiment_center", build_experiment_center_panel)
    else:
        body = {"error": "unknown"}
    return json.dumps(body, default=str).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def _cors_origin(self) -> str:
        port = int(os.getenv("DASHBOARD_HTTP_PORT", "8600") or 8600)
        return f"http://127.0.0.1:{port}"

    def _send(
        self,
        code: int,
        body: bytes,
        ctype: str,
        *,
        cache_control: str = "no-store",
        cookies: list[str] | None = None,
    ) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        for ck in cookies or []:
            self.send_header("Set-Cookie", ck)
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            n = 0
        if n <= 0:
            return {}
        raw = self.rfile.read(min(n, 65536))
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def do_OPTIONS(self) -> None:  # noqa: N802
        if self.path.split("?", 1)[0].startswith("/intel"):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", self._cors_origin())
            self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Jarvis-Token")
            self.end_headers()
            return
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", self._cors_origin())
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Dashboard-Token")
        self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]

        # Hermes hanya boleh POST ke /api/hermes/hypothesis (usulan deklaratif).
        # Token Hermes TIDAK PERNAH diterima oleh /api/trigger/* — pemisahan itu
        # struktural, bukan sekadar setelan.
        body = None
        if path.startswith("/api/hermes/"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(min(n, 64_000)) if n > 0 else b"{}"
            except Exception:
                body = b"{}"
        if self._hermes_gate(path, "POST", body):
            return

        if path == "/api/office/pj":
            from dashboard.ops_triggers import authorize_client as _auth3
            if not _auth3(self.client_address[0] if self.client_address else "", self.headers.get("X-Dashboard-Token")):
                self._send(403, json.dumps({"ok": False, "error": "hanya dari localhost atau dengan token (DASHBOARD_OPS_TOKEN)"}).encode("utf-8"), "application/json")
                return
            try:
                from core.brain import v2_office as _of
                _res = _of.minta_pertanggungjawaban(10)
            except Exception as _pe3:
                _res = {"ok": False, "error": str(_pe3)[:200]}
            self._send(200 if _res.get("ok") else 409, json.dumps(_res).encode("utf-8"), "application/json")
            return

        if path == "/api/office/chat":
            # Obrolan pemilik dengan tim; memicu panggilan LLM => hanya localhost / token (sama seperti persetujuan usulan)
            from dashboard.ops_triggers import authorize_client as _auth2
            if not _auth2(self.client_address[0] if self.client_address else "", self.headers.get("X-Dashboard-Token")):
                self._send(403, json.dumps({"ok": False, "error": "obrolan hanya dari localhost atau dengan token (DASHBOARD_OPS_TOKEN)"}).encode("utf-8"), "application/json")
                return
            try:
                _pl = self._read_json_body() or {}
                from core.brain import v2_office as _of
                _res = _of.kirim_pesan_pemilik(str(_pl.get("pesan", "")), str(_pl.get("target", "ketua")), _pl.get("nicks") if isinstance(_pl.get("nicks"), dict) else None)
            except Exception as _pe2:
                _res = {"ok": False, "error": str(_pe2)[:200]}
            self._send(200 if _res.get("ok") else 409, json.dumps(_res).encode("utf-8"), "application/json")
            return

        if path == "/api/otonom":
            # Saklar otonomi: bekukan / lepas / kembalikan_semua. Hanya localhost / token.
            from dashboard.ops_triggers import authorize_client as _auth
            if not _auth(self.client_address[0] if self.client_address else "", self.headers.get("X-Dashboard-Token")):
                self._send(403, json.dumps({"ok": False, "error": "hanya localhost atau token"}).encode("utf-8"), "application/json")
                return
            try:
                from core.brain import v2_otonom as _ot
                _a = str((self._read_json_body() or {}).get("aksi"))
                if _a == "bekukan":
                    _ot.bekukan("dashboard"); _res = {"ok": True}
                elif _a == "lepas":
                    _ot.lepas_beku(); _res = {"ok": True}
                elif _a == "kembalikan_semua":
                    _res = {"ok": True, "n": _ot.kembalikan_semua()}
                else:
                    _res = {"ok": False, "error": "aksi tidak dikenal"}
            except Exception as _pe:
                _res = {"ok": False, "error": str(_pe)[:200]}
            self._send(200 if _res.get("ok") else 409, json.dumps(_res).encode("utf-8"), "application/json")
            return

        if path == "/api/python/kembalikan":
            # Pemilik mengembalikan setelan karyawan Python (satu / semua) ke bawaan .env. Hanya localhost / token.
            from dashboard.ops_triggers import authorize_client as _auth4
            if not _auth4(self.client_address[0] if self.client_address else "", self.headers.get("X-Dashboard-Token")):
                self._send(403, json.dumps({"ok": False, "error": "hanya localhost atau token"}).encode("utf-8"), "application/json")
                return
            try:
                _pl = self._read_json_body() or {}
                from core.brain import v2_python as _vpyk
                _n = _vpyk.kembalikan(str(_pl["param"]) if _pl.get("param") else None)
                # bot (proses lain) menyinkronkan berkas setelan tiap siklus (v2_python.sinkron)
                _res = {"ok": True, "n": _n}
            except Exception as _pe4:
                _res = {"ok": False, "error": str(_pe4)[:200]}
            self._send(200 if _res.get("ok") else 409, json.dumps(_res).encode("utf-8"), "application/json")
            return

        if path == "/api/office/usulan":
            # Persetujuan pemilik atas usulan rapat. Hanya localhost / token (DASHBOARD_OPS_TOKEN); tanpa itu 403.
            from dashboard.ops_triggers import authorize_client as _auth
            if not _auth(self.client_address[0] if self.client_address else "", self.headers.get("X-Dashboard-Token")):
                self._send(403, json.dumps({"ok": False, "error": "persetujuan hanya dari localhost atau dengan token (DASHBOARD_OPS_TOKEN)"}).encode("utf-8"), "application/json")
                return
            try:
                _pl = self._read_json_body() or {}
                from core.brain import v2_office as _of
                _res = _of.putuskan_usulan(int(_pl.get("id")), str(_pl.get("aksi")))
            except Exception as _pe:
                _res = {"ok": False, "error": str(_pe)[:200]}
            self._send(200 if _res.get("ok") else 409, json.dumps(_res).encode("utf-8"), "application/json")
            return

        if not path.startswith("/api/trigger/"):
            self._send(404, b'{"ok":false,"error":"not found"}', "application/json")
            return

        from dashboard.ops_triggers import authorize_client, dispatch_trigger

        client = self.client_address[0] if self.client_address else ""
        token = self.headers.get("X-Dashboard-Token")
        if not authorize_client(client, token):
            self._send(
                403,
                json.dumps(
                    {
                        "ok": False,
                        "error": "forbidden - set DASHBOARD_OPS_TOKEN or use localhost",
                    }
                ).encode("utf-8"),
                "application/json",
            )
            return

        action = path[len("/api/trigger/") :].strip("/")
        payload = self._read_json_body()
        try:
            result = dispatch_trigger(action, payload)
            code = 200 if result.get("ok") else 409
            self._send(code, json.dumps(result, default=str).encode("utf-8"), "application/json")
        except Exception as exc:
            self._send(
                500,
                json.dumps({"ok": False, "error": str(exc)[:300]}, default=str).encode("utf-8"),
                "application/json",
            )

    # ── gerbang asal-permintaan (2026-09-16) ────────────────────────────
    # Hermes berjalan di VPS pihak lain. Permintaan dari LUAR localhost hanya
    # boleh menyentuh /api/hermes/*; seluruh dashboard lain tetap localhost-only
    # APA PUN isi .env. Batas ini sengaja di kode, bukan di konfigurasi — salah
    # setel di kemudian hari tidak boleh membuka lebih banyak dari yang dimaksud.
    # ── Tailscale diizinkan (permintaan pemilik, 18 Sep 2026) ───────────
    # Pemilik mengakses dashboard dari luar kota lewat Tailscale
    # (100.64.0.11:8600) dan itu kebutuhan normal. Tailnet hanya berisi
    # perangkatnya sendiri: mac-mini, ipad-air, macbook-air, vps-hermes.
    #
    # Yang diizinkan: localhost + rentang Tailscale 100.64.0.0/10
    #   (RFC 6598 CGNAT; Tailscale memakai 100.x.x.x)
    #   + IPv6 Tailscale fd7a:115c:a1e0::/48
    # Internet biasa (mis. 43.x, 8.8.8.8) TETAP DITOLAK.
    _TAILNET_V4 = ("100.64.0.0", "100.127.255.255")   # 100.64.0.0/10

    @staticmethod
    def _in_tailnet(host: str) -> bool:
        h = (host or "").strip()
        if not h:
            return False
        # IPv6 Tailscale
        if h.lower().startswith("fd7a:115c:a1e0:"):
            return True
        # IPv4 Tailscale 100.64.0.0/10
        try:
            import ipaddress
            ip = ipaddress.ip_address(h)
            if ip.version == 4:
                return ip in ipaddress.ip_network("100.64.0.0/10")
            return False
        except Exception:
            return False

    def _is_local(self) -> bool:
        host = (self.client_address[0] if self.client_address else "") or ""
        if host in ("127.0.0.1", "::1", "localhost", ""):
            return True
        # Tailscale / tailnet -> dianggap trusted
        return self._in_tailnet(host)

    def _hermes_gate(self, path: str, method: str, body: bytes | None = None) -> bool:
        """True bila permintaan sudah ditangani (Hermes atau ditolak)."""
        from dashboard import hermes_api

        if path.startswith(hermes_api.PREFIX):
            client = (self.client_address[0] if self.client_address else "") or ""
            res = hermes_api.handle(path, method, self.headers, body, client)
            if res is not None:
                code, payload, ctype = res
                self._send(code, payload, ctype)
                return True
        if not self._is_local():
            self._send(
                403,
                json.dumps({
                    "ok": False,
                    "error": "forbidden — dari luar localhost hanya /api/hermes/* yang tersedia",
                }).encode("utf-8"),
                "application/json",
            )
            return True
        return False

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query or "")
        period = (qs.get("period") or ["7d"])[0]

        if self._hermes_gate(path, "GET"):
            return

        try:
            from dashboard.platform.handler import handle_platform_request

            plat = handle_platform_request(
                "GET",
                self.path,
                client_host=self.client_address[0] if self.client_address else None,
                headers=self.headers,
            )
            if plat is not None:
                code, body, ctype, extra_headers = plat
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Access-Control-Allow-Origin", self._cors_origin())
                for h in extra_headers:
                    if ":" in h:
                        k, v = h.split(":", 1)
                        self.send_header(k.strip(), v.strip())
                self.end_headers()
                self.wfile.write(body)
                return
        except Exception:
            pass

        if path == "/api/trade_history":
            body = _trade_history_cached(period)
            self._send(200, json.dumps(body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/dashboard/bundle":
            raw_sections = (qs.get("sections") or ["core"])[0]
            sections = [s.strip().lower() for s in str(raw_sections).split(",") if s.strip()]
            if not sections:
                sections = ["core"]
            bundle = _bundle_body(sections, period)
            self._send(200, json.dumps(bundle, default=str).encode("utf-8"), "application/json")
            return


        if path in ("/api/office_live", "/api/office_chat", "/api/office_memory"):
            # Tampilan Kantor: percakapan tim orkestra (langsung + arsip) dan ingatan keputusan
            try:
                from core.brain import v2_live as _vl, v2_memory as _vm
                if path == "/api/office_live":
                    _ob = _vl.baca_live() or {}
                    _ob["hold"] = _vl.baca_live("hold") or {}      # jalur hold (tinjau posisi) berjalan terpisah
                    _ob["now"] = time.time()
                elif path == "/api/office_chat":
                    _n = max(1, min(8, int((qs.get("n") or ["3"])[0])))
                    _ob = {"ok": True, "runs": _vl.baca_chat(_n), "now": time.time()}
                else:
                    _r = _vm.ringkas(60)
                    _seen, _bandingan = set(), []
                    for _x in _r.get("terbaru", []):
                        if _x["pair"] in _seen or len(_seen) >= 10:
                            continue
                        _seen.add(_x["pair"])
                        _rw = _vm.riwayat(_x["pair"], limit=5)
                        _flip = sum(1 for a, b in zip(_rw, _rw[1:]) if a["aksi"] != b["aksi"])
                        _bandingan.append({"pair": _x["pair"], "riwayat": [
                            {k: v[k] for k in ("ts", "fungsi", "aksi", "harga", "alasan", "keyakinan")} for v in _rw],
                            "berubah": _flip})
                    try:
                        from core.brain import v2_experience as _vx2
                        _pg = _vx2.get()
                    except Exception:
                        _pg = {}
                    try:
                        from core.brain import v2_auditor as _va2
                        _au = _va2.terbaru(14)
                    except Exception:
                        _au = []
                    _ob = {"ok": True, "pengalaman": _pg, "auditor": _au, "ringkas": {k: _r[k] for k in ("total", "per", "pair_unik", "siklus", "sejak")},
                           "terbaru": _r.get("terbaru", [])[:30], "bandingan": _bandingan, "now": time.time()}
            except Exception as _oe:
                _ob = {"ok": False, "error": str(_oe)[:200]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/struktur":
            try:
                from core.brain import v2_struktur as _vs, v2_bayangan as _vb
                _b = {}
                try:
                    _b = json.loads((_REPO / "data" / "brain" / "v2_bayangan_ringkas.json").read_text(encoding="utf-8"))
                except Exception:
                    _b = {}
                _h = _vb.hasil(14)
                _ob = {"ok": True, "struktur": _vs.status(), "bayangan": _b,
                       "terbaru": [{"pair": x["pair"], "net": x["net"], "exit": x["exit"], "net_rr": x.get("net_rr"), "alasan": x.get("alasan"), "ts": x["ts"]} for x in sorted(_h, key=lambda y: -y["ts"])[:12]],
                       "kurva": [round(sum(z["net"] for z in sorted(_h, key=lambda y: y["ts"])[:i + 1]), 2) for i in range(0, len(_h), max(1, len(_h) // 40))] if _h else [],
                       "roster": _vs.roster_sekarang()}
                try:
                    from core.brain import aturan_belajar as _abl
                    _ob["aturan"] = _abl.status()
                except Exception:
                    _ob["aturan"] = None
                try:
                    _sk_t, _sk_st = [], {}
                    _lines = (_REPO / "data" / "analytics" / "cost_gate_log.jsonl").read_text(encoding="utf-8").splitlines()[-300:]
                    _now = time.time()
                    _seen = set()
                    for _ln in reversed(_lines):
                        _x = json.loads(_ln)
                        _f = _x.get("fitur") or {}
                        if _now - float(_x.get("ts") or 0) > 3600 or _x.get("pair") in _seen or not _f.get("skenario"):
                            continue
                        _seen.add(_x.get("pair"))
                        _sk_t.append({"pair": _x.get("pair"), "skenario": _f.get("skenario"), "pola": (_f.get("skenario_fitur") or {}).get("pola") or [],
                                      "arah": _x.get("arah") or ("short" if "SHORT" in str(_f.get("skenario")) else "long"), "net_rr": _x.get("net_rr"), "lolos": _x.get("lolos"), "alasan": _x.get("alasan")})
                    for _y in _h:
                        _k = ((_y.get("fitur") or {}).get("skenario"))
                        if not _k:
                            continue
                        _st = _sk_st.setdefault(_k, {"n": 0, "net": 0.0, "menang": 0})
                        _st["n"] += 1; _st["net"] += float(_y.get("net") or 0); _st["menang"] += 1 if float(_y.get("net") or 0) > 0 else 0
                    try:
                        from core.brain import orchestrator as _orp
                        _pm = _orp.status_pemutus()
                        _cnt = {}
                        for _ln in (_REPO / "data" / "brain" / "v2_runs.jsonl").read_text(encoding="utf-8").splitlines()[-600:]:
                            try:
                                _rx = json.loads(_ln)
                            except Exception:
                                continue
                            if time.time() - float(_rx.get("ts") or 0) <= 86400 and _rx.get("oleh") == "Ketua":
                                _mk = str((_rx.get("ketua") or {}).get("model") or "tidak ada")
                                _cnt[_mk] = _cnt.get(_mk, 0) + 1
                        _pm["pemutus_24j"] = _cnt
                        try:
                            from core.brain import jev as _jevd
                            _pm["putusan_jev"] = _jevd.putusan_terakhir()
                            from core.brain import jev_evaluasi as _jeve
                            _pm["rapor_jev"] = _jeve.ringkas()
                        except Exception:
                            _pm["putusan_jev"] = []
                        try:
                            from core.brain import gemini_cadangan as _gemd
                            _pm["gemini"] = _gemd.status()
                        except Exception:
                            pass
                        _ob["pemutus"] = _pm
                    except Exception:
                        _ob["pemutus"] = None
                    try:
                        _hb = json.loads((_REPO / "data" / "brain" / "bukti_historis.json").read_text(encoding="utf-8"))
                        _ob["historis"] = {k: _hb.get(k) for k in ("ts", "n_pair", "rentang", "biaya_pct", "dasar_acak", "impas")}
                        _ob["historis"]["semua"] = {k: v for k, v in (_hb.get("exit_bot") or {}).items() if k.endswith("|semua") or k.count("|") == 2}
                        _ob["historis"]["gc4"] = {k: v for k, v in (_hb.get("exit_gc4") or {}).items() if k.endswith("|semua")}
                    except Exception:
                        _ob["historis"] = None
                    try:
                        from core.brain import v2_python as _vpyd
                        _ob["python"] = _vpyd.status()
                    except Exception:
                        _ob["python"] = None
                    try:
                        _ob["pusat_memori"] = json.loads((_REPO / "data" / "brain" / "pusat_status.json").read_text(encoding="utf-8"))
                    except Exception:
                        _ob["pusat_memori"] = None
                    try:
                        _ob["kurva_belajar"] = json.loads((_REPO / "data" / "brain" / "kurva_belajar.json").read_text(encoding="utf-8"))
                        try:
                            from core.brain import kurva_belajar as _kbm
                            _ob["kurva_belajar"]["faktor_karakter"] = _kbm.faktor_karakter()
                        except Exception:
                            pass
                    except Exception:
                        _ob["kurva_belajar"] = None
                    try:
                        from core.brain import arah_pasar as _apd
                        _ob["arah_pasar"] = _apd.terakhir(7200)
                    except Exception:
                        _ob["arah_pasar"] = None
                    _ob["skenario"] = {"terbaru": _sk_t[:14], "statistik": {k: {"n": v["n"], "rata_net": round(v["net"] / v["n"], 2), "wr": round(v["menang"] / v["n"], 2)} for k, v in _sk_st.items()}}
                except Exception:
                    _ob["skenario"] = {"terbaru": [], "statistik": {}}
                try:
                    from core.brain import v2_ide as _vi
                    _ob["ide"] = _vi.terbaru(8)
                except Exception:
                    _ob["ide"] = []
            except Exception as _re:
                _ob = {"ok": False, "error": str(_re)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/rekonsiliasi":                          # 20 Okt 2026: satu status sinkron bot <-> Bybit
            try:
                from core.exchange.bybit_rekonsiliasi import ringkasan as _rks
                _ob = {"ok": True, **_rks()}
            except Exception as _re:
                _ob = {"ok": False, "error": str(_re)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/otonom":
            try:
                from core.brain import v2_otonom as _ot
                _ob = {"ok": True, **_ot.status()}
            except Exception as _re:
                _ob = {"ok": False, "error": str(_re)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/rapat_keputusan":
            try:
                from core.brain import v2_rapat as _vr
                _ob = {"ok": True, "rapat": _vr.terbaru(12), "aktif": _vr.aktif()}
            except Exception as _re:
                _ob = {"ok": False, "error": str(_re)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/kartu_skor":
            try:
                from core.brain import v2_kartu_skor as _ks
                _ob = _ks.muat() or {}
                if not _ob:
                    _ob = _ks.bangun()
            except Exception as _kse:
                _ob = {"error": str(_kse)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/office_keuangan":
            try:
                from core.brain import v2_keuangan as _vk
                from core.risk import cost_profile as _cpf
                _lap = {}
                try:
                    _lap = json.loads((_REPO / "data" / "brain" / "v2_laporan_biaya.json").read_text(encoding="utf-8"))
                except Exception:
                    _lap = _vk.laporan()
                try:
                    _st = _orch_state_terbaru()[0] or {}
                except Exception:
                    _st = {}
                _tr = _st.get("v2_trace") or {}
                _c = _cpf.cfg()
                _ob = {"ok": True, "profil": _cpf.VERSI, "aktif": _cpf.aktif(), "mode_gerbang": _cpf.mode_gerbang(),
                       "tarif": {"roundtrip_cost_pct": round(_cpf.roundtrip_cost_pct(_c), 3), "tax_sell_pct": _c["tax_sell_pct"], "min_net_rr": _c["min_net_rr"],
                                 "sl_min": _c["hard_sl_min_pct"], "sl_max": _c["hard_sl_max_pct"]},
                       "laporan": _lap, "bendahara": _tr.get("bendahara"), "biaya": _tr.get("biaya") or {}, "keuangan": _tr.get("keuangan") or {},
                       "n_tag": len(_cpf._muat())}
            except Exception as _ke:
                _ob = {"ok": False, "error": str(_ke)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/office_pnl":
            try:
                from core.brain import v2_office as _of
                _ob = {"ok": True, **_of.pnl_monitor(sparkline=90)}
            except Exception as _me2:
                _ob = {"ok": False, "error": str(_me2)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/office_agen_memori":
            try:
                from core.brain import v2_office as _of
                _k = str((qs.get("key") or [""])[0])[:120]
                _ob = {"ok": True, "key": _k, "memori": _of.ingatan_terbaru(_k, 14) if _k in _of.agen_keys() else []}
            except Exception as _me:
                _ob = {"ok": False, "error": str(_me)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/office_chat_pemilik":
            try:
                from core.brain import v2_office as _of
                _ob = {"ok": True, "pesan": _of.riwayat_chat(int((qs.get("n") or ["40"])[0]))}
            except Exception as _ce2:
                _ob = {"ok": False, "error": str(_ce2)[:160]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path in ("/api/office_events", "/api/office_rapat"):
            # Kehidupan kantor: peristiwa (pantry/wawancara/bantuan/rapat) dan rapat+usulan+KPI+memori Ketua
            try:
                from core.brain import v2_office as _of
                if path == "/api/office_events":
                    _since = int((qs.get("since") or ["-1"])[0])
                    _last = _of.id_terakhir()
                    _ob = {"ok": True, "last_id": _last, "events": [] if _since < 0 else _of.peristiwa_sejak(_since, 60)}
                else:
                    _ob = {"ok": True, "now": time.time(), "rapat": _of.rapat_terbaru(3), "usulan": _of.usulan_daftar(20),
                           "kpi": _of.kpi_unit(), "ketua": _of.memori_ketua_terbaru(10), "hipotesis": _of.hipotesis_terbaru(8),
                           "autopsi": __import__("core.brain.v2_autopsi", fromlist=["baca"]).baca(6), "inspeksi": __import__("core.brain.v2_inspeksi", fromlist=["baca"]).baca(), "jadwal": _of._jadwal(), "pj": _of.pj_terbaru(), "review_jam": _of.REVIEW_HOURS, "review_jendela": _of.REVIEW_WINDOWS, "besar_jendela": _of.BESAR_WINDOW, "sesi": {**_of.sesi_pasar(), "sepi": _of.pasar_sepi()[0], "alasan": _of.pasar_sepi()[1]}, "kesiapan": _of.kesiapan_live(kpi=_of.kpi_unit()),
                           "param": {k: {"label": v["label"], "min": v["min"], "max": v["max"], "nilai": (_of.nilai_sekarang(k) if v["src"][0] == "env" else None)}
                                     for k, v in _of.PARAM.items()}}
            except Exception as _oe2:
                _ob = {"ok": False, "error": str(_oe2)[:200]}
            self._send(200, json.dumps(_ob, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/office_chart":
            # Candle pair yang sedang dibahas tim (tampilan Kantor); cache 45 dtk per pair/tf
            try:
                _cp = str((qs.get("pair") or [""])[0]).upper().strip()
                _ctf = str((qs.get("tf") or ["15m"])[0])
                if not re.fullmatch(r"[A-Z0-9]{2,12}/USDT", _cp) or _ctf not in ("5m", "15m", "1h"):
                    raise ValueError("pair/tf tidak valid")
                _ck = (_cp, _ctf)
                _hit = _OFFICE_CHART_CACHE.get(_ck)
                if _hit and time.time() - _hit[0] < 45:
                    _ob = _hit[1]
                else:
                    from core.analysis import market_scanner as _ms
                    _df = _ms.fetch_ohlcv(_cp, _ctf, 64)
                    _rows = [[int(i.timestamp()), float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)]
                             for i, r in _df.iterrows()]
                    _ob = {"ok": bool(_rows), "pair": _cp, "tf": _ctf, "candles": _rows, "ts": time.time()}
                    _OFFICE_CHART_CACHE[_ck] = (time.time(), _ob)
                    if len(_OFFICE_CHART_CACHE) > 60:
                        _OFFICE_CHART_CACHE.pop(next(iter(_OFFICE_CHART_CACHE)))
            except Exception as _ce:
                _ob = {"ok": False, "error": str(_ce)[:160]}
            self._send(200, json.dumps(_ob).encode("utf-8"), "application/json")
            return

        if path == "/api/llm_team":
            # Kinerja tim LLM (Orchestrator V2): operasional per model + kualitas (bila data cukup)
            try:
                from core.brain import llm_team_stats as _lts
                _now_lt = time.time()
                _c = _LLM_TEAM_CACHE
                if _c["body"] is None or _now_lt - _c["ts"] > 20:
                    _c["body"], _c["ts"] = _lts.get_report(), _now_lt
                _lt_body = _c["body"]
            except Exception as _lt_e:
                _lt_body = {"ok": False, "error": str(_lt_e)[:200]}
            self._send(200, json.dumps(_lt_body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/jev_shadow":
            # 7 Nov 2026 (Pemilik): portofolio bayangan yang sepenuhnya diputuskan Jev, tanpa order
            try:
                from core.brain import jev_shadow as _js
                _js_body = _js.laporan()
            except Exception as _js_e:
                _js_body = {"ok": False, "error": str(_js_e)[:200]}
            self._send(200, json.dumps(_js_body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/bot_cermin":
            # 29 Okt 2026 (Pemilik): bot bayangan berlawanan arah (shadow, tanpa order), exit berbarengan, equity awal sama
            try:
                from urllib.parse import parse_qs as _pq_bc, urlparse as _up_bc
                from core.brain import bot_cermin as _bc
                _sj = (_pq_bc(_up_bc(self.path).query).get("sejak") or ["titik_nol"])[0]
                _bc_body = _bc.laporan(_sj)
            except Exception as _bc_e:
                _bc_body = {"ok": False, "error": str(_bc_e)[:200]}
            self._send(200, json.dumps(_bc_body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/llm_aktif":
            # 25 Okt 2026 (Pemilik): LLM yang SEDANG dipakai tiap peran (mesin sebenarnya: Qwen/VPS/NVIDIA/Gemini/Ollama/lokal)
            try:
                from core.brain import llm_aktif as _lak
                _la_body = _lak.laporan()
            except Exception as _la_e:
                _la_body = {"ok": False, "error": str(_la_e)[:200]}
            self._send(200, json.dumps(_la_body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/orchestrator_status":
            import json as _json_ocs
            import time as _time_ocs
            # Read orchestrator state from brain directory
            _ocs_st, _ocs_src = _orch_state_terbaru()
            # Determine freshness
            _ocs_ts = float(_ocs_st.get("ts") or 0)
            _ocs_age = _time_ocs.time() - _ocs_ts if _ocs_ts else 9999
            _ocs_basi, _ocs_ok = _orch_batas_segar()
            _ocs_st["tersedia"] = bool(_ocs_st) and _ocs_age < _ocs_ok
            _ocs_st["basi"] = _ocs_age > _ocs_basi
            _ocs_st["usia_s"] = round(_ocs_age, 1)
            _ocs_st["sumber"] = _ocs_src
            # Inti keputusan (hold/entry/exit, model) dari berkas TERBARU; rincian 7 stage dari
            # berkas runner V2 bila ada (keduanya bisa ditulis oleh proses berbeda).
            if _ocs_st.get("v2_stages"):
                _ocs_st["v2_ts"] = _ocs_st.get("ts")
                _ocs_st["v2_usia_s"] = _ocs_st.get("usia_s")
                _ocs_st["v2_pipeline_ms"] = _ocs_st.get("pipeline_ms")
                _ocs_st["v2_n_market"] = _ocs_st.get("n_market")
                _ocs_st["v2"] = _orch_v2_tata_letak(_ocs_st)
                _ocs_st["peringatan"] = _orch_peringatan(_ocs_st, "v2")
            else:
                _v2s = _orch_v2_state()   # runner lama (nonaktif) — hanya bila masih ada berkasnya
                if _v2s and (time.time() - float(_v2s.get("ts") or 0)) < 900:
                    _ocs_st["v2_stages"] = _v2s.get("v2_stages")
                    _ocs_st["v2_ts"] = _v2s.get("ts")
                    _ocs_st["v2_usia_s"] = round(time.time() - float(_v2s.get("ts") or 0), 1)
                    _ocs_st["v2_pipeline_ms"] = _v2s.get("pipeline_ms")
                    _ocs_st["v2_n_market"] = _v2s.get("n_market")
                    _ocs_st["v2"] = _orch_v2_tata_letak(_v2s)
                _ocs_st["peringatan"] = _orch_peringatan(_ocs_st, _ocs_src)
            body = {"ok": True, "state": _ocs_st, "log_stats": {}}
            self._send(200, _json_ocs.dumps(body, default=str).encode("utf-8"), "application/json")
            return


        if path == "/api/brain_status":
            import json as _j_bs
            # Cloud status from orchestrator
            _orch, _ = _orch_state_terbaru()
            _cloud_model = _orch.get("model", "unknown")
            _cloud_ok = bool(_orch) and (time.time() - float(_orch.get("ts") or 0)) < _orch_batas_segar()[1]
            # Local LLM status
            _local_model = "qwen2.5-7b"
            _local_ok = False
            try:
                import urllib.request
                _r = urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2)
                _local_ok = _r.status == 200
            except Exception:
                pass
            # LLM stats from decisions
            _dec_file = _REPO / "data" / "brain" / "memory_decisions.jsonl"
            _dec_lines = []
            try:
                _f = open(_dec_file, encoding="utf-8")
                _all = _f.readlines()
                _f.close()
                _dec_lines = _all[-60:]
            except Exception:
                pass
            _cloud_n = 0
            _local_n = 0
            _last_line = ""
            for _dl in _dec_lines:
                try:
                    _dd = _j_bs.loads(_dl)
                    _cloud_n += 1
                    if _dd.get("ts_str"):
                        _last_line = _dd["ts_str"]
                except Exception:
                    pass
            # Decisions age
            _dec_age = 9999
            _dec_entries = 0
            _dec_exits = 0
            _dec_holds = 0
            _dec_generated = ""
            if _dec_lines:
                try:
                    _last = _j_bs.loads(_dec_lines[-1])
                    _dec_age = time.time() - float(_last.get("ts") or 0)
                    _dec_entries = len(_last.get("entries") or [])
                    _dec_exits = len(_last.get("exits") or [])
                    _dec_holds = len(_last.get("holds") or [])
                    _dec_generated = _last.get("ts_str", "")
                except Exception:
                    pass
            # News
            _news_items = 0
            _news_sectors = 0
            _news_macro = "N/A"
            try:
                _ns = _j_bs.loads((_REPO / "data" / "live" / "runtime_state.json").read_text(encoding="utf-8"))
                _ni = _ns.get("news_intelligence") or {}
                _news_items = _ni.get("item_count") or 0
                _news_sectors = _ni.get("sector_count") or 0
                _news_macro = _ni.get("macro_risk") or "N/A"
            except Exception:
                pass
            # Fix: macro_risk should be a string label, not an object
            _macro_str = "N/A"
            if isinstance(_news_macro, dict):
                _macro_str = _news_macro.get("risk_level") or _news_macro.get("macro_label") or "N/A"
            elif isinstance(_news_macro, str):
                _macro_str = _news_macro
            # Fix: age_s from orchestrator_state ts, not from decisions
            _orch_age = time.time() - float(_orch.get("ts") or 0) if _orch else 9999
            _orch_entries = len(_orch.get("entries") or [])
            _orch_exits = len(_orch.get("exits") or [])
            _orch_holds = _orch.get("n_holds") or 0
            body = {
                "ok": True,
                "cloud": {"status": "AKTIF" if _cloud_ok else "MATI", "model": _cloud_model},
                "local": {"status": "AKTIF" if _local_ok else "MATI", "model": _local_model},
                "llm_stats": {"cloud_ok": _cloud_n, "local_ok": _local_n, "total_ok": _cloud_n + _local_n, "brain_entries": _orch_entries, "brain_exits": _orch_exits, "last_line": _last_line},
                "decisions": {"age_s": round(_orch_age, 1), "entries": _orch_entries, "exits": _orch_exits, "holds": _orch_holds, "generated_at": _dec_generated},
                "news": {"items": _news_items, "sectors": _news_sectors, "macro_risk": _macro_str},
            }
            self._send(200, _j_bs.dumps(body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/brain_reasoning":
            import json as _j_br
            _br_file = _REPO / "data" / "brain" / "memory_decisions.jsonl"
            _br_rows = []
            try:
                _f = open(_br_file, encoding="utf-8")
                _all = _f.readlines()
                _f.close()
                for _l in _all[-20:]:
                    try:
                        _d = _j_br.loads(_l)
                        _ents = _d.get("entries") or []
                        _exs = _d.get("exits") or []
                        _hds = _d.get("holds") or []
                        _ana = _d.get("analysis") or ""
                        if _ents or _exs or _hds or _ana:
                            _br_rows.append({
                                "ts_str": _d.get("ts_str"),
                                "entries": _ents,
                                "exits": _exs,
                                "holds": _hds,
                                "analysis": str(_ana)[:300],
                            })
                    except Exception:
                        pass
            except Exception:
                pass
            # Also include orchestrator analysis
            _orch_analysis = ""
            try:
                _orch_tmp, _ = _orch_state_terbaru()
                _orch_analysis = _orch_tmp.get("analysis", "")
            except Exception:
                pass
            if _orch_analysis and not _br_rows:
                _br_rows = [{"ts_str": "now", "entries": [], "exits": [], "holds": [], "analysis": _orch_analysis}]
            # Load pair scores for frontend
            _br_pair_scores = {}
            try:
                _br_pair_scores = _j_br.loads((_REPO / "data" / "brain" / "memory_scores.json").read_text(encoding="utf-8"))
            except Exception:
                pass
            body = {"ok": True, "decisions": _br_rows, "memory": _br_pair_scores, "orchestrator_analysis": _orch_analysis}
            self._send(200, _j_br.dumps(body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/brain_reviews":
            import json as _j_brv
            _brv_file = _REPO / "data" / "brain" / "exit_reviews.jsonl"
            _brv_rows = []
            try:
                _f = open(_brv_file, encoding="utf-8")
                _all = _f.readlines()
                _f.close()
                for _l in _all[-20:]:
                    try:
                        _brv_rows.append(_j_brv.loads(_l))
                    except Exception:
                        pass
            except Exception:
                pass
            # Stats
            _brv_stats = {"total_reviews": len(_brv_rows), "total_lessons": 0}
            # 5 Okt 2026: dulu membaca lessons.jsonl (tidak ada) -> selalu "Belum ada pelajaran".
            # Sumber nyata: lessons.json (review mandiri: statistik + analisis LLM) dan
            # exit_lessons.json (review exit pasca-trade).
            _brv_lessons = []
            try:
                _bd3 = _REPO / "data" / "brain"
                try:
                    _l1 = _j_brv.loads((_bd3 / "lessons.json").read_text(encoding="utf-8")).get("lessons", [])
                except Exception:
                    _l1 = []
                try:
                    _l2 = _j_brv.loads((_bd3 / "exit_lessons.json").read_text(encoding="utf-8")).get("lessons", [])
                except Exception:
                    _l2 = []
                for _x in _l1:
                    if isinstance(_x, dict):
                        _brv_lessons.append({
                            "ts": _x.get("ts", ""), "source": _x.get("source", "review"),
                            "lesson": _x.get("lesson", "") + (("  [bukti: " + _x["evidence"] + "]") if _x.get("evidence") else ""),
                        })
                for _x in _l2:
                    if isinstance(_x, dict):
                        _t = _x.get("timestamp")
                        _brv_lessons.append({
                            "ts": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(_t))) if _t else "",
                            "source": "exit_review",
                            "lesson": "%s %s: %s" % (_x.get("pair", ""), _x.get("verdict", ""), _x.get("detail", "")),
                        })
                _brv_lessons.sort(key=lambda r: str(r.get("ts", "")))
                _brv_lessons = _brv_lessons[-40:]
                _brv_stats["total_lessons"] = len(_brv_lessons)
            except Exception:
                pass
            # Memory (pair trade counts)
            _brv_mem = {"decisions": 0, "outcomes": len(_brv_rows)}
            try:
                _brv_ms = _j_brv.loads((_REPO / "data" / "brain" / "memory_scores.json").read_text(encoding="utf-8"))
                _brv_mem["decisions"] = sum(s.get("trades", 0) for s in _brv_ms.values())
            except Exception:
                pass
            try:
                from core.brain import v2_experience as _vx
                _xs = _vx.get().get("pelajaran") or []
                _brv_lessons = (_brv_lessons + _xs)[-40:]
                _brv_stats["total_lessons"] = len(_brv_lessons)
                _brv_mem["decisions"] = max(_brv_mem["decisions"], _vx.get().get("n_berlabel", 0))
            except Exception:
                pass
            body = {"ok": True, "reviews": _brv_rows, "stats": _brv_stats, "memory": _brv_mem, "lessons": _brv_lessons}
            self._send(200, _j_brv.dumps(body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/memory_status":
            import json as _j_ms
            _ms_scores = {}
            _ms_lessons = []
            try:
                _ms_scores = _j_ms.loads((_REPO / "data" / "brain" / "memory_scores.json").read_text(encoding="utf-8"))
            except Exception:
                pass
            try:
                _f = open(_REPO / "data" / "brain" / "lessons.jsonl", encoding="utf-8")
                for _l in _f.readlines()[-10:]:
                    try:
                        _ms_lessons.append(_j_ms.loads(_l))
                    except Exception:
                        pass
                _f.close()
            except Exception:
                pass
            # 5 Okt 2026: sebelumnya trade_analytics/adaptive_sltp/ai_journal/trading_style
            # bernilai tetap 0/EMPTY dan lessons dibaca dari lessons.jsonl yang tidak ada.
            # Sekarang semuanya dihitung dari berkas yang benar-benar dipakai bot.
            _bd = _REPO / "data" / "brain"

            def _jl(path, key=None):
                try:
                    d = _j_ms.loads(path.read_text(encoding="utf-8"))
                    return d.get(key, []) if key else d
                except Exception:
                    return None

            _les = _jl(_bd / "lessons.json", "lessons") or []
            _xles = _jl(_bd / "exit_lessons.json", "lessons") or []
            _ms_lessons = (_les + _xles)[-10:] if (_les or _xles) else _ms_lessons
            _q = _jl(_bd / "exit_review_queue.json") or []
            _ta = _jl(_bd / "trade_analytics.json") or {}
            _sl = _jl(_REPO / "data" / "analysis" / "adaptive_sltp_cache.json") or {}
            _n_les = len(_les) + len(_xles)
            _n_ta = int(_ta.get("total_trades") or 0) if isinstance(_ta, dict) else 0
            _n_sl = len(_sl.get("pairs", {})) if isinstance(_sl, dict) else 0
            _n_jr = _hitung_baris_cached(_REPO / "data" / "ai_journal" / "candidates.jsonl")
            _n_rev = _hitung_baris_cached(_bd / "exit_reviews.jsonl")
            _n_md = _hitung_baris_cached(_bd / "memory_decisions.jsonl")
            _md_hari = _keputusan_master_hari_ini(_bd / "memory_decisions.jsonl")
            _style_f = _jl(_bd / "trading_style.json")
            _style = (_style_f or {}).get("style") if isinstance(_style_f, dict) else None
            _ok = lambda n: "OK" if n else "EMPTY"
            _ms_systems = {
                "memory_scores": {"count": len(_ms_scores), "status": _ok(_ms_scores)},
                "lessons": {"count": _n_les, "status": _ok(_n_les)},
                "exit_reviews": {"count": _n_rev, "status": _ok(_n_rev)},
                "exit_queue": {"count": len(_q), "pnl_filled": sum(1 for x in _q if isinstance(x, dict) and x.get("pnl_quote") is not None),
                               "status": _ok(len(_q))},
                "trade_analytics": {"count": _n_ta, "status": _ok(_n_ta)},
                "pair_history": {"count": len(_ms_scores), "status": _ok(_ms_scores)},
                "adaptive_sltp": {"count": _n_sl, "status": _ok(_n_sl)},
                "ai_journal": {"count": _n_jr, "status": _ok(_n_jr)},
                "trading_style": {"style": (_style or "DAY_TRADE (default)"), "status": "OK"},
                "memory_decisions": {"count": _md_hari, "total": _n_md, "status": _ok(_n_md)},
            }
            body = {"ok": True, "systems": _ms_systems, "scores": _ms_scores, "lessons": _ms_lessons, "pair_count": len(_ms_scores)}
            self._send(200, _j_ms.dumps(body, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/ollama_usage":
            import json as _j_ou
            # 5 Okt 2026: kuota/biaya Ollama TIDAK dilacak oleh bot (dulu menampilkan
            # "$0 / $20 (0%) - 0 request" yang menyesatkan). Yang bisa dibuktikan dari data:
            # jumlah keputusan Master (satu panggilan Master = satu baris memory_decisions).
            _bd2 = _REPO / "data" / "brain"
            _ou_data = {
                "ok": True, "tracked": False,
                "master_hari_ini": _keputusan_master_hari_ini(_bd2 / "memory_decisions.jsonl"),
                "master_total": _hitung_baris_cached(_bd2 / "memory_decisions.jsonl"),
                "models": [],
            }
            self._send(200, _j_ou.dumps(_ou_data, default=str).encode("utf-8"), "application/json")
            return

        if path == "/api/trade_history.csv":
            csv_text = build_trade_history_csv(period)
            fname = f"jarvis_trade_history_{str(period or '7d').strip().lower()}.csv"
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            data = csv_text.encode("utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", self._cors_origin())
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/report/pdf":
            report_id = (qs.get("report") or [""])[0].strip().lower()
            if not report_id:
                self._send(400, b'{"error":"missing report query param"}', "application/json")
                return
            try:
                from core.reports.forensic_report_hub import generate_report_pdf_bytes

                pdf_bytes, fname = generate_report_pdf_bytes(report_id)
            except ValueError as exc:
                self._send(404, json.dumps({"error": str(exc)}).encode("utf-8"), "application/json")
                return
            except Exception as exc:
                self._send(
                    500,
                    json.dumps({"error": f"pdf_failed: {exc}"[:300]}).encode("utf-8"),
                    "application/json",
                )
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/pdf")
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.send_header("Content-Length", str(len(pdf_bytes)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", self._cors_origin())
            self.end_headers()
            self.wfile.write(pdf_bytes)
            return

        if path in ("/", "/index.html"):
            try:
                self._send(200, _HTML.read_bytes(), "text/html; charset=utf-8")
            except OSError:
                self._send(500, b"index.html missing", "text/plain")
            return

        if path.startswith("/static/"):
            static = _static_file_body(path)
            if static:
                code, data, ctype = static
                self._send(code, data, ctype, cache_control="public, max-age=86400")
                return
            self._send(404, b'{"error":"not found"}', "application/json")
            return

        if path.startswith("/api/icon/"):
            sym = path[len("/api/icon/") :].upper().strip()
            icon = fetch_token_icon_bytes(sym) if sym else None
            if not icon:
                self._send(404, b"", "image/png")
                return
            data, ctype = icon
            self._send(200, data, ctype, cache_control="public, max-age=86400")
            return

        computed = _COMPUTED.get(path)
        if computed:
            payload = json.loads(_computed_body(computed).decode("utf-8"))
            cookies = _dashboard_cache_cookies(payload if isinstance(payload, dict) else {})
            self._send(
                200,
                json.dumps(payload, default=str).encode("utf-8"),
                "application/json",
                cookies=cookies,
            )
            return

        if path == "/api/ops/forensic":
            fp = _REPO / "data" / "ops" / "forensic_audit_latest.json"
            try:
                data = fp.read_bytes() if fp.is_file() else b"{}"
            except OSError:
                data = b"{}"
            self._send(200, data, "application/json")
            return

        if path == "/api/connection":
            try:
                from dashboard.hermes_api import _connection_status
                payload = {"ok": True, "data": _connection_status()}
            except Exception as e:
                payload = {"ok": False, "error": str(e)}
            self._send(200, json.dumps(payload, default=str).encode("utf-8"), "application/json")
            return

        target = FILE_ROUTES.get(path)
        if target is None:
            self._send(404, b'{"error":"not found"}', "application/json")
            return

        is_csv = target.suffix == ".csv"
        try:
            # 2026-08-22: CSV besar (equity_curve.csv sempat 13,6 MB / 402k baris)
            # dulu dikirim UTUH tiap request -> dashboard berat. Kini hanya ekor
            # file yang dikirim; grafik tidak butuh seluruh riwayat tick.
            data = _tail_csv_bytes(target) if is_csv else target.read_bytes()
        except OSError:
            data = b"" if is_csv else b"{}"
        self._send(200, data, "text/csv" if is_csv else "application/json")

    def log_message(self, *args) -> None:
        return


def _logo_cache_warmup() -> None:
    try:
        ensure_logo_cache(force=False)
    except Exception:
        pass


def main() -> None:
    threading.Thread(target=_logo_cache_warmup, name="logo-cache-warmup", daemon=True).start()
    threading.Thread(target=_cockpit_writer_loop, name="cockpit-writer", daemon=True).start()
    threading.Thread(target=_state_writer_loop, name="state-writer", daemon=True).start()
    threading.Thread(target=_panel_warm_loop, name="panel-warm", daemon=True).start()
    # Prime cockpit + state cache before first request
    try:
        _cockpit_cache["payload"] = resolve_cockpit(build_cockpit())
        _cockpit_cache["ts"] = time.time()
    except Exception:
        pass
    try:
        _state_cache["payload"] = resolve_state(build_state_enriched())
        _state_cache["ts"] = time.time()
    except Exception:
        pass
    try:
        from dashboard.data_bridge import build_trade_history

        _trade_history_cache["payloads"] = {
            p: build_trade_history(p) for p in ("24h", "7d", "30d")
        }
        _trade_history_cache["ts"] = time.time()
    except Exception:
        pass
    try:
        print("Dashboard ready (pair icons: Bybit CDN → Binance fallback via /api/icon/)")
    except Exception:
        pass

    try:                                                               # shadow trade Jev: utas latar, gagal tidak menghalangi dashboard
        from core.brain import jev_shadow as _js_mulai
        print("Shadow trade Jev:", "berjalan" if _js_mulai.mulai_latar() else "tidak aktif")
    except Exception as _js_mulai_e:
        print("Shadow trade Jev gagal dimulai:", type(_js_mulai_e).__name__)

    srv = ThreadingHTTPServer((_BIND_HOST, _PORT), Handler)

    # ── bind ganda (2026-09-16) ─────────────────────────────────────────
    # Bind ke satu IP Tailscale saja mematikan 127.0.0.1: dashboard tidak
    # bisa dibuka di Mac sendiri dan health-check lokal gagal. Jadi saat
    # bind utama bukan localhost, jalankan listener KEDUA di 127.0.0.1.
    #
    # Dua soket terpisah, bukan 0.0.0.0. Alasannya: 0.0.0.0 membuat
    # /api/hermes/* terjangkau dari SETIAP jaringan yang sedang dipakai
    # laptop (WiFi kafe, hotspot) — hanya dilindungi token. Dua soket
    # eksplisit membatasi jangkauan ke localhost + tailnet saja.
    local_srv = None
    if _BIND_HOST not in ("127.0.0.1", "localhost", "0.0.0.0"):
        try:
            local_srv = ThreadingHTTPServer(("127.0.0.1", _PORT), Handler)
            threading.Thread(target=local_srv.serve_forever, daemon=True).start()
        except OSError as exc:
            print(f"WARNING: listener localhost gagal ({exc}) — "
                  f"dashboard hanya bisa dibuka lewat {_BIND_HOST}")

    if local_srv is not None:
        print(f"Jarvis HTML dashboard (zero-API) → http://127.0.0.1:{_PORT}")
    if _BIND_HOST not in ("127.0.0.1", "localhost"):
        print(f"Remote bind active → http://{_BIND_HOST}:{_PORT}")
        print("  (dari luar localhost hanya /api/hermes/* yang tersedia)")
    print("Reads bot JSON only. No exchange calls. Ctrl-C to stop.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()
        if local_srv is not None:
            local_srv.shutdown()


if __name__ == "__main__":
    main()