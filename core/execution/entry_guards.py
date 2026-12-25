"""
Entry guards — 2026-07-15.

Dua gate di titik commit entry (main._commit_qualified_entry):

1. majors_slot_guard — kuota slot untuk MAJOR_CRYPTO_BASES.
   Reserve N slot supaya alt tidak memonopoli book.

2. candle_confirmation_guard — tolak entry bila candle TIMEFRAME_PRIMARY yang
   terakhir CLOSE berwarna merah (close < open). BELUM terbukti —
   semua blokir dicatat ke data/analytics/entry_guard_blocks.jsonl berikut harga,
   supaya bisa divalidasi dari data (berapa yang diblokir lalu naik vs turun).

Kedua gate default OFF via config; diaktifkan lewat .env.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_BLOCK_LOG_PATH = os.path.join("data", "analytics", "entry_guard_blocks.jsonl")
_log_lock = threading.Lock()


def _log_block(record: dict) -> None:
    """Best-effort JSONL append; never raises into the entry path."""
    try:
        record = dict(record)
        record.setdefault("ts", time.time())
        line = json.dumps(record, default=str)
        with _log_lock:
            os.makedirs(os.path.dirname(_BLOCK_LOG_PATH), exist_ok=True)
            with open(_BLOCK_LOG_PATH, "a") as fh:
                fh.write(line + "\n")
    except Exception:
        log.debug("entry_guard block log failed", exc_info=True)


def _pair_base(pair: str) -> str:
    p = str(pair or "").strip().upper()
    return p.split("/")[0] if "/" in p else p


def _major_bases() -> frozenset[str]:
    raw = getattr(config, "MAJOR_CRYPTO_BASES", ()) or ()
    return frozenset(str(x).strip().upper() for x in raw if str(x).strip())


def _count_open_alt_positions(engine: Any) -> int:
    majors = _major_bases()
    n = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = raw
        try:
            from execution import _unwrap_position

            pos = _unwrap_position(raw) or raw
        except Exception:
            pass
        pair = str(getattr(pos, "pair", "") or "")
        if not pair:
            continue
        if _pair_base(pair) not in majors:
            n += 1
    return n


def majors_slot_guard(pair: str, engine: Any) -> tuple[bool, str]:
    """
    Returns (allowed, reason). Blocks ALT entries when non-major positions
    already occupy MAX_OPEN_POSITIONS - MAJORS_RESERVED_SLOTS slots.
    Majors always pass this guard.
    """
    try:
        reserved = int(getattr(config, "MAJORS_RESERVED_SLOTS", 0) or 0)
    except (TypeError, ValueError):
        reserved = 0
    if reserved <= 0:
        return True, ""
    if _pair_base(pair) in _major_bases():
        return True, ""
    max_open = int(getattr(config, "MAX_OPEN_POSITIONS", 12) or 12)
    alt_cap = max(1, max_open - reserved)
    n_alt = _count_open_alt_positions(engine)
    if n_alt >= alt_cap:
        reason = f"alt_slots_full:{n_alt}/{alt_cap}(reserved_majors={reserved})"
        _log_block({"guard": "majors_slot", "pair": pair, "reason": reason,
                    "n_alt": n_alt, "alt_cap": alt_cap})
        return False, reason
    return True, ""


_ENTRY_CTX_PATH = os.path.join("data", "analytics", "entry_context_log.jsonl")
_ctx_last: dict[str, float] = {}


_ABORT_PATH = os.path.join("data", "analytics", "entry_funnel_aborts.jsonl")

# Pola pesan log yang menandakan alasan gagal jadi posisi -> kode ringkas.
# Urutan penting: yang paling spesifik dulu.
_ABORT_PATTERNS = (
    ("SKIP PAPER — orderbook error", "orderbook_error"),
    ("SKIP PAPER — ask=0", "ask_zero"),
    ("SKIP — qty=0", "qty_zero"),
    ("sector_crowd_block", "sector_crowd_block"),
    ("LIVE_SKIP compression", "compression"),
    ("ENTRY_GUARD_SKIP", "entry_guard"),
    ("min_notional", "min_notional"),
    ("insufficient", "insufficient_balance"),
    ("position_cap", "position_cap"),
    ("blacklist", "blacklist"),
    ("cooldown", "cooldown"),
)


# Penolakan terstruktur: "reject:<kategori>:<detail>" — dipancarkan ASYM_GUARD
# dan lapisan lain lewat [ENTRY_SKIP]. Pola ini TIDAK ada di _ABORT_PATTERNS
# sampai 2026-09-16, sehingga 10.283 record (42% dari seluruh abort) tercatat
# sebagai "unknown" padahal alasannya tertulis lengkap di messages.
# Ditemukan Hermes; diverifikasi: 100% record unknown memuat alasan yang bisa
# diekstrak. Dua terbesar: asym_entry_final_score (6.199) dan
# asym_entry_ml_confidence (6.113).
_REJECT_RE = re.compile(r"reject:([a-z_]+):([a-z_0-9]+)", re.I)


def classify_abort(messages: list[str]) -> str:
    """
    Ambil kode alasan pertama yang cocok; 'unknown' bila benar-benar tak ada.

    Urutan disengaja: pola terstruktur `reject:a:b` diperiksa LEBIH DULU karena
    lebih spesifik daripada pencocokan substring di _ABORT_PATTERNS. Kalau
    dibalik, "insufficient" di dalam pesan reject bisa menimpa label aslinya.
    """
    for msg in messages or ():
        m = _REJECT_RE.search(str(msg))
        if m:
            return f"{m.group(1).lower()}:{m.group(2).lower()}"
    for msg in messages or ():
        low = str(msg).lower()
        for needle, code in _ABORT_PATTERNS:
            if needle.lower() in low:
                return code
    return "unknown"


def log_entry_abort(
    pair: str,
    *,
    candidate_id: str = "",
    messages: list[str] | None = None,
    decision_trace: Any = None,
    price: Any = None,
    regime: Any = None,
    eff: Any = None,
) -> None:
    """
    Catat kandidat yang lolos semua gate tapi TIDAK jadi posisi (2026-08-08).

    Mencatat kandidat yang lolos gate tapi tidak menjadi posisi, supaya ada jejak.
    Menyimpan kode alasan + cuplikan pesan log agar pola 'unknown' bisa dikenali
    dan dipetakan ke pola baru belakangan.
    """
    try:
        msgs = [str(m) for m in (messages or [])][-12:]
        rec = {
            "ts": round(time.time(), 3),
            "pair": pair,
            # Kunci join ke jurnal AI (usul Hermes, 2026-09-16). WAJIB
            # dibangkitkan di HULU saat pair mulai dievaluasi, lalu dialirkan
            # ke sini DAN ke jurnal AI. Kalau tiap jalur membangkitkan sendiri,
            # ID-nya berbeda dan join mustahil — itu justru masalah yang
            # hendak ditutup. Kosong = pemanggil belum mengalirkannya.
            "candidate_id": candidate_id or "",
            "reason": classify_abort(msgs),
            "price": price,
            "regime": regime,
            "eff": eff,
            "messages": msgs,
        }
        dt = decision_trace if isinstance(decision_trace, dict) else {}
        for k in ("final_edge_score", "trap_probability", "predictive_confidence"):
            if dt.get(k) not in (None, ""):
                rec[k] = dt[k]
        with _log_lock:
            os.makedirs(os.path.dirname(_ABORT_PATH), exist_ok=True)
            with open(_ABORT_PATH, "a") as fh:
                fh.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        log.debug("log_entry_abort skipped", exc_info=True)


_SNAP_KEYS = (
    "final_edge_score", "structure_score", "structure_penalty", "predictive_confidence",
    "calibrated_confidence", "historical_confidence", "trap_probability", "size_mult",
    "memory_adjustment", "veto_severity", "structure_state", "expansion_state",
    "market_risk_multiplier", "execution_quality", "continuation_score", "ml_confidence",
    "final_score", "market_score", "edge", "grade", "entry_type", "momentum_state",
)


def build_feature_snapshot(
    decision_trace: Any = None, predictive_pre: Any = None
) -> dict:
    """
    Snapshot ringkas fitur saat KEPUTUSAN entry (2026-08-01).

    Akar masalah yang diperbaiki: bot menghitung trap_probability,
    predictive_confidence, execution_quality dll di decision trace, tapi nilai
    itu tidak ikut tersimpan ke catatan trade — di catatan lesson semuanya nol,
    sehingga pola trade menang tidak bisa ditambang. Snapshot ini disisipkan ke
    signal.feature_payload (dibaca extract_entry_context lewat kunci
    'decision_trace'/'predictive_pre') dan dicatat ke entry_context_log.
    """
    dt = decision_trace if isinstance(decision_trace, dict) else {}
    pre = predictive_pre if isinstance(predictive_pre, dict) else {}
    out_dt = {k: dt[k] for k in _SNAP_KEYS if k in dt and dt[k] not in (None, "")}
    out_pre = {k: pre[k] for k in _SNAP_KEYS if k in pre and pre[k] not in (None, "")}
    for extra in ("combined_entry_confidence", "execution_quality_prediction"):
        if extra in pre and pre[extra] not in (None, ""):
            out_pre[extra] = pre[extra]
    # Cermin ke slot yang benar-benar dibaca extract_entry_context():
    #  predictive_confidence -> predictive_pre ; continuation/momentum -> shadow_mce
    # (tanpa ini nilai dari decision_trace terabaikan — ketahuan saat uji e2e).
    out_sm: dict = {}
    if "predictive_confidence" not in out_pre and dt.get("predictive_confidence"):
        out_pre["predictive_confidence"] = dt["predictive_confidence"]
    for src in (dt, pre):
        if not out_sm.get("continuation_score") and src.get("continuation_score"):
            out_sm["continuation_score"] = src["continuation_score"]
        if not out_sm.get("momentum_state") and src.get("momentum_state"):
            out_sm["momentum_state"] = src["momentum_state"]
    return {"decision_trace": out_dt, "predictive_pre": out_pre, "shadow_mce": out_sm}


def attach_feature_snapshot(signal: Any, decision_trace: Any, predictive_pre: Any) -> None:
    """Sisipkan snapshot ke signal.feature_payload (non-destruktif, fail-open)."""
    try:
        snap = build_feature_snapshot(decision_trace, predictive_pre)
        if not any(snap.values()):
            return
        fp = getattr(signal, "feature_payload", None)
        fp = dict(fp) if isinstance(fp, dict) else {}
        for key in ("decision_trace", "predictive_pre", "shadow_mce"):
            existing = fp.get(key)
            merged = dict(existing) if isinstance(existing, dict) else {}
            merged.update(snap[key])  # nilai baru menang bila bentrok
            fp[key] = merged
        signal.feature_payload = fp
    except Exception:
        log.debug("attach_feature_snapshot skipped", exc_info=True)


def log_entry_context(pair: str, df_primary: Any, decision_trace: Any = None,
                      predictive_pre: Any = None, market: Any = None) -> None:
    """
    Pencatatan PASIF status golden-cross/EMA saat entry (2026-07-24, usulan
    user: GC scanner ala IHSG). Tidak mengubah perilaku — murni instrumentasi
    agar hipotesis "hanya entry saat struktur EMA bullish" bisa divalidasi
    dari trade sendiri sebelum dijadikan gate.
    """
    try:
        if df_primary is None or len(df_primary) < 60:
            return
        _iv = float(getattr(config, "ENTRY_CTX_LOG_INTERVAL_S", 900) or 900)
        if _iv > 0:
            _now = time.time()
            if _now - _ctx_last.get(pair, 0.0) < _iv:
                return
            _ctx_last[pair] = _now
        close = df_primary["close"]
        px = float(close.iloc[-1])
        e20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
        e50 = float(close.ewm(span=50, adjust=False).mean().iloc[-1])
        e200 = (
            float(close.ewm(span=200, adjust=False).mean().iloc[-1])
            if len(close) >= 200 else 0.0
        )
        rec = {
            "ts": time.time(),
            "pair": pair,
            "px": px,
            "px_gt_ema20": px > e20,
            "ema20_gt_ema50": e20 > e50,
            "gc_full": bool(e200 > 0 and px > e20 > e50 > e200),
            "ema20": e20, "ema50": e50, "ema200": e200,
        }
        snap = build_feature_snapshot(decision_trace, predictive_pre)
        for src in (snap["decision_trace"], snap["predictive_pre"]):
            for k, v in src.items():
                rec.setdefault(k, v)
        # Kondisi pasar saat entry (2026-08-22) — breadth adalah variabel yang
        # bergerak saat hasil bot berbalik 20 Ags (0,15-0,29 -> 0,6), sementara
        # btc_bias tetap "bullish" sepanjang periode untung MAUPUN rugi.
        # Direkam agar hipotesis "bot hanya untung di breadth tinggi" bisa
        # divalidasi train/test setelah data terkumpul.
        if isinstance(market, dict):
            for k in ("breadth_ratio", "btc_bias", "momentum_quality_index",
                      "bullish_count", "bearish_count", "regime"):
                if market.get(k) not in (None, ""):
                    rec[f"mkt_{k}"] = market[k]
        with _log_lock:
            os.makedirs(os.path.dirname(_ENTRY_CTX_PATH), exist_ok=True)
            with open(_ENTRY_CTX_PATH, "a") as fh:
                fh.write(json.dumps(rec) + "\n")
    except Exception:
        log.debug("[%s] entry context log skipped", pair, exc_info=True)


def candle_confirmation_guard(pair: str, df_primary: Any) -> tuple[bool, str]:
    """
    Returns (allowed, reason). Requires the last CLOSED primary-timeframe
    candle to be green (close > open). df_primary rows: last row is the
    forming candle -> inspect iloc[-2].

    Fail-open: any data problem allows the entry (guard must never be the
    reason the bot can't trade at all).
    """
    if not bool(getattr(config, "ENTRY_CANDLE_CONFIRMATION_ENABLED", False)):
        return True, ""
    try:
        if df_primary is None or len(df_primary) < 3:
            return True, ""
        last_closed = df_primary.iloc[-2]
        o = float(last_closed["open"])
        c = float(last_closed["close"])
        if o <= 0 or c <= 0:
            return True, ""
        if c > o:
            return True, ""
        reason = f"last_candle_red:open={o:.8g},close={c:.8g}"
        # HERMES_GATE_EXPERIMENT: catat veto candle ke missed_edge.jsonl
        try:
            from core.analytics.missed_edge_tracker import record_defensive_veto

            _exp_px = float(df_primary.iloc[-2]["close"])
            if _exp_px > 0:
                record_defensive_veto(
                    pair=pair,
                    veto_reason="GATE_CANDLE_RED",
                    price=_exp_px,
                )
        except Exception:
            pass
        _log_block({
            "guard": "candle_confirmation", "pair": pair, "reason": reason,
            "candle_open": o, "candle_close": c,
            "candle_chg_pct": round((c / o - 1) * 100, 4),
        })
        return False, reason
    except Exception:
        log.debug("[%s] candle confirmation guard fail-open", pair, exc_info=True)
        return True, ""
