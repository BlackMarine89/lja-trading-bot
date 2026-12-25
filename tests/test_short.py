"""Mode SHORT: akuntansi paper (margin + pnl), exit, ekuitas, gerbang biaya arah-sadar, kandidat short, penanda arah di prompt."""
import time

import pytest

import config
from core.short import shortlib as sl


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SHORT_MODE", "on")
    monkeypatch.setenv("SHORT_FUNDING_8H_PCT", "0.01")
    # tulis ke berkas nyata dimatikan
    import core.persistence.paper_wallet_state as pw
    monkeypatch.setattr(pw, "persist_paper_engine_balance", lambda e: None)
    import core.recovery.position_recovery as pr
    monkeypatch.setattr(pr, "remove_position_on_close", lambda *a, **k: None)
    monkeypatch.setattr(config, "PAPER_EXECUTION_COSTS_ENABLED", True, raising=False)
    import core.execution.paper_cost_model as pcm
    monkeypatch.setattr(pcm, "_slip_dari_orderbook", lambda pair, notional: None)       # tanpa jaringan


def _engine(monkeypatch, price):
    import execution
    from execution import PaperExecutionEngine
    e = PaperExecutionEngine()
    e._balance = 10000.0
    harga = {"p": price}
    monkeypatch.setattr(e, "_ticker_snapshot", lambda pair: {"last": harga["p"], "bid": harga["p"], "ask": harga["p"]})
    monkeypatch.setattr(execution, "resolve_monitor_price", lambda pair, snap, pos=None: harga["p"])
    return e, harga


def _buka(e, arah, harga, qty, sl_frac, tp_frac):
    from execution import Position
    stop, tp = sl.level(harga, sl_frac, tp_frac, arah == "short")
    p = Position(id="t1", pair="X/USDT", direction=arah, entry_price=harga, qty=qty, real_qty=qty, stop_loss=stop, take_profit=tp, atr=harga * sl_frac,
                 opened_at=time.time() - 3600, position_type="paper", strategy_name="HERMES")
    p.hard_stop_loss = stop
    e._balance -= harga * qty                                          # sama seperti main.py: margin/biaya dikunci dari kas
    e.open_positions.append(p)
    return p


def test_level_dan_nilai_posisi():
    assert sl.level(100, 0.05, 0.1, True) == pytest.approx((105.0, 90.0))
    assert sl.level(100, 0.05, 0.1, False) == pytest.approx((95.0, 110.0))
    assert sl.nilai_posisi(100, 10, 90, True) == 1100.0              # margin 1000 + untung 100
    assert sl.nilai_posisi(100, 10, 110, True) == 900.0
    assert sl.nilai_posisi(100, 10, 110, False) == 1100.0
    assert sl.ret_signed(100, 90, True) == pytest.approx(0.1) and sl.ret_signed(100, 90, False) == pytest.approx(-0.1)


def test_ekuitas_konsisten_untuk_short(monkeypatch):
    e, h = _engine(monkeypatch, 100.0)
    _buka(e, "short", 100.0, 10.0, 0.05, 0.10)
    assert e.paper_total_equity() == pytest.approx(10000.0)            # tepat saat entry: ekuitas tidak berubah
    h["p"] = 90.0
    assert e.paper_total_equity() == pytest.approx(10100.0)            # untung belum terealisasi +100
    h["p"] = 105.0
    assert e.paper_total_equity() == pytest.approx(9950.0)


def test_short_untung_ditutup_perintah_hermes_dan_kas_konsisten(monkeypatch):
    e, h = _engine(monkeypatch, 100.0)
    p = _buka(e, "short", 100.0, 10.0, 0.05, 0.20)
    h["p"] = 96.0
    e._hermes_exits = {"X/USDT"}
    monkeypatch.setattr("core.brain.hold_duration.should_allow_exit", lambda *a, **k: {"allow_exit": True, "style": "x", "reason": ""}, raising=False)
    closed = e.check_positions()
    assert len(closed) == 1 and closed[0].exit_reason == "HERMES_EXIT"
    assert closed[0].pnl > 0 and closed[0].pnl_pct == pytest.approx(4.0, abs=0.01)
    assert e.open_positions == []
    assert e._balance == pytest.approx(10000.0 + closed[0].pnl, abs=1e-3)   # kas akhir = modal awal + pnl bersih (margin kembali)


def test_short_hard_stop_dan_rugi(monkeypatch):
    e, h = _engine(monkeypatch, 100.0)
    _buka(e, "short", 100.0, 10.0, 0.05, 0.10)
    h["p"] = 105.5                                                      # menembus stop 105
    closed = e.check_positions()
    assert closed and closed[0].exit_reason == "HARD STOP LOSS" and closed[0].pnl < -50.0
    assert e._balance == pytest.approx(10000.0 + closed[0].pnl, abs=1e-3)


def test_short_target_dan_profit_floor(monkeypatch):
    e, h = _engine(monkeypatch, 100.0)
    _buka(e, "short", 100.0, 10.0, 0.05, 0.10)
    h["p"] = 89.9
    assert e.check_positions()[0].exit_reason == "TAKE PROFIT"
    e2, h2 = _engine(monkeypatch, 100.0)
    _buka(e2, "short", 100.0, 10.0, 0.05, 0.10)
    for k in ("TRAIL_ARM_FRAC_TARGET", "TRAIL_MIN_LOCK_PCT", "TRAIL_IMPAS_PCT", "SHORT_PROFIT_LOCK_ARM_PCT", "TRAIL_IMPAS_PICU_PCT",
              "TRAIL_IMPAS_KUNCI_PCT", "TRAIL_IMPAS_KEEP", "TRAIL_IMPAS_PICU_PCT_SHORT", "TRAIL_IMPAS_KUNCI_PCT_SHORT", "TRAIL_IMPAS_KEEP_SHORT"):
        monkeypatch.delenv(k, raising=False)                            # tidak bergantung .env (pengaman impas baru diuji di test_trailing_long)
    monkeypatch.setenv("TANGGA_MODE", "off")                            # uji ini khusus trailing; tangga keluar diuji terpisah
    h2["p"] = 97.6                                                      # puncak 2,4% dari target 10%: belum ada trailing (15 Okt: jangan potong jauh di bawah target)
    assert e2.check_positions() == []
    h2["p"] = 98.6
    assert e2.check_positions() == []
    h2["p"] = 94.0                                                      # puncak 6% >= arm (40% x 10% = 4%) -> lantai max(6% x keep, 2,3%)
    assert e2.check_positions() == []
    h2["p"] = 97.0                                                      # untung turun ke 3% <= lantai -> keluar, masih untung bersih
    c = e2.check_positions()
    assert c and c[0].exit_reason == "PROFIT FLOOR STOP" and c[0].pnl_pct > 0


def test_short_tidak_ditutup_salah_oleh_logika_long(monkeypatch):
    """Harga di bawah stop (kondisi 'stop kena' untuk long) tidak boleh menutup short yang sedang untung."""
    e, h = _engine(monkeypatch, 100.0)
    _buka(e, "short", 100.0, 10.0, 0.05, 0.30)
    h["p"] = 99.9
    assert e.check_positions() == []


def test_pajak_dan_funding_dibebankan(monkeypatch):
    from core.execution import paper_cost_model as pm
    b = pm.paper_close_economics(entry_mid=100, exit_mid=100, qty=10, pair="X/USDT", direction="short", hold_s=8 * 3600)
    assert b["funding_quote"] == pytest.approx(1000 * 0.0001, rel=0.05)
    assert b["pnl_quote"] < 0 and b["tax_base"] > 0


def test_gerbang_biaya_target_short_memakai_support():
    import pandas as pd
    from core.risk import cost_gate as cg
    lows = [100, 98, 95, 96, 99, 97, 94, 96, 98, 100, 99, 97, 96, 98, 100, 101, 99, 98, 100, 102, 101, 100]
    df = pd.DataFrame({"high": [x + 2 for x in lows], "low": lows, "close": [x + 1 for x in lows]})
    r = cg.hitung("X/USDT", 100.0, 3.0, df, None, "short")
    assert r["target_source"] in ("support", "atr")
    rl = cg.hitung("X/USDT", 100.0, 3.0, df, None, "long")
    assert rl["target_source"] in ("resistance", "atr")


def test_kandidat_short_ditambahkan_dan_ditandai(monkeypatch):
    from core.brain import orchestrator as o1
    rsi_peta = {"A/USDT": 55.0, "C/USDT": 78.0, "E/USDT": 80.0}
    monkeypatch.setattr(o1, "_calc_rsi_from_ohlcv", lambda p: rsi_peta.get(p, 50.0))
    mk = lambda pair, chg, rsi: {"pair": pair, "price": 1.0, "change_24h": chg, "rsi": rsi, "vol_ratio": 1.2, "atr_pct": 3.0}
    market = [mk("A/USDT", 3.0, 55.0), mk("B/USDT", -6.0, 40.0), mk("C/USDT", 9.0, 78.0), mk("D/USDT", -8.0, 20.0), mk("E/USDT", 45.0, 80.0)]
    r = o1.filter_shortlist_pairs(market, set(), "UNKNOWN")
    shorts = {m["pair"]: m for m in r if m.get("arah") == "short"}
    assert shorts["B/USDT"]["setup"] == "SHORT_BREAKDOWN" and shorts["C/USDT"]["setup"] == "SHORT_EXHAUSTION"
    assert "D/USDT" not in shorts                                       # RSI 20 = kapitulasi, bukan kandidat short
    assert [m["pair"] for m in r].count("B/USDT") == 1                  # satu pair hanya satu arah
    assert "E/USDT" not in shorts                                       # naik 45% > batas squeeze
    monkeypatch.setenv("SHORT_MODE", "off")
    assert not [m for m in o1.filter_shortlist_pairs(market, set(), "UNKNOWN") if m.get("arah") == "short"]


def test_penanda_arah_di_prompt_dan_jarak_sl():
    from core.brain import orchestrator_v2 as o2
    assert "ARAH=SHORT" in o2._baris_kandidat({"pair": "B/USDT", "arah": "short", "price": 1.0}, {})
    assert "ARAH=SHORT" not in o2._baris_kandidat({"pair": "B/USDT", "price": 1.0}, {})
    p = {"pair": "X/USDT", "direction": "short", "current_price": 100.0, "stop_loss": 105.0, "pnl_pct": 1.0}
    assert o2._jarak_sl(p) == "5.0%" and "SHORT" in o2._baris_posisi(p)
    from core.brain import v2_tier
    assert v2_tier._dsl_pct(p) == pytest.approx(5.0)


def test_simulasi_bayangan_short():
    from core.brain import v2_bayangan as vb
    ts = 1_000_000.0
    c = lambda i, o, h, l, cl: [int((ts + i * 900) * 1000), o, h, l, cl, 1]
    assert vb.simulasi([c(0, 100, 100, 100, 100), c(1, 100, 101, 96, 97)], ts, 4, 3, short=True)["exit"] == "tp"
    assert vb.simulasi([c(0, 100, 100, 100, 100), c(1, 100, 105, 99, 104)], ts, 4, 6, short=True)["exit"] == "sl"


def test_adaptor_live_menolak_tanpa_dua_kunci_dan_memeriksa_level(monkeypatch):
    from core.exchange.bybit_linear_short import BybitLinearShort, simbol_linear

    class Ex:
        def __init__(self): self.calls = []
        def set_margin_mode(self, *a): self.calls.append(("mm", a))
        def set_leverage(self, *a): self.calls.append(("lev", a))
        def amount_to_precision(self, s, q): return f"{q:.3f}"
        def price_to_precision(self, s, p): return f"{p:.4f}"
        def create_order(self, sym, tipe, sisi, qty, harga, params): self.calls.append(("order", sym, sisi, qty, params)); return {"id": "1", "average": 100.0}
        markets = {"ABC/USDT:USDT": {}}
        def privateGetV5PositionList(self, p):                             # posisi bursa setelah order (qty & harga rata-rata isi)
            return {"result": {"list": [{"symbol": "ABCUSDT", "size": "0.5", "avgPrice": "99.9", "side": "Sell", "stopLoss": "105"}]}}
        def privateGetV5PositionClosedPnl(self, p):
            return {"result": {"list": [{"closedSize": "0.5", "closedPnl": "2.0", "avgExitPrice": "96", "avgEntryPrice": "99.9",
                                          "updatedTime": str(10**13)}]}}
    ex = Ex()
    a = BybitLinearShort(ex)
    assert simbol_linear("ABC/USDT") == "ABC/USDT:USDT"
    monkeypatch.delenv("SHORT_LIVE_ENABLED", raising=False)
    monkeypatch.delenv("BYBIT_LINEAR_CONFIRMED", raising=False)            # tidak bergantung pada .env
    monkeypatch.delenv("SHORT_LIVE_TP_BURSA", raising=False)
    with pytest.raises(PermissionError):
        a.buka_short("ABC/USDT", 50, 100, 105, 90)
    monkeypatch.setenv("SHORT_LIVE_ENABLED", "1")
    with pytest.raises(PermissionError):                                  # butuh DUA kunci
        a.buka_short("ABC/USDT", 50, 100, 105, 90)
    monkeypatch.setenv("BYBIT_LINEAR_CONFIRMED", "1")
    with pytest.raises(ValueError):
        a.buka_short("ABC/USDT", 50, 100, 95, 90)                         # stop di bawah harga = salah untuk short
    r = a.buka_short("ABC/USDT", 50, 100, 105, 90)
    order = [c for c in ex.calls if c[0] == "order"][-1]
    assert order[2] == "sell" and order[4]["stopLoss"] == "105.0000" and "takeProfit" not in order[4] and order[4]["reduceOnly"] is False
    assert ("lev", (1, "ABC/USDT:USDT")) in ex.calls and r["qty"] == pytest.approx(0.5) and r["harga_isi"] == pytest.approx(99.9)
    monkeypatch.setenv("SHORT_LIVE_TP_BURSA", "1")                          # TP bursa hanya bila diminta (bawaan: TP/trailing dikelola bot)
    a.buka_short("ABC/USDT", 50, 100, 105, 90)
    assert [c for c in ex.calls if c[0] == "order"][-1][4]["takeProfit"] == "90.0000"
    t = a.tutup_short("ABC/USDT", 0.5)
    assert [c for c in ex.calls if c[0] == "order"][-1][4]["reduceOnly"] is True and t["pnl"] == pytest.approx(2.0) and t["harga_isi"] == pytest.approx(96)


def test_mesin_live_short_butuh_dua_kunci_lalu_ke_perpetual(monkeypatch):
    from execution import LiveExecutionEngine
    class S:  # sinyal minimal
        direction = "short"; pair = "X/USDT"; entry = 1.0
    e = LiveExecutionEngine.__new__(LiveExecutionEngine)
    e._exchange_ready = True
    monkeypatch.setenv("SHORT_LIVE_ENABLED", "1")
    monkeypatch.setenv("BYBIT_LINEAR_CONFIRMED", "0")
    assert e.open_position(S()) is None and e._last_open_position_detail == "reject:short_live_kunci_mati"
    monkeypatch.setenv("BYBIT_LINEAR_CONFIRMED", "1")
    dipanggil = []
    monkeypatch.setattr(LiveExecutionEngine, "_open_short_live", lambda self, sig: dipanggil.append(sig.pair) or "POS")
    assert e.open_position(S()) == "POS" and dipanggil == ["X/USDT"]      # dua kunci aktif -> jalur perpetual linear


def test_autopsi_short_dicerminkan():
    from core.brain import v2_autopsi as ap
    ts = 1_000_000.0
    c = lambda i, o, h, l, cl: [int((ts + i * 900) * 1000), o, h, l, cl, 1]
    # short masuk 100, harga turun ke 96 lalu pulih; keluar 99 (untung kecil)
    candles = [c(0, 100, 100.5, 99.5, 100), c(1, 100, 100.2, 96, 97), c(2, 97, 99.5, 96.5, 99), c(3, 99, 100.0, 98, 99.5)]
    t = {"pair": "X/USDT", "direction": "short", "entry_price": 100.0, "exit_price": 99.0, "opened_at": ts, "closed_at": ts + 2 * 900, "pnl_quote": 1.0,
         "pnl_pct": 1.0, "max_profit_pct": 0.04, "hold_minutes": 30, "sl_pct": 0.05, "tp_pct": 0.05}
    r = ap.analisis_trade(t, candles)
    assert r["metrik"]["puncak_hold_pct"] > 3.0                      # puncak untung short ~4% (harga turun ke 96) terbaca sebagai puncak positif


def test_pengalaman_membalik_return_untuk_keputusan_short(tmp_path, monkeypatch):
    import json
    import sqlite3
    from core.brain import v2_experience as vx
    db, runs, lab = tmp_path / "m.db", tmp_path / "runs.jsonl", tmp_path / "lab.json"
    c = sqlite3.connect(db)
    c.execute("""CREATE TABLE keputusan(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, run_id TEXT, fungsi TEXT, pair TEXT, aksi TEXT, keyakinan REAL, harga REAL, alasan TEXT, panel TEXT)""")
    c.execute("INSERT INTO keputusan(ts,run_id,fungsi,pair,aksi,harga,alasan,panel) VALUES(1000,'r1','entry','A/USDT','ENTRY',1.0,'x','{\"arah\": \"short\"}')")
    c.execute("INSERT INTO keputusan(ts,run_id,fungsi,pair,aksi,harga,alasan,panel) VALUES(1000,'r1','entry','B/USDT','ENTRY',1.0,'x',NULL)")
    c.commit(); c.close()
    runs.write_text(json.dumps({"run_id": "r1", "ts": 1000.0}) + "\n")
    lab.write_text(json.dumps({"1000|A/USDT": {"f4": -3.0}, "1000|B/USDT": {"f4": -3.0}}))
    monkeypatch.setattr(vx, "_paths", lambda: (str(runs), str(lab), str(db)))
    nilai, _ = vx._kumpulkan_nilai()
    hasil = {v["pair"]: v["hasil"] for v in nilai}
    assert hasil["A/USDT"] == "benar" and hasil["B/USDT"] == "salah"          # harga turun 3%: short benar, long salah


def test_penanda_long_short_di_telegram(monkeypatch):
    from core.ops import telegram_notifier as tg
    kirim = []
    monkeypatch.setattr(tg, "telegram_enabled", lambda: True)
    monkeypatch.setattr(tg, "send_telegram_message", lambda t, *a, **k: kirim.append(t) or True)
    tg.notify_trade_entry(pair="X/USDT", direction="short", entry_price=1.0, alloc_usdt=100)
    tg.notify_trade_entry(pair="Y/USDT", entry_price=1.0, alloc_usdt=100)
    tg.notify_trade_exit(pair="X/USDT", pnl_quote=1.0, direction="short")
    tg.notify_trade_exit(pair="Y/USDT", pnl_quote=-1.0)
    assert "ENTRY SHORT" in kirim[0] and "ENTRY LONG" in kirim[1] and "EXIT SHORT" in kirim[2] and "EXIT LONG" in kirim[3]


def test_tangga_keluar_jual_bertahap_dan_sisa_mewarisi_keadaan(monkeypatch):
    for k in ("TRAIL_ARM_FRAC_TARGET", "TRAIL_MIN_LOCK_PCT", "TRAIL_IMPAS_PCT", "SHORT_PROFIT_LOCK_ARM_PCT", "TANGGA_JUAL_1", "TANGGA_JUAL_2"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TANGGA_MODE", "on")
    e, h = _engine(monkeypatch, 100.0)
    p = _buka(e, "short", 100.0, 10.0, 0.05, 0.10)                     # target 10% -> tangga 1 di 3,5%, tangga 2 di 6,5%
    p.gaya = "INTRADAY"
    h["p"] = 96.0                                                      # untung 4%
    c = e.check_positions()
    assert c and c[0].exit_reason.startswith("TANGGA_PARTIAL_EXIT:30") and abs(c[0].qty - 3.0) < 1e-6
    sisa = [x for x in e.open_positions if x.pair == "X/USDT"]
    assert len(sisa) == 1 and abs(sisa[0].qty - 7.0) < 1e-6 and sisa[0].tangga == 1 and sisa[0].gaya == "INTRADAY"
    h["p"] = 93.0                                                      # untung 7% -> tangga 2: jual 43% dari sisa
    c = e.check_positions()
    assert c and c[0].exit_reason.startswith("TANGGA_PARTIAL_EXIT:43")
    sisa = [x for x in e.open_positions if x.pair == "X/USDT"]
    assert len(sisa) == 1 and sisa[0].tangga == 2 and abs(sisa[0].qty - 7.0 * 0.57) < 1e-6


def test_tangga_keluar_pnl_dan_kas_hanya_porsi_terjual(monkeypatch):
    for k in ("TRAIL_ARM_FRAC_TARGET", "TRAIL_MIN_LOCK_PCT", "TRAIL_IMPAS_PCT", "SHORT_PROFIT_LOCK_ARM_PCT", "TANGGA_JUAL_1", "TANGGA_JUAL_2"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TANGGA_MODE", "on")
    e, h = _engine(monkeypatch, 100.0)
    _buka(e, "short", 100.0, 10.0, 0.05, 0.10)
    h["p"] = 96.0                                                      # untung kotor 4% -> jual 30% (3 qty)
    c = e.check_positions()
    assert c and c[0].exit_reason.startswith("TANGGA_PARTIAL_EXIT:30")
    assert 0 < c[0].pnl < 3 * 4.0 + 1e-6                               # pnl hanya dari 3 qty (maks kotor 12), bukan 10 qty (40)
    sisa = [x for x in e.open_positions if x.pair == "X/USDT"][0]
    assert e._balance == pytest.approx(10000.0 - 100.0 * sisa.qty + c[0].pnl, abs=1e-3)   # margin sisa tetap terkunci


def test_batas_long_serentak(monkeypatch):
    from core.short import shortlib
    monkeypatch.delenv("LONG_MAX_POSITIONS", raising=False)
    assert shortlib.maks_posisi_long() == 99                    # tanpa setelan: tidak membatasi
    monkeypatch.setenv("LONG_MAX_POSITIONS", "5")
    assert shortlib.maks_posisi_long() == 5
    assert not shortlib.is_short({"direction": "long"}) and shortlib.is_short({"direction": "short"})
