"""v3.1-cost-aware — profil biaya, pajak, dan penanda posisi.

Berlaku HANYA untuk posisi yang dibuka SETELAH profil aktif (ditandai di data/cost_profile_tags.json). Posisi yang sudah terbuka
saat patch dipasang tidak ditandai, sehingga SL/TP, biaya, dan aturannya tidak berubah.

Semua angka dapat diubah lewat .env (satuan persen, mis. COST_TAX_SELL_PCT=1.0).
Matikan seluruhnya dengan COST_PROFILE_ENABLED=0.
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

VERSI = "v3.1-cost-aware"
_LOCK = threading.Lock()
_TAG_PATH = Path(os.environ.get("COST_PROFILE_TAGS_PATH", str(Path(__file__).resolve().parents[2] / "data/cost_profile_tags.json")))
_JENDELA_TAG_S = 180.0                     # posisi dianggap hasil entry bertanda bila dibuka <= 180 dtk dari tanda


def _f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return float(d)


def aktif() -> bool:
    return os.environ.get("COST_PROFILE_ENABLED", "1").strip().lower() not in ("0", "false", "off", "no")


def mode_gerbang() -> str:
    """off | shadow (hanya mencatat) | enforce (menolak kandidat)."""
    m = os.environ.get("COST_GATE_MODE", "shadow").strip().lower()
    return m if m in ("off", "shadow", "enforce") else "shadow"


def cfg() -> dict:
    return {
        "fee_taker_pct": _f("COST_FEE_TAKER_PCT", 0.10), "slippage_pct": _f("COST_SLIPPAGE_PCT", 0.05),
        "tax_sell_pct": _f("COST_TAX_SELL_PCT", 1.00), "tax_applies_on_loss": os.environ.get("COST_TAX_ON_LOSS", "1") != "0",
        "hard_sl_min_pct": _f("COST_HARD_SL_MIN_PCT", 4.0), "hard_sl_max_pct": _f("COST_HARD_SL_MAX_PCT", 8.0),
        "hard_sl_reject_pct": _f("COST_HARD_SL_REJECT_PCT", 12.0), "min_net_rr": _f("COST_MIN_NET_RR", 2.0), "lookback_4h": int(_f("COST_RESISTANCE_LOOKBACK_4H", 60)),
        "atr_target_mult_4h": _f("COST_ATR_TARGET_MULT_4H", 3.0), "risk_per_trade_pct": _f("COST_RISK_PER_TRADE_PCT", 1.0),
    }


def jepit_sl(sl_pct: float, c: dict | None = None) -> tuple[float, str]:
    """SL rencana (%) -> (SL final, status). Di bawah minimum: dilebarkan ('dilebarkan'); antara batas maksimum dan batas tolak: DIJEPIT ke maksimum
    ('dijepit', ukuran posisi mengecil otomatis lewat sizer karena risiko per trade tetap); di atas batas tolak (terlalu volatil): 'tolak'."""
    c = c or cfg()
    sl = float(sl_pct or 0)
    if sl <= 0:
        return c["hard_sl_min_pct"], "dilebarkan"
    if sl < c["hard_sl_min_pct"]:
        return c["hard_sl_min_pct"], "dilebarkan"
    if sl <= c["hard_sl_max_pct"]:
        return sl, "ok"
    if sl <= max(c["hard_sl_reject_pct"], c["hard_sl_max_pct"]):
        return c["hard_sl_max_pct"], "dijepit"
    return sl, "tolak"


def roundtrip_cost_pct(c: dict | None = None) -> float:
    c = c or cfg()
    return 2 * c["fee_taker_pct"] + 2 * c["slippage_pct"] + c["tax_sell_pct"]


def cost_R(sl_pct: float, c: dict | None = None) -> float:
    return roundtrip_cost_pct(c) / sl_pct if sl_pct and sl_pct > 0 else float("inf")


# ── penanda posisi bertanda ──────────────────────────────────────────────
def _muat() -> list[dict]:
    try:
        return json.loads(_TAG_PATH.read_text(encoding="utf-8")).get("tags", [])
    except Exception:                                                  # noqa: BLE001
        return []


def tandai_entry(pair: str, info: dict | None = None, now: float | None = None) -> None:
    """Dipanggil saat entry baru dikirim (sebelum posisi tercatat)."""
    if not aktif():
        return
    now = time.time() if now is None else now
    with _LOCK:
        tags = [t for t in _muat() if now - t.get("ts", 0) < 30 * 86400][-500:]
        tags.append({"pair": str(pair), "ts": now, "versi": VERSI, "info": info or {}})
        try:
            _TAG_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _TAG_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"tags": tags}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(_TAG_PATH)
        except Exception:                                              # noqa: BLE001
            pass


def tag_untuk(pair: str, opened_at: float) -> dict | None:
    """Tanda untuk posisi (pair, opened_at) atau None bila posisi lama (tidak bertanda)."""
    if not aktif():
        return None
    try:
        opened_at = float(opened_at or 0)
    except (TypeError, ValueError):
        return None
    for t in reversed(_muat()):
        if t.get("pair") == str(pair) and -5 <= opened_at - float(t.get("ts", 0)) <= _JENDELA_TAG_S:
            return t
    return None


def pajak_jual(pos, exit_notional: float) -> float:
    """Pajak final atas NILAI JUAL (bukan keuntungan), hanya untuk posisi bertanda; 0 untuk posisi lama."""
    c = cfg()
    try:
        if c["tax_sell_pct"] <= 0 or exit_notional <= 0:
            return 0.0
        if tag_untuk(getattr(pos, "pair", ""), getattr(pos, "opened_at", 0)) is None:
            return 0.0
        if not c["tax_applies_on_loss"] and float(getattr(pos, "pnl", 0) or 0) <= 0:
            return 0.0
        return exit_notional * c["tax_sell_pct"] / 100.0
    except Exception:                                                  # noqa: BLE001
        return 0.0


_TOLAK: dict[str, float] = {}


def sudah_ditolak(pair: str, ttl_s: float = 300.0) -> bool:
    """Keputusan entry Ketua dievaluasi ulang tiap siklus utama; pair yang baru ditolak profil dilewati diam-diam selama ttl."""
    t = _TOLAK.get(str(pair))
    return bool(t and time.time() - t < ttl_s)


def catat_tolak(pair: str) -> None:
    _TOLAK[str(pair)] = time.time()
