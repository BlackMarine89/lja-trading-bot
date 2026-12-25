"""eksplorasi.py - Entry EKSPLORASI terukur (paper): kandidat yang gugur tipis di net RR boleh masuk dengan ukuran kecil agar bot punya hasil NYATA untuk dipelajari.

Mengapa: gerbang net RR >= 1,5 menolak hampir semua kandidat sehingga bot tidak punya trade untuk belajar; simulasi bayangan tidak mencakup eksekusi nyata.
Batas keselamatan: hanya net RR dalam [COST_EXPLORE_NET_RR_MIN, ambang) (bawaan 1,2-1,5); SL tetap harus lolos (tidak terlalu lebar, tidak di dalam derau 4H);
ukuran = COST_EXPLORE_SIZE_MULT x normal (0,3); maksimal COST_EXPLORE_MAX_HARI per hari (2) dan COST_EXPLORE_MAX_AKTIF posisi bersamaan (2); hanya mode paper;
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("EKSPLORASI_BERKAS", str(_REPO / "data/brain/eksplorasi.jsonl")))


def _envf(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return d


def _mode_belajar() -> bool:
    """Paper, atau live di akun DEMO Bybit (19 Okt 2026, Pemilik: bot belajar live trading di akun demo). Live uang asli tetap mati."""
    m = os.environ.get("TRADING_MODE", "paper").strip().lower()
    demo = os.environ.get("BYBIT_DEMO", "0").strip().lower() in ("1", "true", "on", "yes")
    return m == "paper" or (m == "live" and demo and os.environ.get("LIVE_UANG_ASLI", "0").strip() != "1")


def aktif() -> bool:
    return os.environ.get("COST_EXPLORE_MODE", "off").strip().lower() in ("on", "1", "true") and _mode_belajar()


def net_rr_min(arah: str = "long") -> float:
    if str(arah).lower() == "short":
        v = _envf("COST_EXPLORE_NET_RR_MIN_SHORT", 0.0)
        if v > 0:
            return v
    return _envf("COST_EXPLORE_NET_RR_MIN", 1.2)


def ukuran_mult() -> float:
    return min(1.0, max(0.05, _envf("COST_EXPLORE_SIZE_MULT", 0.3)))


def _baca() -> list[dict]:
    out = []
    try:
        for ln in BERKAS.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    return out


def _tulis(rec: dict) -> None:
    BERKAS.parent.mkdir(parents=True, exist_ok=True)
    with BERKAS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def catat_entry(pair: str, arah: str, net_rr: float | None) -> None:
    _tulis({"ts": time.time(), "jenis": "entry", "pair": pair, "arah": arah, "net_rr": net_rr})


def catat_hasil_eksplor(pos) -> None:
    if not getattr(pos, "eksplorasi", False):
        return
    _tulis({"ts": time.time(), "jenis": "hasil", "pair": str(getattr(pos, "pair", "")), "pnl": float(getattr(pos, "pnl", 0) or 0), "pnl_pct": float(getattr(pos, "pnl_pct", 0) or 0)})


def boleh(sekarang: float | None = None, n_aktif: int = 0) -> tuple[bool, str]:
    """Apakah entry eksplorasi baru diizinkan sekarang."""
    if not aktif():
        return False, "mati"
    now = sekarang or time.time()
    R = _baca()
    hari_ini = [r for r in R if r["jenis"] == "entry" and now - r["ts"] < 86400]
    if len(hari_ini) >= int(_envf("COST_EXPLORE_MAX_HARI", 2)):
        return False, "kuota harian habis"
    if n_aktif >= int(_envf("COST_EXPLORE_MAX_AKTIF", 2)):
        return False, "posisi eksplorasi aktif penuh"
    hasil = [r for r in R if r["jenis"] == "hasil"]
    if len(hasil) >= 6:
        terakhir = hasil[-10:]
        rata = sum(r["pnl_pct"] for r in terakhir) / len(terakhir)
        if rata < -1.5 and now - terakhir[-1]["ts"] < 7 * 86400:
            return False, f"ditutup 7 hari: hasil eksplorasi rugi (rata {rata:.2f}%/trade, n={len(terakhir)})"
    return True, "ok"


def ringkas() -> dict:
    R = _baca()
    h = [r for r in R if r["jenis"] == "hasil"]
    return {"aktif": aktif(), "entry": sum(1 for r in R if r["jenis"] == "entry"), "hasil_n": len(h), "net": round(sum(r["pnl"] for r in h), 2),
            "menang": sum(1 for r in h if r["pnl"] > 0), "boleh": boleh()[1]}
