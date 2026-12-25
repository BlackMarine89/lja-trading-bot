"""Audit harian: catatan bot vs Log Transaksi Bybit (20 Okt 2026, Pemilik: "pencatatan bot mengacu pada data di Bybit").

Tiap hari pukul AUDIT_BYBIT_JAM (bawaan 07:00 waktu lokal) bot mencocokkan 24 jam terakhir:
  * Log Transaksi Bybit (akun Unified): jumlah trade, fee, funding, perubahan saldo USDT;
  * trade live yang ditutup bot vs angka resmi Bybit per trade (short: closed-pnl + funding; long: eksekusi + fee) -> selisih per trade;
  * order penutup di Bybit yang tidak tercatat bot, dan trade bot yang tidak ditemukan di Bybit;
  * ekuitas: kurva ekuitas bot 24 jam lalu -> sekarang vs totalEquity Bybit sekarang.
Hasil: data/live/audit_harian/<tanggal>.json + ringkasan Telegram. Hanya MEMBACA Bybit. AUDIT_BYBIT=off mematikan.
Manual: python3 -m core.exchange.bybit_audit  (cetak laporan tanpa Telegram).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path

from core.exchange import bybit_riwayat as br

log = logging.getLogger("bybit_audit")
_REPO = Path(__file__).resolve().parents[2]
DIR = _REPO / "data" / "live" / "audit_harian"
KURVA = _REPO / "data" / "equity_curve.csv"
_JALAN = threading.Lock()


def aktif() -> bool:
    return (os.environ.get("AUDIT_BYBIT", "on").strip().lower() != "off"
            and os.environ.get("TRADING_MODE", "paper").strip().lower() == "live")


def _log_transaksi(ex, awal: float, akhir: float) -> list[dict]:
    out, cur, seen = [], None, set()
    for _ in range(40):
        p = {"accountType": "UNIFIED", "limit": 50, "startTime": int(awal * 1000), "endTime": int(akhir * 1000)}
        if cur:
            p["cursor"] = cur
        r = ex.privateGetV5AccountTransactionLog(p).get("result") or {}
        rows = r.get("list") or []
        baru = 0
        for x in rows:
            k = (x.get("id") or "", x.get("transactionTime"), x.get("orderId"), x.get("currency"), x.get("type"), x.get("change"))
            if k not in seen:
                seen.add(k)
                out.append(x)
                baru += 1
        cur = r.get("nextPageCursor")
        if not cur or not rows or not baru:
            break
    return [x for x in out if awal * 1000 <= int(x.get("transactionTime") or 0) <= akhir * 1000]


def _ekuitas_kurva(ts: float) -> float | None:
    """Ekuitas bot terdekat sebelum/pada ts dari data/equity_curve.csv (waktu, ekuitas, modal, pnl)."""
    try:
        best = None
        for ln in KURVA.read_text(encoding="utf-8").splitlines():
            bag = ln.split(",")
            if len(bag) < 2:
                continue
            try:
                t = time.mktime(time.strptime(bag[0][:19], "%Y-%m-%d %H:%M:%S"))
                e = float(bag[1])
            except ValueError:
                continue
            if t <= ts or best is None:                                # sebelum kurva ada -> titik pertama yang tersedia
                best = e
            if t > ts:
                break
        return best
    except OSError:
        return None


def susun(ex, jam: float = 24.0, akhir: float | None = None) -> dict:
    akhir = akhir or time.time()
    awal = akhir - jam * 3600
    try:                                                               # pembukuan live dimulai dari reset modal (konversi aset awal tidak dihitung)
        from core.ops.paper_baseline import ts as _baseline_ts
        awal = max(awal, float(_baseline_ts() or 0))
    except Exception:                                                  # noqa: BLE001
        pass
    rows = _log_transaksi(ex, awal, akhir)
    usd = ("USDT", "USDC")
    def _fee(x):
        return float(x.get("fee") or 0) * (1.0 if str(x.get("currency")) in usd else float(x.get("tradePrice") or 0))
    trade_rows = [x for x in rows if x.get("type") == "TRADE"]
    fee_perp = sum(_fee(x) for x in trade_rows if x.get("category") == "linear")
    fee_spot = sum(_fee(x) for x in trade_rows if x.get("category") == "spot")
    fee = fee_perp + fee_spot
    funding = sum(float(x.get("change") or 0) for x in rows if x.get("type") == "SETTLEMENT")
    # hasil trading = perubahan saldo USDT dari TRADE + SETTLEMENT saja (transfer/dana masuk dipisah)
    perubahan = sum(float(x.get("change") or 0) for x in rows if str(x.get("currency")) == "USDT" and x.get("type") in ("TRADE", "SETTLEMENT"))
    transfer = sum(float(x.get("change") or 0) for x in rows if str(x.get("currency")) in usd and x.get("type") not in ("TRADE", "SETTLEMENT"))
    jenis: dict[str, int] = {}
    for x in rows:
        jenis[str(x.get("type"))] = jenis.get(str(x.get("type")), 0) + 1

    sejak = awal - 7 * 86400 + 600 if jam < 24 * 6 else awal              # trade yang ditutup di jendela bisa dibuka sebelumnya
    sejak = max(sejak, time.time() - 7 * 86400 + 60, br._sejak())
    cp, sp, fund = br.closed_pnl(ex, sejak), br.order_eksekusi(ex, "spot", sejak), br.pendanaan(ex, sejak)
    trades = br._baca_trades()
    bot = [t for t in trades if str(t.get("trading_mode") or "") == "live" and awal <= br._ts(t) <= akhir
           and t.get("trade_outcome_class") != "system_failure"]                 # penutupan palsu yang ditandai bukan trade Bybit
    per_trade, selisih, hilang = [], [], []
    for t in bot:
        k = br._koreksi_untuk(t, cp, sp, fund)
        b = float(t.get("pnl_quote") or 0)
        item = {"pair": t.get("pair"), "arah": t.get("direction"), "trade_id": t.get("trade_id"), "order_id": t.get("order_id"),
                "pnl_bot": round(b, 4), "pnl_bybit": round(k["pnl"], 4) if k else None, "basis": t.get("pnl_basis"),
                "fee_bybit": round(k["fee"], 4) if k else None, "funding_bybit": round(k["funding"], 4) if k else None}
        per_trade.append(item)
        if k is None:
            hilang.append(item)
        elif abs(k["pnl"] - b) > 0.01:
            selisih.append(item)
    dirujuk = {str(t.get("order_id") or "") for t in trades if t.get("order_id")}
    yatim = [dict(v, order_id=o, jenis="short_perpetual") for o, v in cp.items() if awal <= v["ts"] <= akhir and o not in dirujuk]
    yatim += [dict(v, order_id=o, jenis="long_spot") for o, v in sp.items()
              if v["side"] == "sell" and awal <= v["ts"] <= akhir and o not in dirujuk
              and any(b["pair"] == v["pair"] and b["side"] == "buy" and br._sejak() <= b["ts"] <= v["ts"] for b in sp.values())]
    try:
        bal = ex.fetch_balance()
        eq_bybit = float(bal["info"]["result"]["list"][0]["totalEquity"])
    except Exception:                                                  # noqa: BLE001
        eq_bybit = None
    eq_awal, eq_akhir = _ekuitas_kurva(awal), _ekuitas_kurva(akhir)
    pnl_bot = sum(x["pnl_bot"] for x in per_trade)
    pnl_bybit = sum(x["pnl_bybit"] for x in per_trade if x["pnl_bybit"] is not None) + sum(float(y.get("pnl") or 0) for y in yatim)
    return {"dibuat": time.time(), "awal": awal, "akhir": akhir, "jam": jam,
            "bybit": {"baris_log": len(rows), "jenis": jenis, "fee": round(fee, 4), "fee_perpetual": round(fee_perp, 4),
                      "fee_spot": round(fee_spot, 4), "funding": round(funding, 4), "perubahan_usdt_trading": round(perubahan, 4),
                      "transfer_usd": round(transfer, 4), "ekuitas_sekarang": eq_bybit},
            "bot": {"trade": len(bot), "pnl": round(pnl_bot, 4), "ekuitas_awal": eq_awal, "ekuitas_akhir": eq_akhir,
                    "basis": {b: sum(1 for t in bot if t.get("pnl_basis") == b) for b in {t.get("pnl_basis") for t in bot}}},
            "pnl_bybit_trade_tertutup": round(pnl_bybit, 4), "selisih_total": round(pnl_bybit - pnl_bot, 4),
            "per_trade": per_trade, "selisih": selisih, "tidak_ditemukan_di_bybit": hilang, "bybit_tanpa_catatan_bot": yatim,
            "selisih_ekuitas": (round(eq_akhir - eq_bybit, 2) if eq_akhir is not None and eq_bybit is not None else None),
            "cocok": not selisih and not hilang and not yatim}


def teks(r: dict) -> str:
    b, o = r["bybit"], r["bot"]
    L = [f"AUDIT HARIAN BYBIT ({datetime.fromtimestamp(r['awal']):%d %b %H:%M} - {datetime.fromtimestamp(r['akhir']):%d %b %H:%M})",
         ("COCOK: catatan bot = Bybit" if r["cocok"] else "ADA SELISIH — periksa rincian"),
         f"Trade ditutup: bot {o['trade']} | PnL bot {o['pnl']:+.2f} vs Bybit {r['pnl_bybit_trade_tertutup']:+.2f} (selisih {r['selisih_total']:+.2f})",
         f"Bybit 24 jam: fee {b['fee']:.2f} (perpetual {b['fee_perpetual']:.2f}, spot {b['fee_spot']:.2f}) | funding {b['funding']:+.2f}",
         f"Perubahan kas USDT (termasuk pembelian/penjualan koin long) {b['perubahan_usdt_trading']:+.2f}" + (f" | transfer/dana masuk {b['transfer_usd']:+,.2f}" if abs(b['transfer_usd']) > 0.005 else "")]
    if o.get("ekuitas_awal") and b.get("ekuitas_sekarang"):
        _de = b['ekuitas_sekarang'] - o['ekuitas_awal']
        L.append(f"Ekuitas: {o['ekuitas_awal']:,.2f} -> {b['ekuitas_sekarang']:,.2f} ({_de:+,.2f}; "
                 f"nilai koin long yang dipegang + untung/rugi belum terealisasi ≈ {_de - b['perubahan_usdt_trading'] - b.get('transfer_usd', 0):+,.2f})")
    for x in r["selisih"][:5]:
        L.append(f"- selisih {x['pair']} {x['trade_id']}: bot {x['pnl_bot']:+.2f} vs Bybit {x['pnl_bybit']:+.2f}")
    for x in r["tidak_ditemukan_di_bybit"][:5]:
        L.append(f"- tidak ada di Bybit: {x['pair']} {x['trade_id']} (order {x['order_id']})")
    for y in r["bybit_tanpa_catatan_bot"][:5]:
        L.append(f"- di Bybit tanpa catatan bot: {y['pair']} {y['jenis']} pnl {float(y.get('pnl') or 0):+.2f}")
    return "\n".join(L)


def jalankan(ex=None, kirim: bool = True, jam: float = 24.0, akhiran: str = "") -> dict:
    if ex is None:
        from data import get_live_exchange_bybit
        ex = get_live_exchange_bybit()
    r = susun(ex, jam)
    DIR.mkdir(parents=True, exist_ok=True)
    (DIR / f"{datetime.fromtimestamp(r['akhir']):%Y-%m-%d}{akhiran}.json").write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str),
                                                                            encoding="utf-8")
    log.warning("[AUDIT_BYBIT] %s", teks(r).replace("\n", " | "))
    try:
        from core.exchange.bybit_rekonsiliasi import catat as _rk
        if not akhiran:
            _rk("audit_harian", "ok" if r["cocok"] else "selisih", " / ".join(teks(r).split("\n")[1:3]))
    except Exception:                                                  # noqa: BLE001
        pass
    if kirim:
        try:
            from core.ops.telegram_notifier import send_telegram_message
            from html import escape
            send_telegram_message("<pre>" + escape(teks(r)) + "</pre>")
        except Exception:                                              # noqa: BLE001
            log.debug("[AUDIT_BYBIT] telegram gagal", exc_info=True)
    return r


def mungkin_jalankan(ex=None) -> bool:
    """Dipanggil loop utama tiap siklus: jalankan sekali sehari setelah AUDIT_BYBIT_JAM, di thread latar (tidak menahan loop)."""
    if not aktif():
        return False
    now = datetime.now()
    try:
        jam = int(os.environ.get("AUDIT_BYBIT_JAM", "7") or 7)
    except ValueError:
        jam = 7
    if now.hour < jam or (DIR / f"{now:%Y-%m-%d}.json").exists() or _JALAN.locked():
        return False

    def _kerja():
        with _JALAN:
            try:
                jalankan(ex)
            except Exception:                                          # noqa: BLE001
                log.warning("[AUDIT_BYBIT] gagal", exc_info=True)

    threading.Thread(target=_kerja, name="audit-bybit", daemon=True).start()
    return True


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(_REPO / ".env", override=True)
    r = jalankan(kirim=False, akhiran="_manual")                    # tidak menggantikan audit otomatis hari ini
    print(teks(r))
