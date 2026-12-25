"""Angka resmi Bybit saat posisi live ditutup (core/exchange/bybit_riwayat.py)."""
import time
from types import SimpleNamespace

import pytest

from core.exchange import bybit_riwayat as br


class Ex:
    def __init__(self, now):
        self.now = now

    def privateGetV5PositionClosedPnl(self, p):
        return {"result": {"list": [{"symbol": "AAVEUSDT", "orderId": "tutup1", "closedSize": "25.68", "avgEntryPrice": "151.11",
                                      "avgExitPrice": "147.54", "closedPnl": "87.4744", "openFee": "2.1343", "closeFee": "2.0839",
                                      "updatedTime": str(int(self.now * 1000))}]}}

    def privateGetV5AccountTransactionLog(self, p):
        return {"result": {"list": [{"symbol": "AAVEUSDT", "type": "SETTLEMENT", "change": "0.015",
                                      "transactionTime": str(int((self.now - 100) * 1000))}]}}

    def privateGetV5ExecutionList(self, p):
        ms = int(self.now * 1000)
        return {"result": {"list": [
            {"symbol": "INJUSDT", "side": "Buy", "orderId": "beli1", "execQty": "10", "execPrice": "8.0", "execFee": "0.01",
             "feeCurrency": "INJ", "execTime": str(ms - 3_600_000)},
            {"symbol": "INJUSDT", "side": "Sell", "orderId": "jual1", "execQty": "9.99", "execPrice": "8.5", "execFee": "0.0849",
             "feeCurrency": "USDT", "execTime": str(ms)}]}}


def test_short_closed_pnl_plus_funding():
    now = time.time()
    pos = SimpleNamespace(pair="AAVE/USDT", direction="short", opened_at=now - 3000)
    k = br.angka_penutupan(Ex(now), pos, "tutup1", tunggu=0)
    assert k["exit"] == pytest.approx(147.54) and k["fee"] == pytest.approx(4.2182)
    assert k["pnl"] == pytest.approx(87.4744 + 0.015)                    # closed-pnl Bybit + funding selama posisi terbuka
    br.terapkan_ke_posisi(pos, k)
    assert pos.pnl_bursa == pytest.approx(87.4894) and pos.exit_price == pytest.approx(147.54)


def test_long_eksekusi_fee_koin_dasar_dinilai_usdt():
    now = time.time()
    pos = SimpleNamespace(pair="INJ/USDT", direction="long", opened_at=now - 3600)
    k = br.angka_penutupan(Ex(now), pos, "jual1", tunggu=0)
    fee_beli = 0.01 * 8.0 * (9.99 / 10)                                # fee beli dalam INJ -> USDT, porsi qty yang dijual
    assert k["pnl"] == pytest.approx(9.99 * (8.5 - 8.0) - 0.0849 - fee_beli)
    assert k["entry"] == pytest.approx(8.0) and k["exit"] == pytest.approx(8.5)


def test_tidak_ditemukan_none():
    now = time.time()
    pos = SimpleNamespace(pair="XYZ/USDT", direction="short", opened_at=now - 100)
    assert br.angka_penutupan(Ex(now), pos, "tidak_ada", tunggu=0) is None


def test_audit_cocok_dan_selisih(monkeypatch, tmp_path):
    from core.exchange import bybit_audit as au
    now = time.time()

    class ExA(Ex):
        def privateGetV5AccountTransactionLog(self, p):
            if p.get("type") == "SETTLEMENT":
                return super().privateGetV5AccountTransactionLog(p)
            return {"result": {"list": [
                {"type": "TRADE", "category": "linear", "currency": "USDT", "fee": "2.0839", "change": "89.5937",
                 "transactionTime": str(int(now * 1000)), "orderId": "tutup1"},
                {"type": "SETTLEMENT", "category": "linear", "currency": "USDT", "fee": "0", "change": "0.015",
                 "transactionTime": str(int((now - 100) * 1000)), "orderId": ""}]}}

        def fetch_balance(self):
            return {"info": {"result": {"list": [{"totalEquity": "1000"}]}}}

        def privateGetV5ExecutionList(self, p):                        # tanpa trade spot di sini
            return {"result": {"list": []}}

    trade = {"pair": "AAVE/USDT", "direction": "short", "order_id": "tutup1", "trade_id": "t1", "trading_mode": "live",
             "opened_at": now - 3000, "closed_at": now - 1, "pnl_quote": 87.4894, "pnl_basis": "bybit"}
    monkeypatch.setattr(br, "_baca_trades", lambda: [trade])
    monkeypatch.setattr(br, "_sejak", lambda: 0.0)
    monkeypatch.setattr(au, "KURVA", tmp_path / "tidak_ada.csv")
    monkeypatch.setattr("core.ops.paper_baseline.ts", lambda: 0.0)
    r = au.susun(ExA(now), 24.0, akhir=now)
    assert r["cocok"] and r["selisih_total"] == pytest.approx(0.0) and r["bybit"]["funding"] == pytest.approx(0.015)
    trade["pnl_quote"] = -94.09                                          # catatan bot salah -> selisih terdeteksi
    r = au.susun(ExA(now), 24.0, akhir=now)
    assert not r["cocok"] and r["selisih"][0]["pair"] == "AAVE/USDT" and "ADA SELISIH" in au.teks(r)


def test_long_perpetual_tanpa_venue_dikenali_dari_closed_pnl():
    """Catatan trades.jsonl tidak memuat venue: long perpetual tetap harus ketemu lewat order penutupnya."""
    from core.exchange.bybit_riwayat import _koreksi_untuk
    t = {"pair": "XRP/USDT", "order_id": "o1", "direction": "long", "opened_at": 100.0, "closed_at": 200.0}
    cp = {"o1": {"pair": "XRP/USDT", "ts": 200.0, "qty": 10.0, "entry": 1.3, "exit": 1.2, "fee": 0.1, "pnl": -1.1}}
    fund = [{"pair": "XRP/USDT", "ts": 150.0, "usdt": -0.2}]
    k = _koreksi_untuk(t, cp, {}, fund)
    assert k is not None and abs(k["pnl"] + 1.3) < 1e-9 and abs(k["funding"] + 0.2) < 1e-9
    assert _koreksi_untuk(dict(t, order_id="lain", closed_at=9999.0), cp, {}, fund) is None   # long spot: tetap jalur spot
