"""Bot cermin: arah dibalik, exit berbarengan, biaya sama, equity awal sama (core/brain/bot_cermin)."""
import json
import time

from core.brain import bot_cermin as bc


def test_cermin_membalik_untung_dan_membayar_biaya(tmp_path, monkeypatch):
    t = time.time() - 3600
    tr = tmp_path / "trades.jsonl"
    tr.write_text("\n".join(json.dumps(x) for x in [
        {"trading_mode": "live", "direction": "short", "pair": "A/USDT", "opened_at": t, "closed_at": t + 60, "entry_price": 100, "exit_price": 102,
         "notional": 1000, "pnl_gross_quote": -20.0, "fee_total_quote": 2.0, "pnl_quote": -22.0, "exit_reason": "TESIS BATAL"},
        {"trading_mode": "live", "direction": "long", "pair": "B/USDT", "opened_at": t, "closed_at": t + 120, "entry_price": 10, "exit_price": 11,
         "notional": 1000, "pnl_gross_quote": 100.0, "fee_total_quote": 2.0, "pnl_quote": 98.0},
        {"trading_mode": "paper", "direction": "long", "pair": "C/USDT", "opened_at": t, "closed_at": t + 5, "pnl_quote": 5}]))
    rt = tmp_path / "rt.json"
    rt.write_text(json.dumps({"equity_quote": 10076.0, "positions": []}))
    monkeypatch.setattr(bc, "TRADES", tr)
    monkeypatch.setattr(bc, "RUNTIME", rt)
    monkeypatch.setattr(bc, "POSISI", tmp_path / "tidak_ada.json")
    d = bc.laporan(t - 10)
    assert d["asli"]["n"] == d["cermin"]["n"] == 2
    a, b = d["riwayat"][1], d["riwayat"][0]                       # urut terbaru dulu
    assert a["arah_cermin"] == "long" and a["pnl_cermin"] == 18.0       # -(-20) - 2
    assert b["arah_cermin"] == "short" and b["pnl_cermin"] == -102.0    # -(100) - 2
    assert d["equity_awal"] == 10000.0 and d["cermin"]["equity"] == round(10000 + 18 - 102, 2)
