"""bybit_linear_short.py - Adaptor SHORT LIVE untuk perpetual USDT Bybit (akun Unified), leverage 1x.

19 Okt 2026 (Pemilik: "demo juga mendukung short"): TERSAMBUNG ke LiveExecutionEngine (execution.py):
  * buka: jual pasar perpetual + STOP LOSS sisi bursa (pengaman bila bot mati); TP & trailing tetap dikelola bot (exit short paper sama);
  * tutup: beli pasar reduceOnly (tidak mungkin membuka long tanpa sengaja);
  * bot memeriksa posisi bursa tiap ~20 dtk: bila posisi hilang (SL bursa kena / ditutup manual) posisi bot ditutup dengan PnL dari closed-pnl Bybit;
  * rekonsiliasi spot (dompet) MELEWATI short; pemantau pengaman_live membandingkan short dengan fetch_positions.
Dua kunci wajib: SHORT_LIVE_ENABLED=1 dan BYBIT_LINEAR_CONFIRMED=1. Tanpa keduanya metode trading menolak.
SHORT_LIVE_TP_BURSA=1 juga memasang TP di bursa (bawaan mati: TP bursa memotong trailing/kunci untung bot).
"""
from __future__ import annotations

import logging
import time
from typing import Any

from core.short import shortlib

log = logging.getLogger(__name__)
MIN_NOTIONAL_USDT = 5.0


_POS_CACHE: dict = {"ts": 0.0, "data": None, "kotor": True}


def tandai_kotor() -> None:
    """Dipanggil WS privat (topik position / execution linear): cache posisi tidak berlaku lagi."""
    _POS_CACHE["kotor"] = True


def _ws_privat_sehat() -> bool:
    try:
        from core.exchange.bybit_ws_manager import get_manager
        m = get_manager()
        return bool(m is not None and getattr(m, "_auth_ok", False)
                    and time.time() - float(getattr(m, "_last_liveness_ts", 0) or 0) < 60)
    except Exception:                                                  # noqa: BLE001
        return False


def simbol_linear(pair: str) -> str:
    """'ABC/USDT' -> 'ABC/USDT:USDT' (format ccxt untuk perpetual linear)."""
    p = str(pair).strip()
    return p if ":" in p else f"{p}:{p.split('/')[-1]}"


_PERP: dict = {"ts": 0.0, "set": None}
_GAGAL: dict[str, float] = {}                                          # pair -> ts gagal buka (jeda ulang)


def ada_perpetual(pair: str) -> bool:
    """21 Okt 2026: apakah Bybit punya perpetual linear 'ABC/USDT:USDT' untuk pair ini? Paper/short non-live -> selalu True.
    Bybit memakai kontrak berpengali untuk koin murah (mis. 1000PEPEUSDT): tanpa saringan ini PEPE dipilih jadi short lalu
    gagal dibuka 123x ('tidak ada perpetual'). Daftar pasar di-cache 6 jam; gagal memuat -> True (tidak memblokir)."""
    import os
    if not shortlib.live_diizinkan() or os.environ.get("TRADING_MODE", "paper").strip().lower() != "live":
        return True
    now = time.time()
    if _PERP["set"] is None or now - _PERP["ts"] > 6 * 3600:
        try:
            ex = BybitLinearShort()._exchange()
            mk = getattr(ex, "markets", None) or ex.load_markets()
            _PERP.update(ts=now, set={k for k, v in mk.items() if (v or {}).get("linear") and (v or {}).get("swap") and (v or {}).get("active", True) is not False})
        except Exception:                                              # noqa: BLE001
            log.debug("[SHORT_LIVE] daftar perpetual gagal dimuat", exc_info=True)
            return True
    return simbol_linear(pair) in (_PERP["set"] or set())


def catat_gagal(pair: str) -> None:
    _GAGAL[str(pair)] = time.time()


def sedang_jeda(pair: str, detik: float = 1800.0) -> bool:
    return time.time() - _GAGAL.get(str(pair), 0.0) < detik


class BybitLinearShort:
    def __init__(self, exchange: Any | None = None) -> None:
        self._ex = exchange

    def _cek_izin(self) -> None:
        if not shortlib.live_diizinkan():
            raise PermissionError("short live ditolak: butuh SHORT_LIVE_ENABLED=1 dan BYBIT_LINEAR_CONFIRMED=1")

    def _exchange(self):
        if self._ex is None:
            from exchange_executor import get_live_exchange
            self._ex = get_live_exchange()
        return self._ex

    def batas_leverage(self, pair: str) -> float:
        """Leverage maksimum Bybit untuk simbol ini (0 bila tidak terbaca)."""
        try:
            ex, sym = self._exchange(), simbol_linear(pair)
            return float((((ex.markets[sym].get("info") or {}).get("leverageFilter")) or {}).get("maxLeverage") or 0)
        except Exception:                                              # noqa: BLE001
            return 0.0

    def siapkan(self, pair: str, leverage: int = 1) -> None:
        """Isolated margin dan leverage untuk simbol ini (galat 'tidak berubah' diabaikan)."""
        self._cek_izin()
        sym, ex = simbol_linear(pair), self._exchange()
        leverage = max(1, int(leverage))
        for fn, args in (("set_margin_mode", ("isolated", sym, {"leverage": leverage})), ("set_leverage", (leverage, sym))):
            try:
                getattr(ex, fn)(*args)
            except Exception as e:                                     # noqa: BLE001
                if "not modified" not in str(e).lower() and "same" not in str(e).lower():
                    log.warning("[SHORT_LIVE] %s %s gagal: %s", fn, sym, e)

    def buka_short(self, pair: str, notional_usdt: float, harga: float, sl_price: float, tp_price: float | None = None) -> dict:
        return self.buka(pair, "short", notional_usdt, harga, sl_price, tp_price)

    def buka_long(self, pair: str, notional_usdt: float, harga: float, sl_price: float, tp_price: float | None = None) -> dict:
        return self.buka(pair, "long", notional_usdt, harga, sl_price, tp_price)

    def buka(self, pair: str, arah: str, notional_usdt: float, harga: float, sl_price: float, tp_price: float | None = None) -> dict:
        """Order pasar sebesar notional dengan SL sisi bursa (TP bursa hanya bila SHORT_LIVE_TP_BURSA=1).
        Mengembalikan {id, qty, harga_isi, simbol, ts, leverage, liq} — dibaca dari posisi bursa setelah order."""
        import os
        self._cek_izin()
        if notional_usdt < MIN_NOTIONAL_USDT or harga <= 0:
            raise ValueError("notional/harga tidak valid")
        _short = str(arah).lower() == "short"
        if _short and (not (sl_price > harga > 0) or (tp_price is not None and not (harga > tp_price > 0))):
            raise ValueError("level short salah: butuh SL > harga > TP > 0")
        if not _short and (not (harga > sl_price > 0) or (tp_price is not None and not (tp_price > harga))):
            raise ValueError("level long salah: butuh TP > harga > SL > 0")
        sym, ex = simbol_linear(pair), self._exchange()
        if sym not in (getattr(ex, "markets", None) or {}):
            raise ValueError(f"tidak ada perpetual {sym}")
        _lev = shortlib.leverage_target(abs(harga - sl_price) / harga, self.batas_leverage(pair))
        self.siapkan(pair, _lev)
        qty = float(ex.amount_to_precision(sym, notional_usdt / harga))
        try:                                                           # 31 Okt 2026: Bybit menolak order pasar > maxMktOrderQty (SSV 3297 > 1797)
            maks = float(((ex.markets[sym].get("info") or {}).get("lotSizeFilter") or {}).get("maxMktOrderQty") or 0)
        except Exception:                                              # noqa: BLE001
            maks = 0.0
        if maks > 0 and qty > maks:
            log.warning("[SHORT_LIVE] %s qty %s > batas order pasar Bybit %s — dipotong ke batas", pair, qty, maks)
            qty = float(ex.amount_to_precision(sym, maks))
        prm = {"stopLoss": ex.price_to_precision(sym, sl_price), "slTriggerBy": "LastPrice", "tpslMode": "Full",
               "positionIdx": 0, "reduceOnly": False}
        if tp_price and os.environ.get("SHORT_LIVE_TP_BURSA", "0").strip() == "1":
            prm.update(takeProfit=ex.price_to_precision(sym, tp_price), tpTriggerBy="LastPrice")
        o = ex.create_order(sym, "market", "sell" if _short else "buy", qty, None, prm)
        tandai_kotor()
        isi = {}
        for _ in range(5):                                             # posisi bursa = kebenaran (qty & harga rata-rata isi)
            isi = self.semua_posisi().get(str(pair).split(":")[0]) or {}
            if isi.get("qty"):
                break
            time.sleep(0.6)
        return {"id": o.get("id"), "qty": float(isi.get("qty") or qty), "harga_isi": float(isi.get("avg") or o.get("average") or harga),
                "simbol": sym, "ts": time.time(), "terkonfirmasi": bool(isi.get("qty")),
                "leverage": float(isi.get("leverage") or _lev), "liq": float(isi.get("liq") or 0)}

    def pasang_sl(self, pair: str, sl_price: float) -> None:
        """Pasang/ubah SL sisi bursa untuk posisi yang sudah terbuka (dipakai saat adopsi posisi tanpa SL)."""
        self._cek_izin()
        sym, ex = simbol_linear(pair), self._exchange()
        ex.privatePostV5PositionTradingStop({"category": "linear", "symbol": sym.split("/")[0] + "USDT", "positionIdx": 0, "tpslMode": "Full",
                                             "stopLoss": ex.price_to_precision(sym, sl_price), "slTriggerBy": "LastPrice"})
        tandai_kotor()

    def tutup_short(self, pair: str, qty: float) -> dict:
        return self.tutup(pair, qty, "short")

    def tutup_long(self, pair: str, qty: float) -> dict:
        return self.tutup(pair, qty, "long")

    def tutup(self, pair: str, qty: float, arah: str) -> dict:
        """Lawan pasar dengan reduceOnly (tidak mungkin membuka arah baru). Harga keluar & PnL bersih dari closed-pnl Bybit (fallback: harga order)."""
        self._cek_izin()
        sym, ex = simbol_linear(pair), self._exchange()
        t0 = time.time() - 5
        o = ex.create_order(sym, "market", "buy" if str(arah).lower() == "short" else "sell", float(ex.amount_to_precision(sym, qty)), None,
                            {"reduceOnly": True, "positionIdx": 0})
        tandai_kotor()
        tp = {}
        for _ in range(5):
            tp = self.pnl_tertutup(pair, t0) or {}
            if tp:
                break
            time.sleep(0.8)
        return {"id": o.get("id"), "harga_isi": float(tp.get("exit") or o.get("average") or o.get("price") or 0), "simbol": sym,
                "pnl": tp.get("pnl"), "qty": tp.get("qty"), "terkonfirmasi": bool(tp)}

    def semua_posisi(self, paksa: bool = False) -> dict:
        """{'ABC/USDT': {qty, avg, side, sl}} posisi perpetual linear USDT yang terbuka (read-only).
        Cache: dipakai ulang sampai WS privat mengabarkan perubahan posisi/eksekusi linear (tandai_kotor) atau umur > 60 dtk
        (WS sehat) / 15 dtk (WS tidak sehat)."""
        umur = time.time() - float(_POS_CACHE["ts"] or 0)
        batas = 60.0 if _ws_privat_sehat() else 15.0
        if not paksa and not _POS_CACHE["kotor"] and _POS_CACHE["data"] is not None and umur < batas:
            return dict(_POS_CACHE["data"])
        _POS_CACHE["kotor"] = False
        r = self._exchange().privateGetV5PositionList({"category": "linear", "settleCoin": "USDT", "limit": 200})
        out = {}
        for p in (r.get("result") or {}).get("list") or []:
            sz = float(p.get("size") or 0)
            if sz <= 0:
                continue
            sym = str(p.get("symbol") or "")
            pair = (sym[:-4] + "/USDT") if sym.endswith("USDT") else sym
            out[pair] = {"qty": sz, "avg": float(p.get("avgPrice") or 0), "side": str(p.get("side") or "").lower(),
                         "sl": float(p.get("stopLoss") or 0), "leverage": float(p.get("leverage") or 0), "liq": float(p.get("liqPrice") or 0)}
        _POS_CACHE.update(ts=time.time(), data=dict(out))
        return out

    def pnl_tertutup(self, pair: str, sejak_ts: float) -> dict | None:
        """Gabungan catatan closed-pnl Bybit untuk pair sejak waktu tertentu: {exit, pnl (bersih fee), qty, entry}."""
        sym = simbol_linear(pair).split("/")[0] + "USDT"
        r = self._exchange().privateGetV5PositionClosedPnl({"category": "linear", "symbol": sym, "startTime": int(sejak_ts * 1000), "limit": 50})
        rows = [x for x in (r.get("result") or {}).get("list") or [] if int(x.get("updatedTime") or x.get("createdTime") or 0) >= sejak_ts * 1000]
        if not rows:
            return None
        q = sum(float(x.get("closedSize") or 0) for x in rows)
        if q <= 0:
            return None
        return {"qty": q, "pnl": sum(float(x.get("closedPnl") or 0) for x in rows),
                "exit": sum(float(x.get("avgExitPrice") or 0) * float(x.get("closedSize") or 0) for x in rows) / q,
                "entry": sum(float(x.get("avgEntryPrice") or 0) * float(x.get("closedSize") or 0) for x in rows) / q}

    def posisi(self, pair: str) -> dict | None:
        self._cek_izin()
        sym = simbol_linear(pair)
        for p in self._exchange().fetch_positions([sym]) or []:
            if str(p.get("side")).lower() == "short" and float(p.get("contracts") or 0) > 0:
                return p
        return None

    def funding_rate(self, pair: str) -> float | None:
        try:
            r = self._exchange().fetch_funding_rate(simbol_linear(pair))
            return float(r.get("fundingRate"))
        except Exception:                                              # noqa: BLE001
            return None
