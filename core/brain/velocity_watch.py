"""
Velocity Watch — pemicu laju penurunan (MODE BAYANGAN: hanya mencatat, tidak memengaruhi exit).

Latar belakang (5 Okt 2026): 2Z/USDT turun dari -2,2% ke -6,9% dalam SATU candle 5 menit
(21:30). Master LLM berjalan tiap 10 menit dan menahan keputusan HOLD sampai 900 dtk, jadi ia
ambang yang konsisten menguntungkan (16 kombinasi, hasil campur, sampel kecil, rawan overfit),
sehingga modul ini TIDAK dipakai sebagai exit. Ia hanya mengumpulkan data ke depan:

  data/brain/velocity_shadow.jsonl
    - event "trigger": penurunan >= D% dari puncak W menit terakhir
    - event "followup": harga 10/30/60 menit sesudah pemicu (untuk menilai apakah pemicu benar)

Dua definisi dicatat berdampingan:
    fast = turun >=3% dari puncak 15 menit    slow = turun >=2% dari puncak 30 menit

Mode (env VELOCITY_WATCH_MODE): shadow (bawaan) | off
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import deque
from typing import Any

log = logging.getLogger("velocity_watch")

_PATH = os.path.join(os.getcwd(), "data", "brain", "velocity_shadow.jsonl")
DEFS: dict[str, tuple[int, float]] = {"fast": (15, 3.0), "slow": (30, 2.0)}   # (menit, persen)
COOLDOWN_S = 1800.0
HIST_S = 70 * 60
FOLLOWUPS_S = (600, 1800, 3600)

_hist: dict[str, deque] = {}
_last_fire: dict[tuple[str, str], float] = {}
_pending: list[dict[str, Any]] = []


def mode() -> str:
    m = os.environ.get("VELOCITY_WATCH_MODE", "shadow").strip().lower()
    return m if m in ("off", "shadow") else "shadow"


def _write(rec: dict[str, Any]) -> None:
    try:
        os.makedirs(os.path.dirname(_PATH), exist_ok=True)
        rec["ts_str"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(rec["ts"]))
        with open(_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")
    except Exception:  # noqa: BLE001
        pass


def observe(pair: str, price: float, pnl_pct: float | None = None,
            hold_min: float | None = None, now: float | None = None) -> list[str]:
    """Catat satu sampel harga. Mengembalikan nama definisi yang baru menyala (untuk log/uji)."""
    if mode() == "off":
        return []
    try:
        price = float(price)
    except (TypeError, ValueError):
        return []
    if price <= 0 or not pair:
        return []
    now = time.time() if now is None else now
    h = _hist.setdefault(pair, deque())
    h.append((now, price))
    while h and now - h[0][0] > HIST_S:
        h.popleft()

    fired: list[str] = []
    for name, (w_min, d_pct) in DEFS.items():
        lo_t = now - w_min * 60
        hi = max((p for t, p in h if t >= lo_t), default=price)
        drop = (hi - price) / hi * 100.0 if hi > 0 else 0.0
        if drop >= d_pct and now - _last_fire.get((pair, name), 0.0) >= COOLDOWN_S:
            _last_fire[(pair, name)] = now
            fired.append(name)
            rec = {"event": "trigger", "ts": now, "pair": pair, "def": name,
                   "window_min": w_min, "threshold_pct": d_pct, "drop_pct": round(drop, 3),
                   "price": price, "window_high": hi,
                   "pnl_pct": None if pnl_pct is None else round(float(pnl_pct), 3),
                   "hold_min": None if hold_min is None else round(float(hold_min), 1)}
            _write(rec)
            _pending.append({"pair": pair, "def": name, "t": now, "price": price, "done": set()})
            log.warning("[VELOCITY] %s %s turun %.2f%% dari puncak %dm (pnl=%s) — MODE BAYANGAN, tidak ada aksi",
                        pair, name, drop, w_min, "?" if pnl_pct is None else "%.2f%%" % pnl_pct)

    # tindak lanjut: harga setelah 10/30/60 menit, dihitung dari sampel pair itu sendiri
    for p in list(_pending):
        if p["pair"] != pair:
            continue
        for fu in FOLLOWUPS_S:
            if fu not in p["done"] and now - p["t"] >= fu:
                p["done"].add(fu)
                _write({"event": "followup", "ts": now, "pair": pair, "def": p["def"],
                        "after_s": fu, "trigger_price": p["price"], "price": price,
                        "move_pct": round((price / p["price"] - 1) * 100, 3)})
        if len(p["done"]) == len(FOLLOWUPS_S):
            _pending.remove(p)
    return fired


def cleanup(pair: str) -> None:
    """Dipanggil saat posisi ditutup (opsional)."""
    _hist.pop(pair, None)
