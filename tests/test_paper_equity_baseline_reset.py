"""Paper equity baseline reset."""

import json
from pathlib import Path

import config
from core.persistence import paper_wallet_state as pws


def test_reset_paper_equity_baseline(tmp_path, monkeypatch):
    pos_path = tmp_path / "paper_positions.json"
    pos_path.write_text(
        json.dumps(
            [
                {
                    "pair": "BTC/USDT",
                    "qty": 0.01,
                    "entry_price": 100.0,
                }
            ]
        ),
        encoding="utf-8",
    )
    state_path = tmp_path / "paper_wallet_state.json"
    monkeypatch.setattr(pws, "_STATE_PATH", str(state_path))
    monkeypatch.setattr(pws, "_REPO", str(tmp_path))

    def fake_mtm(_path=None):
        return 500.0, 400.0

    monkeypatch.setattr(pws, "_open_mtm_from_paper_positions", fake_mtm)

    out = pws.reset_paper_equity_baseline(target_equity=20_000.0, target_realized_pnl=0.0)
    assert out["cash_quote"] == 19_500.0
    assert out["realized_pnl"] == 0.0

    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["realized_pnl"] == 0.0
    assert saved["starting_balance"] == 20_000.0
    assert saved["cash_quote"] == 19_500.0
