"""
GERBANG TESIS — Marcus #3 (2026-09-21).

FILOSOFI YANG DIKODEKAN
════════════════════════════════════════════════════════════════════════
Michael Marcus, dari wawancara Market Wizards:

  "Analisa fundamental seharusnya menyajikan 3 hal: pertama, ada
   KETIDAKSEIMBANGAN SUPPLY DAN DEMAND sehingga akan terjadi pergerakan
   signifikan. Kedua, CHART menunjukkan pergerakan searah. Ketiga, ketika
   berita dirilis, market bergerak selaras psikologi pelaku pasar."

Perhatikan urutannya. Fundamental memberi TESIS. Chart hanya KONFIRMASI
dan timing. Bukan sebaliknya.

MASALAH YANG DIPECAHKAN
────────────────────────────────────────────────────────────────────────
Bot ini hanya punya langkah kedua. Seluruh mesinnya — RSI, ADX, stochastic,
final_edge, fusion 5 lapis, continuation_quality — adalah alat KONFIRMASI.
Tapi tidak ada tesis yang dikonfirmasi: bot mencari chart yang "terlihat
benar" tanpa alasan kenapa harga HARUS bergerak.

Itu penjelasan paling ringkas untuk banyak hipotesis yang nol lolos. Bukan
indikatornya salah — alat konfirmasi dipakai sebagai alat prediksi.

TESIS YANG DIPAKAI: FUNDING RATE
────────────────────────────────────────────────────────────────────────
Funding rate perpetual adalah ketidakseimbangan supply-demand yang NYATA
dan terukur, bukan pola di chart:

  funding tinggi positif  -> long padat, long membayar short untuk bertahan
                             -> trade yang ramai, bahan bakar long-squeeze
                             -> TESIS LONG BURUK
  funding netral/negatif  -> long tidak padat, atau short yang padat
                             -> ruang untuk naik, bahan bakar short-squeeze
                             -> TESIS LONG BOLEH

Ini juga satu-satunya sinyal yang pernah LOLOS uji di proyek ini: riset
funding carry menemukan 1,7-2,5%/tahun delta-netral di BTC/ETH/NEAR.
Waktu itu dianggap terlalu kecil lalu ditinggalkan.

DISIPLIN YANG DIWARISI DARI KESALAHAN SEBELUMNYA
────────────────────────────────────────────────────────────────────────
 1. SETIAP penolakan dicatat. Gerbang stochastic menolak 43 kali dalam 24
    jam tanpa satu baris pun di entry_funnel_aborts.jsonl — kami buta di
    tempat keputusan terjadi. Tidak diulang di sini.
 2. None != 0.0. Funding tidak tersedia bukan berarti funding nol.
 3. FAIL-OPEN. Data tidak ada -> izinkan. Gerbang ini tidak boleh
    menghentikan bot karena masalah jaringan.
 4. Default MATI. Menyalakan butuh THESIS_GATE_ENABLED=1 di .env.
 5. Bulk fetch. 80 pair x per-pair per siklus akan menghajar API.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any

import config
from core.exchange import wilayah

log = logging.getLogger(__name__)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_LOG_PATH = os.path.join(_REPO, "data", "analytics", "thesis_gate.jsonl")

_LOCK = threading.Lock()
_BULK: dict[str, Any] = {"ts": 0.0, "rates": {}}


# ── konfigurasi ─────────────────────────────────────────────────────────
def _f(name: str, default: float) -> float:
    try:
        return float(getattr(config, name, default))
    except (TypeError, ValueError):
        return default


def enabled() -> bool:
    return bool(getattr(config, "THESIS_GATE_ENABLED", False))


def _max_funding_long() -> float:
    """
    Batas funding untuk mengizinkan LONG.

    Default 0.0005 = 0,05% per 8 jam (~55%/tahun). Di atas ini, long sudah
    sangat padat: mereka membayar mahal untuk bertahan, dan itu bahan bakar
    long-squeeze. Sama dengan ambang CROWD_LONG_HIGH di crowding.py.
    """
    return _f("THESIS_MAX_FUNDING_LONG", 0.0005)


def _cache_ttl() -> float:
    return _f("THESIS_CACHE_TTL_S", 600.0)


def _fail_open() -> bool:
    return bool(getattr(config, "THESIS_GATE_FAIL_OPEN", True))


# ── pengambilan data (bulk, ber-cache) ──────────────────────────────────
def _perp(pair: str) -> str:
    p = str(pair or "").strip().upper()
    if not p:
        return ""
    if ":" in p:
        return p
    return f"{p.split('/')[0]}/USDT:USDT"


def _refresh_bulk() -> dict[str, float]:
    """
    Ambil SEMUA funding rate sekali jalan.

    Per-pair fetch untuk 80 pair tiap siklus akan menghajar rate limit.
    fetchFundingRates() mengambil semuanya dalam satu panggilan.
    """
    now = time.time()
    if (now - float(_BULK.get("ts") or 0)) < _cache_ttl() and _BULK.get("rates"):
        return _BULK["rates"]
    try:
        import ccxt

        ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True, "options": {"defaultType": "swap"}}))
        raw = ex.fetch_funding_rates()
        rates: dict[str, float] = {}
        for sym, info in (raw or {}).items():
            fr = (info or {}).get("fundingRate")
            if fr is None:
                continue
            try:
                rates[str(sym).upper()] = float(fr)
            except (TypeError, ValueError):
                continue
        if rates:
            _BULK["ts"] = now
            _BULK["rates"] = rates
            log.info("[THESIS_GATE] funding diperbarui: %d pair", len(rates))
        return _BULK.get("rates") or {}
    except Exception as exc:
        log.debug("[THESIS_GATE] bulk funding gagal: %s", type(exc).__name__)
        return _BULK.get("rates") or {}


def funding_for(pair: str) -> float | None:
    """Funding rate pair. None = TIDAK TAHU (bukan nol)."""
    sym = _perp(pair)
    if not sym:
        return None
    rates = _refresh_bulk()
    if sym in rates:
        return rates[sym]
    # fallback per-pair lewat modul yang sudah ada
    try:
        from core.analysis.crowding import ambil_funding

        return ambil_funding(pair)
    except Exception:
        return None


# ── pencatatan (setiap keputusan, bukan hanya yang lolos) ───────────────
def _record(rec: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_LOG_PATH), exist_ok=True)
        with open(_LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
    except Exception:
        log.debug("[THESIS_GATE] tulis log gagal", exc_info=True)


# ── gerbang ─────────────────────────────────────────────────────────────
def evaluate(pair: str, direction: str = "long") -> dict[str, Any]:
    """
    Nilai tesis untuk satu pair. Tidak memutuskan apa pun — hanya menilai.

    Return dict berisi: thesis_ok, funding, reason, source.
    """
    d = str(direction or "long").lower()
    f = funding_for(pair)

    if f is None:
        return {"thesis_ok": _fail_open(), "funding": None,
                "reason": "funding_tidak_tersedia", "source": "none"}

    if d == "long":
        cap = _max_funding_long()
        ok = f <= cap
        return {
            "thesis_ok": ok,
            "funding": round(f, 8),
            "funding_pct_8h": round(f * 100, 4),
            "threshold": cap,
            "reason": "ok" if ok else f"long_padat:{f * 100:.4f}%>{cap * 100:.4f}%",
            "source": "funding",
        }

    # SHORT: cermin. Funding sangat negatif = short padat.
    cap = -_max_funding_long()
    ok = f >= cap
    return {
        "thesis_ok": ok,
        "funding": round(f, 8),
        "funding_pct_8h": round(f * 100, 4),
        "threshold": cap,
        "reason": "ok" if ok else f"short_padat:{f * 100:.4f}%<{cap * 100:.4f}%",
        "source": "funding",
    }


def should_allow_entry(pair: str, direction: str = "long") -> tuple[bool, dict[str, Any]]:
    """
    GERBANG. Return (boleh_masuk, detail).

    FAIL-OPEN: gerbang mati ATAU data tidak ada -> (True, ...).
    Bot tidak boleh berhenti karena gerbang ini.

    SETIAP pemanggilan dicatat ke data/analytics/thesis_gate.jsonl — termasuk
    yang ditolak. Itu pelajaran dari gerbang stochastic yang menolak 43x
    dalam 24 jam tanpa jejak apa pun.
    """
    if not enabled():
        return True, {"gate": "disabled", "allow": True}

    try:
        r = evaluate(pair, direction)
    except Exception as exc:
        log.debug("[THESIS_GATE] evaluate exception pair=%s: %s", pair, exc)
        return (True, {"gate": "error", "allow": True, "error": str(exc)[:120]})

    allow = bool(r.get("thesis_ok"))
    rec = {
        "ts": round(time.time(), 3),
        "pair": pair,
        "direction": direction,
        "allow": allow,
        **{k: v for k, v in r.items() if k != "thesis_ok"},
    }
    _record(rec)
    if not allow:
        log.info("[THESIS_GATE] TOLAK %s %s | funding=%.4f%%/8j | %s",
                 pair, direction, float(r.get("funding") or 0) * 100, r.get("reason"))
    return allow, {"gate": "thesis", "allow": allow, **r}


def snapshot() -> dict[str, Any]:
    """Ringkasan untuk dashboard / diagnosa. Read-only."""
    rates = _BULK.get("rates") or {}
    age = time.time() - float(_BULK.get("ts") or 0)
    n_block = sum(1 for v in rates.values() if v > _max_funding_long())
    return {
        "enabled": enabled(),
        "pairs_cached": len(rates),
        "cache_age_s": round(age, 1) if rates else None,
        "threshold_long": _max_funding_long(),
        "pairs_over_threshold": n_block,
        "pct_blocked": round(n_block / len(rates) * 100, 1) if rates else None,
    }
