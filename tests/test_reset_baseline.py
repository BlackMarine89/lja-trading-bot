import json
import os
import shutil
import time

from core.ops import paper_baseline
from scripts import reset_baseline_pnl as rb


def _siapkan(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "live").mkdir()
    trades = [{"trade_id": f"t{i}", "pair": "X/USDT", "pnl_quote": -10.0 + i, "closed_at": time.time() - 1000 + i} for i in range(5)]
    (d / "trades.jsonl").write_text("\n".join(json.dumps(t) for t in trades) + "\n")
    (d / "paper_wallet_state.json").write_text(json.dumps({"cash_quote": 5000, "realized_pnl": -600, "starting_balance": 10000}))
    (d / "paper_positions.json").write_text(json.dumps([{"pair": "A/USDT"}]))
    (d / "capital.json").write_text(json.dumps({"initial_capital": 10000, "last_known_equity": 9300, "peak_equity": 9500}))
    (d / "risk_state.json").write_text(json.dumps({"pair_consecutive_losses": {"X/USDT": 4}, "pair_session_locks": {"X/USDT": 1}, "consecutive_losses": 3}))
    (d / "equity_curve.csv").write_text("2026-10-08 10:00:00,9300,10000,-700\n")
    (d / "daily_summary.json").write_text("{}")
    return tmp_path


def test_reset_mempertahankan_riwayat_dan_mereset_hasil(tmp_path):
    repo = str(_siapkan(tmp_path))
    sebelum = open(os.path.join(repo, "data", "trades.jsonl")).read()
    r = rb.reset(repo, 10000.0)
    d = lambda n: json.load(open(os.path.join(repo, "data", n)))        # noqa: E731
    assert open(os.path.join(repo, "data", "trades.jsonl")).read() == sebelum          # riwayat trade utuh
    w = d("paper_wallet_state.json")
    assert w["cash_quote"] == 10000 and w["realized_pnl"] == 0
    assert json.load(open(os.path.join(repo, "data", "paper_positions.json"))) == []
    c = d("capital.json")
    assert c["last_known_equity"] == 10000 and c["peak_equity"] == 10000
    rs = d("risk_state.json")
    assert rs["pair_consecutive_losses"] == {} and rs["consecutive_losses"] == 0
    assert d("paper_baseline.json")["ts"] > 0
    assert os.path.getsize(os.path.join(repo, "data", "equity_curve.csv")) == 0
    assert any(f.startswith("equity_curve_sebelum_reset_") for f in os.listdir(os.path.join(repo, "data")))
    assert not os.path.exists(os.path.join(repo, "data", "daily_summary.json"))
    assert os.path.isfile(os.path.join(r["arsip"], "data__paper_wallet_state.json"))   # arsip ada & bisa dipulihkan


def test_reset_menolak_bila_bot_hidup(tmp_path):
    repo = str(_siapkan(tmp_path))
    json.dump({"updated_at": time.time(), "cycle": 1}, open(os.path.join(repo, "data", "live", "heartbeat.json"), "w"))
    assert rb._hidup(repo)[0] is True
    assert rb.main(["--repo", repo, "--lakukan"]) == 1
    assert json.load(open(os.path.join(repo, "data", "paper_wallet_state.json")))["cash_quote"] == 5000   # tidak diubah


def test_baseline_menyaring_penjumlahan_pnl(tmp_path, monkeypatch):
    monkeypatch.setattr(paper_baseline, "_PATH", str(tmp_path / "b.json"))
    t = {"closed_at": 1000.0}
    assert paper_baseline.sejak_baseline(t) is True                      # tanpa baseline: perilaku lama
    (tmp_path / "b.json").write_text(json.dumps({"ts": 2000.0}))
    assert paper_baseline.ts() == 2000.0
    assert paper_baseline.sejak_baseline(t) is False and paper_baseline.sejak_baseline({"closed_at": 3000.0}) is True


def test_reset_windows_arsip_lalu_kosongkan(tmp_path):
    from scripts import reset_windows_bot as rw
    d = tmp_path / "data"
    (d / "live").mkdir(parents=True)
    (d / "ops").mkdir()
    (tmp_path / "dist" / "LJATradingBot" / "_internal").mkdir(parents=True)
    (d / "trades.jsonl").write_text('{"pnl_quote": -5}\n{"pnl_quote": 3}\n')
    (d / "trade_history.csv").write_text("a,b\n1,2\n")
    (d / "live" / "closed_positions.json").write_text('[{"x": 1}]')
    (d / "live" / "trade_ledger.jsonl").write_text('{"x":1}\n')
    (d / "equity_curve.csv").write_text("t,9000,10000,-1000\n")
    (d / "paper_wallet_state.json").write_text(json.dumps({"cash_quote": 3000, "realized_pnl": -900, "starting_balance": 300}))
    (d / "paper_positions.json").write_text(json.dumps([{"pair": "A"}, {"pair": "B"}]))
    (d / "risk_state.json").write_text(json.dumps({"consecutive_losses": 3, "daily_pnl": -65.4, "drawdown_pct": -16.1, "sumber": "x"}))
    (tmp_path / "capital.json").write_text(json.dumps({"initial_capital": 9497, "peak_equity": 9513}))
    (tmp_path / "dist" / "LJATradingBot" / "_internal" / "capital.json").write_text(json.dumps({"initial_capital": 9497}))
    (tmp_path / "capital_accounting.json").write_text(json.dumps({"starting_capital": 9497}))
    (tmp_path / "capital_flow.csv").write_text("timestamp,type,delta_quote,equity_after,net_capital_after\nx,DEPOSIT,1,2,3\n")
    r = rw.reset(str(tmp_path), 10000.0)
    j = lambda p: json.load(open(tmp_path / p))                      # noqa: E731
    assert r["n_trade_diarsipkan"] == 2 and os.path.isfile(os.path.join(r["arsip"], "data__trades.jsonl"))
    assert open(d / "trades.jsonl").read() == "" and open(d / "equity_curve.csv").read() == ""
    assert j("data/live/closed_positions.json") == []
    assert j("data/paper_wallet_state.json")["cash_quote"] == 10000 and j("data/paper_positions.json") == []
    for p in ("capital.json", "dist/LJATradingBot/_internal/capital.json"):
        assert j(p)["initial_capital"] == 10000 and j(p)["peak_equity"] == 10000
    assert j("capital_accounting.json")["starting_capital"] == 10000
    assert open(tmp_path / "capital_flow.csv").read().count("\n") == 1                     # hanya header
    rs = j("data/risk_state.json")
    assert rs["consecutive_losses"] == 0 and rs["daily_pnl"] == 0 and rs["sumber"] == "x"
