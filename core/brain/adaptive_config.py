"""
Adaptive Config — LLM-driven parameter override system.

LLM menganalisa trade history, exit reviews, dan lessons, lalu menulis
parameter override ke data/brain/adaptive_config.json. Python exit layers
membaca override ini untuk menyesuaikan perilaku secara real-time.

Arsitektur:
  LLM (setelah N trade) → analisa → tulis override → Python baca → trade berikutnya

Safety:
  - Setiap parameter punya min/max bounds
  - Audit log setiap perubahan
  - Rollback otomatis kalau performa turun > threshold
  - User bisa lihat semua perubahan di dashboard
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger(__name__)

# ═══════════════════════════════════════════
# PATHS
# ═══════════════════════════════════════════
_REPO = Path(os.getcwd())
_CONFIG_PATH = _REPO / "data" / "brain" / "adaptive_config.json"
_AUDIT_PATH = _REPO / "data" / "brain" / "adaptive_config_audit.jsonl"
_ROLLBACK_PATH = _REPO / "data" / "brain" / "adaptive_config_rollback.json"

# ═══════════════════════════════════════════
# SAFETY BOUNDS — parameter yang boleh diubah + min/max
# ═══════════════════════════════════════════
PARAMETER_BOUNDS = {
    # profit_floor_pct: minimum profit yang dikunci sebelum exit
    "profit_floor_pct": {"min": 0.005, "max": 0.15, "default": 0.015,
                         "desc": "Profit floor — minimum profit dikunci sebelum exit"},
    # trailing_stop_pct: trailing stop distance dari peak
    "trailing_stop_pct": {"min": 0.01, "max": 0.20, "default": 0.03,
                          "desc": "Trailing stop — jarak dari peak sebelum exit"},
    # hard_stop_pct: maximum loss sebelum exit paksa
    "hard_stop_pct": {"min": 0.02, "max": 0.15, "default": 0.08,
                      "desc": "Hard stop — maximum loss sebelum exit paksa"},
    # hold_duration_min: minimum hold sebelum exit diizinkan
    "hold_duration_min": {"min": 5, "max": 1440, "default": 120,
                          "desc": "Minimum hold (menit) sebelum exit diizinkan"},
    # entry_confidence_min: minimum confidence untuk entry
    "entry_confidence_min": {"min": 0.3, "max": 0.9, "default": 0.5,
                             "desc": "Minimum confidence untuk entry"},
    # exit_aggressiveness: 0=konservatif, 1=agresif (mempengaruhi semua exit)
    "exit_aggressiveness": {"min": 0.0, "max": 1.0, "default": 0.5,
                            "desc": "Exit aggressiveness — 0=konservatif, 1=agresif"},
}

# Per-pair overrides: pair spesifik bisa punya parameter berbeda
PAIR_PARAM_TEMPLATE = {
    "profit_floor_pct": None,
    "trailing_stop_pct": None,
    "hard_stop_pct": None,
    "hold_duration_min": None,
}

# ═══════════════════════════════════════════
# CORE FUNCTIONS
# ═══════════════════════════════════════════

def load_config() -> dict:
    """Load adaptive config from disk. Returns empty dict if not found."""
    try:
        if _CONFIG_PATH.exists():
            return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        log.warning("[ADAPTIVE_CONFIG] load error: %s", e)
    return {}


def save_config(cfg: dict) -> None:
    """Save adaptive config to disk (atomic write)."""
    try:
        _CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _CONFIG_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, default=str), encoding="utf-8")
        tmp.replace(_CONFIG_PATH)
    except Exception as e:
        log.warning("[ADAPTIVE_CONFIG] save error: %s", e)


def get_param(name: str, pair: str = "", fallback: float = None) -> float:
    """
    Get effective parameter value.
    Priority: per-pair override > global override > fallback > default.
    """
    bounds = PARAMETER_BOUNDS.get(name)
    if not bounds:
        return fallback if fallback is not None else 0.0

    default = bounds["default"]
    cfg = load_config()

    # Per-pair override
    if pair:
        pair_cfg = cfg.get("pairs", {}).get(pair, {})
        val = pair_cfg.get(name)
        if val is not None:
            return _clamp(float(val), bounds["min"], bounds["max"])

    # Global override
    val = cfg.get("global", {}).get(name)
    if val is not None:
        return _clamp(float(val), bounds["min"], bounds["max"])

    return fallback if fallback is not None else default


# "wide" DINONAKTIFKAN (4 Okt 2026): trailing hanya boleh MENGETAT (batas atas = jarak lama 3%).
# Replay menunjukkan pelebaran tidak membantu pair volatil. Pita hanya tight/normal.
CATEGORICAL_PARAMS = {"trail_band": ("tight", "normal")}
_BAND_ORDER = ["tight", "normal"]


def _apply_enabled() -> bool:
    """True hanya jika ADAPTIVE_CONFIG_APPLY diaktifkan secara eksplisit (parameter numerik)."""
    return os.environ.get("ADAPTIVE_CONFIG_APPLY", "0").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _trail_band_apply_enabled() -> bool:
    """Gerbang TERPISAH untuk pita trailing per pair (bawaan mati)."""
    return os.environ.get("ADAPTIVE_TRAIL_BAND_APPLY", "0").strip().lower() in (
        "1", "true", "yes", "on",
    )


def _count_outcomes(pair: str = "") -> int:
    """Jumlah outcome trade di memory_outcomes.jsonl (semua, atau satu pair)."""
    path = _CONFIG_PATH.parent / "memory_outcomes.jsonl"
    n = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                if not pair:
                    n += 1
                    continue
                try:
                    if json.loads(line).get("pair") == pair:
                        n += 1
                except Exception:
                    pass
    except Exception:
        return 0
    return n


def validate_trail_band(pair: str, band: str, cfg: dict, now: float | None = None) -> tuple[bool, str]:
    """Pagar perubahan pita trailing per pair. Mengembalikan (boleh, alasan).

    Aturan (semuanya di kode, bukan di prompt):
      * pair wajib, pita harus salah satu dari tight/normal (wide dinonaktifkan)
      * harus berubah, dan hanya SATU langkah (tight<->normal)
      * jeda minimal TRAIL_BAND_MIN_INTERVAL_S (bawaan 6 jam) per pair
      * wajib ada BUKTI BARU sejak perubahan terakhir pair itu: minimal
        TRAIL_BAND_MIN_PAIR_OUTCOMES (5) trade pair tsb ATAU
        TRAIL_BAND_MIN_TOTAL_OUTCOMES (30) trade baru secara keseluruhan.
        (Dulu LLM bertindak 36 kali dari SATU review yang sama.)
    """
    now = time.time() if now is None else now
    pair = str(pair or "").strip()
    band = str(band or "").strip().lower()
    if not pair:
        return False, "pair wajib untuk trail_band"
    if band not in CATEGORICAL_PARAMS["trail_band"]:
        return False, "pita tidak diizinkan: %r (hanya tight/normal; trailing tidak boleh melebar)" % band
    cur = str(cfg.get("pairs", {}).get(pair, {}).get("trail_band", "normal")).lower()
    if cur not in _BAND_ORDER:
        cur = "normal"
    if band == cur:
        return False, "tidak berubah (sudah %s)" % cur
    if abs(_BAND_ORDER.index(band) - _BAND_ORDER.index(cur)) > 1:
        return False, "hanya satu langkah per perubahan (%s -> %s)" % (cur, band)
    meta = cfg.get("meta", {}).get(pair, {})
    min_iv = float(os.environ.get("TRAIL_BAND_MIN_INTERVAL_S", "21600") or 21600)
    last_ts = float(meta.get("trail_band_ts", 0) or 0)
    if last_ts and now - last_ts < min_iv:
        return False, "jeda %.1f jam < %.1f jam sejak perubahan terakhir" % (
            (now - last_ts) / 3600, min_iv / 3600)
    need_pair = int(os.environ.get("TRAIL_BAND_MIN_PAIR_OUTCOMES", "5") or 5)
    need_total = int(os.environ.get("TRAIL_BAND_MIN_TOTAL_OUTCOMES", "30") or 30)
    new_pair = _count_outcomes(pair) - int(meta.get("trail_band_pair_n", 0) or 0)
    new_total = _count_outcomes() - int(meta.get("trail_band_total", 0) or 0)
    if new_pair < need_pair and new_total < need_total:
        return False, "bukti baru kurang (pair %d/%d, total %d/%d)" % (
            max(new_pair, 0), need_pair, max(new_total, 0), need_total)
    return True, "lolos pagar (%s -> %s)" % (cur, band)


def apply_override(params: dict, pair: str = "", reason: str = "",
                   confidence: float = 0.5) -> bool:
    """
    Terapkan rekomendasi parameter dari LLM — dengan TIGA gerbang terpisah:

      * Parameter numerik (profit_floor_pct, hold_duration_min, exit_aggressiveness, ...):
        hanya diterapkan jika ADAPTIVE_CONFIG_APPLY=1. Bawaan MATI.
        (4 Okt 2026: LLM mengubah parameter exit 36 kali dari SATU review basi sehingga
        semuanya menabrak batas: exit_aggressiveness=0.0, hold_duration_min=1440; profit
        floor diveto 3.134 kali dalam 8 jam.)
      * trailing_stop_pct: SELALU ditolak. Jarak trailing sekarang dihitung Python per pair
        (core/brain/trail_bounds.py); LLM hanya memilih pita lewat trail_band.
      * trail_band (per pair): divalidasi validate_trail_band(); diterapkan hanya jika
        ADAPTIVE_TRAIL_BAND_APPLY=1 DAN lolos pagar. Selain itu hanya dicatat.

    Usulan yang tidak diterapkan dicatat di audit sebagai action="proposed" beserta
    putusan pagar (would_apply / verdict) agar bisa ditinjau manusia.

    Returns:
        True jika ada parameter yang benar-benar berubah.
    """
    params = dict(params or {})
    numeric_on = _apply_enabled()
    band_on = _trail_band_apply_enabled()
    cfg = load_config()
    changed = False
    label = pair or "GLOBAL"

    def _proposed(name, value, verdict, would_apply=False):
        _audit({
            "action": "proposed",
            "param": name,
            "new": value,
            "pair": label,
            "reason": str(reason)[:200],
            "confidence": confidence,
            "applied": False,
            "would_apply": bool(would_apply),
            "verdict": verdict,
        })
        log.info("[ADAPTIVE_CONFIG] DITUNDA %s %s=%r (%s) conf=%.2f", label, name, value, verdict, confidence)

    for name, value in params.items():
        # ── pita trailing per pair ──────────────────────────────────────────
        if name in CATEGORICAL_PARAMS:
            ok, verdict = validate_trail_band(pair, str(value), cfg)
            if ok and band_on:
                band = str(value).strip().lower()
                old_val = cfg.get("pairs", {}).get(pair, {}).get("trail_band")
                cfg.setdefault("pairs", {}).setdefault(pair, {})["trail_band"] = band
                cfg.setdefault("meta", {}).setdefault(pair, {}).update({
                    "trail_band_ts": time.time(),
                    "trail_band_total": _count_outcomes(),
                    "trail_band_pair_n": _count_outcomes(pair),
                })
                changed = True
                _audit({
                    "action": "override", "param": name, "old": old_val, "new": band,
                    "pair": pair, "reason": str(reason)[:200], "confidence": confidence,
                    "verdict": verdict,
                })
                log.info("[ADAPTIVE_CONFIG] %s trail_band: %s -> %s (%s)", pair, old_val, band, verdict)
            else:
                _proposed(name, value,
                          verdict if not ok else "lolos pagar tapi ADAPTIVE_TRAIL_BAND_APPLY=0",
                          would_apply=ok)
            continue

        # ── trailing numerik: ditolak (jarak dihitung Python) ───────────────
        if name == "trailing_stop_pct":
            _proposed(name, value, "ditolak: jarak trailing dihitung Python per pair; pilih trail_band")
            continue

        bounds = PARAMETER_BOUNDS.get(name)
        if not bounds:
            log.warning("[ADAPTIVE_CONFIG] unknown param: %s", name)
            continue

        # ── parameter numerik lain: di bawah gerbang lama ───────────────────
        if not numeric_on:
            _proposed(name, value, "ADAPTIVE_CONFIG_APPLY=0")
            continue

        if pair:
            target = cfg.setdefault("pairs", {}).setdefault(pair, {})
        else:
            target = cfg.setdefault("global", {})
        old_val = target.get(name)
        new_val = _clamp(float(value), bounds["min"], bounds["max"])

        if old_val is not None and abs(float(old_val) - new_val) < 0.001:
            continue  # no change

        target[name] = round(new_val, 6)
        changed = True
        _audit({
            "action": "override",
            "param": name,
            "old": old_val,
            "new": new_val,
            "pair": label,
            "reason": str(reason)[:200],
            "confidence": confidence,
            "bounds": {"min": bounds["min"], "max": bounds["max"]},
        })
        log.info("[ADAPTIVE_CONFIG] %s %s: %s -> %s (reason: %s, conf=%.2f)",
                 label, name, old_val, new_val, str(reason)[:80], confidence)

    if changed:
        cfg["updated_at"] = time.time()
        cfg["updated_reason"] = str(reason)[:200]
        save_config(cfg)

    return changed


def rollback(reason: str = "manual") -> bool:
    """Rollback to previous config (stored in rollback file)."""
    try:
        if _ROLLBACK_PATH.exists():
            prev = json.loads(_ROLLBACK_PATH.read_text(encoding="utf-8"))
            save_config(prev)
            _audit({"action": "rollback", "reason": reason})
            log.info("[ADAPTIVE_CONFIG] rolled back: %s", reason)
            return True
    except Exception as e:
        log.warning("[ADAPTIVE_CONFIG] rollback error: %s", e)
    return False


def save_rollback_point() -> None:
    """Save current config as rollback point."""
    try:
        cfg = load_config()
        _ROLLBACK_PATH.write_text(json.dumps(cfg, indent=2, default=str), encoding="utf-8")
    except Exception:
        pass


def get_summary() -> str:
    """Get human-readable summary of current overrides."""
    cfg = load_config()
    lines = ["=== Adaptive Config ==="]

    # Global overrides
    global_cfg = cfg.get("global", {})
    if global_cfg:
        lines.append("Global:")
        for k, v in global_cfg.items():
            bounds = PARAMETER_BOUNDS.get(k, {})
            lines.append(f"  {k}: {v} (default={bounds.get('default','?')}, "
                        f"range=[{bounds.get('min','?')}, {bounds.get('max','?')}])")

    # Per-pair overrides
    pairs_cfg = cfg.get("pairs", {})
    if pairs_cfg:
        lines.append(f"Per-pair ({len(pairs_cfg)} pairs):")
        for pair, p_cfg in pairs_cfg.items():
            overrides = {k: v for k, v in p_cfg.items() if v is not None}
            if overrides:
                lines.append(f"  {pair}: {overrides}")

    # Last update
    if cfg.get("updated_at"):
        t = time.strftime("%Y-%m-%d %H:%M", time.localtime(cfg["updated_at"]))
        lines.append(f"Last update: {t}")
        lines.append(f"Reason: {cfg.get('updated_reason', '?')}")

    return "\n".join(lines) if len(lines) > 1 else "No overrides active"


def get_context_for_llm() -> str:
    """Get adaptive config context string for LLM prompt."""
    cfg = load_config()
    lines = ["ADAPTIVE CONFIG (parameter yang bisa diubah):"]

    for name, bounds in PARAMETER_BOUNDS.items():
        if name == "trailing_stop_pct":
            continue  # diganti trail_band (jarak dihitung Python per pair)
        current = get_param(name)
        lines.append(f"- {name}: sekarang={current:.4f}, "
                    f"range=[{bounds['min']}, {bounds['max']}], "
                    f"default={bounds['default']}, "
                    f"deskripsi: {bounds['desc']}")
    lines.append(
        "- trail_band (PER PAIR, wajib isi pair): 'tight' | 'normal'. Jarak trailing "
        "dihitung Python dari volatilitas nyata pair itu (tight 0.8x, normal 1.0x dari jarak dasar, "
        "dengan lantai/atap keras) dan TIDAK PERNAH melebihi jarak lama 3% (hanya boleh mengetat). "
        "Pilih tight untuk pair yang mengembalikan banyak profit sebelum trailing memicu. Pagar: hanya satu langkah per "
        "perubahan, jeda minimal 6 jam per pair, dan wajib ada bukti baru (>=5 trade pair itu "
        "atau >=30 trade baru). Usulan di luar pagar ditolak dan hanya dicatat."
    )

    pairs_cfg = cfg.get("pairs", {})
    if pairs_cfg:
        lines.append("\nOverride per-pair aktif:")
        for pair, p_cfg in pairs_cfg.items():
            overrides = {k: v for k, v in p_cfg.items() if v is not None}
            if overrides:
                lines.append(f"  {pair}: {overrides}")

    lines.append("\nUntuk mengubah: tulis JSON {\"param\": value} + pair (opsional) + reason + confidence. "
                 "Contoh trailing per pair: {\"trail_band\": \"tight\"} dengan pair \"BTC/USDT\". "
                 "trailing_stop_pct TIDAK bisa diubah (selalu ditolak).")
    return "\n".join(lines)


def parse_llm_recommendation(llm_output: str) -> Optional[dict]:
    """
    Parse LLM output for parameter recommendations.
    Expected format:
    {
        "action": "adjust_config",
        "params": {"profit_floor_pct": 0.02, ...},
        "pair": "ZRO/USDT" or "" for global,
        "reason": "...",
        "confidence": 0.7
    }
    """
    try:
        # Try to extract JSON from LLM output
        import re
        json_match = re.search(r'\{[^{}]*"action"\s*:\s*"adjust_config"[^{}]*\}',
                               llm_output, re.DOTALL)
        if not json_match:
            return None

        data = json.loads(json_match.group())

        if data.get("action") != "adjust_config":
            return None

        params = data.get("params", {})
        if not params:
            return None

        # Validate all params are known
        valid_params = {}
        for k, v in params.items():
            if k in PARAMETER_BOUNDS:
                valid_params[k] = float(v)
            else:
                log.warning("[ADAPTIVE_CONFIG] LLM recommended unknown param: %s", k)

        if not valid_params:
            return None

        return {
            "params": valid_params,
            "pair": str(data.get("pair", "")),
            "reason": str(data.get("reason", "LLM recommendation")),
            "confidence": float(data.get("confidence", 0.5)),
        }
    except Exception as e:
        log.debug("[ADAPTIVE_CONFIG] parse error: %s", e)
        return None


# ═══════════════════════════════════════════
# INTERNAL HELPERS
# ═══════════════════════════════════════════

def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _audit(entry: dict) -> None:
    """Append to audit log."""
    try:
        entry["ts"] = time.time()
        entry["ts_str"] = time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(entry["ts"]))
        _AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")
    except Exception:
        pass