"""Otak aturan dipensiunkan: bawaannya tidak boleh memengaruhi exit/watchlist/gate."""
import json

from core.brain import exits as X
from core.brain import source as S
from core.brain import watchlist as W


def _tulis(tmp_path, monkeypatch):
    f = tmp_path / "hermes_brain_decisions.jsonl"
    f.write_text(json.dumps({"pair": "ADA/USDT", "action": "enter", "confidence": 0.8,
                             "candidate_id": "hermes-1-adausdt"}) + "\n")
    monkeypatch.setattr(S, "_DECISIONS", str(f))
    S._cache.update(mtime=0.0, rows=[])


def test_bawaan_mati_baca_ekor_kosong(tmp_path, monkeypatch):
    monkeypatch.delenv("RULE_BRAIN_INPUT", raising=False)
    _tulis(tmp_path, monkeypatch)
    assert S._baca_ekor() == []
    assert S.keputusan_untuk("ADA/USDT") is None


def test_bawaan_mati_watchlist_dan_exit_netral(tmp_path, monkeypatch):
    monkeypatch.delenv("RULE_BRAIN_INPUT", raising=False)
    _tulis(tmp_path, monkeypatch)
    assert X.perintah_untuk("ADA/USDT") is None
    asli = ["BTC/USDT", "ETH/USDT"]
    assert W.sisipkan(list(asli))[0] == asli


def test_dinyalakan_eksplisit_membaca_lagi(tmp_path, monkeypatch):
    monkeypatch.setenv("RULE_BRAIN_INPUT", "1")
    _tulis(tmp_path, monkeypatch)
    assert len(S._baca_ekor()) == 1
