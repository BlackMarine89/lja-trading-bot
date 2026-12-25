"""Label pelajaran dengan ATURAN EXIT NYATA (22 Okt 2026, Pemilik: "cari cara agar bot lebih mengerti pasar" -> rekomendasi #1).

Masalah: sampel bayangan (v2_bayangan) dinilai dengan exit sederhana (SL / target / tutup di batas waktu), padahal hasil trading nyata
datang dari trailing kunci untung + pembatal tesis. Akibatnya skor kualitas entry, pola pemenang, dan trade belajar belajar dari pertanyaan
yang salah (long tampak "tidak bisa diprediksi", semua setup tampak rugi).

Di sini setiap sampel bayangan disimulasikan ulang dengan candle 15 menit memakai aturan bot yang SAMA dengan posisi sungguhan:
  * SL & TP dari kalibrasi biaya (fitur sl_pct / target_pct -> SL >= 4%), SL didahulukan bila satu candle menyentuh keduanya;
  * trailing: execution.lantai_trailing (setelan TRAIL_IMPAS_* aktif), lantai dicek terhadap harga terburuk candle;
  * pembatal tesis: posisi >= PEMBATAL_MIN_JAM, rugi, RSI 14 candle 1 jam (selesai) melawan arah (core/strategy/pembatal_tesis);
  * batas waktu = horizon gaya (v2_bayangan._hz); biaya = profil biaya aktif (0,21% Bybit).
Hasil: data/brain/bayangan_exit_nyata.jsonl (satu baris per pair|bucket, tambah-saja). sampel(): sampel bayangan dengan 'net' = label exit nyata.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("label_exit_nyata")
_REPO = Path(__file__).resolve().parents[2]
OUT = _REPO / "data" / "brain" / "bayangan_exit_nyata.jsonl"


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _rsi(c: list[float], n: int = 14) -> float | None:
    if len(c) < n + 2:
        return None
    g = [max(0.0, c[i] - c[i - 1]) for i in range(1, len(c))]
    lo = [max(0.0, c[i - 1] - c[i]) for i in range(1, len(c))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag, al = (ag * (n - 1) + g[i]) / n, (al * (n - 1) + lo[i]) / n
    return 100.0 if al <= 0 else 100 - 100 / (1 + ag / al)


def simulasi(candles: list, ts: float, short: bool, sl_pct: float, tp_pct: float, horizon_s: float, biaya_pct: float) -> dict | None:
    """candles 15 mnt [[ms,o,h,l,c,v]] mencakup ~40 jam sebelum ts (untuk RSI 1 jam) sampai ts + horizon. None bila data/horizon belum cukup."""
    from execution import lantai_trailing
    seq = [c for c in candles if c[0] >= ts * 1000]
    pra = [c for c in candles if c[0] < ts * 1000]
    if len(seq) < 2:
        return None
    e = _f(seq[0][1])
    if e <= 0:
        return None
    sl, tp = max(_f(sl_pct), 0.1) / 100.0, max(_f(tp_pct), 0.1) / 100.0
    arah = "short" if short else "long"
    tp_px = e * (1 - tp) if short else e * (1 + tp)
    min_jam = _f(os.environ.get("PEMBATAL_MIN_JAM", 2.0), 2.0)
    batas_rsi = _f(os.environ.get("PEMBATAL_RSI", 48.0), 48.0)
    pembatal_on = os.environ.get("PEMBATAL_TESIS_MODE", "on").strip().lower() != "off"
    tutup_jam = [c[4] for c in pra if (c[0] // 900000) % 4 == 3][-60:]      # penutupan candle 1 jam dari candle 15 mnt ke-4 tiap jam
    batas = (ts + horizon_s) * 1000
    pk = 0.0
    for c in seq:
        if c[0] > batas:
            break
        hi, lo, cl = _f(c[2]), _f(c[3]), _f(c[4])
        buruk = (hi / e - 1) if short else (1 - lo / e)
        baik = (1 - lo / e) if short else (hi / e - 1)
        jam = (c[0] / 1000 - ts) / 3600
        if buruk >= sl:
            return {"exit": "sl", "gross": -sl * 100, "jam": round(jam, 2)}
        fl = lantai_trailing(pk, e, tp_px, None, arah)
        if fl is not None and -buruk <= fl:
            return {"exit": "trailing", "gross": fl * 100, "jam": round(jam, 2)}
        pk = max(pk, baik)
        if baik >= tp:
            return {"exit": "tp", "gross": tp * 100, "jam": round(jam, 2)}
        if (c[0] // 900000) % 4 == 3:                                       # penutupan jam
            tutup_jam.append(cl)
            ret = (e - cl) / e if short else (cl - e) / e
            if pembatal_on and jam >= min_jam and ret < 0:
                r = _rsi(tutup_jam[-60:])
                if r is not None and ((not short and r < batas_rsi) or (short and r > 100 - batas_rsi)):
                    return {"exit": "tesis_batal", "gross": ret * 100, "jam": round(jam, 2)}
    if seq[-1][0] < batas - 900_000:
        return None
    akhir = [c for c in seq if c[0] <= batas][-1]
    ret = (e - _f(akhir[4])) / e if short else (_f(akhir[4]) - e) / e
    return {"exit": "waktu", "gross": ret * 100, "jam": round(horizon_s / 3600, 2)}


def _selesai() -> set[str]:
    try:
        return {f"{d['pair']}|{d['bucket']}" for d in (json.loads(x) for x in OUT.read_text(encoding="utf-8").splitlines() if x.strip())}
    except (OSError, ValueError, KeyError):
        return set()


def proses(ambil=None, maks_pair: int = 80, hari: float = 30.0) -> int:
    """Label ulang sampel bayangan yang belum berlabel exit nyata. Tidak melempar. Mengembalikan jumlah label baru."""
    try:
        from core.brain import v2_bayangan as vb
        if ambil is None:
            from core.brain.v2_autopsi import ambil_candle as ambil
        biaya = vb.biaya_putaran()
        sudah = _selesai()
        per_pair: dict[str, list[dict]] = {}
        for d in vb.hasil(hari, bersama=False):                     # label hanya sampel sendiri; label bot lain datang dari salinannya
            if d.get("fitur") and f"{d.get('pair')}|{d.get('bucket')}" not in sudah:
                per_pair.setdefault(str(d["pair"]), []).append(d)
        n = 0
        OUT.parent.mkdir(parents=True, exist_ok=True)
        for pair, L in list(per_pair.items())[:maks_pair]:
            t0 = min(_f(x["ts"]) for x in L) - 42 * 3600
            hz = {id(x): vb._hz(x) for x in L}
            t1 = min(time.time(), max(_f(x["ts"]) + hz[id(x)] for x in L) + 900)
            candles = ambil(pair, t0, t1)
            if not candles:
                continue
            for x in L:
                f = x.get("fitur") or {}
                sl = _f(f.get("sl_pct")) or _f(x.get("sl_pct")) or 4.0
                tp = _f(f.get("target_pct")) or _f(x.get("target_pct")) or 2 * sl
                h = simulasi(candles, _f(x["ts"]), str(x.get("arah")) == "short", sl, tp, hz[id(x)], biaya)
                if not h:
                    continue
                rec = {"pair": pair, "bucket": x.get("bucket"), "ts": x["ts"], "arah": x.get("arah"), "sl_pct": sl, "tp_pct": tp,
                       "exit": h["exit"], "gross": round(h["gross"], 3), "jam": h["jam"], "label_lama": x.get("gross")}
                with OUT.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec) + "\n")
                n += 1
        return n
    except Exception:                                              # noqa: BLE001
        log.debug("[LABEL_EXIT] proses gagal", exc_info=True)
        return 0


def sampel(hari: float = 30.0) -> list[dict]:
    """Sampel bayangan (dengan fitur) yang 'net'-nya diganti label exit nyata. Sampel tanpa label exit nyata dilewati."""
    try:
        from core.brain import v2_bayangan as vb
        biaya = vb.biaya_putaran()
        lab = {}
        try:                                                       # 29 Okt 2026: label bot lain (ingatan bersama); label sendiri menimpa
            from core.brain import ingatan_bersama as _ib
            for d in _ib.baris(OUT.name):
                lab[f"{d.get('pair')}|{d.get('bucket')}"] = d
        except Exception:                                          # noqa: BLE001
            pass
        for x in OUT.read_text(encoding="utf-8").splitlines():
            try:
                d = json.loads(x)
                lab[f"{d['pair']}|{d['bucket']}"] = d
            except (ValueError, KeyError):
                continue
        out = []
        for d in vb.hasil(hari):
            k = lab.get(f"{d.get('pair')}|{d.get('bucket')}")
            if d.get("fitur") and k:
                out.append({**d, "net": round(_f(k["gross"]) - biaya, 3), "gross": k["gross"], "exit": k["exit"], "label": "exit_nyata"})
        return out
    except OSError:
        return []
