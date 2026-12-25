"""Aliran modal live = Log Transaksi Bybit (21 Okt 2026, Pemilik: "equity bot harus bisa memisahkan pnl dari withdraw, deposit").

Mode live: ekuitas bot = ekuitas akun Bybit, dan PnL trading = ekuitas - modal awal - setoran + penarikan. Setoran/penarikan dibaca dari
Log Transaksi akun Unified (type TRANSFER_IN / TRANSFER_OUT: dana demo, setoran dari akun Funding, penarikan ke akun Funding).
Hasil ditulis ke data/capital_accounting.json (total_deposit / total_withdrawal, dipakai calculate_trading_pnl) dan rinciannya ke
data/live/aliran_modal.json. Mode paper tidak tersentuh (aktif() hanya untuk TRADING_MODE=live).

Nilai USD: stablecoin (USDT/USDC/...) memakai kurs USD koin itu di dompet saat ini (sama dengan cara Bybit menilai ekuitas, jadi selisih
kurs stablecoin tidak dihitung sebagai PnL); koin lain dinilai dengan harga 1 jam saat transfer.
Aliran dihitung sejak capital_accounting["aliran_sejak_ts"] (saat modal awal ditetapkan); sebelum itu sudah termasuk modal awal.
Aliran yang terjadi SETELAH bot menyala juga menggeser titik awal hari & puncak ekuitas pengelola risiko (risk.sesuaikan_aliran),
supaya penarikan tidak terbaca sebagai drawdown dan setoran tidak terbaca sebagai untung. BYBIT_ALIRAN=off mematikan.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
BERKAS = _REPO / "data" / "live" / "aliran_modal.json"
JENIS_MASUK, JENIS_KELUAR = ("TRANSFER_IN",), ("TRANSFER_OUT",)
STABIL = ("USDT", "USDC", "USDE", "FDUSD", "DAI", "TUSD", "USD1", "PYUSD")
_BOOT = time.time()
_STATE = {"cek": 0.0}


def aktif() -> bool:
    return (os.environ.get("BYBIT_ALIRAN", "on").strip().lower() != "off"
            and os.environ.get("TRADING_MODE", "paper").strip().lower() == "live")


def _baca(p: Path, bawaan):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return bawaan


def _tulis(p: Path, d) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)


def _log_transaksi(ex, mulai: float, akhir: float) -> list[dict]:
    from core.exchange.bybit_riwayat import _halaman
    rows: list[dict] = []
    while mulai < akhir:                                               # API: jendela <= 7 hari, tanpa startTime hanya 24 jam
        ujung = min(akhir, mulai + 7 * 86400 - 60)
        for jenis in JENIS_MASUK + JENIS_KELUAR:
            rows += _halaman(ex.privateGetV5AccountTransactionLog,
                             {"accountType": "UNIFIED", "type": jenis, "startTime": int(mulai * 1000), "endTime": int(ujung * 1000)},
                             mulai, "transactionTime", maks=50)
        mulai = ujung
    return rows


def _kurs_stabil(ex) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        lst = ex.privateGetV5AccountWalletBalance({"accountType": "UNIFIED"})["result"]["list"][0].get("coin") or []
        for c in lst:
            wb, uv = float(c.get("walletBalance") or 0), float(c.get("usdValue") or 0)
            if wb > 0 and uv > 0:
                out[str(c.get("coin"))] = uv / wb
    except Exception:                                                  # noqa: BLE001
        log.debug("[ALIRAN] kurs dompet gagal", exc_info=True)
    return out


def _harga_saat(ex, koin: str, ts: float) -> float:
    try:
        c = ex.fetch_ohlcv(f"{koin}/USDT", "1h", since=int((ts - 3600) * 1000), limit=2)
        return float(c[-1][4]) if c else 0.0
    except Exception:                                                  # noqa: BLE001
        return 0.0


def sinkron(ex=None, paksa: bool = False) -> dict:
    """Perbarui setoran/penarikan dari Bybit (dibatasi 5 menit). Mengembalikan {'baru_usd': delta aliran baru setelah bot menyala}."""
    now = time.time()
    if not aktif() or (not paksa and now - _STATE["cek"] < 300):
        return {"lewat": True, "baru_usd": 0.0}
    _STATE["cek"] = now
    from core.persistence.capital_accounting import CAPITAL_ACCOUNTING_PATH
    pa = Path(CAPITAL_ACCOUNTING_PATH)
    ca = _baca(pa, {})
    sejak = float(ca.get("aliran_sejak_ts") or os.environ.get("LIVE_SEJAK_TS") or 0)
    if sejak <= 0:
        return {"lewat": True, "baru_usd": 0.0, "alasan": "aliran_sejak_ts belum ada"}
    st = _baca(BERKAS, {})
    if float(st.get("sejak") or 0) != sejak:
        st = {"sejak": sejak, "terakhir": sejak, "baris": {}}           # modal awal ditetapkan ulang -> hitung ulang dari titik itu
    if ex is None:
        from data import get_live_exchange_bybit
        ex = get_live_exchange_bybit()
    mulai = max(sejak, float(st.get("terakhir") or sejak) - 3600)       # tumpang 1 jam: baris yang terlambat muncul tetap terbaca
    try:
        rows = _log_transaksi(ex, mulai, now)
    except Exception as e:                                             # noqa: BLE001
        log.warning("[ALIRAN] log transaksi gagal: %s", e)
        return {"gagal": str(e), "baru_usd": 0.0}
    kurs = _kurs_stabil(ex)
    baris = st.get("baris") or {}
    baru_setelah_boot = 0.0
    for x in rows:
        ts = int(x.get("transactionTime") or 0) / 1000.0
        kid = str(x.get("id") or f"{x.get('transactionTime')}:{x.get('currency')}:{x.get('change')}")
        if kid in baris or ts < sejak:
            continue
        koin, qty = str(x.get("currency") or "USDT"), float(x.get("change") or x.get("cashFlow") or 0)
        if qty == 0:
            continue
        stabil = koin in STABIL
        usd_saat = qty * (1.0 if stabil else _harga_saat(ex, koin, ts))
        baris[kid] = {"ts": ts, "jenis": str(x.get("type")), "koin": koin, "qty": qty, "stabil": stabil, "usd_saat": round(usd_saat, 4)}
        if ts > _BOOT:
            baru_setelah_boot += usd_saat * (kurs.get(koin, 1.0) if stabil else 1.0)
        log.warning("[ALIRAN] %s %s %+.6f %s (≈ $%+.2f) — modal, BUKAN PnL", time.strftime("%d %b %H:%M", time.localtime(ts)),
                    x.get("type"), qty, koin, usd_saat)
    dep = sum(b["qty"] * kurs.get(b["koin"], 1.0) if b["stabil"] else b["usd_saat"] for b in baris.values() if b["qty"] > 0)
    wd = sum(-(b["qty"] * kurs.get(b["koin"], 1.0) if b["stabil"] else b["usd_saat"]) for b in baris.values() if b["qty"] < 0)
    st.update(terakhir=now, baris=baris, setoran_usd=round(dep, 2), penarikan_usd=round(wd, 2), n=len(baris), diperbarui=now)
    _tulis(BERKAS, st)
    if (abs(float(ca.get("total_deposit") or 0) - dep) > 0.01 or abs(float(ca.get("total_withdrawal") or 0) - wd) > 0.01
            or ca.get("aliran_sumber") != "bybit_transaction_log"):
        ca.update(total_deposit=round(dep, 2), total_withdrawal=round(wd, 2), total_withdraw=round(wd, 2), aliran_sumber="bybit_transaction_log",
                  aliran_n=len(baris), updated_at=now, aliran_sejak_ts=sejak)
        _tulis(pa, ca)
        log.info("[ALIRAN] setoran $%.2f penarikan $%.2f (%d baris Bybit sejak %s)", dep, wd, len(baris),
                 time.strftime("%d %b %H:%M", time.localtime(sejak)))
    try:
        from core.exchange.bybit_rekonsiliasi import catat as _rk
        _rk("aliran_modal", "ok", f"setoran ${dep:,.2f} | penarikan ${wd:,.2f} — dipisahkan dari PnL (Log Transaksi Bybit, {len(baris)} baris)")
    except Exception:                                                  # noqa: BLE001
        pass
    return {"setoran_usd": dep, "penarikan_usd": wd, "baru_usd": baru_setelah_boot, "n": len(baris)}
