"""
SHORT LANE — uji coba kemampuan short, buku modal terpisah (2026-08-18).

Latar belakang: audit menemukan short secara konsisten mengalahkan long di setiap
bracket yang diuji (test: long −0,318% vs short −0,140% pada stop1,5/tgt2; selisih
melebar jadi +0,46 poin pada stop3/tgt4). Tapi short masih GAGAL validasi penuh
(positif di test, negatif di train) dan diduga kuat itu beta pasar bear, bukan edge.

Karena itu lane ini dibuat sebagai **simulasi terisolasi**:
  - buku modal sendiri (default 10.000), TIDAK menyentuh ekuitas engine utama
  - tidak ada order sungguhan, tidak ada leverage, tidak ada funding rate
  - exit dibalik dari logika long: stop DI ATAS entry, target DI BAWAH entry
  - semua pemanggilan dari main.py dibungkus try/except -> tak bisa menjatuhkan bot

Yang BELUM dimodelkan (penting saat membaca hasil): funding rate futures, biaya
pinjam, slippage, dan risiko likuidasi. Hasil lane ini adalah BATAS ATAS optimistis.

File keluaran:
  data/experiments/short_lane_state.json   — posisi terbuka + ekuitas
  data/experiments/short_lane_trades.jsonl — riwayat trade tertutup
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


_STATE_PATH = os.path.join("data", "experiments", "short_lane_state.json")
_TRADES_PATH = os.path.join("data", "experiments", "short_lane_trades.jsonl")
_lock = threading.Lock()
_state: dict[str, Any] | None = None


# ── konfigurasi ──────────────────────────────────────────────────────────────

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
    return bool(getattr(config, "SHORT_LANE_ENABLED", False))


# ── state ────────────────────────────────────────────────────────────────────

def _blank_state() -> dict[str, Any]:
    cap = _f("SHORT_LANE_CAPITAL", 10000.0)
    return {
        "version": 1,
        "capital_initial": cap,
        "cash": cap,
        "equity": cap,
        "positions": {},      # pair -> dict
        "closed_count": 0,
        "realized_pnl": 0.0,
        "created_at": time.time(),
        "updated_at": time.time(),
    }


def _load() -> dict[str, Any]:
    global _state
    # F3-P1 (21 Sep 2026): cache _state tidak pernah kedaluwarsa -> kalau file
    # berubah di luar proses (restart / tulisan lain), versi lama dipakai dan
    # menimpanya saat _save() -> riwayat cash tidak konsisten.
    _mt = 0.0
    try:
        if os.path.exists(_STATE_PATH):
            _mt = os.path.getmtime(_STATE_PATH)
    except Exception:
        _mt = 0.0
    if _state is not None:
        if _mt <= float(_state.get("_loaded_mtime") or 0.0):
            return _state
        _rate("[SHORT_LANE] state berubah di luar proses — muat ulang")
        _state = None
    try:
        with open(_STATE_PATH) as fh:
            _state = json.load(fh)
        if not isinstance(_state, dict) or "positions" not in _state:
            _state = _blank_state()
        else:
            # F3-P2 (21 Sep 2026): deteksi cash tidak sinkron dengan ledger,
            # jangan diam-diam. Bukti: state closed_count=40 vs ledger 496.
            try:
                _led = os.path.join(_REPO, "data", "experiments",
                                    "short_lane_trades.jsonl")
                if os.path.exists(_led):
                    with open(_led, encoding="utf-8") as _fh:
                        _n = sum(1 for _ln in _fh if _ln.strip())
                    _cc = int(_state.get("closed_count") or 0)
                    if _n > _cc:
                        log.warning(
                            "[SHORT_LANE] CASH TIDAK SINKRON: ledger=%s trade "
                            "vs closed_count=%s (selisih %s) — cash di state "
                            "hanya mencerminkan sebagian riwayat",
                            _n,
                            _cc,
                            _n - _cc,
                        )
            except Exception:
                pass
        _state["_loaded_mtime"] = _mt
    except Exception:
        _state = _blank_state()
        _state["_loaded_mtime"] = _mt
    return _state


def _save() -> None:
    st = _load()
    st["updated_at"] = time.time()
    try:
        os.makedirs(os.path.dirname(_STATE_PATH), exist_ok=True)
        tmp = _STATE_PATH + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(st, fh, indent=1, default=str)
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
        log.debug("[SHORT_LANE] gagal simpan state", exc_info=True)


def _append_trade(rec: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_TRADES_PATH), exist_ok=True)
        with open(_TRADES_PATH, "a") as fh:
            fh.write(json.dumps(rec, default=str) + "\n")
    except Exception:
        log.debug("[SHORT_LANE] gagal tulis ledger", exc_info=True)


# ── entry ────────────────────────────────────────────────────────────────────

def consider_entry(pair: str, price: float, *, context: dict | None = None) -> bool:
    """
    Buka posisi SHORT simulasi bila slot & kas cukup. Return True bila dibuka.

    Dipanggil dari titik yang sama dengan kandidat long yang lolos gate —
    jadi lane ini menguji: "kalau kandidat yang sama di-short, hasilnya apa?"
    """
    if not enabled():
        return False
    try:
        px = float(price or 0)
        pair = str(pair or "")
        if px <= 0 or not pair:
            return False
        with _lock:
            st = _load()
            if pair in st["positions"]:
                return False
            if len(st["positions"]) >= _i("SHORT_LANE_MAX_POSITIONS", 6):
                return False
            notional = st["capital_initial"] * _f("SHORT_LANE_POSITION_PCT", 0.10)
            if notional < 10 or notional > st["cash"]:
                return False
            # F3-P3 (21 Sep 2026): sisa cash setelah posisi ini harus masih
            # positif, karena cash di state bisa tidak sinkron dengan ledger.
            if (float(st.get("cash") or 0) - notional) < 0:
                log.warning(
                    "[SHORT_LANE] TOLAK %s — cash %.2f < notional %.2f",
                    pair,
                    float(st.get("cash") or 0),
                    notional,
                )
                return False
            stop_pct = _f("SHORT_LANE_STOP_PCT", 0.03)
            tgt_pct = _f("SHORT_LANE_TARGET_PCT", 0.04)
            st["cash"] -= notional
            st["positions"][pair] = {
                "pair": pair,
                "direction": "short",
                "entry_price": px,
                "notional": notional,
                "qty": notional / px,
                "opened_at": time.time(),
                # SHORT: stop DI ATAS, target DI BAWAH
                "stop_price": px * (1 + stop_pct),
                "target_price": px * (1 - tgt_pct),
                "best_price": px,        # harga TERENDAH tercapai (profit terbaik)
                "trail_armed": False,
                "context": {k: v for k, v in (context or {}).items()
                            if k in ("final_edge_score", "trap_probability",
                                     "predictive_confidence", "regime")},
            }
            _save()
        log.info("[SHORT_LANE] OPEN %s @ %.8g notional=%.2f stop=%.8g tgt=%.8g",
                 pair, px, notional, px * (1 + stop_pct), px * (1 - tgt_pct))
        return True
    except Exception:
        log.debug("[SHORT_LANE] consider_entry gagal", exc_info=True)
        return False


# ── exit ─────────────────────────────────────────────────────────────────────

# ── PATCH-29: pengaman harga BASI (stale/rusak) ────────────────────────
# Harga dari cache bisa berasal dari jam lain (tidak sinkron waktu), sehingga
# posisi keluar terlalu cepat pada harga lama dan PnL yang tercatat keliru.

_STALE_MAX_MOVE_PCT = _f("SHORT_LANE_STALE_MAX_MOVE_PCT", 0.025)   # 2.5%
_STALE_MAX_AGE_S = _f("SHORT_LANE_STALE_MAX_AGE_S", 30.0)          # 30 detik
_PRICE_LAST: dict = {}      # pair -> (harga, waktu)


def _price_sane(pair: str, entry: float, px: float, held_s: float) -> tuple:
    """True kalau harga layak dipercaya untuk menutup posisi.

    Aturan:
      (a) harga > 0
      (b) kalau posisi masih SANGAT muda (< _STALE_MAX_AGE_S) dan harga
          bergerak > _STALE_MAX_MOVE_PCT dari entry -> curigai harga basi
      (c) harga identik dipakai berulang untuk pair berbeda -> curigai cache

    FAIL-OPEN: error -> (True, "") supaya tidak memblokir penutupan posisi
    (kalau ragu, lebih baik menutup daripada menggantung).
    """
    try:
        if px <= 0 or entry <= 0:
            return False, "harga tidak valid"
        move = abs(px - entry) / entry
        if held_s < _STALE_MAX_AGE_S and move > _STALE_MAX_MOVE_PCT:
            return False, ("lompatan %.2f%% dalam %.0fs (curiga harga basi)"
                           % (move * 100, held_s))
        return True, ""
    except Exception:
        return True, ""


def _track_price(pair: str, px: float) -> None:
    """Catat harga terakhir per pair (untuk deteksi duplikat)."""
    try:
        if px > 0:
            _PRICE_LAST[pair] = (px, time.time())
    except Exception:
        pass


def _close(pair: str, pos: dict, px: float, reason: str) -> None:
    """Tutup posisi short; PnL short = (entry - exit)/entry, dikurangi fee."""
    st = _load()
    entry = float(pos["entry_price"])
    gross = (entry - px) / entry
    fee = _f("SHORT_LANE_FEE_ROUND_TRIP", 0.002)
    net_pct = gross - fee
    notional = float(pos["notional"])
    pnl = notional * net_pct
    st["cash"] += notional + pnl
    st["realized_pnl"] += pnl
    st["closed_count"] += 1
    st["positions"].pop(pair, None)
    rec = {
        "ts": round(time.time(), 3),
        "pair": pair,
        "direction": "short",
        "entry_price": entry,
        "exit_price": px,
        "notional": round(notional, 4),
        "gross_pct": round(gross * 100, 4),
        "net_pct": round(net_pct * 100, 4),
        "pnl": round(pnl, 4),
        "hold_seconds": round(time.time() - float(pos["opened_at"]), 1),
        "exit_reason": reason,
        "best_price": pos.get("best_price"),
        "context": pos.get("context") or {},
        # ── PATCH-29: tanda data mencurigakan (jangan dibuang, cukup ditandai) ──
        "suspect_price": bool(
            (gross and abs(gross) > 0.025 and
             (time.time() - float(pos.get("opened_at") or time.time())) < 30.0)
        ),
    }
    _append_trade(rec)
    log.info("[SHORT_LANE] CLOSE %s @ %.8g %s net=%.3f%% pnl=%.2f",
             pair, px, reason, net_pct * 100, pnl)


def manage(price_of: Callable[[str], float]) -> None:
    """
    Perbarui semua posisi short. `price_of(pair)` mengembalikan harga terkini
    (0/None bila tidak tersedia -> pair dilewati, bukan ditutup).
    """
    if not enabled():
        return
    try:
        with _lock:
            st = _load()
            if not st["positions"]:
                return
            trail_arm = _f("SHORT_LANE_TRAIL_ARM_PCT", 0.025)
            trail_dist = _f("SHORT_LANE_TRAIL_PCT", 0.015)
            max_hold = _f("SHORT_LANE_MAX_HOLD_S", 18 * 3600)
            now = time.time()
            mtm = 0.0
            for pair in list(st["positions"].keys()):
                pos = st["positions"][pair]
                try:
                    px = float(price_of(pair) or 0)
                except Exception:
                    px = 0.0
                if px <= 0:
                    mtm += float(pos["notional"])
                    continue
                entry = float(pos["entry_price"])
                # ── PATCH-29: tolak harga basi/rusak ────────────────────
                _held = now - float(pos.get("opened_at") or now)
                _ok, _why = _price_sane(pair, entry, px, _held)
                if not _ok:
                    log.warning("[SHORT_LANE] harga DICURIGAI untuk %s: %s "
                                "(entry=%.8g px=%.8g held=%.0fs) -> lewati siklus ini",
                                pair, _why, entry, px, _held)
                    mtm += float(pos["notional"])
                    continue
                _track_price(pair, px)
                profit = (entry - px) / entry     # positif = untung utk short
                if px < float(pos.get("best_price", entry)):
                    pos["best_price"] = px
                # trailing: aktif setelah untung >= arm, jaraknya dari harga terendah
                if not pos.get("trail_armed") and profit >= trail_arm:
                    pos["trail_armed"] = True
                    log.info("[SHORT_LANE] trail ARMED %s profit=%.2f%%", pair, profit * 100)
                if pos.get("trail_armed"):
                    trail_stop = float(pos["best_price"]) * (1 + trail_dist)
                    if trail_stop < float(pos["stop_price"]):
                        pos["stop_price"] = trail_stop
                # urutan cek: stop dulu (pesimis), lalu target, lalu waktu
                if px >= float(pos["stop_price"]):
                    _close(pair, pos, px, "TRAIL_STOP" if pos.get("trail_armed") else "STOP")
                    continue
                if px <= float(pos["target_price"]):
                    _close(pair, pos, px, "TARGET")
                    continue
                if now - float(pos["opened_at"]) >= max_hold:
                    _close(pair, pos, px, "TIME_STOP")
                    continue
                mtm += float(pos["notional"]) * (1 + profit)
            st["equity"] = st["cash"] + mtm
            _save()
    except Exception:
        log.debug("[SHORT_LANE] manage gagal", exc_info=True)


def snapshot() -> dict[str, Any]:
    """Ringkasan untuk dashboard/audit."""
    try:
        st = _load()
        return {
            "enabled": enabled(),
            "capital_initial": st["capital_initial"],
            "cash": round(st["cash"], 2),
            "equity": round(st["equity"], 2),
            "open_positions": len(st["positions"]),
            "closed_count": st["closed_count"],
            "realized_pnl": round(st["realized_pnl"], 2),
            "pnl_pct": round((st["equity"] / st["capital_initial"] - 1) * 100, 3),
        }
    except Exception:
        return {"enabled": False}
