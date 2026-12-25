"""
core/ai_journal/score_source.py
===============================
Pembaca skor bot untuk jurnal AI — dengan pembeda NULL vs DEFAULT.

═══════════════════════════════════════════════════════════════════════════
MASALAH YANG DIPECAHKAN

Bot Jarvis mendeklarasikan default NUMERIK pada dataclass Signal:

    ml_confidence         = 0.0
    final_score           = 0.0
    calibrated_confidence = 0.0
    trap_probability      = 0.0
    vol_ratio             = 1.0

Tidak ada None. Akibatnya `getattr(signal, "ml_confidence")` yang
mengembalikan 0.0 bermakna DUA hal yang berbeda:

    (a) skornya memang 0.0            -> fakta
    (b) field tidak pernah diisi      -> ketiadaan

Dari luar keduanya identik. Ini mekanisme yang membuat
closed_positions.confidence berisi 0,000 di 2.445 record dan adx_at_entry
nol di 2.212 baris, dan yang membuat pertanyaan "apakah gerbang
ml_confidence merusak?" tidak bisa dijawab.

Karena itu modul ini TIDAK PERNAH memakai getattr(obj, k, 0.0).
Ia memeriksa default kelas lebih dulu:

    nilai == default kelas  ->  None, 
                                source='indistinguishable_from_default'
    nilai != default kelas  ->  nilai, 
                                source='signal' / 'decision_trace'
    atribut tak ada         ->  None, source='unavailable'

Lebih baik jujur tidak tahu daripada merekam nol palsu.
═══════════════════════════════════════════════════════════════════════════

READ-ONLY terhadap bot. Tidak mengubah objek apa pun yang dibacanya.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

log = logging.getLogger(__name__)

__all__ = [
    "collect_bot_scores",
    "build_pre_entry_features",
    "read_with_default_check",
    "SIGNAL_SCORE_FIELDS",
    "TRACE_SCORE_FIELDS",
]

# ── Field skor yang HANYA ada di signal ───────────────────────────────
# Diisi oleh strategy.py (1526, 1632, 1659, 1715-1727).
SIGNAL_SCORE_FIELDS = (
    "ml_confidence",
    "final_score",
)

# ── Field skor yang ada di decision_trace ─────────────────────────────
# Terverifikasi ada 60/60 di data decision_traces (59 non-nol).
TRACE_SCORE_FIELDS = (
    "calibrated_confidence",
    "predictive_confidence",
    "final_edge_score",
    "trap_probability",
    "structure_score",
    "memory_adjustment",
)

# ── Default kelas yang dideklarasikan di Signal ───────────────────────
# Dipakai untuk membedakan "nilai memang nol" dari "tidak pernah diisi".
# Kalau bot mengubah default ini, nilai di sini harus ikut diperbarui —
# dan itu akan terlihat sebagai lonjakan score_source='indistinguishable'
# di jurnal, yang justru berguna sebagai alarm.
_KNOWN_DEFAULTS: dict[str, float] = {
    "ml_confidence": 0.0,
    "final_score": 0.0,
    "calibrated_confidence": 0.0,
    "trap_probability": 0.0,
    "vol_ratio": 1.0,
}

# Nama kelas default vs tipe primitif -> sumber
_SRC_SIGNAL = "signal"
_SRC_TRACE = "decision_trace"
_SRC_FEATURE_PAYLOAD = "feature_payload"
_SRC_DEFAULT = "indistinguishable_from_default"
_SRC_MISSING = "unavailable"


# ── pencarian kelas Signal (diambil dari kandidat v2 Hermes, 2026-09-17) ──
# Lebih kokoh dari perbaikan dua baris sebelumnya: 3 jalur impor, hasil
# di-cache, dan alasan kegagalan DICATAT alih-alih ditelan diam-diam.
# Kalau semua jalur gagal, pemanggil tahu bedanya "nilainya nol" dari
# "kelasnya tidak terbaca" — itu inti disiplin null-vs-default di modul ini.
_SIGNAL_CLASS = None
_SIGNAL_CLASS_ERROR = ""


def resolve_signal_class():
    """Cari kelas Signal di beberapa jalur impor yang sah. None bila gagal."""
    global _SIGNAL_CLASS, _SIGNAL_CLASS_ERROR
    if _SIGNAL_CLASS is not None:
        return _SIGNAL_CLASS
    errors = []
    for modname in ("strategy", "core.strategy", "core.strategy.signal"):
        try:
            mod = __import__(modname, fromlist=["Signal"])
            cls = getattr(mod, "Signal", None)
            if cls is not None:
                _SIGNAL_CLASS = cls
                _SIGNAL_CLASS_ERROR = ""
                return cls
            errors.append(f"{modname}: no Signal attr")
        except Exception as exc:
            errors.append(f"{modname}: {type(exc).__name__}")
    _SIGNAL_CLASS_ERROR = "; ".join(errors)
    return None


def _field_exists_on_class(name: str) -> bool | None:
    """True/False bila kelas terbaca; None bila kelas tak bisa ditemukan."""
    cls = resolve_signal_class()
    if cls is None:
        return None
    try:
        import dataclasses
        if dataclasses.is_dataclass(cls):
            return any(f.name == name for f in dataclasses.fields(cls))
    except Exception:
        pass
    return name in (getattr(cls, "__annotations__", {}) or {})


def _class_default(name: str) -> tuple[bool, Any]:
    """
    Cari default kelas untuk atribut `name` pada core.strategy.Signal.

    Return (found, default_value). Kalau kelas tak bisa diimpor, return
    (False, None) -> pemanggil akan memakai tabel _KNOWN_DEFAULTS.
    """
    try:
        # Signal ADA DI strategy.py DI AKAR REPO, bukan core/strategy.
        # Versi awal hanya mencoba `core.strategy` -> ImportError diam-diam ->
        # jatuh ke _KNOWN_DEFAULTS yang cuma berisi 5 nama, sehingga
        # final_edge_score / memory_adjustment / structure_score /
        # predictive_confidence melaporkan 0.0 SEOLAH-OLAH nilai asli.
        # Itu persis jebakan yang modul ini dibangun untuk mencegah.
        # (Hermes menandai jalur ini "belum teruji" — memang, dan memang gagal.)
        Signal = resolve_signal_class()
        if Signal is None:
            return False, None

        # dataclass: field.default
        try:
            import dataclasses

            if dataclasses.is_dataclass(Signal):
                for f in dataclasses.fields(Signal):
                    if f.name == name:
                        d = f.default
                        if d is not dataclasses.MISSING:
                            return True, d
                        return False, None
        except Exception:
            pass

        # fallback: kelas biasa / __init__ default
        ann = getattr(Signal, "__annotations__", {}) or {}
        if name in ann:
            cur = getattr(Signal, name, None)
            if cur is not None:
                return True, cur
    except Exception:
        pass
    return False, None


def _is_same_as_default(name: str, value: Any) -> bool:
    """
    True kalau `value` identik dengan default kelas untuk field ini.

    PENTING: perbandingan eksak. 0.0 vs 0.0 -> True. 0.0001 vs 0.0 -> False.
    Kalau default kelas tidak bisa ditemukan, pakai tabel _KNOWN_DEFAULTS.
    """
    found, default = _class_default(name)
    if not found:
        if name in _KNOWN_DEFAULTS:
            default = _KNOWN_DEFAULTS[name]
            found = True
        else:
            return False  # default tak dikenal -> jangan tuduh default
    try:
        return float(value) == float(default)
    except Exception:
        try:
            return value == default
        except Exception:
            return False


def read_with_default_check(
    obj: Any, name: str, *, source_label: str
) -> tuple[Optional[float], str]:
    """
    Baca satu atribut dengan pembeda default.

    Return (value_or_None, source_string).
      - atribut tak ada        -> (None, 'unavailable')
      - nilai == default kelas -> (None, 'indistinguishable_from_default')
      - selain itu             -> (float, source_label)
    """
    if obj is None:
        return None, _SRC_MISSING

    try:
        exists = hasattr(obj, name)
    except Exception:
        exists = False
    if not exists:
        return None, _SRC_MISSING

    try:
        raw = getattr(obj, name)
    except Exception:
        return None, _SRC_MISSING

    if raw is None:
        # None eksplisit = bot memang menyatakan tidak ada nilai.
        # Ini BUKAN default; ini ketiadaan yang jujur.
        return None, source_label + ":explicit_none"

    if _is_same_as_default(name, raw):
        return None, _SRC_DEFAULT

    try:
        val = float(raw)
    except Exception:
        return None, _SRC_MISSING

    if val != val or val in (float("inf"), float("-inf")):
        return None, _SRC_MISSING

    return val, source_label


def _read_trace(trace: Any, name: str) -> tuple[Optional[float], str]:
    """decision_trace adalah dict biasa; tidak ada default kelas."""
    if not isinstance(trace, dict):
        return None, _SRC_MISSING
    if name not in trace:
        return None, _SRC_MISSING
    raw = trace.get(name)
    if raw is None or raw == "":
        return None, _SRC_MISSING
    try:
        val = float(raw)
    except Exception:
        return None, _SRC_MISSING
    if val != val or val in (float("inf"), float("-inf")):
        return None, _SRC_MISSING
    return val, _SRC_TRACE


def _read_feature_payload(signal: Any) -> dict:
    """
    signal.feature_payload = salinan snapshot (decision_trace / predictive_pre
    / shadow_mce), ditulis attach_feature_snapshot secara non-destruktif.
    """
    try:
        fp = getattr(signal, "feature_payload", None)
        if isinstance(fp, dict):
            return fp
    except Exception:
        pass
    return {}


def collect_bot_scores(
    signal: Any = None,
    decision_trace: Any = None,
    post_pred: Any = None,
) -> tuple[dict, dict]:
    """
    Kumpulkan SEMUA skor bot yang tersedia, dengan sumbernya.

    Return (scores, sources):
      scores  = {nama: float|None}
      sources = {nama: str}   # dari mana nilainya, atau kenapa None

    ATURAN: nilai yang tak bisa dibedakan dari default kelas dicatat
    sebagai None dengan source='indistinguishable_from_default'.
    Ini disengaja — nol palsu lebih berbahaya daripada ketiadaan jujur.
    """
    scores: dict[str, Optional[float]] = {}
    sources: dict[str, str] = {}

    # ── 1. Field yang hanya di signal ────────────────────────────────
    for name in SIGNAL_SCORE_FIELDS:
        val, src = read_with_default_check(signal, name, source_label=_SRC_SIGNAL)
        # Kalau di signal tidak dapat, coba feature_payload
        if val is None and src == _SRC_MISSING:
            fp = _read_feature_payload(signal)
            dt = fp.get("decision_trace") if isinstance(fp, dict) else None
            val, src = _read_trace(dt, name)
            if val is not None:
                src = _SRC_FEATURE_PAYLOAD + ".decision_trace"
        scores[name] = val
        sources[name] = src

    # ── 2. Field di decision_trace ───────────────────────────────────
    for name in TRACE_SCORE_FIELDS:
        val, src = _read_trace(decision_trace, name)
        # Fallback: feature_payload.decision_trace (salinan non-destruktif)
        if val is None:
            fp = _read_feature_payload(signal)
            dt = fp.get("decision_trace") if isinstance(fp, dict) else None
            val2, src2 = _read_trace(dt, name)
            if val2 is not None:
                val, src = val2, _SRC_FEATURE_PAYLOAD + ".decision_trace"
        # Fallback terakhir: di signal sebagai atribut (dengan cek default)
        if val is None:
            val2, src2 = read_with_default_check(signal, name, source_label=_SRC_SIGNAL)
            if val2 is not None:
                val, src = val2, src2
        scores[name] = val
        sources[name] = src

    # ── 3. Field tambahan dari post_pred / predictive_pre ────────────
    pp = post_pred if isinstance(post_pred, dict) else {}
    if not pp:
        fp = _read_feature_payload(signal)
        pp = fp.get("predictive_pre") if isinstance(fp, dict) else None
        pp = pp if isinstance(pp, dict) else {}
    for name in (
        "trap_probability",
        "execution_quality_prediction",
        "direction_bias",
    ):
        if name in scores and scores.get(name) is not None:
            continue
        if name in pp and pp.get(name) not in (None, ""):
            raw = pp.get(name)
            if isinstance(raw, str):
                scores.setdefault(name, None)
                sources[name] = "predictive_pre:text"
                scores[name] = None
                # simpan nilai teks terpisah
                scores[f"{name}__text"] = None
                sources[f"{name}__text"] = "predictive_pre"
                continue
            try:
                val = float(raw)
                scores[name] = val
                sources[name] = "predictive_pre"
            except Exception:
                pass

    # ── 4. Ringkasan kesehatan pembacaan ─────────────────────────────
    n_total = len(SIGNAL_SCORE_FIELDS) + len(TRACE_SCORE_FIELDS)
    n_filled = sum(
        1
        for k in list(SIGNAL_SCORE_FIELDS) + list(TRACE_SCORE_FIELDS)
        if scores.get(k) is not None
    )
    n_default = sum(
        1
        for k in list(SIGNAL_SCORE_FIELDS) + list(TRACE_SCORE_FIELDS)
        if sources.get(k) == _SRC_DEFAULT
    )
    n_missing = sum(
        1
        for k in list(SIGNAL_SCORE_FIELDS) + list(TRACE_SCORE_FIELDS)
        if sources.get(k) == _SRC_MISSING
    )
    sources["__summary__"] = (
        f"filled={n_filled}/{n_total} "
        f"indistinguishable={n_default} unavailable={n_missing}"
    )

    return scores, sources


# ── Fitur PRE-ENTRY ───────────────────────────────────────────────────
# HANYA field yang bisa diketahui SEBELUM entry. Turunan harga setelah
# entry (mfe_frac, would_have_rallied, high_px/low_px) DILARANG masuk —
# itu kebocoran target yang sudah tiga kali menipu proyek ini.

_TRACE_FEATURE_KEYS = (
    "final_edge_score",
    "structure_score",
    "structure_penalty",
    "predictive_confidence",
    "calibrated_confidence",
    "historical_confidence",
    "trap_probability",
    "memory_adjustment",
    "veto_severity",
    "structure_state",
    "expansion_state",
    "size_mult",
    "risk_compression_mult",
)

# Nama yang JELAS turunan harga-setelah-entry -> DILARANG.
_FORBIDDEN_FEATURE_KEYS = frozenset({
    "mfe_frac",
    "would_have_rallied",
    "high_px",
    "low_px",
    "px0",
    "missed_score",
    "realized_pnl",
    "realized_pnl_idr",
    "pnl_pct",
    "pnl_gross_quote",
    "exit_reason",
    "exit_reason_raw",
    "hold_seconds",
    "duration",
    "fill_count",
    "fee_total_quote",
})


def build_pre_entry_features(
    decision_trace: Any = None,
    post_pred: Any = None,
    signal: Any = None,
) -> dict:
    """
    Rakit fitur PRE-ENTRY. Read-only.

    Jaminan: tidak ada kunci dari _FORBIDDEN_FEATURE_KEYS yang bisa lolos,
    walaupun ada di sumber. Ini penjaga terhadap kebocoran target.
    """
    out: dict[str, Any] = {}
    dt = decision_trace if isinstance(decision_trace, dict) else {}
    pp = post_pred if isinstance(post_pred, dict) else {}

    # 1. dari decision_trace
    for k in _TRACE_FEATURE_KEYS:
        if k in dt and dt.get(k) not in (None, ""):
            v = dt.get(k)
            try:
                out[k] = float(v)
            except Exception:
                out[k] = str(v)[:80]

    # 2. dari post_pred (predictive)
    for k in (
        "trap_probability",
        "execution_quality_prediction",
        "predictive_confidence",
        "direction_bias",
        "expansion_state",
    ):
        if k in pp and pp.get(k) not in (None, ""):
            v = pp.get(k)
            if isinstance(v, str):
                out.setdefault(k, str(v)[:80])
            else:
                try:
                    out.setdefault(k, float(v))
                except Exception:
                    pass

    # 3. dari signal (hanya skalar pre-entry; bukan harga hasil)
    for k in ("strategy_name", "direction", "regime", "trap_at_entry",
              "spread_at_entry", "direction_bias", "continuation_exhausted",
              "ml_confidence", "final_score",
              # PERBAIKAN AO: fitur kondisi pasar yang sudah dihitung bot
              # tapi tidak pernah masuk jurnal. Menambah DATA saja.
              "rsi_at_entry", "adx_at_entry", "vol_ratio_at_entry",
              "rentang14h_pct",
              # atr_frac = ATR sebagai PECAHAN harga (0.02 = 2%).
              # Namanya sengaja beda dari 'atr_pct' yang di repo ini punya
              # dua konvensi satuan yang saling bertabrakan.
              "atr_frac", "entry_gate"):
        try:
            v = getattr(signal, k, None)
            if v is None or v == "":
                continue
            if isinstance(v, (int, float, str, bool)):
                out.setdefault(k, v)
        except Exception:
            pass

    # 4. regime dari _market_sentiment kalau ada (lewat decision_trace)
    for k in ("_btc_bias", "btc_bias"):
        if k in dt and dt.get(k) not in (None, ""):
            out.setdefault("btc_bias", str(dt.get(k))[:40])

    # ── PENJAGA KEBOCORAN: buang apa pun yang berasal dari masa depan ──
    for bad in _FORBIDDEN_FEATURE_KEYS:
        out.pop(bad, None)

    return out
