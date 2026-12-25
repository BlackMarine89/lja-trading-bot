"""v2_rekan.py - Memori bersama dua mesin (Mac <-> PC Lucky): rekan hanya MEMBERI PERTIMBANGAN TAMBAHAN, tidak pernah memutuskan.

Prinsip (agar bot makin bijak, bukan makin bingung):
  * Yang dibagikan hanya FAKTA hasil trade (per pair, per alasan exit) - bukan keputusan/instruksi rekan, bukan prompt, bukan rahasia.
  * Tiap mesin punya kebijakan berbeda (gerbang, SL, pajak), jadi data rekan dilabeli "kebijakan berbeda" dan tidak menimpa data sendiri.
  * Masuk prompt hanya bila bukti cukup (>= MIN_N trade per pair), maksimal beberapa baris, dengan aturan prioritas: data sendiri > rekan.
  * Gerbang Python (biaya, SL, risiko) tidak berubah oleh rekan.
Mac menarik trades.jsonl Windows lewat scp (kunci SSH), menghitung ringkasan, dan menaruh ringkasan Mac di Windows.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from pathlib import Path

log = logging.getLogger("v2_rekan")

_REPO = Path(__file__).resolve().parents[2]
DIR = Path(os.environ.get("REKAN_DIR", str(_REPO / "data/rekan")))
TRADES_SENDIRI = Path(os.environ.get("REKAN_TRADES", str(_REPO / "data/trades.jsonl")))
MIN_N = int(os.environ.get("REKAN_MIN_N", "3"))
HARI = float(os.environ.get("REKAN_HARI", "14"))
MAKS_BARIS = 4


def aktif() -> bool:
    return os.environ.get("REKAN_MODE", "off").strip().lower() in ("on", "1", "true")


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def ringkasan(trades: list[dict], hari: float = HARI, sekarang: float | None = None) -> dict:
    """Fakta saja: statistik global, per pair, dan per alasan exit dalam `hari` terakhir."""
    now = sekarang or time.time()
    X = [t for t in trades if now - _f(t.get("closed_at")) <= hari * 86400]

    def stat(L):
        p = [_f(t.get("pnl_quote")) for t in L]
        pct = [_f(t.get("pnl_pct")) for t in L]
        w = sum(x for x in p if x > 0)
        k = -sum(x for x in p if x < 0)
        return {"n": len(L), "wr": round(sum(1 for x in p if x > 0) / len(L), 3) if L else 0.0, "net": round(sum(p), 2),
                "rata_pct": round(sum(pct) / len(L), 2) if L else 0.0, "pf": round(w / k, 2) if k > 0 else (99.0 if w > 0 else 0.0),
                "hold_med_mnt": round(sorted(_f(t.get("hold_minutes")) for t in L)[len(L) // 2]) if L else 0}
    pair: dict[str, list] = {}
    alasan: dict[str, list] = {}
    for t in X:
        pair.setdefault(str(t.get("pair")), []).append(t)
        alasan.setdefault(str(t.get("exit_reason")), []).append(t)
    return {"ts": now, "hari": hari, "global": stat(X), "pair": {k: stat(v) for k, v in pair.items() if len(v) >= 1},
            "alasan_exit": {k: stat(v) for k, v in alasan.items()}}


def _baca(path: Path) -> list[dict]:
    out = []
    try:
        for ln in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out


def muat_rekan() -> dict | None:
    try:
        return json.loads((DIR / "rekan_ringkasan.json").read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        return None


def blok_prompt(pairs: list[str], posisi: list | None = None, sekarang: float | None = None) -> str:
    """Blok pertimbangan tambahan untuk Ketua. "" bila mati/belum ada bukti cukup/data basi (> 6 jam)."""
    if not aktif():
        return ""
    r = muat_rekan()
    now = sekarang or time.time()
    if not r or now - _f(r.get("ts_tarik")) > 6 * 3600:
        return ""
    sasaran = {str(p) for p in pairs}
    for p in posisi or []:
        sasaran.add(str(p.get("pair") if isinstance(p, dict) else p))
    baris = []
    for pr in sorted(sasaran):
        s = (r.get("pair") or {}).get(pr)
        if s and s["n"] >= MIN_N:
            baris.append(f"- {pr}: rekan {s['n']} trade, menang {int(s['wr'] * 100)}%, rata-rata {s['rata_pct']:+.2f}%, net {s['net']:+.1f}, tahan ±{s['hold_med_mnt']} mnt")
    if not baris:
        return ""
    g = r.get("global") or {}
    kepala = (f"\nPERTIMBANGAN TAMBAHAN DARI MESIN REKAN (PC Lucky; {g.get('n', 0)} trade {int(r.get('hari', 14))} hari, menang {int(g.get('wr', 0) * 100)}%, PF {g.get('pf', 0)}). "
              "Rekan memakai kebijakan BERBEDA (gerbang volume/RSI, SL lebih lebar, tanpa pajak), jadi ini hanya fakta hasil di pair yang sama:\n")
    ekor = ("Aturan pakai: data dan gerbang kita sendiri lebih diutamakan; fakta rekan hanya untuk menambah atau menunda keyakinan, "
            "tidak untuk membalik keputusan dan bukan alasan melewati gerbang biaya. Abaikan bila bertentangan dengan data kita atau sampelnya kecil.\n")
    return kepala + "\n".join(baris[:MAKS_BARIS]) + "\n" + ekor


# ───────────────────────── sinkronisasi (Mac menarik/mendorong) ─────────────────────────

def _scp(args: list[str], timeout: float = 30.0) -> bool:
    try:
        r = subprocess.run(["scp", "-q", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "LogLevel=error"] + args,
                           capture_output=True, timeout=timeout)
        return r.returncode == 0
    except Exception:                                              # noqa: BLE001
        return False


def sinkron(host: str | None = None, path_win: str | None = None) -> dict:
    """Tarik trades.jsonl rekan -> ringkasan; dorong ringkasan Mac ke rekan. Tidak melempar."""
    host = host or os.environ.get("REKAN_HOST", "").strip()
    if not host:
        return {"tarik": False, "dorong": False, "ts": time.time()}
    path_win = path_win or os.environ.get("REKAN_PATH", "C:/build/KIT_BUILD_WINDOWS")
    hasil = {"tarik": False, "dorong": False, "ts": time.time()}
    try:
        DIR.mkdir(parents=True, exist_ok=True)
        tujuan = DIR / "rekan_trades.jsonl"
        if _scp([f"{host}:{path_win}/data/trades.jsonl", str(tujuan)]):
            rk = ringkasan(_baca(tujuan))
            rk["ts_tarik"] = time.time()
            tmp = DIR / "rekan_ringkasan.tmp"
            tmp.write_text(json.dumps(rk), encoding="utf-8")
            os.replace(tmp, DIR / "rekan_ringkasan.json")
            hasil["tarik"] = True
            hasil["n_rekan"] = rk["global"]["n"]
        mine = ringkasan(_baca(TRADES_SENDIRI))
        mine["ts_tarik"] = time.time()
        mine["sumber"] = "mac"
        (DIR / "mac_ringkasan.json").write_text(json.dumps(mine), encoding="utf-8")
        if _scp([str(DIR / "mac_ringkasan.json"), f"{host}:{path_win}/data/rekan_mac_ringkasan.json"]):
            hasil["dorong"] = True
    except Exception:                                              # noqa: BLE001
        log.debug("[REKAN] sinkron gagal", exc_info=True)
    try:
        (DIR / "status.json").write_text(json.dumps(hasil), encoding="utf-8")
    except Exception:                                              # noqa: BLE001
        pass
    return hasil


def status() -> dict:
    try:
        s = json.loads((DIR / "status.json").read_text(encoding="utf-8"))
    except Exception:                                              # noqa: BLE001
        s = {}
    return {"aktif": aktif(), **s, "umur_s": round(time.time() - s.get("ts", 0)) if s.get("ts") else None}
