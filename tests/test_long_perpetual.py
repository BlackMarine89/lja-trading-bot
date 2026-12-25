"""Long lewat perpetual linear + leverage latihan (5 Nov 2026). Bursa palsu: tidak ada order sungguhan."""
import types

import pytest

import execution as ex
from core.exchange import bybit_linear_short as bls
from core.short import shortlib


@pytest.fixture(autouse=True)
def _jangan_tulis_data_bot(monkeypatch, tmp_path):
    """Adopsi menulis live_positions.json & status rekonsiliasi; tes tidak boleh menimpa berkas bot yang sedang jalan."""
    from core.exchange import bybit_rekonsiliasi
    from core.persistence import live_positions_persistence
    monkeypatch.setattr(bybit_rekonsiliasi, "BERKAS", tmp_path / "rekonsiliasi_status.json")
    monkeypatch.setattr(live_positions_persistence, "persist_open_positions_from_engine", lambda *a, **k: True)


class BursaPalsu:
    def __init__(self):
        self.markets = {"UNI/USDT:USDT": {"info": {"leverageFilter": {"maxLeverage": "75"}, "lotSizeFilter": {"maxMktOrderQty": "0"}}}}
        self.order, self.lev, self.sl, self.posisi = [], [], [], []

    def amount_to_precision(self, sym, q):
        return str(round(q, 3))

    def price_to_precision(self, sym, p):
        return str(p)

    def set_margin_mode(self, *a):
        pass

    def set_leverage(self, lev, sym):
        self.lev.append(lev)

    def create_order(self, sym, tipe, sisi, qty, harga, prm):
        self.order.append((sisi, qty, prm))
        self.posisi = [{"size": str(qty), "symbol": "UNIUSDT", "avgPrice": "7.0", "side": "Buy", "stopLoss": "6.7", "leverage": str(self.lev[-1] if self.lev else 1), "liqPrice": "4.8"}]
        return {"id": "o1"}

    def privateGetV5PositionList(self, q):
        return {"result": {"list": self.posisi}}

    def privateGetV5PositionClosedPnl(self, q):
        return {"result": {"list": []}}

    def privatePostV5PositionTradingStop(self, q):
        self.sl.append(q)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k, v in (("SHORT_LIVE_ENABLED", "1"), ("BYBIT_LINEAR_CONFIRMED", "1"), ("LONG_VENUE", "linear"), ("BYBIT_DEMO", "1"), ("LEVERAGE_TARGET", "3")):
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("LIVE_UANG_ASLI", raising=False)
    bls._POS_CACHE.update(ts=0.0, data=None, kotor=True)
    monkeypatch.setattr(bls, "_ws_privat_sehat", lambda: False)
    monkeypatch.setattr(bls.time, "sleep", lambda s: None)


def test_leverage_berpagar(monkeypatch):
    assert shortlib.leverage_target(0.04, 75) == 3
    assert shortlib.leverage_target(0.04, 2) == 2                      # batas Bybit
    monkeypatch.setenv("LEVERAGE_TARGET", "20")
    assert shortlib.leverage_target(0.04) == 14                        # jarak likuidasi >= 1,5x SL
    assert shortlib.leverage_target(0.12) == 5
    monkeypatch.setenv("LIVE_UANG_ASLI", "1")
    assert shortlib.leverage_target(0.04, 75) == 1                     # uang asli: 1x
    monkeypatch.delenv("LIVE_UANG_ASLI")
    monkeypatch.setenv("BYBIT_DEMO", "0")
    assert shortlib.leverage_target(0.04, 75) == 1


def test_buka_tutup_long_arah_benar():
    b = BursaPalsu()
    ad = bls.BybitLinearShort(b)
    r = ad.buka_long("UNI/USDT", 700.0, 7.0, 6.7, 7.6)
    sisi, qty, prm = b.order[0]
    assert sisi == "buy" and prm["stopLoss"] == "6.7" and prm["reduceOnly"] is False and float(qty) == 100.0   # notional tidak dikali leverage
    assert b.lev[-1] == 3 and r["leverage"] == 3.0
    ad.tutup_long("UNI/USDT", 100.0)
    assert b.order[1][0] == "sell" and b.order[1][2]["reduceOnly"] is True
    with pytest.raises(ValueError):
        ad.buka_long("UNI/USDT", 700.0, 7.0, 7.2, 7.6)                 # SL di atas harga


def test_di_perpetual():
    assert shortlib.di_perpetual({"direction": "short"}) and shortlib.di_perpetual({"direction": "long", "venue": "linear"})
    assert not shortlib.di_perpetual({"direction": "long"})
    assert not shortlib.di_perpetual(types.SimpleNamespace(direction="long", venue=""))


def _mesin(b):
    return next(v for v in vars(ex).values() if isinstance(v, type) and "_adopsi_short_bursa" in vars(v)), types.SimpleNamespace(
        _adopsi_short_ts=0, _exchange=b, open_positions=[], current_btc_bias="NEUTRAL")


def test_adopsi_long_tanpa_sl_dipasang_sl(monkeypatch):
    b = BursaPalsu()
    b.posisi = [{"size": "19.9", "symbol": "UNIUSDT", "avgPrice": "7.0", "side": "Buy", "stopLoss": "", "leverage": "1", "liqPrice": "0"}]
    kls, m = _mesin(b)
    assert kls._adopsi_short_bursa(m) == 1
    p = m.open_positions[0]
    assert p.direction == "long" and p.venue == "linear" and p.stop_loss == pytest.approx(6.65) and p.take_profit == pytest.approx(7.7)
    assert b.sl and b.sl[0]["stopLoss"] == str(p.stop_loss)


def test_long_hilang_di_bursa_tertutup_dengan_tanda_benar(monkeypatch):
    b = BursaPalsu()
    kls, m = _mesin(b)
    p = ex.Position(id="a", pair="UNI/USDT", direction="long", entry_price=7.0, qty=10.0, real_qty=10.0, stop_loss=6.7, take_profit=7.6,
                    initial_take_profit=7.6, atr=0.1, strategy_name="HERMES", regime="X", btc_bias="NEUTRAL", position_type="live", registered=True)
    p.venue, p.hard_stop_loss, p.opened_at = "linear", 6.7, 1.0
    m._ticker_snapshot = lambda pr: {"last": 6.69}
    tangkap = {}
    m._selesaikan_short = lambda pos, px, pnl, alasan, oid: tangkap.update(px=px, pnl=pnl, alasan=alasan) or True
    monkeypatch.setattr(ex, "resolve_monitor_price", lambda pr, snap, pos: 6.69)
    assert kls._cek_short_live(m, p) is True
    assert tangkap["pnl"] == pytest.approx(-3.1) and tangkap["alasan"] == "STOP LOSS (bursa)"


def test_spot_mati_long_ke_perpetual(monkeypatch):
    kls, m = _mesin(BursaPalsu())
    m._open_short_live = lambda sig, arah="short": ("perp", arah)
    sig = types.SimpleNamespace(direction="long", pair="UNI/USDT")
    assert kls.open_position(m, sig) == ("perp", "long")
