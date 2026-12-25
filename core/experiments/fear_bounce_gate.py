#!/usr/bin/env python3
"""
Fear Bounce Gate v2 untuk bot Jarvis.

Konsep (diperbaiki dari v1 yang terlalu sederhana):
- Fear/Greed LEVEL saja TIDAK cukup — extreme bisa berlanjut
- Yang penting: ARAH perubahan + KONFIRMASI bounce
- Gate ini HANYA aktif di kondisi ekstrem, tidak mengganggu pasar normal

Logika:
  FEAR_NAIK + HARGA_TURUN  → BLOKIR (knife catching)
  FEAR_NAIK + HARGA_PULIH  → BOUNCE CANDIDATE (masuk dengan confidence tinggi)
  GREED_NAIK + HARGA_NAIK  → NORMAL (momentum, jangan ganggu)
  GREED_TURUN + HARGA_TURUN → WASPADA (kurangi entry)

Sumber data:
- Fear & Greed: api.alternative.me/fng/ (cache 1 jam)
- BTC trend: SMA5 dari kline 1d Bybit (sudah ada di bot)
"""

import json
import logging
import time
import urllib.request
from pathlib import Path
from core.exchange import wilayah

log = logging.getLogger(__name__)

_FNG_CACHE_TTL = 3600
_FNG_CACHE_FILE = Path("data/analysis/fng_cache.json")
_FNG_API = "https://api.alternative.me/fng/?limit=5"


def _fetch_fng() -> dict | None:
    try:
        if _FNG_CACHE_FILE.exists():
            data = json.loads(_FNG_CACHE_FILE.read_text(encoding="utf-8"))
            if time.time() - data.get("ts", 0) < _FNG_CACHE_TTL:
                return data

        req = urllib.request.Request(_FNG_API, headers={"User-Agent": "Jarvis/1.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            raw = json.loads(r.read().decode())

        items = raw.get("data", [])
        if not items:
            return None

        vals = [int(it["value"]) for it in items[:5]]
        result = {
            "ts": time.time(),
            "values": vals,
            "current": vals[0],
            "label": items[0]["value_classification"],
            "avg_3d": sum(vals[:3]) / min(3, len(vals)),
            "trend": "RISING" if vals[0] > vals[1] + 2 else "FALLING" if vals[0] < vals[1] - 2 else "STABLE",
        }

        _FNG_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _FNG_CACHE_FILE.write_text(json.dumps(result, indent=1), encoding="utf-8")
        return result
    except Exception as e:
        log.debug("[FNG] fetch gagal: %s", e)
        return None


def _btc_trend() -> dict:
    """BTC trend dari kline 1d Bybit (5 hari terakhir)."""
    try:
        import urllib.request as ur
        url = wilayah.rest("/v5/market/kline?category=spot&symbol=BTCUSDT&interval=D&limit=6")
        d = json.loads(ur.urlopen(url, timeout=10).read())
        rows = d["result"]["list"]
        rows.reverse()
        closes = [float(r[4]) for r in rows]
        if len(closes) < 3:
            return {"trend": "UNKNOWN", "pct_1d": 0, "pct_3d": 0}

        pct_1d = (closes[-1] - closes[-2]) / closes[-2] * 100
        pct_3d = (closes[-1] - closes[-3]) / closes[-3] * 100

        if pct_1d > 1.0:
            trend = "RISING"
        elif pct_1d < -1.0:
            trend = "FALLING"
        else:
            trend = "FLAT"

        return {"trend": trend, "pct_1d": pct_1d, "pct_3d": pct_3d, "close": closes[-1]}
    except Exception:
        return {"trend": "UNKNOWN", "pct_1d": 0, "pct_3d": 0}


def fear_bounce_context() -> dict:
    """
    Kembalikan konteks fear + bounce untuk keputusan entry.

    Returns:
        action: str (BLOCK/BOOST/NORMAL/WATCH)
        reason: str
        fng_current: int
        fng_trend: str
        btc_trend: str
        btc_pct_1d: float
    """
    result = {
        "action": "NORMAL",
        "reason": "",
        "fng_current": None,
        "fng_trend": "UNKNOWN",
        "btc_trend": "UNKNOWN",
        "btc_pct_1d": 0,
        "should_avoid": False,
        "should_boost": False,
    }

    fng = _fetch_fng()
    btc = _btc_trend()

    if not fng:
        return result

    fng_val = fng["current"]
    fng_trend = fng["trend"]
    btc_trend = btc["trend"]
    btc_pct = btc["pct_1d"]

    result["fng_current"] = fng_val
    result["fng_trend"] = fng_trend
    result["btc_trend"] = btc_trend
    result["btc_pct_1d"] = btc_pct

    # Logika kombinasi
    if fng_val >= 75 and btc_trend == "FALLING":
        # Extreme greed + harga turun = pembalikan, BLOKIR
        result["action"] = "BLOCK"
        result["reason"] = "greed %d + BTC turun %+.1f%% = reversal risk" % (fng_val, btc_pct)
        result["should_avoid"] = True

    elif fng_val <= 35 and btc_trend == "FALLING":
        # Fear tinggi + harga masih turun = knife catching, BLOKIR
        result["action"] = "BLOCK"
        result["reason"] = "fear %d + BTC turun %+.1f%% = knife catching" % (fng_val, btc_pct)
        result["should_avoid"] = True

    elif fng_val <= 35 and btc_trend in ("RISING", "FLAT"):
        # Fear tinggi + harga pulih/datar = BOUNCE CANDIDATE
        result["action"] = "BOOST"
        result["reason"] = "fear %d + BTC %s %+.1f%% = bounce candidate" % (fng_val, btc_trend, btc_pct)
        result["should_boost"] = True

    elif fng_val >= 75 and btc_trend == "RISING":
        # Extreme greed + harga masih naik = momentum, NORMAL
        result["action"] = "NORMAL"
        result["reason"] = "greed %d + BTC naik %+.1f%% = momentum" % (fng_val, btc_pct)

    elif 40 <= fng_val <= 70:
        # Rentang normal = tidak ada intervensi
        result["action"] = "NORMAL"
        result["reason"] = "FNG %d = normal range" % fng_val

    else:
        # Kondisi campuran = WASPADA
        result["action"] = "WATCH"
        result["reason"] = "FNG %d trend=%s BTC %s %+.1f%% = mixed" % (fng_val, fng_trend, btc_trend, btc_pct)

    return result


def log_fear_status():
    ctx = fear_bounce_context()
    if ctx["fng_current"] is not None:
        log.info(
            "[FNG] %d (%s) trend=%s | BTC %s %+.1f%% → %s: %s",
            ctx["fng_current"], ctx.get("fng_label", "?"), ctx["fng_trend"],
            ctx["btc_trend"], ctx["btc_pct_1d"],
            ctx["action"], ctx["reason"],
        )
    return ctx