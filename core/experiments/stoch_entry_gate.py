#!/usr/bin/env python3
"""
STOCHASTIC ENTRY GATE — bot hanya boleh masuk kalau stochastic bilang BELI.

ATURAN PEMILIK (dari pengalaman trading saham pribadi):
    BELI  -> titik MERAH di stochastic  (%K<25 & %K memotong %D ke atas)
    JUAL  -> titik BIRU  di stochastic  (%K>75 & %K memotong %D ke bawah)

SETELAN
    BTC 1h   cross_in_zone %K(14) beli<20 jual>80

DESAIN (mengikuti pola hermes_brain.py yang sudah terbukti):
  1. FAIL-OPEN. Apa pun error-nya -> izinkan entry (return True).
     Gate tidak boleh memblokir bot karena bug sendiri.
  2. TIMEOUT keras pada pengambilan data (ccxt timeout).
  3. CACHE per (pair, tf), TTL = setengah durasi bar. Nol panggilan API
     berulang dalam siklus yang sama.
  4. NOL import dari execution.py / main.py / core.risk / core.execution.
  5. ENV saja untuk konfigurasi, tidak ada kredensial.
  6. Default MATI (STOCH_GATE_ENABLED=0) sampai dinyalakan eksplisit.

Dipakai sebagai GATE: sebelum bot membuka posisi, tanya
    should_allow_entry(pair, timeframe) -> (bool, dict)
Kalau False, entry dibatalkan dan alasannya dicatat.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any
from core.exchange import wilayah

log = logging.getLogger(__name__)

_REPO = Path(__file__).resolve().parents[2]
CACHE_FILE = _REPO / "data" / "experiments" / "stoch_gate_cache.json"
STATE_FILE = _REPO / "data" / "experiments" / "stoch_gate_state.json"

# ── konfigurasi (ENV, aman) ──────────────────────────────────────────────
def _env_str(name: str, default: str) -> str:
    """Baca env string (dipakai PATCH P5)."""
    try:
        import os
        v = os.getenv(name)
        return str(v) if v not in (None, "") else str(default)
    except Exception:
        return str(default)


def _baca_regime(pair: str, tf: str = "1d") -> str:
    """Baca regime pair (PATCH P5). FAIL-OPEN: error/kosong -> 'UNKNOWN'.

    Pakai ma50 vs ma100 pada TF yang diminta. Cukup untuk membedakan BEAR.
    """
    try:
        n = 120
        o = _fetch_ohlcv(pair, tf, n)
        if not o or len(o) < 105:
            return "UNKNOWN"
        c = [float(x[4]) for x in o]
        ma50 = sum(c[-50:]) / 50.0
        ma100 = sum(c[-100:]) / 100.0
        px = c[-1]
        if px < ma100 and ma50 < ma100:
            return "BEAR"
        if px > ma100 and ma50 > ma100:
            return "BULL"
        return "SIDE"
    except Exception:
        return "UNKNOWN"

def _env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None:
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except (TypeError, ValueError):
        return default


ENABLED = _env_bool("STOCH_GATE_ENABLED", False)
CACHE_TTL_S = _env_float("STOCH_GATE_CACHE_TTL_S", 900.0)     # 15 menit
FETCH_TIMEOUT_S = _env_float("STOCH_GATE_FETCH_TIMEOUT_S", 8.0)
FAIL_OPEN = _env_bool("STOCH_GATE_FAIL_OPEN", True)           # WAJIB True
REQUIRE_BUY = _env_bool("STOCH_GATE_REQUIRE_BUY", True)       # butuh sinyal beli

OS_RSI_MAX = _env_float("OS_RSI_MAX", 30.0)
GATE2_ENABLED = _env_bool("STOCH_GATE2_ENABLED", True)

PRESETS: dict[tuple[str, str], dict] = {
    # pair yang sudah dikalibrasi: semua pakai cross_rsi (RSI sebagai filter oversold)
    ("VVV/USDT", "1d"):  {"mode": "cross_rsi", "kp": 14, "rsi_max": 40, "rsi_sell": 65, "sell_level": 75},
    ("ETH/USDT", "1h"):  {"mode": "cross_rsi", "kp": 9,  "rsi_max": 40, "rsi_sell": 65, "sell_level": 75},
    ("ETH/USDT", "4h"):  {"mode": "cross_rsi", "kp": 14, "rsi_max": 40, "rsi_sell": 65, "sell_level": 80},
    ("BTC/USDT", "4h"):  {"mode": "cross_rsi", "kp": 14, "rsi_max": 40, "rsi_sell": 65, "sell_level": 80},
    ("BTC/USDT", "1h"):  {"mode": "cross_rsi", "kp": 14, "rsi_max": 40, "rsi_sell": 65, "sell_level": 80},
    ("SOL/USDT", "1h"):  {"mode": "cross_rsi", "kp": 9,  "rsi_max": 40, "rsi_sell": 65, "sell_level": 65},
    ("SOL/USDT", "15m"): {"mode": "cross_rsi", "kp": 14, "rsi_max": 40, "rsi_sell": 65, "sell_level": 75},
}
DEFAULT_PRESET = {
    "mode": "cross_rsi",
    "kp": int(_env_float("STOCH_GATE_KP", 14) or 14),
    "rsi_max": _env_float("STOCH_GATE_RSI_MAX", 40.0),
    "rsi_sell": _env_float("STOCH_GATE_RSI_SELL", 65.0),
    "buy_level": 100.0,   # tidak dipakai di cross_rsi, disisakan utk kompatibilitas
    "sell_level": _env_float("STOCH_GATE_SELL_LEVEL", 75.0),
}

# timeframe default per pair (kalau pair tidak ada di preset)
DEFAULT_TF = "1h"

_lock = threading.Lock()
_mem: dict[str, Any] = {"ts": 0.0, "data": {}}


# ─────────────────────────────────────────────────────────────────────────
def get_preset(pair: str, tf: str) -> dict:
    p = dict(DEFAULT_PRESET)
    over = PRESETS.get((pair, tf))
    if over:
        p.update(over)
    return p


def stochastic(highs, lows, closes, k: int, d: int, smooth: int = 3):
    n = len(closes)
    raw = [None] * n
    for i in range(k - 1, n):
        hh = max(highs[i - k + 1:i + 1])
        ll = min(lows[i - k + 1:i + 1])
        rng = hh - ll
        raw[i] = 50.0 if rng <= 1e-12 else 100.0 * (closes[i] - ll) / rng
    kk = [None] * n
    for i in range(smooth - 1, n):
        w = [raw[j] for j in range(i - smooth + 1, i + 1) if raw[j] is not None]
        if len(w) == smooth:
            kk[i] = sum(w) / smooth
    dd = [None] * n
    for i in range(d - 1, n):
        w = [kk[j] for j in range(i - d + 1, i + 1) if kk[j] is not None]
        if len(w) == d:
            dd[i] = sum(w) / d
    # PATCH-14: hitung RSI sekali di sini (pakai closes yang sama, nol API ekstra)
    try:
        global _RSI_SERIES
        _RSI_SERIES = rsi_series(closes)
    except Exception:
        _RSI_SERIES = []
    # PATCH-19: hitung EMA9/EMA21 sekali di sini juga (nol API ekstra)
    try:
        global _EMA9_SERIES, _EMA21_SERIES
        _EMA9_SERIES = ema_series(closes, 9)
        _EMA21_SERIES = ema_series(closes, 21)
    except Exception:
        _EMA9_SERIES = []
        _EMA21_SERIES = []
    return kk, dd




# ── PATCH-14: RSI untuk filter oversold ────────────────────────────────
_RSI_SERIES: list = []          # diset oleh stochastic(); dipakai signal_at()


def rsi_series(closes, n: int = 14) -> list:
    """RSI Wilder. Mengembalikan list sama panjang (None di awal)."""
    out: list = [None] * len(closes)
    if len(closes) < n + 1:
        return out
    gains: list = []
    losses: list = []
    ag = al = 0.0
    for i in range(1, len(closes)):
        ch = float(closes[i]) - float(closes[i - 1])
        g = ch if ch > 0 else 0.0
        l = -ch if ch < 0 else 0.0
        if i <= n:
            gains.append(g); losses.append(l)
            if i == n:
                ag = sum(gains) / n; al = sum(losses) / n
                out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
        else:
            ag = (ag * (n - 1) + g) / n
            al = (al * (n - 1) + l) / n
            out[i] = 100.0 if al == 0 else 100.0 - 100.0 / (1.0 + ag / al)
    return out


def rsi_val(params: dict, idx: int):
    """Ambil RSI pada indeks idx dari seri yang dihitung terakhir."""
    ser = params.get("_rsi_series")
    if not ser:
        return None
    if idx < 0 or idx >= len(ser):
        return None
    return ser[idx]


_EMA9_SERIES: list = []
_EMA21_SERIES: list = []


def ema_series(vals, n: int) -> list:
    """EMA sederhana. Panjang sama dengan input."""
    out: list = []
    k = 2.0 / (n + 1)
    e = None
    for v in vals:
        e = float(v) if e is None else float(v) * k + e * (1 - k)
        out.append(e)
    return out


def ema_cross_down(idx: int) -> bool:
    """True kalau EMA9 memotong EMA21 KE BAWAH pada indeks idx."""
    try:
        if idx < 1 or idx >= len(_EMA9_SERIES):
            return False
        f0, f1 = _EMA9_SERIES[idx], _EMA9_SERIES[idx - 1]
        s0, s1 = _EMA21_SERIES[idx], _EMA21_SERIES[idx - 1]
        return (f1 >= s1) and (f0 < s0)
    except Exception:
        return False

BYPASS_BREAKOUT_ENABLED = _env_bool("STOCH_GATE_BYPASS_ENABLED", True)
BYPASS_BREAKOUT_LOOKBACK = int(_env_float("STOCH_BYPASS_BREAKOUT_LOOKBACK", 10) or 10)
BYPASS_BREAKOUT_VOL_MULT = _env_float("STOCH_BYPASS_BREAKOUT_VOL_MULT", 1.5)
BYPASS_BREAKOUT_VOL_WINDOW = int(_env_float("STOCH_BYPASS_VOL_WINDOW", 20) or 20)


def _ema_brk(vals, n: int) -> list:
    out: list = []
    k = 2.0 / (n + 1)
    e = None
    for v in vals:
        e = float(v) if e is None else float(v) * k + e * (1 - k)
        out.append(e)
    return out


def breakout_override(highs, lows, closes, vols) -> tuple:
    """True kalau breakout + volume terpenuhi (boleh lewati gate stochastic).

    Syarat:
      (a) close terakhir > tertinggi N bar sebelumnya   -> tembus resistance
      (b) volume terakhir > mult x rata-rata W bar      -> ada tenaga
      (c) pengaman: EMA9 > EMA21                        -> hindari breakout palsu
    FAIL-CLOSED: error/kurang data -> (False, ...) sehingga gate tetap dipakai.
    """
    out = {"bypass": False, "reason": "",
           "brk_lookback": BYPASS_BREAKOUT_LOOKBACK,
           "vol_mult": BYPASS_BREAKOUT_VOL_MULT}
    try:
        if not BYPASS_BREAKOUT_ENABLED:
            out["reason"] = "bypass disabled"
            return False, out
        n = len(closes)
        need = max(BYPASS_BREAKOUT_LOOKBACK + 2, BYPASS_BREAKOUT_VOL_WINDOW + 2, 30)
        if n < need:
            out["reason"] = "data kurang (%d<%d)" % (n, need)
            return False, out
        window = highs[n - 1 - BYPASS_BREAKOUT_LOOKBACK:n - 1]
        if not window:
            out["reason"] = "window kosong"
            return False, out
        prior_high = max(window)
        px = float(closes[-1])
        if px <= prior_high * 0.998:
            out["reason"] = "belum breakout"
            return False, out
        vwin = vols[n - 1 - BYPASS_BREAKOUT_VOL_WINDOW:n - 1]
        vavg = (sum(float(v) for v in vwin) / len(vwin)) if vwin else 0.0
        vnow = float(vols[-1])
        if vavg <= 0 or vnow < BYPASS_BREAKOUT_VOL_MULT * vavg:
            out["reason"] = "volume kurang"
            return False, out
        e9 = _ema_brk(closes, 9)
        e21 = _ema_brk(closes, 21)
        if not (e9[-1] > e21[-1]):
            out["reason"] = "tren EMA9<=EMA21"
            return False, out
        out["bypass"] = True
        out["reason"] = ("BREAKOUT %dd + vol %.1fx"
                         % (BYPASS_BREAKOUT_LOOKBACK, vnow / vavg))
        out["prior_high"] = prior_high
        out["vol_ratio"] = round(vnow / vavg, 2)
        return True, out
    except Exception as exc:
        out["reason"] = "error: %s" % type(exc).__name__
        return False, out


def signal_at(kk, dd, params: dict, idx: int = -1) -> str:
    """'buy' | 'sell' | 'none' pada indeks tertentu (default bar terakhir)."""
    i = idx if idx >= 0 else len(kk) + idx
    if i < 1:
        return "none"
    k0, k1, d0, d1 = kk[i], kk[i - 1], dd[i], dd[i - 1]
    if None in (k0, k1, d0, d1):
        return "none"
    mode = params.get("mode", "cross_rsi")
    lo = float(params.get("buy_level", 25))
    hi = float(params.get("sell_level", 75))
    if mode == "cross_rsi":
        # PATCH-14: cross %K/%D + filter RSI (bukan level %K).
        # %K mengukur posisi dlm rentang; RSI mengukur kekuatan momentum.
        # Filter RSI bisa dicapai walau %K di tengah -- sesuai permintaan pemilik.
        r0 = rsi_val(params, i)
        rsi_max = float(params.get("rsi_max", 40.0))
        rsi_sell = float(params.get("rsi_sell", 65.0))
        if r0 is None:
            return "none"
        if k1 <= d1 and k0 > d0 and r0 < rsi_max:
            return "buy"
        if k1 >= d1 and k0 < d0 and r0 > rsi_sell:
            return "sell"
        if ema_cross_down(i):
            return "sell"
    elif mode == "oversold_reversal":
        r0 = rsi_val(params, i)
        os_max = float(params.get("os_rsi_max", 30.0))
        rsi_sell2 = float(params.get("rsi_sell", 65.0))
        if r0 is None:
            return "none"
        if k1 <= d1 and k0 > d0 and r0 < os_max:
            return "buy"
        if k1 >= d1 and k0 < d0 and r0 > rsi_sell2:
            return "sell"
        if ema_cross_down(i):
            return "sell"
    elif mode == "cross_in_zone":
        if k1 <= d1 and k0 > d0 and k0 < lo:
            return "buy"
        if k1 >= d1 and k0 < d0 and k0 > hi:
            return "sell"
    elif mode == "in_zone_turn":
        if k0 < lo and k0 > k1:
            return "buy"
        if k0 > hi and k0 < k1:
            return "sell"
    elif mode == "enter_zone":
        if k1 >= lo and k0 < lo:
            return "buy"
        if k1 <= hi and k0 > hi:
            return "sell"
    return "none"


def gate_signal(pair: str, tf: str = DEFAULT_TF) -> dict:
    """PATCH 37 — jalankan DUA gate berdampingan, laporkan mana yang menyala.

    Tujuan pemilik: "cek gate mana yang memiliki alpha".
    Return dict: {allow, gate, signal, gate1, gate2, k, d, rsi, ...}

    GATE-1 stoch             : cross %K/%D + RSI<rsi_max(40)
    GATE-2 oversold_reversal : cross %K/%D + RSI<os_rsi_max(30)
    FAIL-OPEN: error -> allow=True (bot tidak boleh mati karena gate ini).
    """
    out: dict = {
        "allow": False, "gate": "none", "signal": "none",
        "gate1_stoch": False, "gate2_oversold": False,
        "k": None, "d": None, "rsi": None, "rsi_max": None,
        "os_rsi_max": None, "source": "error", "tf": tf, "pair": pair,
    }
    try:
        o = _fetch_ohlcv(pair, tf, 200)
        if not o or len(o) < 40:
            out["source"] = "insufficient_data"
            return out
        base = dict(get_preset(pair, tf))
        h_ = [x[2] for x in o]
        l_ = [x[3] for x in o]
        c_ = [x[4] for x in o]
        kk, dd = stochastic(h_, l_, c_, base["kp"], 3, 3)
        rsi_series = list(_RSI_SERIES)

        # ── GATE-1 stoch (mode asli, TIDAK diubah) ─────────────────
        p1 = dict(base)
        p1["_rsi_series"] = rsi_series
        sig1 = signal_at(kk, dd, p1)
        g1 = (sig1 == "buy")

        # ── GATE-2 oversold_reversal ──────────────────────────────
        p2 = dict(base)
        p2["mode"] = "oversold_reversal"
        p2["_rsi_series"] = rsi_series
        p2["os_rsi_max"] = OS_RSI_MAX
        sig2 = signal_at(kk, dd, p2)
        g2 = (sig2 == "buy")

        r0 = rsi_series[-1] if rsi_series else None
        out.update({
            "signal": "buy" if (g1 or g2) else (sig1 if sig1 != "none" else sig2),
            "gate1_stoch": bool(g1),
            "gate2_oversold": bool(g2),
            "k": round(kk[-1], 2) if kk[-1] is not None else None,
            "d": round(dd[-1], 2) if dd[-1] is not None else None,
            "rsi": round(r0, 2) if r0 is not None else None,
            "rsi_max": p1.get("rsi_max"),
            "os_rsi_max": OS_RSI_MAX,
            "source": "live",
        })
        if g1 and g2:
            out["gate"] = "both"
            out["allow"] = True
        elif g1:
            out["gate"] = "stoch"
            out["allow"] = True
        elif g2:
            out["gate"] = "oversold_reversal"
            out["allow"] = True
    except Exception as exc:
        out["source"] = f"error:{type(exc).__name__}"
        log.debug("[GATE2] gate_signal gagal pair=%s: %s", pair, exc)
    return out


def _load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            j = json.loads(CACHE_FILE.read_text())
            if isinstance(j, dict):
                return j
        except Exception:
            pass
    return {}


def _save_cache(c: dict) -> None:
    try:
        # ── PATCH-18: buang entri basi supaya cache tidak tumbuh tanpa batas
        # dan log tidak menampilkan mode lama. Ambang: 3x TTL.
        _cut = time.time() - max(3.0 * CACHE_TTL_S, 1800.0)
        pruned = {}
        for k, v in (c or {}).items():
            try:
                if float((v or {}).get("ts") or 0) >= _cut:
                    pruned[k] = v
            except Exception:
                pruned[k] = v
        CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        CACHE_FILE.write_text(json.dumps(pruned, indent=1, default=str))
    except Exception:
        pass


def _fetch_ohlcv(pair: str, tf: str, limit: int = 200):
    import ccxt
    ex = ccxt.bybit(wilayah.opsi_ccxt({"enableRateLimit": True, "timeout": int(FETCH_TIMEOUT_S * 1000)}))
    return ex.fetch_ohlcv(pair, tf, limit=limit)


# ─────────────────────────────────────────────────────────────────────────
def evaluate(pair: str, tf: str = DEFAULT_TF, *, force: bool = False) -> dict:
    """Hitung sinyal stochastic untuk pair. Hasil di-cache. Never raise."""
    key = f"{pair}|{tf}"
    now = time.time()

    with _lock:
        c = _load_cache()
        rec = c.get(key) or {}
        age = now - float(rec.get("ts") or 0)
        if not force and rec and age < CACHE_TTL_S:
            return dict(rec)

    out: dict[str, Any] = {"pair": pair, "tf": tf, "ts": now, "ok": False,
                           "signal": "none", "k": None, "d": None,
                           "source": "error"}
    try:
        o = _fetch_ohlcv(pair, tf, 200)
        if not o or len(o) < 40:
            out["source"] = "insufficient_data"
        else:
            p = get_preset(pair, tf)
            p = dict(p)
            h_ = [x[2] for x in o]
            l_ = [x[3] for x in o]
            cc_ = [x[4] for x in o]
            # PATCH-14B: stochastic() MENGHITUNG RSI ke _RSI_SERIES.
            # Baris di bawah WAJIB setelah stochastic() -- kalau sebelum,
            # RSI masih kosong dan gate selalu menolak (bug asli).
            kk, dd = stochastic(h_, l_, cc_, p["kp"], 3, 3)
            p["_rsi_series"] = list(_RSI_SERIES)
            sig = signal_at(kk, dd, p)
            out.update({
                "ok": True,
                "signal": sig,
                "k": round(kk[-1], 2) if kk[-1] is not None else None,
                "d": round(dd[-1], 2) if dd[-1] is not None else None,
                "price": cc_[-1],
                "rsi": (round(p["_rsi_series"][-1], 2)
                        if p.get("_rsi_series") and p["_rsi_series"][-1] is not None
                        else None),
                "rsi_max": p.get("rsi_max"),
                "mode": p["mode"], "kp": p["kp"],
                "buy_level": p["buy_level"], "sell_level": p["sell_level"],
                "bar_ts": o[-1][0] / 1000.0,
                "source": "live",
            })
    except Exception as exc:
        out["source"] = f"error:{type(exc).__name__}"
        log.debug("[STOCH_GATE] evaluate gagal pair=%s: %s", pair, exc)

    with _lock:
        # ── PATCH-18: jangan cemari cache PRODUKSI dengan data uji.
        # Skrip uji pernah menulis PAIRANEH/PAIRBOOM/CACHEUJI ke sini.
        _p = str(pair).upper()
        _is_test = any(t in _p for t in ("CACHEUJI", "PAIRANEH", "PAIRBOOM",
                                         "TESTHERMES", "DUMMY"))
        if not _is_test:
            c = _load_cache()
            c[key] = out
            _save_cache(c)
    return dict(out)


def should_allow_entry(pair: str, tf: str = DEFAULT_TF) -> tuple[bool, dict]:
    """GATE. Return (boleh_masuk, detail).

    FAIL-OPEN: kalau gate mati ATAU ada masalah apa pun -> (True, ...).
    Bot tidak boleh terhenti karena gate ini.
    """
    if not ENABLED:
        return True, {"gate": "disabled", "allow": True}

    try:
        r = evaluate(pair, tf)
    except Exception as exc:                       # tidak boleh terjadi, tapi
        log.debug("[STOCH_GATE] evaluate exception pair=%s: %s", pair, exc)
        return (True, {"gate": "error", "allow": True, "error": str(exc)[:120]}) \
            if FAIL_OPEN else (False, {"gate": "error", "allow": False})

    if not r.get("ok"):
        src = str(r.get("source") or "")
        # BUG yang diperbaiki: exception dari _fetch_ohlcv ditangkap di dalam
        # evaluate() dan dilabeli 'error:...', tapi di sini diperlakukan sama
        # seperti 'tidak ada data'. Untuk diagnostik, bedakan keduanya.
        label = "error" if src.startswith("error:") else "no_data"
        if FAIL_OPEN:
            return True, {"gate": label, "allow": True, "source": src}
        return False, {"gate": label, "allow": False, "source": src}

    sig = str(r.get("signal") or "none")
    if not REQUIRE_BUY:
        return True, {**r, "gate": "observe_only", "allow": True}

    # ── PATCH 37: jalankan DUA gate berdampingan (stoch + oversold_reversal)
    # Sekaligus rekam GATE MANA yang menyala, supaya alpha masing-masing
    # gate bisa diukur dari trade history (permintaan pemilik).
    if GATE2_ENABLED:
        try:
            _g2 = gate_signal(pair, tf)
            if _g2.get("allow"):
                return True, {
                    "gate": _g2.get("gate") or "stoch",
                    "allow": True,
                    "signal": "buy",
                    "gate1_stoch": _g2.get("gate1_stoch"),
                    "gate2_oversold": _g2.get("gate2_oversold"),
                    "k": _g2.get("k"), "d": _g2.get("d"),
                    "rsi": _g2.get("rsi"),
                    "rsi_max": _g2.get("rsi_max"),
                    "os_rsi_max": _g2.get("os_rsi_max"),
                    "tf": tf,
                    "reason": (
                        "TITIK MERAH (beli)" if _g2.get("gate") == "stoch"
                        else ("OVERSOLD REVERSAL (beli)"
                              if _g2.get("gate") == "oversold_reversal"
                              else "DUA GATE (beli)")
                    ),
                }
        except Exception as _exc2:
            log.debug("[GATE2] dilewati pair=%s: %s", pair, _exc2)

    allow = (sig == "buy")
    detail = {
        "gate": "stoch",
        "allow": allow,
        "signal": sig,
        "k": r.get("k"), "d": r.get("d"),
        "mode": r.get("mode"), "tf": tf,
        "reason": ("titik MERAH (beli)" if allow
                   else ("titik BIRU (jual) -> tolak" if sig == "sell"
                         else f"tanpa sinyal (%K={r.get('k')}) -> tunggu")),
    }

    # ── PATCH X4c (21 Sep 2026): CATAT PENOLAKAN KE LEDGER ─────────────
    # Sebelumnya gate stoch menolak 28-30x per siklus TANPA JEJAK sama sekali
    # (stoch_entry_gate.py: 0 rujukan ke gate_veto_ledger). Akibatnya kita
    # tidak punya data nasib harga setelah penolakan -> setiap usulan "pintu
    # masuk alternatif" jadi tebakan, bukan bukti.
    #
    # Ledger sudah terhubung ke missed_edge_tracker yang mengisi nasib harga
    # (high_px/low_px/mfe_frac) di horizon 900/1800/3600s.
    # FAIL-SAFE: gagal catat -> JANGAN ganggu keputusan.
    if not allow:
        try:
            from core.analytics.gate_veto_ledger import record as _gv_record
            _gv_record(
                gate="STOCH_GATE",
                pair=str(pair),
                reason=str(detail.get("reason") or sig or "no_signal"),
                price=float(r.get("price") or 0.0),
                extra={
                    "k": r.get("k"), "d": r.get("d"), "rsi": r.get("rsi"),
                    "rsi_max": r.get("rsi_max"), "tf": tf,
                    "signal": sig,
                },
            )
        except Exception:
            try:
                log.debug("[GATE_VETO_RECORD] gagal catat pair=%s", pair,
                          exc_info=True)
            except Exception:
                pass

    if not allow:
        _p5_tf = str(tf or "").strip().lower()
        _p5_max = str(_env_str("STOCH_BYPASS_MAX_TF", "1h")).strip().lower()
        _p5_order = {"15m": 0, "30m": 1, "1h": 2, "2h": 3, "4h": 4, "6h": 5,
                     "12h": 6, "1d": 7, "3d": 8, "1w": 9}
        _p5_tf_ok = True
        if _p5_tf in _p5_order and _p5_max in _p5_order:
            _p5_tf_ok = _p5_order[_p5_tf] <= _p5_order[_p5_max]
        _p5_reg_ok = True
        if _env_bool("STOCH_BYPASS_BLOCK_BEAR", True):
            try:
                _p5_reg_ok = _baca_regime(pair, _p5_tf) != "BEAR"
            except Exception:
                _p5_reg_ok = True   # fail-open
        if not (_p5_tf_ok and _p5_reg_ok):
            detail["bypass_blocked"] = (
                "P5 pembatas: tf=%s (maks %s) regime_ok=%s"
                % (_p5_tf, _p5_max, _p5_reg_ok)
            )
        else:
          try:
            _o = _fetch_ohlcv(pair, tf, 200)
            if _o and len(_o) > 60:
                _h = [x[2] for x in _o]
                _l = [x[3] for x in _o]
                _c = [x[4] for x in _o]
                _v = [x[5] for x in _o]
                _byp, _bd = breakout_override(_h, _l, _c, _v)
                if _byp:
                    allow = True
                    detail["gate"] = "stoch+breakout_bypass"
                    detail["allow"] = True
                    detail["reason"] = _bd.get("reason") or "breakout bypass"
                    detail["bypass"] = _bd
                else:
                    detail["bypass_blocked"] = _bd.get("reason")
          except Exception as _exc:
            # FAIL-OPEN: error -> JANGAN lewati gate (perilaku lama)
            detail["bypass_error"] = f"{type(_exc).__name__}"
    return allow, detail


def status() -> dict:
    """Ringkas status gate untuk dashboard / diagnostik."""
    return {
        "enabled": ENABLED,
        "require_buy": REQUIRE_BUY,
        "fail_open": FAIL_OPEN,
        "cache_ttl_s": CACHE_TTL_S,
        "presets": {f"{k[0]}|{k[1]}": v for k, v in PRESETS.items()},
        "default_preset": DEFAULT_PRESET,
        "default_tf": DEFAULT_TF,
    }


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("=" * 92)
    print("STOCHASTIC ENTRY GATE — status & uji")
    print("=" * 92)
    s = status()
    for k, v in s.items():
        print(f"  {k:16} = {json.dumps(v, default=str)[:110]}")
    print()
    print("  UJI GATE (mode paksa, apa pun ENABLED-nya):")
    for pair, tf in (("ETH/USDT", "1h"), ("BTC/USDT", "4h"), ("BTC/USDT", "1h"),
                     ("ETH/USDT", "4h"), ("SOL/USDT", "1h"), ("SOL/USDT", "15m")):
        r = evaluate(pair, tf, force=True)
        print(f"    {pair:10} {tf:4} ok={r.get('ok')} "
              f"%K={r.get('k')} %D={r.get('d')} signal={r.get('signal')} "
              f"src={r.get('source')}")