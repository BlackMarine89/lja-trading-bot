"""
Trail Bounds — batas trailing stop PER PAIR yang dihitung Python dari volatilitas nyata.

Latar belakang (4 Okt 2026): trailing otak memakai jarak tetap 3% (ATR bawaan 2% x 1,5)
untuk semua pair, padahal volatilitas antar pair berbeda sekitar 50x. Terukur dari
200 candle 1 jam: p90 pullback 12 jam BTC ~1,8% (3% terlalu lebar) sedangkan NEAR/VVV/ZRO
~5,9-7,3% (3% terlalu sempit, noise biasa memicu exit).

Prinsip desain:
  * LLM TIDAK menulis persen mentah. Ia hanya memilih PITA per pair:
    tight (0,8x) / normal (1,0x) / wide (1,3x) dari jarak dasar D0 yang dihitung Python.
  * TRAILING HANYA MENGETAT: jarak akhir <= jarak lama (bawaan 3%, TRAIL_PAIR_MAX_DIST_PCT).
    Pita 'wide' praktis tidak melebihi jarak lama; LLM hanya boleh memilih tight/normal.
  * Batas keras (tidak bisa dilewati LLM):
      lantai = p80 pullback 12 jam pair itu (min ABS_FLOOR_PCT)
      atap   = min(1,5 x p90, ABS_CAP_PCT)
      dan jarak <= R_FRAC x R (R = jarak SL posisi) supaya saat trailing aktif di +1R,
      keluar masih mengunci profit.
  * Profil dihitung di thread latar (tidak memblokir loop utama) dan di-cache 24 jam.

Mode (env TRAIL_PER_PAIR_MODE):
  off    : tidak dipakai sama sekali
  shadow : (BAWAAN) hitung + catat perbandingan, exit TETAP memakai jarak lama
  on     : jarak per pair dipakai untuk exit
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("trail_bounds")

_REPO = Path(os.getcwd())
_TABLE_PATH = _REPO / "data" / "brain" / "trail_vol_table.json"
_SHADOW_PATH = _REPO / "data" / "brain" / "trail_shadow.jsonl"

BANDS: dict[str, float] = {"tight": 0.8, "normal": 1.0, "wide": 1.3}
BAND_ORDER = ["tight", "normal", "wide"]
DEFAULT_BAND = "normal"

ABS_FLOOR_PCT = 0.8      # jarak minimum absolut (poin PnL)
ABS_CAP_PCT = 10.0       # jarak maksimum absolut
R_FRAC = 0.8             # jarak <= 0,8 x R
LEGACY_DIST_PCT = 3.0    # jarak lama bila profil belum tersedia (2% ATR bawaan x 1,5)

PULLBACK_WINDOW = 12     # jam
LOOKBACK_CANDLES = 720   # 30 hari candle 1 jam
MIN_CANDLES = 200
PROFILE_TTL_S = 24 * 3600
SHADOW_MIN_INTERVAL_S = 300.0

_lock = threading.Lock()
_save_lock = threading.Lock()
_profiles: dict[str, dict[str, Any]] = {}
_inflight: set[str] = set()
_disk_loaded = False
_last_shadow: dict[str, float] = {}


# ---------------------------------------------------------------- mode
def mode() -> str:
    m = os.environ.get("TRAIL_PER_PAIR_MODE", "shadow").strip().lower()
    return m if m in ("off", "shadow", "on") else "shadow"


# ---------------------------------------------------------------- profil
def compute_profile_from_closes(closes: list[float]) -> Optional[dict[str, float]]:
    """Hitung profil dari deret close 1 jam. None kalau data kurang."""
    try:
        import numpy as np

        arr = np.asarray([float(c) for c in closes if c and float(c) > 0], dtype=float)
    except Exception:
        return None
    if arr.size < MIN_CANDLES:
        return None
    w = PULLBACK_WINDOW
    # pullback dari puncak berjalan 12 jam (dalam % harga)
    from numpy.lib.stride_tricks import sliding_window_view

    win = sliding_window_view(arr, w)
    run_max = win.max(axis=1)
    last = win[:, -1]
    dd = (run_max - last) / run_max * 100.0
    p50 = float(np.percentile(dd, 50))
    p80 = float(np.percentile(dd, 80))
    p90 = float(np.percentile(dd, 90))
    floor = max(p80, ABS_FLOOR_PCT)
    d0 = max(p90, floor)
    cap = min(max(1.5 * p90, d0), ABS_CAP_PCT)
    d0 = min(d0, cap)
    floor = min(floor, d0)
    return {
        "p50": round(p50, 4), "p80": round(p80, 4), "p90": round(p90, 4),
        "floor": round(floor, 4), "d0": round(d0, 4), "cap": round(cap, 4),
        "n": int(arr.size),
    }


def _fetch_closes(pair: str) -> Optional[list[float]]:
    """Ambil close 1 jam dari bursa publik (hanya dipanggil di thread latar)."""
    try:
        from data import get_public_exchange_bybit

        ex = get_public_exchange_bybit()
        rows = ex.fetch_ohlcv(pair, "1h", limit=LOOKBACK_CANDLES)
        return [r[4] for r in rows or []]
    except Exception as e:  # noqa: BLE001
        log.debug("[TRAIL_BOUNDS] fetch gagal %s: %s", pair, e)
        return None


def _load_disk_once() -> None:
    global _disk_loaded
    with _lock:
        if _disk_loaded:
            return
        _disk_loaded = True
        try:
            if _TABLE_PATH.exists():
                raw = json.loads(_TABLE_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(v, dict) and "d0" in v:
                            _profiles[str(k)] = v
        except Exception as e:  # noqa: BLE001
            log.warning("[TRAIL_BOUNDS] tabel disk tidak terbaca: %s", e)


def _save_disk() -> None:
    # Beberapa thread latar (satu per pair) bisa selesai bersamaan. Dulu semuanya
    # memakai satu nama berkas sementara yang sama, sehingga satu thread
    # me-rename berkas yang sudah di-rename thread lain (ENOENT). Sekarang
    # penulisan diserialkan dan nama sementara dibuat unik.
    try:
        with _save_lock:
            _TABLE_PATH.parent.mkdir(parents=True, exist_ok=True)
            tmp = _TABLE_PATH.with_suffix(".%d.%d.tmp" % (os.getpid(), threading.get_ident()))
            with _lock:
                snap = dict(_profiles)
            tmp.write_text(json.dumps(snap, indent=1), encoding="utf-8")
            tmp.replace(_TABLE_PATH)
    except Exception as e:  # noqa: BLE001
        log.warning("[TRAIL_BOUNDS] simpan tabel gagal: %s", e)


def refresh_profile(pair: str) -> Optional[dict[str, Any]]:
    """Hitung ulang profil satu pair (sinkron). Dipakai thread latar dan pengujian."""
    closes = _fetch_closes(pair)
    prof = compute_profile_from_closes(closes) if closes else None
    if prof is None:
        return None
    prof["updated"] = time.time()
    with _lock:
        _profiles[pair] = prof
    _save_disk()
    log.info("[TRAIL_BOUNDS] profil %s: lantai=%.2f%% D0=%.2f%% atap=%.2f%% (p80=%.2f p90=%.2f n=%d) mode=%s",
             pair, prof["floor"], prof["d0"], prof["cap"], prof["p80"], prof["p90"], prof["n"], mode())
    return prof


def _refresh_bg(pair: str) -> None:
    try:
        refresh_profile(pair)
    finally:
        with _lock:
            _inflight.discard(pair)


def get_profile(pair: str, *, allow_refresh: bool = True) -> Optional[dict[str, Any]]:
    """Profil dari cache (boleh basi). Memicu refresh di thread latar bila perlu."""
    pair = str(pair or "").strip().upper()
    if not pair:
        return None
    _load_disk_once()
    with _lock:
        prof = _profiles.get(pair)
        stale = prof is None or (time.time() - float(prof.get("updated", 0) or 0)) > PROFILE_TTL_S
        start = bool(
            allow_refresh and stale and pair not in _inflight
            and os.environ.get("TRAIL_PROFILE_FETCH", "1").strip().lower() not in ("0", "false", "no", "off")
        )
        if start:
            _inflight.add(pair)
    if start:
        threading.Thread(target=_refresh_bg, args=(pair,), name="trail-profile", daemon=True).start()
    return prof


# ---------------------------------------------------------------- pita & jarak
def band_for_pair(pair: str) -> str:
    """Pita aktif untuk pair (dari adaptive_config); bawaan normal."""
    try:
        from core.brain.adaptive_config import load_config

        b = str(load_config().get("pairs", {}).get(pair, {}).get("trail_band", DEFAULT_BAND)).lower()
        return b if b in BANDS else DEFAULT_BAND
    except Exception:  # noqa: BLE001
        return DEFAULT_BAND


def max_dist_default() -> float:
    """Batas atas jarak per pair (poin PnL, %). Bawaan = jarak lama 3%: trailing hanya boleh MENGETAT."""
    try:
        v = float(os.environ.get("TRAIL_PAIR_MAX_DIST_PCT", str(LEGACY_DIST_PCT)))
        return v if v > 0 else LEGACY_DIST_PCT
    except ValueError:
        return LEGACY_DIST_PCT


def effective_trail_dist(pair: str, sl_pct: float = 0.0, *, band: str | None = None,
                         profile: dict | None = None,
                         max_dist: float | None = None) -> Optional[tuple[float, dict[str, Any]]]:
    """Jarak trailing (poin PnL, %) untuk pair + info rinci. None bila profil belum ada.

    HANYA MENGETAT (4 Okt 2026): jarak akhir tidak pernah melebihi ``max_dist`` (bawaan
    jarak lama 3%). Replay 19 pair x ~26 hari menunjukkan pelebaran untuk pair volatil
    tidak membantu (merugikan 5 dari 8 pair volatil), sedangkan pengetatan untuk pair
    volatilitas rendah (BTC/WBTC/ETH/SOL) konsisten sedikit lebih baik.
    """
    prof = profile if profile is not None else get_profile(pair)
    if not prof:
        return None
    b = (band or band_for_pair(pair)).lower()
    mult = BANDS.get(b, 1.0)
    floor, d0, cap = float(prof["floor"]), float(prof["d0"]), float(prof["cap"])
    dist = min(max(mult * d0, floor), cap)
    r_limit = None
    if sl_pct and sl_pct > 0:
        r_limit = R_FRAC * float(sl_pct)
        dist = min(dist, max(r_limit, ABS_FLOOR_PCT))
    ceiling = float(max_dist) if (max_dist is not None and max_dist > 0) else max_dist_default()
    capped = dist > ceiling
    if capped:
        dist = ceiling
    info = {
        "band": b, "mult": mult, "d0": d0, "floor": floor, "cap": cap,
        "r_limit": r_limit, "ceiling": round(ceiling, 4), "capped_by_legacy": capped,
        "dist": round(dist, 4),
    }
    return round(dist, 4), info


# ---------------------------------------------------------------- catatan bayangan
def record_shadow(pair: str, rec: dict[str, Any], *, force: bool = False) -> None:
    """Tulis perbandingan lama vs per-pair (dibatasi 1 baris / 5 menit / pair)."""
    now = time.time()
    if not force and now - _last_shadow.get(pair, 0.0) < SHADOW_MIN_INTERVAL_S:
        return
    _last_shadow[pair] = now
    try:
        rec = dict(rec)
        rec["ts"] = now
        rec["ts_str"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now))
        rec["pair"] = pair
        _SHADOW_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(_SHADOW_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:  # noqa: BLE001
        pass
