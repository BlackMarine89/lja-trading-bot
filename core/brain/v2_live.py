"""
V2 Live — jejak langsung "percakapan" tim orkestra selama satu siklus, untuk tampilan Kantor di dashboard.

  data/brain/v2_live.json   — keadaan siklus yang SEDANG/BARU berjalan (kecil, ditulis atomik, dibaca dashboard
                              tiap ~1,5 dtk): status tiap agen (bekerja/menjawab/gagal/dibatalkan), pesan terakhir,
                              dan ring peristiwa terakhir.
  data/brain/v2_chat.jsonl  — arsip: satu baris per siklus berisi SEMUA pesan tim (urut waktu) + keputusan
                              entry/hold/exit. Inilah "pembicaraan tim" yang tercatat untuk dibandingkan kemudian.

Tidak pernah melempar: pencatatan bukan jalur keputusan.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import contextvars

log = logging.getLogger("v2_live")

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_BRAIN = os.path.join(_REPO, "data", "brain")
LIVE_PATH = os.path.join(_BRAIN, "v2_live.json")
CHAT_PATH = os.path.join(_BRAIN, "v2_chat.jsonl")
MAX_EVENTS = 220
MAX_CHAT_BYTES = 40 * 1024 * 1024

HOLD_LIVE_PATH = os.path.join(_BRAIN, "v2_live_hold.json")

_lock = threading.RLock()
# Dua jalur (entry, hold) bisa berjalan bersamaan; jalur aktif dibawa lewat ContextVar (ikut ke task asyncio).
_jalur_var: contextvars.ContextVar = contextvars.ContextVar("v2_jalur", default="entry")
_curs: dict[str, dict | None] = {"entry": None, "hold": None}
_last_writes: dict[str, float] = {"entry": 0.0, "hold": 0.0}


def set_jalur(j: str) -> None:
    _jalur_var.set(j if j in _curs else "entry")


def _path(j: str) -> str:
    return HOLD_LIVE_PATH if j == "hold" else LIVE_PATH


def _write(force: bool = False) -> None:
    j = _jalur_var.get()
    cur = _curs.get(j)
    if cur is None:
        return
    now = time.time()
    if not force and now - _last_writes[j] < 0.25:
        return
    _last_writes[j] = now
    try:
        path = _path(j)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".%d.tmp" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cur, f, ensure_ascii=False, default=str)
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001
        log.debug("[V2_LIVE] tulis gagal", exc_info=True)


def mulai(run_id: str, info: dict | None = None) -> None:
    j = _jalur_var.get()
    with _lock:
        _curs[j] = {"run_id": run_id, "jalur": j, "mulai": time.time(), "selesai": None, "status": "berjalan", "fase": None,
                "seq": 0, "agen": {}, "events": [], "info": info or {}, "keputusan": None}
        _write(True)


def event(stage: str | None, model: str, state: str, ms: int | None = None, teks: str | None = None,
          angka: dict | None = None) -> None:
    """state: working | ok | gagal | dibatalkan | pesan | info. 'pesan' hanya menambah teks (tanpa mengubah status)."""
    try:
        with _lock:
            _cur = _curs.get(_jalur_var.get())
            if _cur is None:
                return
            _cur["seq"] += 1
            now = time.time()
            ev = {"seq": _cur["seq"], "t": now, "t_ms": int((now - _cur["mulai"]) * 1000), "stage": stage,
                  "model": model, "state": state, "ms": ms, "teks": (teks or "")[:420] or None, "angka": angka}
            _cur["events"].append(ev)
            if len(_cur["events"]) > MAX_EVENTS:
                _cur["events"] = _cur["events"][-MAX_EVENTS:]
            key = f"{stage}|{model}"
            a = _cur["agen"].setdefault(key, {"stage": stage, "model": model, "state": "idle", "ms": None,
                                              "teks": None, "t": now})
            if state != "pesan":
                a["state"], a["t"] = state, now
                if ms is not None:
                    a["ms"] = ms
            if teks:
                a["teks"] = teks[:420]
            if state in ("working",) and stage:
                _cur["fase"] = stage
            _write(state in ("ok", "gagal", "dibatalkan", "pesan"))
    except Exception:  # noqa: BLE001
        log.debug("[V2_LIVE] event gagal", exc_info=True)


def selesai(keputusan: dict | None, ringkas: dict | None = None) -> None:
    """Tutup siklus: tulis keadaan akhir dan tambahkan arsip percakapan."""
    try:
        with _lock:
            j = _jalur_var.get()
            _cur = _curs.get(j)
            if _cur is None:
                return
            _cur["status"], _cur["selesai"], _cur["fase"] = "selesai", time.time(), None
            _cur["keputusan"] = keputusan
            if ringkas:
                _cur["ringkas"] = ringkas
            _write(True)
            msgs = [{"t_ms": e["t_ms"], "stage": e["stage"], "model": e["model"], "state": e["state"], "ms": e["ms"],
                     "teks": e["teks"], "angka": e["angka"]}
                    for e in _cur["events"] if e["teks"] or e["state"] in ("ok", "gagal", "dibatalkan")]
            rec = {"run_id": _cur["run_id"], "jalur": j, "ts": _cur["mulai"], "dur_ms": int((_cur["selesai"] - _cur["mulai"]) * 1000),
                   "pesan": msgs, "keputusan": keputusan, "ringkas": ringkas, "info": _cur.get("info")}
            os.makedirs(os.path.dirname(CHAT_PATH), exist_ok=True)
            with open(CHAT_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
            try:
                if os.path.getsize(CHAT_PATH) > MAX_CHAT_BYTES:
                    with open(CHAT_PATH, "rb") as f:
                        tail = f.readlines()[-1500:]
                    with open(CHAT_PATH + ".tmp", "wb") as f:
                        f.writelines(tail)
                    os.replace(CHAT_PATH + ".tmp", CHAT_PATH)
            except OSError:
                pass
            _curs[j] = None
    except Exception:  # noqa: BLE001
        log.debug("[V2_LIVE] selesai gagal", exc_info=True)


def baca_live(jalur: str = "entry") -> dict:
    try:
        return json.loads(open(HOLD_LIVE_PATH if jalur == "hold" else LIVE_PATH, encoding="utf-8").read())
    except Exception:  # noqa: BLE001
        return {}


def baca_chat(n: int = 3) -> list[dict]:
    out: list[dict] = []
    try:
        with open(CHAT_PATH, encoding="utf-8", errors="replace") as f:
            for ln in f.readlines()[-max(1, n):]:
                try:
                    out.append(json.loads(ln))
                except Exception:
                    continue
    except OSError:
        pass
    return out
