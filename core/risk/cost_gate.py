"""Gerbang biaya v3.1: hitung biaya per kandidat dan tolak yang `net_rr` terlalu rendah (mode shadow = hanya mencatat).

  roundtrip_cost_pct = 2*fee + 2*slippage + pajak_jual          (bawaan 1,30%)
  cost_R             = roundtrip_cost_pct / sl_pct
  target_pct         = resistance 4H terdekat di atas harga, atau ATR(4H)% x mult bila tidak ada / < sl_pct
  gross_R            = target_pct / sl_pct
  net_rr             = (gross_R - cost_R) / (1 + cost_R)

SL dilebarkan ke minimal `hard_sl_min_pct`; SL di atas `hard_sl_max_pct` DIJEPIT ke maksimum bila <= `hard_sl_reject_pct` (12%), di atasnya kandidat ditolak.
Hanya Python yang menghitung dan menegakkan; LLM hanya membaca angkanya.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time

from core.risk import cost_profile as cp

log = logging.getLogger(__name__)
_LAST: dict[str, dict] = {}
_LOCK = threading.Lock()
_SHADOW_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "analytics", "cost_gate_log.jsonl")


def _swing_low_terdekat(lows: list[float], harga: float, k: int = 2) -> float | None:
    """Swing low (lebih rendah dari k candle di kiri-kanan) terdekat DI BAWAH harga (support untuk target short); None bila tidak ada."""
    n = len(lows)
    ada = [lows[i] for i in range(k, n - k)
           if all(lows[i] < lows[i - j] and lows[i] <= lows[i + j] for j in range(1, k + 1)) and lows[i] < harga * 0.999]
    return max(ada) if ada else None


def _swing_high_terdekat(highs: list[float], harga: float, k: int = 2) -> float | None:
    """Swing high (lebih tinggi dari k candle di kiri-kanan) terdekat di atas harga; None bila tidak ada."""
    n = len(highs)
    ada = [highs[i] for i in range(k, n - k)
           if all(highs[i] > highs[i - j] and highs[i] >= highs[i + j] for j in range(1, k + 1)) and highs[i] > harga * 1.001]
    return min(ada) if ada else None


def _atr_pct(df, periode: int = 14) -> float | None:
    try:
        h, l, c = df["high"].astype(float), df["low"].astype(float), df["close"].astype(float)
        tr = (h - l).combine((h - c.shift()).abs(), max).combine((l - c.shift()).abs(), max)
        atr = float(tr.rolling(periode).mean().iloc[-1])
        return atr / float(c.iloc[-1]) * 100.0 if atr > 0 else None
    except Exception:                                                  # noqa: BLE001
        return None


def min_net_rr(arah: str = "long", c: dict | None = None) -> float:
    """Ambang net RR per arah. Short (15 Okt 2026, disetujui Pemilik): COST_MIN_NET_RR_SHORT (bawaan = ambang long),
    sebab SL minimum 4-8% lebih lebar dari gerak melawan yang biasa terjadi."""
    c = c or cp.cfg()
    if str(arah).lower() == "short":
        try:
            v = float(os.environ.get("COST_MIN_NET_RR_SHORT", "") or 0)
            if v > 0:
                return v
        except ValueError:
            pass
    return float(c["min_net_rr"])


def _env_f(k: str, d: float) -> float:
    try:
        return float(os.environ.get(k, d) or d)
    except ValueError:
        return d


SL_ATR4_K = {"INTRADAY": 1.2, "SWING_PENDEK": 1.5, "SWING_PANJANG": 2.0}


def sl_atr_gaya(a4: float | None, gaya: str | None) -> float | None:
    """SL wajar = k_gaya x ATR 4H (%). None bila data tidak ada atau COST_SL_ATR4_MODE=off."""
    if not a4 or not gaya or os.environ.get("COST_SL_ATR4_MODE", "on").lower() == "off":
        return None
    return float(a4) * _env_f(f"COST_SL_ATR4_K_{gaya}", SL_ATR4_K.get(gaya, 1.5))


def target_maks_gaya(a4: float | None, gaya: str | None) -> float | None:
    """Target maksimal yang realistis dalam horizon gaya: ATR4H x akar(jam_horizon / 4) x COST_TARGET_CAP_X (bawaan 1,0)."""
    if not a4 or not gaya or os.environ.get("COST_SL_ATR4_MODE", "on").lower() == "off":
        return None
    try:
        from core.brain import gaya_adaptif as _ga
        jam = float(_ga.profil(gaya)["max_hold"]) / 60.0
    except Exception:                                              # noqa: BLE001
        return None
    return float(a4) * (max(jam, 4.0) / 4.0) ** 0.5 * _env_f("COST_TARGET_CAP_X", 1.0)


def hitung(pair: str, harga: float, sl_rencana_pct: float, df_4h=None, c: dict | None = None, arah: str = "long") -> dict:
    """Satu kandidat -> dict angka biaya + keputusan (lolos / alasan)."""
    c = c or cp.cfg()
    # KALIBRASI 17 Okt 2026: SL & target selaras dengan volatilitas 4H dan horizon gaya. Dulu SL rencana (ATR 1 jam x pengali) dijepit ke 8%
    # walau ATR 4H hanya 2-4% (SL ~2,5x ATR 4H untuk intraday) dan target = pengali ATR tanpa batas horizon -> Ketua & Keuangan menolak
    # hampir semua kandidat "SL terlalu lebar / target tidak realistis". Sekarang: SL rencana diketatkan ke k_gaya x ATR4H (tetap >= SL minimum),
    # target dibatasi ATR4H x akar(horizon_jam/4) (gerak wajar dalam horizon gaya).
    sl_asal = float(sl_rencana_pct or 0)
    a4_awal, gaya0 = None, None
    try:
        if df_4h is not None and len(df_4h) >= 40:
            from core.brain import gaya_adaptif as _ga0
            a4_awal = _atr_pct(df_4h)
            gaya0 = _ga0.pilih_gaya(_ga0.fitur_4h(df_4h), arah)[0]
    except Exception:                                              # noqa: BLE001
        a4_awal, gaya0 = None, None
    sl_atr = sl_atr_gaya(a4_awal, gaya0)
    if sl_atr and sl_asal > sl_atr:
        sl_rencana_pct = sl_atr
    sl_pct, st_sl = cp.jepit_sl(float(sl_rencana_pct or 0), c)
    out = {"pair": pair, "sl_pct": round(sl_pct, 2), "sl_rencana_pct": round(sl_asal, 2), "sl_status": st_sl, "versi": cp.VERSI,
           "sl_atr4_pct": round(sl_atr, 2) if sl_atr else None,
           "roundtrip_cost_pct": round(cp.roundtrip_cost_pct(c), 3), "breakeven_move_pct": round(cp.roundtrip_cost_pct(c), 3)}
    if st_sl == "tolak":                                               # SL rencana > batas tolak (terlalu volatil); antara maksimum dan batas tolak SL dijepit, bukan ditolak
        out.update(lolos=False, alasan="sl_terlalu_lebar", target_pct=None, target_source=None, cost_R=None, gross_R=None, net_rr=None)
        return out
    cost_r = cp.cost_R(sl_pct, c)
    gaya, gaya_why, mult_atr = None, "", c["atr_target_mult_4h"]
    try:                                                               # gaya adaptif per pair/arah dari fitur 4H -> pengali target ATR
        from core.brain import gaya_adaptif as _ga
        if df_4h is not None and len(df_4h) >= 40:
            gaya, gaya_why = _ga.pilih_gaya(_ga.fitur_4h(df_4h), arah)
            mult_atr = float(c["atr_target_mult_4h"]) * _ga.profil(gaya)["mult_atr"] / _ga.profil("SWING_PENDEK")["mult_atr"]
    except Exception:                                              # noqa: BLE001
        gaya = None
    out["gaya"], out["gaya_alasan"] = gaya, gaya_why
    try:                                                               # fitur 4H dicatat untuk belajar (aturan_belajar menambang pola dari sini)
        out["gaya_fitur"] = _ga.fitur_4h(df_4h) if (df_4h is not None and len(df_4h) >= 40) else None
    except Exception:                                              # noqa: BLE001
        out["gaya_fitur"] = None
    target, sumber = None, None
    if df_4h is not None and len(df_4h) >= 10:
        try:
            if str(arah or "long").lower() == "short":                 # short: target = support (swing low 4H) terdekat di bawah harga
                lows = [float(x) for x in df_4h["low"].astype(float).tolist()[-int(c["lookback_4h"]):]]
                sl_ = _swing_low_terdekat(lows, float(harga))
                if sl_:
                    t = (1.0 - sl_ / float(harga)) * 100.0
                    if t >= sl_pct:
                        target, sumber = t, "support"
            else:
                highs = [float(x) for x in df_4h["high"].astype(float).tolist()[-int(c["lookback_4h"]):]]
                sh = _swing_high_terdekat(highs, float(harga))
                if sh:
                    t = (sh / float(harga) - 1.0) * 100.0
                    if t >= sl_pct:
                        target, sumber = t, "resistance"
        except Exception:                                              # noqa: BLE001
            pass
        if target is None:
            a = _atr_pct(df_4h)
            if a:
                target, sumber = a * mult_atr, "atr"
    if target is not None:
        cap = target_maks_gaya(a4_awal, gaya)
        if cap and target > cap:
            out["target_asal_pct"], target, sumber = round(target, 2), cap, (sumber or "") + "+batas_horizon"
    if target is None:
        out.update(lolos=False, alasan="target_tidak_tersedia", target_pct=None, target_source=None, cost_R=round(cost_r, 3), gross_R=None, net_rr=None)
        return out
    try:                                                               # stop di dalam derau 4H (SL < rasio x ATR 4H) = peluang kena stop hanya karena gerak biasa; target ATR-nya pun tidak realistis
        rasio = float(os.environ.get("COST_SL_MIN_ATR4_RATIO", "0.6") or 0)
        a4 = _atr_pct(df_4h) if (df_4h is not None and len(df_4h) >= 14) else None
        if rasio > 0 and a4 and sl_pct < rasio * a4:
            out.update(lolos=False, alasan="sl_dalam_noise", target_pct=round(target, 2), target_source=sumber, cost_R=round(cost_r, 3), gross_R=None, net_rr=None, atr4h_pct=round(a4, 2))
            return out
        out["atr4h_pct"] = round(a4, 2) if a4 else None
    except Exception:                                              # noqa: BLE001
        pass
    gross_r = target / sl_pct
    net_rr = (gross_r - cost_r) / (1.0 + cost_r)
    _short = str(arah).lower() == "short"
    ambang = min_net_rr(arah, c)
    out["ambang_net_rr"] = ambang
    lolos = net_rr >= ambang
    eksplor = False
    if not lolos:
        try:                                                           # eksplorasi terukur: gagal tipis di net RR -> boleh masuk kecil agar bot punya hasil nyata untuk dipelajari
            from core.risk import eksplorasi as _ex
            if _ex.aktif() and net_rr >= _ex.net_rr_min(arah) and _ex.boleh()[0]:
                lolos, eksplor = True, True
        except Exception:                                          # noqa: BLE001
            pass
    out["eksplorasi"] = eksplor
    out.update(target_pct=round(target, 2), target_source=sumber, cost_R=round(cost_r, 3), gross_R=round(gross_r, 3), net_rr=round(net_rr, 3),
               lolos=bool(lolos), alasan=("eksplorasi" if eksplor else ("" if lolos else "cost_gate")))
    return out


def info_terakhir(pair: str, maks_umur_s: float = 1800.0) -> dict | None:
    with _LOCK:
        v = _LAST.get(str(pair))
    if v and time.time() - v.get("_ts", 0) <= maks_umur_s:
        return v
    # 17 Okt 2026: cache memori hilang saat bot restart -> baca catatan gerbang terakhir dari log (ekor 512 KB)
    try:
        with open(_SHADOW_PATH, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 524288))
            baris = f.read().decode("utf-8", "ignore").splitlines()
        for ln in reversed(baris):
            if f'"pair": "{pair}"' not in ln:
                continue
            d = json.loads(ln)
            if time.time() - float(d.get("ts", 0)) <= maks_umur_s:
                d["_ts"] = float(d.get("ts", 0))
                return d
            break
    except (OSError, ValueError):
        pass
    return None


def _catat(rows: list[dict], mode: str) -> None:
    try:
        os.makedirs(os.path.dirname(_SHADOW_PATH), exist_ok=True)
        with open(_SHADOW_PATH, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps({k: v for k, v in r.items() if not k.startswith("_")} | {"ts": time.time(), "mode": mode}, ensure_ascii=False) + "\n")
    except Exception:                                                  # noqa: BLE001
        pass


def saring(kandidat: list[dict], rencana_sl_pct, ambil_df_4h=None) -> tuple[list[dict], dict[str, dict]]:
    """Terapkan gerbang pada daftar kandidat (dict dengan 'pair','price').

    rencana_sl_pct(s) -> SL rencana (%) per kandidat; ambil_df_4h(pair) -> DataFrame 4H atau None.
    Mode shadow: semua kandidat tetap lewat, angka dicatat. Mode enforce: yang gagal dibuang. Mode off: tidak melakukan apa pun.
    Mengembalikan (kandidat_lolos, {pair: info})."""
    mode = cp.mode_gerbang() if cp.aktif() else "off"
    if mode == "off" or not kandidat:
        return list(kandidat), {}
    c = cp.cfg()
    info: dict[str, dict] = {}
    for s in kandidat:
        pair = str(s.get("pair", ""))
        try:
            df = ambil_df_4h(pair) if ambil_df_4h else None
        except Exception:                                              # noqa: BLE001
            df = None
        try:
            r = hitung(pair, float(s.get("price") or 0), float(rencana_sl_pct(s) or 0), df, c, str(s.get("arah") or "long"))
            if str(s.get("arah") or "").lower() == "short":
                r["arah"] = "short"
                if r.get("eksplorasi") and s.get("skenario") and not str(s.get("skenario")).startswith("SHORT_"):
                    r.update(lolos=False, eksplorasi=False, alasan="cost_gate")          # eksplorasi short hanya untuk skenario short yang jelas
            r["fitur"] = {k: s.get(k) for k in ("rsi", "vol_ratio", "atr_pct", "change_24h", "setup", "price", "skenario", "skenario_fitur", "bias_searah", "condong_pasar") if s.get(k) is not None}
            r["fitur"]["jam_wib"] = time.localtime().tm_hour
        except Exception as e:                                         # noqa: BLE001
            r = {"pair": pair, "lolos": False, "alasan": "galat:" + type(e).__name__, "versi": cp.VERSI}
        info[pair] = r
        with _LOCK:
            _LAST[pair] = dict(r, _ts=time.time())
    _catat(list(info.values()), mode)
    if mode == "shadow":
        n_gagal = sum(1 for r in info.values() if not r.get("lolos"))
        log.info("[COST_GATE/shadow] %d kandidat: %d akan ditolak (net_rr<%.1f / target tak ada), %d lolos", len(info), n_gagal, c["min_net_rr"], len(info) - n_gagal)
        return list(kandidat), info
    lolos = [s for s in kandidat if info.get(str(s.get("pair")), {}).get("lolos")]
    for s in kandidat:
        r = info.get(str(s.get("pair")), {})
        if not r.get("lolos"):
            _catat_funnel(str(s.get("pair")), r)
    log.info("[COST_GATE/enforce] %d -> %d kandidat lolos", len(kandidat), len(lolos))
    return lolos, info


def _catat_funnel(pair: str, r: dict) -> None:
    try:
        from core.execution.entry_guards import log_entry_abort
        log_entry_abort(pair, messages=[f"reject:cost_gate:{r.get('alasan') or 'net_rr'} net_rr={r.get('net_rr')} target={r.get('target_pct')}%"])
    except Exception:                                                  # noqa: BLE001
        pass


def baris_llm(r: dict | None) -> str:
    """Satu baris angka biaya untuk prompt LLM (angka, bukan label)."""
    if not r or r.get("net_rr") is None:
        return ""
    g = ""
    if r.get("gaya"):
        try:
            from core.brain import gaya_adaptif as _ga
            p = _ga.profil(r["gaya"])
            g = f" | GAYA={r['gaya']} (hold {p['min_hold']}-{p['max_hold']} mnt; {r.get('gaya_alasan', '')})"
        except Exception:                                          # noqa: BLE001
            g = f" | GAYA={r['gaya']}"
    if r.get("eksplorasi"):
        g += (f" | EKSPLORASI: net_rr {r['net_rr']} di bawah ambang {r.get('ambang_net_rr') or cp.cfg()['min_net_rr']}; boleh masuk dengan ukuran kecil HANYA untuk belajar — "
              "nilai kualitas setup seperti biasa dan tolak bila setup lemah")
    return (f"BIAYA: sl_pct={r['sl_pct']} target_pct={r['target_pct']} ({r['target_source']}) cost_R={r['cost_R']} "
            f"gross_R={r['gross_R']} net_rr={r['net_rr']} breakeven_move_pct={r['breakeven_move_pct']}"
            + (f" | ATR4H={r['atr4h_pct']}% (target ATR = pengali x ATR 4H, horizon hold hari; bandingkan dengan ATR 4H, bukan ATR 1 jam)" if r.get("atr4h_pct") else "") + g)
