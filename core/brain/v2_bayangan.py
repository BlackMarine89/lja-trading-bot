"""v2_bayangan.py - Trade BAYANGAN: bot belajar dari kandidat yang ditolak gerbang biaya, tanpa perlu trading sungguhan.

Tiap kandidat yang dicatat gerbang biaya (data/analytics/cost_gate_log.jsonl) disimulasikan seolah-olah diambil: masuk di harga candle 15 menit
berikutnya, SL = sl_pct (dijepit ke SL maksimum gerbang), target = target_pct (bila tidak ada: 2 x SL), dan ditutup pada SL/TP yang tersentuh
duluan (bila SL dan TP di candle yang sama dianggap SL, konservatif) atau pada harga penutupan setelah 24 jam. Hasil bersih = hasil kotor - biaya putaran.
Hasilnya dipakai dewan otonom sebagai bukti menyetel gerbang (net RR) dua arah: longgarkan bila kandidat yang ditolak terbukti untung bersih,
ketatkan bila yang lolos tipis terbukti rugi. Hanya mencatat; tidak membuka posisi.
"""
from __future__ import annotations

import json
import logging
import os
import random
import time
from pathlib import Path

log = logging.getLogger("v2_bayangan")

_REPO = Path(__file__).resolve().parents[2]
GATE_LOG = Path(os.environ.get("BAYANGAN_GATE_LOG", str(_REPO / "data/analytics/cost_gate_log.jsonl")))
OUT = Path(os.environ.get("BAYANGAN_OUT", str(_REPO / "data/analytics/gate_bayangan.jsonl")))
RINGKAS = Path(os.environ.get("BAYANGAN_RINGKAS", str(_REPO / "data/brain/v2_bayangan_ringkas.json")))
BUCKET_S = 7200          # satu sampel per pair per 2 jam (kandidat sama berulang tiap 20 mnt bukan sampel baru)
HORIZON_S = 24 * 3600
RT_COST_PCT = 1.3            # cadangan bila profil biaya tak terbaca


def biaya_putaran() -> float:
    """Biaya pulang-pergi (%) dari profil biaya aktif (satu sumber dengan gerbang biaya). 17 Okt 2026: dulu tetap 1,3% padahal profil sudah
    biaya nyata Bybit (~0,21%) -> semua 'net' bayangan, uji aturan, dan penalti gaya terlalu pesimistis ~1,1% per trade."""
    try:
        from core.risk import cost_profile as _cp
        return round(float(_cp.roundtrip_cost_pct()), 3)
    except Exception:                                              # noqa: BLE001
        return RT_COST_PCT


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def simulasi(candles: list, ts: float, sl_pct: float, target_pct: float, sl_maks: float = 8.0, short: bool = False, horizon_s: float | None = None) -> dict | None:
    """Murni: candles [[ts_ms,o,h,l,c,v]]. None bila belum terselesaikan (kurang data / belum 24 jam dan belum kena SL/TP)."""
    sl = min(max(sl_pct, 0.1), sl_maks)
    seq = [c for c in candles if c[0] >= ts * 1000]
    if len(seq) < 2:
        return None
    entry = _f(seq[0][1])
    if entry <= 0:
        return None
    if short:                                                      # short: stop di atas, target di bawah
        sl_p, tp_p = entry * (1 + sl / 100), entry * (1 - target_pct / 100)
    else:
        sl_p, tp_p = entry * (1 - sl / 100), entry * (1 + target_pct / 100)
    hz = float(horizon_s or HORIZON_S)
    batas = (ts + hz) * 1000
    for c in seq:
        if c[0] > batas:
            break
        if (_f(c[2]) >= sl_p) if short else (_f(c[3]) <= sl_p):    # SL didahulukan bila satu candle menyentuh keduanya
            return {"exit": "sl", "gross": -sl, "hold_mnt": round((c[0] / 1000 - ts) / 60)}
        if (_f(c[3]) <= tp_p) if short else (_f(c[2]) >= tp_p):
            return {"exit": "tp", "gross": target_pct, "hold_mnt": round((c[0] / 1000 - ts) / 60)}
    if seq[-1][0] < batas - 900_000:
        return None                                                # horizon belum selesai
    akhir = [c for c in seq if c[0] <= batas][-1]
    ret = (_f(akhir[4]) / entry - 1) * 100
    return {"exit": "waktu", "gross": round(-ret if short else ret, 3), "hold_mnt": round(hz / 60)}


def _muat_selesai() -> set[str]:
    s: set[str] = set()
    try:
        for ln in OUT.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
                s.add(f"{d['pair']}|{d['bucket']}")
            except Exception:                                      # noqa: BLE001
                continue
    except OSError:
        pass
    return s


def _fitur_aturan(x: dict) -> dict | None:
    """Fitur kandidat yang diizinkan aturan_belajar (hanya bila catatan gerbang memuatnya)."""
    if not x.get("fitur"):
        return None
    try:
        from core.brain import aturan_belajar as _ab
        return _ab.fitur_kandidat(x["fitur"], x, jam=(x["fitur"] or {}).get("jam_wib"))
    except Exception:                                              # noqa: BLE001
        return None


def _hz(g: dict) -> float:
    """Horizon simulasi mengikuti gaya trading entri itu (intraday 12 j / swing pendek 48 j / swing panjang 96 j); bawaan 24 j."""
    try:
        from core.brain import gaya_adaptif as _ga
        if g.get("gaya") in _ga.PROFIL:
            return _ga.PROFIL[g["gaya"]]["horizon_h"] * 3600.0
    except Exception:                                              # noqa: BLE001
        pass
    return HORIZON_S


def proses(maks_pair: int = 24, ambil=None, sekarang: float | None = None, hari: float = 10.0) -> int:
    """Simulasikan kandidat tertolak yang sudah cukup umur. Mengembalikan jumlah hasil baru. Tidak melempar."""
    now = sekarang or time.time()
    if ambil is None:
        from core.brain.v2_autopsi import ambil_candle as ambil
    try:
        selesai = _muat_selesai()
        kand: dict[str, list[dict]] = {}
        for ln in GATE_LOG.read_text(encoding="utf-8").splitlines():
            try:
                g = json.loads(ln)
            except json.JSONDecodeError:
                continue
            ts = _f(g.get("ts"))
            if not ts or now - ts < 3 * 3600 or now - ts > hari * 86400 or g.get("sl_pct") is None or now - ts < min(_hz(g), 24 * 3600) * 0.25:
                continue
            b = int(ts // BUCKET_S)
            kunci = f"{g.get('pair')}|{b}"
            if kunci in selesai or any(x["bucket"] == b for x in kand.get(g["pair"], [])):
                continue
            kand.setdefault(g["pair"], []).append({**g, "bucket": b})
        n = 0
        OUT.parent.mkdir(parents=True, exist_ok=True)
        # 14 Okt 2026: dulu selalu 12 pair PERTAMA -> pair yang horizonnya belum selesai menyumbat antrean dan kandidat SHORT tidak pernah
        # disimulasikan (0 dari 595 hasil). Sekarang: pair yang punya catatan dengan horizon sudah lewat didahulukan (tertua dulu).
        def _prioritas(item):
            L_ = item[1]
            siap = [_f(x["ts"]) for x in L_ if now - _f(x["ts"]) >= _hz(x)]
            return (0, min(siap)) if siap else (1, min(_f(x["ts"]) for x in L_))
        for pair, L in sorted(kand.items(), key=_prioritas)[:maks_pair]:
            t0 = min(_f(x["ts"]) for x in L)
            hz_maks = max(_hz(x) for x in L)
            candles = ambil(pair, t0 - 900, min(now, max(_f(x["ts"]) for x in L) + hz_maks + 900))
            if not candles:
                continue
            for x in L:
                sl = _f(x.get("sl_rencana_pct")) or _f(x["sl_pct"])
                tgt = _f(x.get("target_pct")) or 2 * min(sl, 8.0)
                _short = str(x.get("arah") or "").lower() == "short"
                h = simulasi(candles, _f(x["ts"]), sl, tgt, short=_short, horizon_s=_hz(x))
                if not h:
                    continue
                rec = {"pair": pair, "bucket": x["bucket"], "ts": x["ts"], "alasan": x.get("alasan") or "lolos", "lolos": bool(x.get("lolos")),
                       "arah": "short" if _short else "long", "gaya": x.get("gaya"), "fitur": _fitur_aturan(x), "net_rr": x.get("net_rr"), "sl_pct": sl, "target_pct": tgt, "exit": h["exit"], "gross": h["gross"],
                       "net": round(h["gross"] - biaya_putaran(), 3), "hold_mnt": h["hold_mnt"]}
                with OUT.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec) + "\n")
                n += 1
        if n:
            ringkas_tulis()
        return n
    except Exception:                                              # noqa: BLE001
        log.debug("[BAYANGAN] proses gagal", exc_info=True)
        return 0


def hasil(hari: float = 14.0, sekarang: float | None = None, bersama: bool = True) -> list[dict]:
    """Sampel bayangan. bersama=True (29 Okt 2026, ingatan bersama Mac+PC): ikut sampel bot lain (data/brain/peer), tanpa duplikat."""
    now = sekarang or time.time()
    out = []
    _rt = biaya_putaran()
    try:
        for ln in OUT.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if now - _f(d.get("ts")) <= hari * 86400:
                if d.get("gross") is not None:
                    d["net"] = round(_f(d["gross"]) - _rt, 3)       # selalu dengan biaya profil AKTIF (catatan lama ditulis dengan 1,3%)
                out.append(d)
    except OSError:
        pass
    if bersama:
        try:
            from core.brain import ingatan_bersama as _ib
            lain = []
            for d in _ib.baris("gate_bayangan.jsonl"):
                if now - _f(d.get("ts")) <= hari * 86400:
                    if d.get("gross") is not None:
                        d["net"] = round(_f(d["gross"]) - _rt, 3)
                    lain.append(d)
            out = _ib.gabung(out, lain)
        except Exception:                                          # noqa: BLE001
            pass
    return out


def batas_bawah(x: list[float], b: int = 300, seed: int = 11) -> float:
    rng = random.Random(seed)
    m = sorted(sum(rng.choice(x) for _ in x) / len(x) for _ in range(b))
    return m[int(0.10 * b)]


def batas_atas(x: list[float], b: int = 300, seed: int = 11) -> float:
    rng = random.Random(seed)
    m = sorted(sum(rng.choice(x) for _ in x) / len(x) for _ in range(b))
    return m[int(0.90 * b) - 1]


def pita(lo: float, hi: float, data: list[dict] | None = None) -> list[float]:
    """Hasil bersih (%) bayangan untuk kandidat dengan net_rr dalam [lo, hi)."""
    D = data if data is not None else hasil()
    return [_f(d["net"]) for d in D if d.get("net_rr") is not None and lo <= _f(d["net_rr"]) < hi and str(d.get("arah") or "long") != "short"]


def ringkas_tulis() -> dict:
    D = hasil()
    pitas = [("<0,5", -99, 0.5), ("0,5-1", 0.5, 1.0), ("1-1,5", 1.0, 1.5), ("1,5-2", 1.5, 2.0), (">=2", 2.0, 99)]
    out = {"ts": time.time(), "n": len(D), "pita_net_rr": {}, "sl_ditolak": None}
    for nama, lo, hi in pitas:
        x = pita(lo, hi, D)
        if x:
            out["pita_net_rr"][nama] = {"n": len(x), "rata_net": round(sum(x) / len(x), 3), "wr": round(sum(1 for v in x if v > 0) / len(x), 3),
                                        "bb90": round(batas_bawah(x), 3) if len(x) >= 5 else None}
    sh = [_f(d["net"]) for d in D if str(d.get("arah") or "long") == "short"]
    if sh:
        out["short"] = {"n": len(sh), "rata_net": round(sum(sh) / len(sh), 3), "wr": round(sum(1 for v in sh if v > 0) / len(sh), 3)}
    pg: dict = {}
    for d in D:
        if d.get("gaya"):
            pg.setdefault(d["gaya"], []).append(_f(d["net"]))
    out["per_gaya"] = {k: {"n": len(v), "rata_net": round(sum(v) / len(v), 3), "wr": round(sum(1 for z in v if z > 0) / len(v), 3)} for k, v in pg.items()}
    w = [_f(d["net"]) for d in D if d.get("alasan") == "sl_terlalu_lebar" and str(d.get("arah") or "long") != "short"]
    if w:
        out["sl_ditolak"] = {"n": len(w), "rata_net": round(sum(w) / len(w), 3), "wr": round(sum(1 for v in w if v > 0) / len(w), 3)}
    try:
        RINGKAS.parent.mkdir(parents=True, exist_ok=True)
        RINGKAS.write_text(json.dumps(out), encoding="utf-8")
    except OSError:
        pass
    return out
