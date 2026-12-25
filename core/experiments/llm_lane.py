"""
JALUR LLM — eksperimen terisolasi (2026-09-17).

PERTANYAAN YANG DIJAWAB
────────────────────────────────────────────────────────────────────────
Bot rule-based belum menemukan edge: banyak hipotesis diuji atas fitur
teknikal turunan harga, 0 lolos. Pertanyaan user: apakah LLM sebagai
pengambil keputusan bisa lebih baik?

Jalur ini menjawabnya dengan cara yang bisa dibantah — bukan dengan
pendapat. LLM memutuskan SEMUANYA di buku terpisah; rule engine tetap
jalan di bukunya sendiri; setelah beberapa ratus keputusan, dua buku
dibandingkan pada pasar dan periode yang sama.

POLA ISOLASI — disalin dari core/experiments/short_lane.py
────────────────────────────────────────────────────────────────────────
short_lane berjalan 3 bulan berdampingan tanpa pernah menyentuh satu
order pun di jalur utama, dan memberi vonis tegas (10.000 -> 1.860,
hipotesis short terbantah). Pola yang sama dipakai di sini:

  • modal sendiri, state sendiri, file sendiri
  • NOL referensi ke engine/risk/posisi jalur utama
  • hanya MEMBACA harga; tidak pernah menulis ke state mana pun
  • satu titik masuk (consider_entry) dan satu titik kelola (manage)

ATURAN YANG TIDAK BOLEH DILANGGAR SAAT MENGUBAH FILE INI
────────────────────────────────────────────────────────────────────────
 1. Tidak ada import dari execution.py / main.py / core.risk.
 2. Tidak ada fungsi di sini yang mengembalikan nilai yang dipakai jalur
    utama untuk memutuskan apa pun. Pemanggilnya mengabaikan hasilnya.
 3. Panggilan LLM TIDAK BOLEH berada di jalur commit yang memblokir.
    Ia dipanggil dari titik terpisah dengan timeout ketat; kalau gagal,
    jalur ini melewatkan kandidat — bukan menyendatkan bot.
 4. Kredensial dibaca dari ENV, tidak pernah di-log, tidak pernah masuk
    ke file state atau jurnal.

Semua nilai default MEMATIKAN jalur ini. LLM_LANE_ENABLED=1 di .env
untuk menyalakan.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable

import config

log = logging.getLogger(__name__)


# F5 (21 Sep 2026): pembatas laju log — peringatan "state berubah" muncul tiap
# siklus (62x dalam 2 menit) karena dashboard juga menulis file state yang sama.
# Catat maksimal sekali per menit supaya log tidak banjir tapi jejaknya tetap ada.
_RATE_LAST: dict = {}


def _rate(msg: str, *, every_s: float = 60.0) -> None:
    """log.info dengan pembatas laju per pesan (fail-safe: selalu catat pertama)."""
    try:
        _now = time.time()
        _last = float(_RATE_LAST.get(msg) or 0.0)
        if _now - _last < every_s:
            return
        _RATE_LAST[msg] = _now
        log.info(msg)
    except Exception:
        pass


_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_STATE_PATH = os.path.join(_REPO, "data", "experiments", "llm_lane_state.json")
_TRADES_PATH = os.path.join(_REPO, "data", "experiments", "llm_lane_trades.jsonl")
_DECISIONS_PATH = os.path.join(_REPO, "data", "experiments", "llm_lane_decisions.jsonl")

_LOCK = threading.Lock()
_STATE: dict[str, Any] | None = None


# ── konfigurasi (semua default MATI) ────────────────────────────────────
def _f(name: str, default: float) -> float:
    try:
        return float(getattr(config, name, default) or default)
    except (TypeError, ValueError):
        return default


def _i(name: str, default: int) -> int:
    try:
        return int(getattr(config, name, default) or default)
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return bool(getattr(config, "LLM_LANE_ENABLED", False))


def _capital() -> float:
    return _f("LLM_LANE_CAPITAL", 10_000.0)


def _max_positions() -> int:
    return _i("LLM_LANE_MAX_POSITIONS", 5)


def _position_pct() -> float:
    return _f("LLM_LANE_POSITION_PCT", 0.18)


def _fee_round_trip() -> float:
    """Fee realistis. Disamakan dengan jalur utama agar perbandingan adil."""
    return _f("FEE_ROUND_TRIP_TAKER", 0.0015)


def _max_decisions_per_day() -> int:
    """Pagar biaya. 0 = tanpa batas (tidak disarankan)."""
    return _i("LLM_LANE_MAX_DECISIONS_DAY", 40)


# ── state ───────────────────────────────────────────────────────────────
def _blank() -> dict[str, Any]:
    cap = _capital()
    return {
        "version": 1,
        "created_at": time.time(),
        "capital_initial": cap,
        "cash": cap,
        "equity": cap,
        "positions": {},          # pair -> dict
        "closed_count": 0,
        "realized_pnl": 0.0,
        "decisions_today": 0,
        "decisions_day": time.strftime("%Y-%m-%d"),
        "llm_calls": 0,
        "llm_errors": 0,
    }


def _load() -> dict[str, Any]:
    global _STATE
    # F4 (21 Sep 2026): cache _STATE tidak pernah kedaluwarsa -> kalau file
    # berubah di luar proses (restart / penulis lain), versi lama dipakai dan
    # menimpanya saat _save(). Pola sama ditemukan di short_lane.py dan
    # hermes_brain.py (keduanya sudah diperbaiki).
    _mt = 0.0
    try:
        if os.path.exists(_STATE_PATH):
            _mt = os.path.getmtime(_STATE_PATH)
    except Exception:
        _mt = 0.0
    if _STATE is not None:
        if _mt <= float(_STATE.get("_loaded_mtime") or 0.0):
            return _STATE
        _rate("[LLM_LANE] state berubah di luar proses — muat ulang")
        _STATE = None
    try:
        with open(_STATE_PATH, encoding="utf-8") as fh:
            _STATE = json.load(fh)
        if isinstance(_STATE, dict):
            _STATE["_loaded_mtime"] = _mt
    except Exception:
        _STATE = _blank()
        if isinstance(_STATE, dict):
            _STATE["_loaded_mtime"] = _mt
    return _STATE


def _save() -> None:
    st = _load()
    try:
        os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)
        tmp = _STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(st, fh, indent=1)
        os.replace(tmp, _STATE_PATH)
        # F7 (21 Sep 2026): catat mtime tulisan SENDIRI. Tanpa ini, _load()
        # berikutnya melihat mtime lebih baru, mengira ada penulis luar, lalu
        # MEMBUANG state di memori. Bug identik ditemukan & diperbaiki lebih
        # dulu di hermes_brain.py (bukti: pesan "berubah di luar proses" tiap
        # ~60 detik padahal tidak ada penulis kedua).
        try:
            st["_loaded_mtime"] = os.path.getmtime(_STATE_PATH)
        except Exception:
            pass
    except Exception:
        log.debug("[LLM_LANE] simpan state gagal", exc_info=True)


def _append(path: str, rec: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
    except Exception:
        log.debug("[LLM_LANE] tulis %s gagal", path, exc_info=True)


def _roll_day(st: dict[str, Any]) -> None:
    today = time.strftime("%Y-%m-%d")
    if st.get("decisions_day") != today:
        st["decisions_day"] = today
        st["decisions_today"] = 0


# ── titik sambung ke LLM — SENGAJA KOSONG ───────────────────────────────
# Diisi Hermes. Kontraknya ditetapkan DI SINI supaya isolasi tetap terjaga
# apa pun isi promptnya.
#
# Masukan  : dict fitur pre-entry (hanya yang diketahui SEBELUM entry)
# Keluaran : dict atau None
#     {"action": "enter" | "skip",
#      "confidence": 0.0-1.0,
#      "stop_pct": 0.005-0.10,        # jarak stop dari entry
#      "target_pct": 0.005-0.30,      # jarak target dari entry
#      "reason": "<=200 char"}
#
# WAJIB:
#   - timeout keras; kalau lewat, kembalikan None (jalur ini melewatkan
#     kandidat, bot utama tidak terpengaruh sama sekali)
#   - tidak boleh melempar exception ke pemanggil
#   - tidak boleh menerima fitur turunan-hasil (mfe, would_have_rallied,
#     harga setelah entry). Lihat _LEAKED di hypothesis_mill.py.
def _ask_llm(features: dict[str, Any]) -> dict[str, Any] | None:
    """
    Placeholder. Kembalikan None = jalur ini tidak mengambil keputusan.

    Hermes mengisi ini. Sampai terisi, jalur LLM berjalan tanpa membuka
    posisi apa pun — aman untuk dinyalakan lebih dulu guna memverifikasi
    isolasinya sebelum ada biaya LLM sama sekali.
    """
    return None


_LEAKED_FEATURE_KEYS = (
    "mfe", "mfe_frac", "mfe_pct", "would_have_rallied", "missed_score",
    "high_px", "low_px", "exit_", "pnl", "outcome", "result",
)


def _scrub(features: dict[str, Any]) -> dict[str, Any]:
    """
    Buang apa pun yang diturunkan dari harga SETELAH entry.

    Tanpa ini, LLM akan tampak jenius dan angkanya palsu — proyek ini sudah
    tiga kali tertipu pola yang sama (mfe_frac, beta regime, driver:low_trap).
    Penyaringan di sini, bukan di prompt: prompt bisa diubah siapa saja.
    """
    return {
        k: v for k, v in (features or {}).items()
        if not any(bad in str(k).lower() for bad in _LEAKED_FEATURE_KEYS)
    }


# ── keputusan masuk ─────────────────────────────────────────────────────
def consider_entry(pair: str, price: float, *, context: dict | None = None) -> bool:
    """
    Tawarkan satu kandidat ke jalur LLM.

    Pemanggil WAJIB mengabaikan nilai kembaliannya. Ia ada hanya untuk uji.
    """
    if not enabled():
        return False
    try:
        with _LOCK:
            st = _load()
            _roll_day(st)

            px = float(price or 0)
            if px <= 0 or pair in st["positions"]:
                return False
            if len(st["positions"]) >= _max_positions():
                return False
            cap_day = _max_decisions_per_day()
            if cap_day > 0 and st["decisions_today"] >= cap_day:
                return False

            feats = _scrub(dict(context or {}))
            feats["pair"] = pair

            st["decisions_today"] += 1
            st["llm_calls"] += 1
            t0 = time.perf_counter()
            verdict = _ask_llm(feats)
            latency_ms = (time.perf_counter() - t0) * 1000.0

            rec = {
                "ts": round(time.time(), 3),
                "pair": pair,
                "price": px,
                "latency_ms": round(latency_ms, 1),
                "verdict": verdict,
                "features_sent": sorted(feats),
            }
            if verdict is None:
                st["llm_errors"] += 1
                rec["outcome"] = "no_verdict"
                _append(_DECISIONS_PATH, rec)
                _save()
                return False

            if str(verdict.get("action") or "").lower() != "enter":
                rec["outcome"] = "skip"
                _append(_DECISIONS_PATH, rec)
                _save()
                return False

            notional = min(st["cash"], st["equity"] * _position_pct())
            if notional < 10.0:
                rec["outcome"] = "insufficient_cash"
                _append(_DECISIONS_PATH, rec)
                _save()
                return False

            stop_pct = max(0.005, min(0.10, float(verdict.get("stop_pct") or 0.03)))
            tgt_pct = max(0.005, min(0.30, float(verdict.get("target_pct") or 0.06)))
            qty = notional / px
            st["cash"] -= notional
            st["positions"][pair] = {
                "pair": pair,
                "entry_price": px,
                "qty": qty,
                "notional": notional,
                "opened_at": time.time(),
                "stop_price": px * (1.0 - stop_pct),
                "target_price": px * (1.0 + tgt_pct),
                "best_price": px,
                "llm_confidence": float(verdict.get("confidence") or 0),
                "llm_reason": str(verdict.get("reason") or "")[:200],
                "features": feats,
            }
            rec["outcome"] = "entered"
            rec["notional"] = round(notional, 2)
            _append(_DECISIONS_PATH, rec)
            _save()
            log.info("[LLM_LANE] MASUK %s @ %.8g notional=%.2f conf=%.2f",
                     pair, px, notional, float(verdict.get("confidence") or 0))
            return True
    except Exception:
        log.debug("[LLM_LANE] consider_entry dilewati", exc_info=True)
        return False


# ── kelola posisi ───────────────────────────────────────────────────────
def _close(st: dict[str, Any], pair: str, pos: dict, px: float, reason: str) -> None:
    fee = _fee_round_trip()
    gross = (px - pos["entry_price"]) * pos["qty"]
    fee_cost = pos["notional"] * fee
    net = gross - fee_cost
    st["cash"] += pos["notional"] + net
    st["realized_pnl"] += net
    st["closed_count"] += 1
    st["positions"].pop(pair, None)
    _append(_TRADES_PATH, {
        "ts": round(time.time(), 3),
        "pair": pair,
        "entry_price": pos["entry_price"],
        "exit_price": px,
        "qty": pos["qty"],
        "notional": round(pos["notional"], 2),
        "pnl": round(net, 4),
        "pnl_pct": round((px / pos["entry_price"] - 1.0) * 100 - fee * 100, 4),
        "fee_paid": round(fee_cost, 4),
        "hold_seconds": round(time.time() - pos["opened_at"], 1),
        "exit_reason": reason,
        "llm_confidence": pos.get("llm_confidence"),
        "llm_reason": pos.get("llm_reason"),
        "features": pos.get("features"),
    })
    log.info("[LLM_LANE] KELUAR %s @ %.8g pnl=%.2f (%s)", pair, px, net, reason)


def manage(price_of: Callable[[str], float]) -> None:
    """Perbarui posisi terbuka. Hanya MEMBACA harga; tidak menyentuh apa pun."""
    if not enabled():
        return
    try:
        with _LOCK:
            st = _load()
            if not st["positions"]:
                st["equity"] = st["cash"]
                _save()
                return
            for pair, pos in list(st["positions"].items()):
                try:
                    px = float(price_of(pair) or 0)
                except Exception:
                    continue
                if px <= 0:
                    continue
                pos["best_price"] = max(pos.get("best_price") or px, px)
                if px <= pos["stop_price"]:
                    _close(st, pair, pos, px, "STOP")
                elif px >= pos["target_price"]:
                    _close(st, pair, pos, px, "TARGET")
            eq = st["cash"]
            for pair, pos in st["positions"].items():
                try:
                    px = float(price_of(pair) or pos["entry_price"])
                except Exception:
                    px = pos["entry_price"]
                eq += pos["qty"] * px
            st["equity"] = eq
            _save()
    except Exception:
        log.debug("[LLM_LANE] manage dilewati", exc_info=True)


def snapshot() -> dict[str, Any]:
    """Ringkasan untuk dashboard / perbandingan. Read-only."""
    st = _load()
    cap = float(st.get("capital_initial") or _capital())
    eq = float(st.get("equity") or cap)
    return {
        "enabled": enabled(),
        "llm_wired": _ask_llm({}) is not None,
        "capital_initial": cap,
        "equity": round(eq, 2),
        "return_pct": round((eq / cap - 1.0) * 100, 3) if cap else 0.0,
        "realized_pnl": round(float(st.get("realized_pnl") or 0), 2),
        "open_positions": len(st.get("positions") or {}),
        "closed_count": int(st.get("closed_count") or 0),
        "llm_calls": int(st.get("llm_calls") or 0),
        "llm_errors": int(st.get("llm_errors") or 0),
        "decisions_today": int(st.get("decisions_today") or 0),
    }
