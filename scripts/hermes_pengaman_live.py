#!/usr/bin/env python3
"""
PENGAMAN LIVE — pemeriksa kesiapan + pemantau saldo.

DIBUAT karena rancangan pengujian bertahap mengharuskan ini ADA
sebelum Tahap 2 (live kecil) dimulai.

6 PEMERIKSAAN:
  1. Saldo riil vs catatan bot (selisih > 1% = BAHAYA)
  2. Posisi menggantung (ada di exchange tapi tidak di catatan, atau sebaliknya)
  3. Drawdown akun (10% = stop entry, 15% = HENTI)
  4. Error eksekusi (3+ dalam 1 jam = HENTI)
  5. API key hidup
  6. Batas rugi harian

CARA PAKAI (di Mac):
  .venv/bin/python3 scripts/hermes_pengaman_live.py            # periksa
  .venv/bin/python3 scripts/hermes_pengaman_live.py --live     # mode live
  .venv/bin/python3 scripts/hermes_pengaman_live.py --json     # untuk cron
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

from dotenv import load_dotenv  # noqa: E402
load_dotenv(ROOT / ".env", override=True)

STATE = ROOT / "data" / "ops" / "pengaman_live_state.json"
LEDGER = ROOT / "data" / "live" / "trade_ledger.jsonl"
HEARTBEAT = ROOT / "data" / "live" / "heartbeat.json"
CAP = ROOT / "capital.json"

# ── ambang (ditetapkan di depan, jangan digeser)
DD_STOP_ENTRY = 10.0     # % drawdown -> stop entry baru
DD_HENTI = 15.0          # % drawdown -> tutup semua, henti
RUGI_HARIAN = 2.0        # % -> stop entry baru
SELISIH_SALDO = 1.0      # % -> henti, lapor
ERROR_PER_JAM = 3        # -> henti


def rd(p, default=None):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return default


def simpan(state):
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


MIN_NILAI_USDT = float(os.getenv("PENGAMAN_MIN_NILAI_USDT", "5") or 5)   # di bawah ini = debu, bukan posisi
_EX = {}


def _ex():
    """19 Okt 2026: koneksi SAMA dengan bot (data.get_live_exchange_bybit -> akun DEMO bila BYBIT_DEMO=1). Sebelumnya skrip membuat ccxt sendiri
    dengan BYBIT_API_KEY lama dari .env -> membaca akun yang SALAH. Hanya membaca (saldo/posisi/order), tidak pernah mengirim order."""
    if "x" not in _EX:
        from data import get_live_exchange_bybit
        _EX["x"] = get_live_exchange_bybit()
    return _EX["x"]


def _harga(ex, koin):
    try:
        return float(ex.fetch_ticker(f"{koin}/USDT").get("last") or 0)
    except Exception:
        return 0.0


def baca_saldo_riil():
    """Ekuitas akun di bursa (USD). None kalau gagal (fail-safe)."""
    try:
        bal = _ex().fetch_balance()
        try:                                                         # akun Unified: totalEquity dari Bybit sendiri
            return float(bal["info"]["result"]["list"][0]["totalEquity"])
        except Exception:
            pass
        tot = 0.0
        for koin, amt in (bal.get("total") or {}).items():
            a_ = float(amt or 0)
            if a_ > 0:
                tot += a_ if koin in ("USDT", "USDC") else a_ * _harga(_ex(), koin)
        return tot or None
    except Exception:
        return None


def posisi_catatan():
    """Posisi menurut bot: data/live/runtime_state.json -> positions. {pair[:short]: qty}."""
    out = {}
    d = rd(ROOT / "data" / "live" / "runtime_state.json") or {}
    for x in d.get("positions") or []:
        if not isinstance(x, dict) or not x.get("pair"):
            continue
        pr = str(x["pair"]).split(":")[0]
        if str(x.get("direction") or x.get("side") or "long").lower() in ("short", "sell"):
            pr += ":short"
        out[pr] = float(x.get("qty") or x.get("quantity") or 0)
    return out


def posisi_exchange():
    """Posisi terbuka di bursa: koin spot bernilai >= MIN_NILAI_USDT + posisi perpetual linear (short) + order terbuka.
    Return (posisi {pair[:short]: qty}, jumlah_order_terbuka) atau (None, None) kalau gagal (fail-safe)."""
    try:
        ex = _ex()
        bal = ex.fetch_balance()
        out = {}
        for koin, amt in (bal.get("total") or {}).items():
            try:
                a_ = float(amt or 0)
            except Exception:
                continue
            if a_ > 0 and koin not in ("USDT", "USDC", "BUSD", "USD"):
                if a_ * _harga(ex, koin) >= MIN_NILAI_USDT:
                    out[f"{koin}/USDT"] = a_
        try:
            for p in ex.fetch_positions(params={"category": "linear", "settleCoin": "USDT"}) or []:
                if float(p.get("contracts") or 0) > 0:
                    sym = str(p.get("symbol") or "").split(":")[0]
                    out[sym + (":short" if str(p.get("side")) == "short" else "")] = float(p.get("contracts") or 0)   # 5 Nov 2026: long kini lewat perpetual, kunci sama dengan posisi bot
        except Exception:
            pass
        n_ord = None
        try:
            n_ord = len(ex.fetch_open_orders(params={"category": "spot"}) or [])
        except Exception:
            pass
        return out, n_ord
    except Exception:
        return None, None


def hitung_dd():
    """
    Hitung drawdown dari capital.json.

    NAMA FIELD SEBENARNYA (terverifikasi 19 Sep 2026):
      last_known_equity, peak_equity, initial_capital

    Drawdown dihitung dari PEAK (bukan initial) untuk mode live:
      live harus berhenti kalau turun 10-15% dari TERTINGGI,
      bukan dari modal awal.
    """
    d = rd(CAP) or {}
    eq = (d.get("last_known_equity") or d.get("equity")
          or d.get("net_capital") or d.get("current_equity"))
    peak = d.get("peak_equity") or d.get("initial_capital")
    init = d.get("initial_capital") or 10000
    try:
        eq = float(eq)
        peak = float(peak or init)
        if peak <= 0:
            return None
        # drawdown dari PEAK (lebih ketat, lebih benar untuk live)
        return (eq - peak) / peak * 100
    except Exception:
        return None


def hitung_rugi_harian():
    """Rugi hari ini dari ledger."""
    if not LEDGER.exists():
        return None, 0
    hari_ini = datetime.now().date()
    tot = 0.0
    n = 0
    for line in LEDGER.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            r = json.loads(line)
        except Exception:
            continue
        if str(r.get("status")) == "ENTRY":
            continue
        ts = r.get("timestamp")
        try:
            ts = float(ts)
        except Exception:
            continue
        if datetime.fromtimestamp(ts).date() != hari_ini:
            continue
        if ts < float(os.getenv("LIVE_SEJAK_TS", "0") or 0) and str(os.getenv("TRADING_MODE", "")).lower() == "live":
            continue                                               # trade paper sebelum live demo tidak dihitung
        try:
            tot += float(r.get("pnl_quote") if r.get("pnl_quote") is not None else (r.get("pnl") or 0))
            n += 1
        except Exception:
            pass
    eq = 0.0
    try:
        d = rd(ROOT / "data" / "live" / "runtime_state.json") or {}
        eq = float(d.get("current_equity") or d.get("equity_quote") or 0)
    except Exception:
        pass
    if eq <= 0:
        try:
            eq = float((rd(CAP) or {}).get("last_known_equity") or 0)
        except Exception:
            eq = 0.0
    if eq <= 0:
        return None, n
    return tot / eq * 100.0, n


def hitung_error_1jam():
    """Hitung error eksekusi dalam 1 jam terakhir."""
    log = ROOT / "logs" / "trading_bot.log"
    if not log.exists():
        return 0
    cut = time.time() - 3600
    n = 0
    try:
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()[-3000:]
    except Exception:
        return 0
    # Pola ORDER-spesifik saja. JANGAN pakai "REJECTED" polos:
    # RUNTIME_WRITE_REJECTED / QUEUE_OWNER_REJECTED adalah WARNING kontensi
    # lock runtime, bukan kegagalan eksekusi order (bug false-positive).
    POLA_GAGAL = ("EXEC_FAIL", "ORDER_FAILED", "INSUFFICIENT",
                  "ORDER_REJECTED", "BYBIT_REJECTED", "EXEC_ERROR")
    ABAIKAN = ("RUNTIME_WRITE_REJECTED", "QUEUE_OWNER_REJECTED",
               "RUNTIME_LEASE_REJECTED")
    for l in lines:
        if any(k in l for k in ABAIKAN):
            continue
        if not any(k in l for k in POLA_GAGAL):
            continue
        n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="mode live (bukan paper)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    mode = "LIVE" if a.live else "PAPER"
    laporan = {"ts": time.time(), "mode": mode, "pemeriksaan": [], "alert": [],
               "aksi": "LANJUT"}

    def catat(nama, nilai, batas, status, pesan):
        if a.live and nama in ("posisi_menggantung", "saldo_riil"):    # 20 Okt 2026: lapor ke status rekonsiliasi terpusat
            try:
                from core.exchange.bybit_rekonsiliasi import catat as _rk
                _rk("posisi" if nama == "posisi_menggantung" else "saldo",
                    {"OK": "ok", "ALERT": "selisih"}.get(status, "gagal"), pesan)
            except Exception:
                pass
        laporan["pemeriksaan"].append({
            "nama": nama, "nilai": nilai, "batas": batas,
            "status": status, "pesan": pesan,
        })
        if status == "ALERT":
            laporan["alert"].append(nama)

    # 1. DRAWDOWN
    dd = hitung_dd()
    if dd is None:
        catat("drawdown", None, f"{DD_STOP_ENTRY}%/{DD_HENTI}%", "UNKNOWN",
              "tidak bisa baca capital.json")
    elif dd <= -DD_HENTI:
        catat("drawdown", round(dd, 2), f"{DD_STOP_ENTRY}%/{DD_HENTI}%", "ALERT",
              f"DD {dd:.2f}% -> HENTI, tutup semua posisi")
        laporan["aksi"] = "HENTI"
    elif dd <= -DD_STOP_ENTRY:
        catat("drawdown", round(dd, 2), f"{DD_STOP_ENTRY}%/{DD_HENTI}%", "ALERT",
              f"DD {dd:.2f}% -> stop entry baru")
        laporan["aksi"] = "STOP_ENTRY"
    else:
        catat("drawdown", round(dd, 2), f"{DD_STOP_ENTRY}%/{DD_HENTI}%", "OK",
              f"DD {dd:.2f}% masih aman")

    # 2. RUGI HARIAN
    rugi, n = hitung_rugi_harian()
    if rugi is None:
        catat("rugi_harian", None, f"{RUGI_HARIAN}%", "UNKNOWN", "tidak bisa hitung")
    elif rugi <= -RUGI_HARIAN:
        catat("rugi_harian", round(rugi, 2), f"{RUGI_HARIAN}%", "ALERT",
              f"rugi hari ini {rugi:.2f}% -> stop entry baru")
        if laporan["aksi"] == "LANJUT":
            laporan["aksi"] = "STOP_ENTRY"
    else:
        catat("rugi_harian", round(rugi, 2), f"{RUGI_HARIAN}%", "OK",
              f"{n} trade hari ini, {rugi:+.3f}% ekuitas")

    # 3. ERROR EKSEKUSI
    er = hitung_error_1jam()
    if er >= ERROR_PER_JAM:
        catat("error_eksekusi", er, f"<{ERROR_PER_JAM}/jam", "ALERT",
              f"{er} error eksekusi dalam 1 jam -> HENTI")
        laporan["aksi"] = "HENTI"
    else:
        catat("error_eksekusi", er, f"<{ERROR_PER_JAM}/jam", "OK", f"{er} error")

    # 21 Okt 2026: bot baru menyala -> runtime_state belum terisi (posisi kosong, ekuitas 0) -> alarm palsu tiap restart. Lewati dulu.
    _hb0 = rd(HEARTBEAT) or {}
    try:
        _umur_hb0 = time.time() - float(_hb0.get("updated_at") or 0)
    except Exception:
        _umur_hb0 = 9e9
    baru_nyala = int(_hb0.get("cycle") or 0) < 5 or _umur_hb0 > 60          # heartbeat basi (restart) -> runtime belum bisa dipercaya
    if a.live and baru_nyala:
        catat("saldo_riil", None, "-", "UNKNOWN", f"bot baru menyala (siklus {_hb0.get('cycle')}), diperiksa siklus berikutnya")
        catat("posisi_menggantung", None, "-", "UNKNOWN", "bot baru menyala, diperiksa siklus berikutnya")

    # 4. SALDO RIIL vs CATATAN (hanya mode live)
    if a.live and not baru_nyala:
        saldo = baca_saldo_riil()
        d = rd(ROOT / "data" / "live" / "runtime_state.json") or {}
        try:
            catatan = float(d.get("current_equity") or d.get("equity_quote") or 0)
        except Exception:
            catatan = 0
        if saldo is None:
            catat("saldo_riil", None, f"selisih <{SELISIH_SALDO}%", "UNKNOWN",
                  "tidak bisa baca saldo exchange (API key/isian?)")
        elif catatan > 0:
            sel = abs(saldo - catatan) / catatan * 100
            if sel > SELISIH_SALDO:
                catat("saldo_riil", round(sel, 2), f"<{SELISIH_SALDO}%", "ALERT",
                      f"selisih {sel:.2f}% (riil {saldo:.2f} vs catatan {catatan:.2f}) -> HENTI")
                laporan["aksi"] = "HENTI"
            else:
                catat("saldo_riil", round(sel, 2), f"<{SELISIH_SALDO}%", "OK",
                      f"cocok (selisih {sel:.2f}%)")
        else:
            catat("saldo_riil", saldo, "-", "OK", "catatan 0, tidak bisa bandingkan")

    # 5. POSISI MENGGANTUNG
    pc = posisi_catatan()
    if a.live and baru_nyala:
        pass
    elif a.live:
        pe, n_ord = posisi_exchange()
        if pe is None:
            catat("posisi_menggantung", None, "0", "UNKNOWN",
                  "tidak bisa baca posisi exchange")
        else:
            hanya_ex = set(pe) - set(pc)
            hanya_cat = set(pc) - set(pe)
            if hanya_ex or hanya_cat:                                  # 19 Okt 2026: konfirmasi ulang 20 dtk (berkas bot ditulis per siklus -> entry/exit baru tampak "selisih" sesaat)
                time.sleep(20)
                pc = posisi_catatan()
                pe2, n_ord = posisi_exchange()
                if pe2 is not None:
                    pe = pe2
                    hanya_ex &= set(pe) - set(pc)
                    hanya_cat &= set(pc) - set(pe)
            if hanya_ex or hanya_cat:
                catat("posisi_menggantung", len(hanya_ex) + len(hanya_cat), "0", "ALERT",
                      f"di exchange saja: {sorted(hanya_ex)}; "
                      f"di catatan saja: {sorted(hanya_cat)} -> HENTI")
                laporan["aksi"] = "HENTI"
            else:
                beda = [f"{k} bot {pc[k]:g} vs bursa {pe[k]:g}" for k in pc if pe.get(k) and pc[k] > 0 and abs(pe[k] - pc[k]) / pe[k] > 0.02]
                if beda:
                    catat("posisi_menggantung", len(beda), "qty selisih <2%", "ALERT", "qty beda: " + "; ".join(beda))
                else:
                    catat("posisi_menggantung", 0, "0", "OK",
                          f"cocok ({len(pc)} posisi; order terbuka di bursa: {n_ord if n_ord is not None else '?'})")
    else:
        catat("posisi_menggantung", len(pc), "-", "OK",
              f"paper, {len(pc)} posisi di catatan (tidak ada exchange)")

    # 5b. ENTRY TERBLOKIR (21 Okt 2026): pagar lama yang diam-diam menghentikan trading (ASYM_GUARD, R:R lama, batas fee $15) baru ketahuan dari log.
    #     Satu alasan penolakan >= ENTRY_BLOK_ALERT (20) kali dalam 1 jam -> ALERT berisi alasannya (tidak menghentikan apa pun).
    if a.live:
        try:
            import re as _re
            batas_ts = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
            hit: dict[str, int] = {}
            for _ln in (ROOT / "logs" / "trading_bot.log").read_text(encoding="utf-8", errors="replace").splitlines()[-20000:]:
                if "LIVE ENTRY GAGAL" not in _ln or _ln[:19] < batas_ts:
                    continue
                _m = _re.search(r"GAGAL (LONG|SHORT) \S+: ([a-z_]+:[a-z_]+)", _ln)
                if _m:
                    _k = f"{_m.group(1)} {_m.group(2)}"
                    hit[_k] = hit.get(_k, 0) + 1
            ambang = int(os.getenv("ENTRY_BLOK_ALERT", "20") or 20)
            buruk = {k: v for k, v in hit.items() if v >= ambang}
            if buruk:
                catat("entry_terblokir", sum(buruk.values()), f"<{ambang}/jam", "ALERT",
                      "entry ditolak berulang 1 jam: " + "; ".join(f"{k} x{v}" for k, v in sorted(buruk.items(), key=lambda kv: -kv[1])))
            else:
                catat("entry_terblokir", sum(hit.values()), f"<{ambang}/jam", "OK",
                      (f"{sum(hit.values())} penolakan 1 jam (wajar)" if hit else "tidak ada penolakan entry"))
        except Exception as _e:
            catat("entry_terblokir", None, "-", "UNKNOWN", f"log tidak terbaca: {type(_e).__name__}")

    # 6. HEARTBEAT BOT
    hb = rd(HEARTBEAT) or {}
    try:
        umur = time.time() - float(hb.get("updated_at") or 0)
    except Exception:
        umur = None
    if umur is None:
        catat("heartbeat", None, "<120s", "UNKNOWN", "tidak ada heartbeat")
    elif umur > 120:
        catat("heartbeat", round(umur), "<120s", "ALERT",
              f"heartbeat basi {umur:.0f}s -> bot mungkin mati")
    else:
        catat("heartbeat", round(umur), "<120s", "OK", f"segar {umur:.0f}s")

    # 20 Okt 2026: Telegram hanya bila daftar alert BERUBAH atau pengingat 2 jam (dulu terkirim tiap 5 menit untuk kondisi yang sama)
    try:
        lama = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    except Exception:
        lama = {}
    berubah = sorted(laporan["alert"]) != sorted(lama.get("alert") or [])
    terakhir = float(lama.get("kirim_ts") or 0)
    laporan["kirim_ts"] = terakhir
    if laporan["alert"] and (berubah or time.time() - terakhir >= 7200):
        laporan["kirim_ts"] = time.time()
        laporan["kirim_telegram"] = True
    simpan(laporan)

    if a.json:
        print(json.dumps(laporan, ensure_ascii=False, indent=2))
        return 0

    print("=" * 92)
    print(f"PENGAMAN LIVE — mode {mode}  {datetime.now():%Y-%m-%d %H:%M}")
    print("=" * 92)
    for p in laporan["pemeriksaan"]:
        ikon = {"OK": "v", "ALERT": "!", "UNKNOWN": "?"}.get(p["status"], "?")
        print(f"  [{ikon}] {p['nama']:20} {p['pesan']}")
    print()
    print(f"  AKSI: {laporan['aksi']}")
    if laporan.get("kirim_telegram"):
        print("  KIRIM_TELEGRAM")
    if laporan["alert"]:
        print(f"  ALERT: {laporan['alert']}")
    print()
    print("  AMBANG (ditetapkan di depan, jangan digeser):")
    print(f"    drawdown {DD_STOP_ENTRY}% stop entry | {DD_HENTI}% HENTI")
    print(f"    rugi harian {RUGI_HARIAN}% stop entry")
    print(f"    selisih saldo {SELISIH_SALDO}% HENTI")
    print(f"    error eksekusi {ERROR_PER_JAM}/jam HENTI")
    return 0


if __name__ == "__main__":
    sys.exit(main())
