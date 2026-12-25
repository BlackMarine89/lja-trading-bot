"""Pemantauan Ketua: pair + pemicu angka yang disebut Ketua ("PYTH bila RSI>45 dan vol>1.3x") dicatat, dicek tiap siklus entry,
dan hasilnya dinilai (apakah pemicu terpenuhi, bagaimana harga sesudahnya) lalu disajikan kembali ke Ketua sebagai bahan belajar.

Hanya MENCATAT dan MENYAJIKAN; tidak membuka posisi dan tidak mengubah parameter apa pun.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

STATE = Path(os.environ.get("V2_PANTAU_PATH", "data/brain/v2_pemantauan.json"))
HASIL = Path(os.environ.get("V2_PANTAU_HASIL_PATH", "data/brain/v2_pemantauan_hasil.jsonl"))
MAKS_AKTIF = 6
KEDALUWARSA_S = 6 * 3600
NILAI_SETELAH_S = 2 * 3600
_POLA = re.compile(r"(rsi|vol(?:_?ratio)?|volume|atr|harga|price)\s*(>=|<=|>|<|=>|=<)\s*([0-9]+(?:[.,][0-9]+)?)", re.I)
_KUNCI = {"rsi": "rsi", "vol": "vol_ratio", "vol_ratio": "vol_ratio", "volratio": "vol_ratio", "volume": "vol_ratio", "atr": "atr_pct", "harga": "price", "price": "price"}


def _muat() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        return {"aktif": []}


def _simpan(d: dict) -> None:
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        tmp.replace(STATE)
    except Exception:                                                  # noqa: BLE001
        pass


def parse_kondisi(teks: str) -> list[dict]:
    out = []
    for m in _POLA.finditer(str(teks or "")):
        k = _KUNCI.get(m.group(1).lower().replace(" ", ""))
        op = {"=>": ">=", "=<": "<="}.get(m.group(2), m.group(2))
        if k:
            out.append({"k": k, "op": op, "v": float(m.group(3).replace(",", "."))})
    return out


def _angka(c: dict, k: str):
    try:
        v = c.get(k)
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def terpenuhi(kond: list[dict], c: dict) -> bool | None:
    """True/False bila bisa dievaluasi dengan data kandidat; None bila tidak ada kondisi/data."""
    if not kond:
        return None
    hasil = []
    for q in kond:
        x = _angka(c, q["k"])
        if x is None:
            return None
        hasil.append({">": x > q["v"], ">=": x >= q["v"], "<": x < q["v"], "<=": x <= q["v"]}[q["op"]])
    return all(hasil)


def _catat_hasil(r: dict) -> None:
    try:
        HASIL.parent.mkdir(parents=True, exist_ok=True)
        with HASIL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    except Exception:                                                  # noqa: BLE001
        pass


def catat(pemantauan, cand: list[dict], now: float | None = None) -> int:
    """Simpan pemantauan baru dari Ketua. Mengembalikan jumlah yang tersimpan."""
    now = time.time() if now is None else now
    peta = {str(c.get("pair")): c for c in cand or []}
    d = _muat()
    aktif = d.get("aktif", [])
    n = 0
    for it in (pemantauan or [])[:3]:
        if not isinstance(it, dict):
            continue
        pair, pemicu = str(it.get("pair") or "").strip(), str(it.get("pemicu") or it.get("syarat") or "").strip()[:140]
        if not pair or not pemicu or any(a["pair"] == pair and a["status"] in ("aktif", "terpicu") for a in aktif):
            continue
        c = peta.get(pair, {})
        aktif.append({"pair": pair, "pemicu": pemicu, "kondisi": parse_kondisi(pemicu), "ts": now, "harga_awal": _angka(c, "price"),
                      "status": "aktif", "ts_picu": None, "harga_picu": None})
        n += 1
    d["aktif"] = [a for a in aktif if a["status"] in ("aktif", "terpicu")][-MAKS_AKTIF:]
    _simpan(d)
    return n


def perbarui(cand: list[dict], now: float | None = None) -> None:
    now = time.time() if now is None else now
    peta = {str(c.get("pair")): c for c in cand or []}
    d = _muat()
    sisa = []
    for a in d.get("aktif", []):
        c = peta.get(a["pair"])
        harga = _angka(c, "price") if c else None
        if a["status"] == "aktif" and c is not None and terpenuhi(a.get("kondisi") or [], c):
            a["status"], a["ts_picu"], a["harga_picu"] = "terpicu", now, harga
        if a["status"] == "terpicu" and harga and a.get("harga_picu") and now - a["ts_picu"] >= NILAI_SETELAH_S:
            ret = 100 * (harga / a["harga_picu"] - 1)
            _catat_hasil({"ts": now, "pair": a["pair"], "pemicu": a["pemicu"], "hasil": "terpicu", "ret_setelah_picu_pct": round(ret, 2),
                          "benar": ret >= 0.5, "jam_sejak_catat": round((now - a["ts"]) / 3600, 1)})
            continue
        if now - a["ts"] >= KEDALUWARSA_S and a["status"] == "aktif":
            ret = 100 * (harga / a["harga_awal"] - 1) if harga and a.get("harga_awal") else None
            _catat_hasil({"ts": now, "pair": a["pair"], "pemicu": a["pemicu"], "hasil": "tidak_terpicu", "ret_sejak_catat_pct": None if ret is None else round(ret, 2),
                          "benar": None if ret is None else ret < 0.5})
            continue
        sisa.append(a)
    d["aktif"] = sisa
    _simpan(d)


def blok_prompt(cand: list[dict] | None = None, now: float | None = None) -> str:
    now = time.time() if now is None else now
    peta = {str(c.get("pair")): c for c in cand or []}
    d = _muat()
    L = []
    for a in d.get("aktif", []):
        c = peta.get(a["pair"]) or {}
        skr = ", ".join(f"{k}={_angka(c, k):.4g}" for k in ("rsi", "vol_ratio", "price") if _angka(c, k) is not None)
        umur = (now - a["ts"]) / 60
        if a["status"] == "terpicu":
            L.append(f"- TERPICU: {a['pair']} (pemicu '{a['pemicu']}' terpenuhi; harga saat terpicu {a.get('harga_picu')}) — nilai ulang sebagai peluang MASUK; data sekarang: {skr or 'tidak ada'}")
        else:
            L.append(f"- dipantau {umur:.0f} mnt: {a['pair']} pemicu '{a['pemicu']}' (belum terpenuhi); data sekarang: {skr or 'pair tidak di daftar kandidat'}")
    hasil = []
    try:
        for ln in HASIL.read_text(encoding="utf-8").splitlines()[-5:]:
            hasil.append(json.loads(ln))
    except Exception:                                                  # noqa: BLE001
        pass
    for r in hasil:
        if r.get("hasil") == "terpicu":
            L.append(f"- hasil: {r['pair']} pemicu '{r['pemicu']}' terpenuhi lalu {r['ret_setelah_picu_pct']:+.2f}% dalam >=2 jam ({'BENAR' if r.get('benar') else 'SALAH'})")
        else:
            L.append(f"- hasil: {r['pair']} pemicu '{r['pemicu']}' tidak pernah terpenuhi dalam 6 jam; harga {r.get('ret_sejak_catat_pct')}%")
    if not L:
        return ""
    return "\nPEMANTAUAN KETUA SEBELUMNYA (belajar darinya; pemicu yang terpenuhi layak dipertimbangkan sebagai entry bila data masih mendukung):\n" + "\n".join(L) + "\n"
