"""Kecenderungan arah pasar (15 Okt 2026, masukan Pemilik): market breadth + bias BTC -> condong LONG / SHORT / NETRAL.

Bukan pemblokir: arah lawan tetap boleh bila bukti pair kuat. Dipakai untuk (1) porsi kandidat long vs short di shortlist, (2) ambang mufakat
tim (searah lebih mudah, melawan lebih sulit), (3) panduan tim & Ketua di prompt, (4) fitur belajar (apakah trade searah bias lebih untung).
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
BERKAS = Path(os.environ.get("ARAH_PASAR_BERKAS", str(_REPO / "data/brain/arah_pasar.json")))


def mode_aktif() -> bool:
    return os.environ.get("ARAH_PASAR_MODE", "on").strip().lower() != "off"


def breadth(market_data: list[dict]) -> dict:
    """Napas pasar dari semua pair yang dipindai: % naik 24 jam, median perubahan, % RSI > 50."""
    ch = sorted(float(m.get("change_24h") or 0) for m in market_data if m.get("change_24h") is not None)
    rs = [float(m.get("rsi")) for m in market_data if m.get("rsi") is not None and abs(float(m.get("rsi")) - 50.0) > 0.05]
    if not ch:
        return {"n": 0}
    return {"n": len(ch), "naik_pct": round(100.0 * sum(1 for x in ch if x > 0) / len(ch), 1), "median_24h": round(ch[len(ch) // 2], 2),
            "rsi_di_atas_50_pct": round(100.0 * sum(1 for x in rs if x > 50) / len(rs), 1) if rs else None}


def bias_btc(ambil=None) -> str:
    """'bullish' / 'bearish' / 'neutral' dari mesin bias BTC yang sudah ada (strategy.get_btc_bias, 4H + 1H)."""
    try:
        if ambil is None:
            from data import fetch_ohlcv
            ambil = fetch_ohlcv
        from strategy import get_btc_bias
        return str(get_btc_bias(ambil("BTC/USDT", timeframe="4h", limit=100), ambil("BTC/USDT", timeframe="1h", limit=100)) or "neutral")
    except Exception:                                              # noqa: BLE001
        log.debug("[ARAH_PASAR] bias BTC gagal", exc_info=True)
        return "neutral"


def nilai(b: dict, btc: str) -> dict:
    """Gabungkan breadth & bias BTC menjadi skor -1..+1 dan label kecenderungan."""
    s = 0.0
    if b.get("n"):
        s += max(-1.0, min(1.0, (b["naik_pct"] - 50.0) / 25.0)) * 0.35          # 75% naik -> +0,35; 25% naik -> -0,35
        s += max(-1.0, min(1.0, b["median_24h"] / 3.0)) * 0.25                 # median +3% -> +0,25
    s += {"bullish": 0.4, "bearish": -0.4}.get(btc, 0.0)
    s = round(max(-1.0, min(1.0, s)), 2)
    ambang = float(os.environ.get("ARAH_PASAR_AMBANG", "0.3") or 0.3)
    label = "LONG" if s >= ambang else ("SHORT" if s <= -ambang else "NETRAL")
    # 27 Okt 2026 (Pemilik): label tidak boleh hanya karena BTC — 26 Okt BTC bearish (-0,4) membuat "condong SHORT" padahal 54% pair naik.
    # SHORT hanya bila breadth juga lemah (< 50% pair naik), LONG hanya bila breadth juga kuat (> 50%); bertentangan -> NETRAL.
    if b.get("n") and os.environ.get("ARAH_PASAR_WAJIB_SELARAS", "on").strip().lower() != "off":
        if (label == "SHORT" and b["naik_pct"] >= 50.0) or (label == "LONG" and b["naik_pct"] <= 50.0):
            label = "NETRAL"
    return {"skor": s, "condong": label, "btc": btc, "breadth": b}


def hitung(market_data: list[dict], ambil=None) -> dict:
    r = nilai(breadth(market_data), bias_btc(ambil))
    try:                                                           # 27 Okt 2026: hasil kandidat terbaru menunjukkan arah berganti -> ikuti bukti terbaru
        from core.brain import pergantian_arah as _pa
        pg = _pa.status()
        if pg.get("arah"):
            r["condong_asal"], r["condong"], r["pergantian"] = r["condong"], pg["arah"].upper(), pg["teks"]
    except Exception:                                              # noqa: BLE001
        log.debug("[ARAH_PASAR] pergantian arah gagal", exc_info=True)
    r["ts"] = time.time()
    r["teks"] = teks(r)
    try:
        BERKAS.parent.mkdir(parents=True, exist_ok=True)
        tmp = BERKAS.with_suffix(".tmp")
        tmp.write_text(json.dumps(r), encoding="utf-8")
        os.replace(tmp, BERKAS)
    except OSError:
        pass
    return r


def terakhir(maks_umur_s: float = 3600) -> dict | None:
    try:
        r = json.loads(BERKAS.read_text(encoding="utf-8"))
        return r if time.time() - float(r.get("ts", 0)) <= maks_umur_s else None
    except (OSError, ValueError):
        return None


def searah(arah: str, r: dict | None) -> int:
    """+1 searah kecenderungan, -1 melawan, 0 netral/tidak ada data."""
    if not r or r.get("condong") == "NETRAL":
        return 0
    return 1 if (r["condong"] == "SHORT") == (str(arah).lower() == "short") else -1


def teks(r: dict | None) -> str:
    if not r:
        return ""
    b = r.get("breadth") or {}
    return (f"KECENDERUNGAN PASAR: condong {r['condong']} (skor {r['skor']:+.2f}) | BTC bias {r['btc']} | breadth: {b.get('naik_pct', '?')}% pair naik 24j, "
            f"median {b.get('median_24h', '?')}%, RSI>50 {b.get('rsi_di_atas_50_pct', '?')}%"
            + (f" | {r['pergantian']} (label asal {r.get('condong_asal')})" if r.get("pergantian") else ""))
