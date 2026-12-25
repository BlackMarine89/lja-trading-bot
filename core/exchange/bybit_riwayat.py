"""Sinkron riwayat trade bot dengan catatan RESMI Bybit (19 Okt 2026, Pemilik: "bot harus bisa menyesuaikan dengan log di Bybit, trade history
terutama").

Saat posisi live ditutup, bot mencatat trade dengan angka yang tersedia saat itu (harga monitor, model fee). Bybit kemudian punya angka pasti:
  * short (perpetual linear): closed-pnl per order penutup -> harga masuk/keluar rata-rata, fee buka+tutup, PnL bersih; + pendanaan (funding)
    dari Log Transaksi (type SETTLEMENT) selama posisi terbuka;
  * long (spot): daftar eksekusi per order -> harga isi rata-rata & fee (fee beli spot biasanya dalam koin dasar -> dinilai ke USDT).
Modul ini (dipanggil loop utama bot tiap 60 dtk, satu thread dengan record_trade -> tidak ada tabrakan tulis):
  1. trade live yang belum tersinkron (pnl_basis != 'bybit') dan sudah > 15 dtk ditutup dicocokkan lewat order_id penutup
     (cadangan: pair + waktu), lalu dikoreksi di trades.jsonl, trade_history.json, dan trade_exit_events.json (pnl_basis='bybit');
  2. tiap 10 menit: order penutup di Bybit yang TIDAK ada di catatan bot (mis. ditutup manual di aplikasi, bot mati) dicatat ke
     data/live/bybit_tanpa_catatan.jsonl + peringatan (tidak dimasukkan ke data belajar).
Hanya MEMBACA dari Bybit. BYBIT_SINKRON=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path

from core.exchange.bybit_rekonsiliasi import catat as _rk

log = logging.getLogger("bybit_riwayat")
_REPO = Path(__file__).resolve().parents[2]
TRADES = _REPO / "data" / "trades.jsonl"
HISTORY = _REPO / "data" / "trade_history.json"
EVENTS = _REPO / "data" / "trade_exit_events.json"
YATIM = _REPO / "data" / "live" / "bybit_tanpa_catatan.jsonl"
LEDGER = _REPO / "data" / "live" / "trade_ledger.jsonl"
_STATE = {"cek": 0.0, "yatim": 0.0}


def aktif() -> bool:
    return (os.environ.get("BYBIT_SINKRON", "on").strip().lower() != "off"
            and os.environ.get("TRADING_MODE", "paper").strip().lower() == "live")


def _sejak() -> float:
    try:
        return float(os.environ.get("LIVE_SEJAK_TS", "0") or 0)
    except ValueError:
        return 0.0


def _pair(sym: str) -> str:
    sym = str(sym or "")
    return sym[:-4] + "/USDT" if sym.endswith("USDT") else sym


def _ts(t) -> float:
    c = t.get("closed_at") or t.get("exit_time") or 0
    try:
        c = float(c)
    except (TypeError, ValueError):
        try:
            c = time.mktime(time.strptime(str(c)[:19], "%Y-%m-%d %H:%M:%S"))
        except ValueError:
            return 0.0
    return c / 1000.0 if c > 1e12 else c


def _halaman(fn, prm: dict, sejak: float, kunci_ts: str, maks: int = 10) -> list[dict]:
    """Ambil berhalaman (cursor) sampai melewati batas waktu `sejak`."""
    out, cur = [], None
    for _ in range(maks):
        p = dict(prm, limit=100)
        if cur:
            p["cursor"] = cur
        r = fn(p).get("result") or {}
        rows = r.get("list") or []
        out += rows
        cur = r.get("nextPageCursor")
        if not cur or not rows or min(int(x.get(kunci_ts) or 0) for x in rows) < sejak * 1000:
            break
    return [x for x in out if int(x.get(kunci_ts) or 0) >= sejak * 1000]


def order_eksekusi(ex, kategori: str, sejak: float) -> dict[str, dict]:
    """{orderId: {pair, side, qty, avg, fee_usdt, ts}} dari daftar eksekusi Bybit."""
    rows = _halaman(ex.privateGetV5ExecutionList, {"category": kategori}, sejak, "execTime")
    agg: dict[str, dict] = {}
    for x in rows:
        if str(x.get("execType") or "Trade") not in ("Trade", ""):
            continue
        q, px = float(x.get("execQty") or 0), float(x.get("execPrice") or 0)
        fee = float(x.get("execFee") or 0)
        if str(x.get("feeCurrency") or "USDT").upper() not in ("USDT", ""):
            fee *= px                                                  # fee dalam koin dasar -> USDT
        a = agg.setdefault(str(x.get("orderId")), {"pair": _pair(x.get("symbol")), "side": str(x.get("side") or "").lower(),
                                                   "qty": 0.0, "nilai": 0.0, "fee_usdt": 0.0, "ts": 0.0})
        a["qty"] += q
        a["nilai"] += q * px
        a["fee_usdt"] += fee
        a["ts"] = max(a["ts"], int(x.get("execTime") or 0) / 1000.0)
    for a in agg.values():
        a["avg"] = a["nilai"] / a["qty"] if a["qty"] else 0.0
    return agg


def closed_pnl(ex, sejak: float) -> dict[str, dict]:
    """{orderId penutup: {pair, qty, entry, exit, pnl, fee, ts}} perpetual linear."""
    rows = _halaman(ex.privateGetV5PositionClosedPnl, {"category": "linear"}, sejak, "updatedTime")
    out = {}
    for x in rows:
        out[str(x.get("orderId"))] = {"pair": _pair(x.get("symbol")), "qty": float(x.get("closedSize") or 0),
                                      "entry": float(x.get("avgEntryPrice") or 0), "exit": float(x.get("avgExitPrice") or 0),
                                      "pnl": float(x.get("closedPnl") or 0),
                                      "fee": float(x.get("openFee") or 0) + float(x.get("closeFee") or 0),
                                      "ts": int(x.get("updatedTime") or 0) / 1000.0}
    return out


def pendanaan(ex, sejak: float) -> list[dict]:
    """Baris funding (SETTLEMENT) dari Log Transaksi: [{pair, ts, usdt}] (positif = diterima)."""
    # 21 Okt 2026: tanpa startTime Bybit hanya mengembalikan 24 JAM terakhir -> audit harian kehilangan funding awal posisi.
    # Rentang dikirim eksplisit, per jendela <= 7 hari (batas API).
    rows: list[dict] = []
    try:
        akhir = time.time()
        mulai = max(float(sejak), akhir - 7 * 86400 + 60)
        while mulai < akhir:
            ujung = min(akhir, mulai + 7 * 86400 - 60)
            rows += _halaman(ex.privateGetV5AccountTransactionLog,
                             {"accountType": "UNIFIED", "category": "linear", "type": "SETTLEMENT",
                              "startTime": int(mulai * 1000), "endTime": int(ujung * 1000)}, mulai, "transactionTime")
            mulai = ujung
    except Exception:                                                  # noqa: BLE001
        return []
    return [{"pair": _pair(x.get("symbol")), "ts": int(x.get("transactionTime") or 0) / 1000.0, "usdt": float(x.get("change") or 0)}
            for x in rows]


def _baca_trades() -> list[dict]:
    try:
        return [json.loads(x) for x in TRADES.read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


def _koreksi_untuk(t: dict, cp: dict, sp: dict, fund: list[dict]) -> dict | None:
    """Angka Bybit untuk satu trade bot, atau None bila belum/tidak ditemukan."""
    pair, oid = str(t.get("pair") or ""), str(t.get("order_id") or "")
    closed, opened = _ts(t), float(t.get("opened_at") or 0)
    # catatan trades.jsonl tidak memuat "venue": long perpetual dikenali dari order penutupnya di closed-pnl
    if str(t.get("direction") or "long").lower() == "short" or t.get("venue") == "linear" or oid in cp:
        c = cp.get(oid)
        if c is None:                                                  # cadangan: pair sama, ditutup dalam 120 dtk
            c = next((v for v in cp.values() if v["pair"] == pair and abs(v["ts"] - closed) < 120), None)
        if c is None or c["qty"] <= 0:
            return None
        f = sum(x["usdt"] for x in fund if x["pair"] == pair and (opened or c["ts"] - 86400) <= x["ts"] <= c["ts"] + 5)
        return {"entry": c["entry"], "exit": c["exit"], "qty": c["qty"], "fee": c["fee"], "funding": f, "pnl": c["pnl"] + f}
    s = sp.get(oid)
    if s is None:
        s = next((v for v in sp.values() if v["pair"] == pair and v["side"] == "sell" and abs(v["ts"] - closed) < 120), None)
    if s is None or s["qty"] <= 0:
        return None
    beli = [v for v in sp.values() if v["pair"] == pair and v["side"] == "buy" and (opened - 120) <= v["ts"] <= s["ts"]]
    if not beli:
        return None
    bq = sum(v["qty"] for v in beli)
    bavg = sum(v["nilai"] for v in beli) / bq
    bfee = sum(v["fee_usdt"] for v in beli) * min(1.0, s["qty"] / bq)  # porsi fee beli untuk qty yang dijual
    pnl = s["qty"] * (s["avg"] - bavg) - s["fee_usdt"] - bfee
    return {"entry": bavg, "exit": s["avg"], "qty": s["qty"], "fee": s["fee_usdt"] + bfee, "funding": 0.0, "pnl": pnl}


def _terapkan(baris: dict, k: dict, now: float) -> None:
    notional = k["entry"] * k["qty"]
    pct = k["pnl"] / notional * 100.0 if notional > 0 else 0.0
    baris.setdefault("pnl_bot_awal", baris.get("pnl_quote", baris.get("realized_pnl_quote")))
    for kk, v in (("entry_price", round(k["entry"], 10)), ("exit_price", round(k["exit"], 10)), ("pnl_quote", round(k["pnl"], 4)),
                  ("realized_pnl_quote", round(k["pnl"], 4)), ("pnl_pct", round(pct, 4)), ("realized_pnl_pct", round(pct, 4)),
                  ("fee_total_quote", round(k["fee"], 4)), ("funding_quote", round(k["funding"], 4)), ("pnl_basis", "bybit"),
                  ("bybit_sinkron_ts", now)):
        baris[kk] = v
    if "result" in baris:
        baris["result"] = ("win" if k["pnl"] > 0 else "loss" if k["pnl"] < 0 else "flat") if str(baris["result"]).islower() else \
            ("WIN" if k["pnl"] > 0 else "LOSS" if k["pnl"] < 0 else "FLAT")


def _tulis_atomik(path: Path, teks: str) -> None:
    tmp = path.with_suffix(path.suffix + ".sinkron_tmp")
    tmp.write_text(teks, encoding="utf-8")
    os.replace(tmp, path)


def sinkron(ex=None, paksa: bool = False) -> dict:
    """Koreksi trade live yang belum tersinkron. Aman dipanggil tiap siklus (dibatasi 60 dtk)."""
    now = time.time()
    if not aktif() or (not paksa and now - _STATE["cek"] < 60):
        return {"lewat": True}
    _STATE["cek"] = now
    sejak = _sejak()
    trades = _baca_trades()
    perlu = [i for i, t in enumerate(trades)
             if str(t.get("trading_mode") or "") == "live" and t.get("pnl_basis") != "bybit" and t.get("trade_outcome_class") != "system_failure"
             and _ts(t) >= sejak and now - _ts(t) > 15 and now - _ts(t) < 7 * 86400]
    cek_yatim = paksa or now - _STATE["yatim"] >= 600
    if not perlu and not cek_yatim:
        try:
            _selaraskan_ledger(trades, now)
        except Exception as e:                                         # noqa: BLE001
            log.warning("[BYBIT_SINKRON] ledger gagal: %s", e)
            _rk("ledger", "gagal", str(e))
        _rk("riwayat", "ok", "tidak ada trade live yang menunggu angka Bybit")
        return {"perlu": 0}
    if ex is None:
        from data import get_live_exchange_bybit
        ex = get_live_exchange_bybit()
    batas = max(sejak, now - 7 * 86400 + 60)
    cp, sp = closed_pnl(ex, batas), order_eksekusi(ex, "spot", batas)
    fund = pendanaan(ex, batas) if any(str(trades[i].get("direction")) == "short" or trades[i].get("venue") == "linear"
                                       or str(trades[i].get("order_id") or "") in cp for i in perlu) else []
    fix = {}
    for i in perlu:
        k = _koreksi_untuk(trades[i], cp, sp, fund)
        if k is None:
            if now - _ts(trades[i]) > 3600:
                log.warning("[BYBIT_SINKRON] %s %s (order %s) tidak ditemukan di Bybit setelah 1 jam", trades[i].get("pair"),
                            trades[i].get("trade_id"), trades[i].get("order_id"))
            continue
        lama = trades[i].get("pnl_quote")
        _terapkan(trades[i], k, now)
        fix[str(trades[i].get("trade_id") or "")] = trades[i]
        log.info("[BYBIT_SINKRON] %s %s: pnl bot %s -> Bybit %+.4f (exit %.6f, fee %.4f, funding %+.4f)", trades[i].get("pair"),
                 trades[i].get("trade_id"), lama, k["pnl"], k["exit"], k["fee"], k["funding"])
    if fix:
        cad = TRADES.with_name("trades.jsonl.sebelum_sinkron_" + time.strftime("%Y%m%d"))
        if not cad.exists():
            shutil.copy2(TRADES, cad)
        _tulis_atomik(TRADES, "".join(json.dumps(t, default=str) + "\n" for t in trades))
        for path, kunci in ((HISTORY, "trade_id"), (EVENTS, "event_id")):
            try:
                d = json.loads(path.read_text(encoding="utf-8"))
                rows = d.get("trades") if isinstance(d, dict) and "trades" in d else (d.get("events") if isinstance(d, dict) else d)
                for r in rows or []:
                    t = fix.get(str(r.get(kunci) or r.get("close_uuid") or ""))
                    if t:
                        k = {"entry": t["entry_price"], "exit": t["exit_price"], "qty": float(r.get("quantity") or t.get("qty") or 0) or 1,
                             "fee": t["fee_total_quote"], "funding": t.get("funding_quote", 0.0), "pnl": t["pnl_quote"]}
                        _terapkan(r, k, now)
                        r["pnl_pct"] = r["realized_pnl_pct"] = t["pnl_pct"]   # persen dari catatan utama (qty baris bisa berbeda)
                _tulis_atomik(path, json.dumps(d, ensure_ascii=False, indent=2, default=str))
            except Exception as e:                                     # noqa: BLE001
                log.warning("[BYBIT_SINKRON] koreksi %s gagal: %s", path.name, e)
    try:
        _selaraskan_ledger(trades, now)
    except Exception as e:                                             # noqa: BLE001
        log.warning("[BYBIT_SINKRON] ledger gagal: %s", e)
        _rk("ledger", "gagal", str(e))
    _menunggu = len(perlu) - len(fix)
    _rk("riwayat", "diperbaiki" if fix else "ok",
        (f"{len(fix)} trade dikoreksi ke angka Bybit: " + ", ".join(f"{t.get('pair')} {t.get('pnl_bot_awal')}->{t.get('pnl_quote')}" for t in fix.values()))
        if fix else (f"{_menunggu} trade menunggu angka Bybit" if _menunggu else "semua trade live = angka Bybit"))
    yatim = []
    if cek_yatim:
        _STATE["yatim"] = now
        yatim = _cari_yatim(trades, cp, sp, sejak)
        _rk("trade_tanpa_catatan", "selisih" if yatim else "ok",
            ", ".join(f"{c['pair']} {c['jenis']}" for c in yatim) if yatim else "semua order penutup Bybit tercatat di bot")
    return {"perlu": len(perlu), "dikoreksi": len(fix), "yatim": len(yatim)}


def _cari_yatim(trades: list[dict], cp: dict, sp: dict, sejak: float) -> list[dict]:
    """Order penutup di Bybit (closed-pnl linear; jual spot yang punya beli sesudah LIVE_SEJAK_TS) tanpa trade bot yang merujuknya."""
    dirujuk = {str(t.get("order_id") or "") for t in trades if t.get("order_id")}
    waktu_bot = [(str(t.get("pair")), _ts(t)) for t in trades if str(t.get("trading_mode") or "") == "live"]
    calon = [dict(v, order_id=o, jenis="short_perpetual") for o, v in cp.items()]
    for o, v in sp.items():                                            # jual spot tanpa beli sesudah batas = likuidasi aset lama, bukan trade
        if v["side"] == "sell" and any(b["pair"] == v["pair"] and b["side"] == "buy" and sejak <= b["ts"] <= v["ts"] for b in sp.values()):
            calon.append(dict(v, order_id=o, jenis="long_spot"))
    try:
        sudah = {json.loads(x).get("order_id") for x in YATIM.read_text(encoding="utf-8").splitlines() if x.strip()}
    except (OSError, ValueError):
        sudah = set()
    baru = [c for c in calon if c["order_id"] not in dirujuk and c["order_id"] not in sudah
            and not any(p == c["pair"] and abs(ts - c["ts"]) < 120 for p, ts in waktu_bot)]
    if baru:
        YATIM.parent.mkdir(parents=True, exist_ok=True)
        with YATIM.open("a", encoding="utf-8") as f:
            for c in baru:
                f.write(json.dumps(dict(c, dicatat=time.time()), default=str) + "\n")
                log.warning("[BYBIT_SINKRON] order penutup di Bybit TANPA catatan bot: %s %s order=%s qty=%s pnl=%s", c["jenis"], c["pair"],
                            c["order_id"], c.get("qty"), c.get("pnl"))
        try:
            from core.ops.telegram_notifier import notify_critical
            notify_critical("BYBIT SINKRON: %d trade di Bybit tidak tercatat di bot: %s" % (len(baru), ", ".join(f"{c['pair']} ({c['jenis']})" for c in baru)[:600]))
        except Exception:                                              # noqa: BLE001
            pass
    return baru


def _selaraskan_ledger(trades: list[dict], now: float) -> int:
    """20 Okt 2026: data/live/trade_ledger.jsonl (dibaca pemantau rugi harian & statistik live) ikut angka Bybit: baris dengan trade_uuid
    yang trade-nya sudah pnl_basis='bybit' disamakan (pnl, pnl_pct, exit_price). Dulu ledger tetap -94 (rumus long) walau Bybit +87."""
    benar = {str(t.get("trade_id")): t for t in trades if t.get("pnl_basis") == "bybit" and t.get("trade_id")}
    if not benar or not LEDGER.exists():
        return 0
    baris = LEDGER.read_text(encoding="utf-8").splitlines()
    n = 0
    for i, ln in enumerate(baris):
        if not ln.strip():
            continue
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        t = benar.get(str(r.get("trade_uuid") or ""))
        if not t or str(r.get("status") or "").upper() == "ENTRY":
            continue
        if abs(float(r.get("pnl") or 0) - float(t["pnl_quote"])) < 0.005 and r.get("pnl_basis") == "bybit":
            continue
        r.setdefault("pnl_bot_awal", r.get("pnl"))
        r.update(pnl=round(float(t["pnl_quote"]), 4), pnl_pct=t.get("pnl_pct"), exit_price=t.get("exit_price"), pnl_basis="bybit",
                 bybit_sinkron_ts=now)
        baris[i] = json.dumps(r, allow_nan=False, default=str)
        n += 1
        log.info("[BYBIT_SINKRON] ledger %s %s: pnl %s -> %s", r.get("pair"), r.get("trade_uuid"), r.get("pnl_bot_awal"), r["pnl"])
    if n:
        _tulis_atomik(LEDGER, "\n".join(baris) + "\n")
    _rk("ledger", "diperbaiki" if n else "ok", f"{n} baris disamakan dengan Bybit" if n else "buku besar = angka Bybit")
    return n


def angka_penutupan(ex, pos, order_id: str, tunggu: float = 8.0) -> dict | None:
    """20 Okt 2026 (Pemilik: "live = pencatatan mengacu ke data Bybit"): angka RESMI Bybit untuk posisi yang baru ditutup, diambil SEBELUM
    record_trade sehingga ledger/riwayat/memori/kartu skor menerima angka Bybit sejak awal (bukan perkiraan bot yang dikoreksi belakangan).
    Menunggu sampai `tunggu` detik (closed-pnl / eksekusi butuh 1-5 dtk). None bila belum tersedia -> penyelaras 60 dtk menangani."""
    t = {"pair": str(getattr(pos, "pair", "") or ""), "order_id": str(order_id or ""),
         "direction": str(getattr(pos, "direction", "long") or "long").lower(), "venue": str(getattr(pos, "venue", "") or ""),
         "opened_at": float(getattr(pos, "opened_at", 0) or 0), "closed_at": time.time()}
    sejak = max(t["opened_at"] - 300, time.time() - 7 * 86400 + 60)
    batas = time.time() + max(0.0, tunggu)
    while True:
        try:
            if t["direction"] == "short" or t.get("venue") == "linear":
                k = _koreksi_untuk(t, closed_pnl(ex, sejak), {}, pendanaan(ex, sejak))
            else:
                k = _koreksi_untuk(t, {}, order_eksekusi(ex, "spot", sejak), [])
            if k:
                return k
        except Exception as e:                                         # noqa: BLE001
            log.debug("[BYBIT_ANGKA] %s gagal: %s", t["pair"], e)
        if time.time() >= batas:
            return None
        time.sleep(1.5)


def terapkan_ke_posisi(pos, k: dict) -> None:
    """Pasang angka Bybit ke objek posisi (dibaca record_trade -> pnl_basis='bybit')."""
    pos.pnl = float(k["pnl"])
    pos.exit_price = float(k["exit"])
    if k.get("entry"):
        pos.entry_price = float(k["entry"])
    pos.pnl_bursa = float(k["pnl"])                                    # type: ignore[attr-defined]
    pos.fee_bursa = float(k.get("fee") or 0)                           # type: ignore[attr-defined]
    pos.funding_bursa = float(k.get("funding") or 0)                   # type: ignore[attr-defined]
    pos.fee_paid_quote = float(k.get("fee") or 0)                      # type: ignore[attr-defined]
