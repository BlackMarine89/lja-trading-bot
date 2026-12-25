"""
Endpoint umpan balik `hasil_saya` — 25 Sep 2026.

KENAPA ENDPOINT INI HARUS TERPISAH DARI `recent_trades`
════════════════════════════════════════════════════════════════════════
`recent_trades` mengembalikan `closed_positions.json` — trade JALUR
UTAMA (strategy=ASYM_GUARD). Kalau Hermes memakainya sebagai umpan
balik, ia menyesuaikan diri terhadap sebab-akibat yang tidak pernah ia
timbulkan.

Itu lebih buruk daripada tidak belajar: hasilnya tampak seperti
pembelajaran padahal kebisingan, dan tidak ada yang akan menyadarinya
karena grafiknya bergerak.

Tes ini menjaga pemisahan itu tetap ada.
"""

from __future__ import annotations

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dashboard import hermes_api as H  # noqa: E402


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "data" / "experiments").mkdir(parents=True)
    (tmp_path / "data" / "live").mkdir(parents=True)
    monkeypatch.setattr(H, "_REPO", str(tmp_path), raising=False)
    monkeypatch.setattr(H, "_p", lambda *a: os.path.join(str(tmp_path), *a))
    return tmp_path


def _tulis(repo, rows, nama="hermes_brain_trades.jsonl"):
    p = repo / "data" / "experiments" / nama
    with open(p, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r) + "\n")


def _t(pair, pct, conf=0.6, cid=None, ts=1.0):
    return {"pair": pair, "pnl_pct": pct, "confidence": conf,
            "candidate_id": cid or f"{pair}-{ts}", "ts": ts,
            "reason": "TARGET" if pct > 0 else "STOP", "hold_s": 600}


# ══ pemisahan sumber ════════════════════════════════════════════════
def test_terdaftar_sebagai_rute():
    assert "hasil_saya" in H._ROUTES


def test_tidak_membaca_closed_positions(repo):
    """
    Umpan palsu: kalau ada yang memindahkan sumbernya ke jalur utama,
    tes ini gagal.
    """
    (repo / "data" / "live" / "closed_positions.json").write_text(
        json.dumps({"closed_positions": [{"pnl_pct": 999.0, "pair": "PALSU/USDT"}]}),
        encoding="utf-8",
    )
    _tulis(repo, [_t("ZRO/USDT", 5.0)])
    r = H._hasil_saya()
    assert r["count"] == 1
    assert all(p["pair"] != "PALSU/USDT" for p in r["per_pair_terburuk_dulu"])


def test_kosong_tidak_meledak(repo):
    r = H._hasil_saya()
    assert r["count"] == 0 and "catatan" in r


# ══ perhitungan ═════════════════════════════════════════════════════
def test_ringkasan_benar(repo):
    _tulis(repo, [_t("A/USDT", 6.0, ts=1), _t("B/USDT", -3.0, ts=2),
                  _t("C/USDT", 6.0, ts=3), _t("D/USDT", -3.0, ts=4)])
    s = H._hasil_saya()["ringkasan"]
    assert s["menang"] == 2 and s["kalah"] == 2
    assert s["win_rate_pct"] == 50.0
    assert s["profit_factor"] == pytest.approx(2.0)
    assert s["total_pct"] == pytest.approx(6.0)


def test_tanpa_kerugian_profit_factor_None(repo):
    """
    'Tak hingga' memberi kesan sistem sempurna; artinya cuma 'belum
    pernah rugi', dan itu sementara.
    """
    _tulis(repo, [_t("A/USDT", 5.0, ts=1), _t("B/USDT", 4.0, ts=2)])
    assert H._hasil_saya()["ringkasan"]["profit_factor"] is None


def test_pair_diurut_terburuk_dulu(repo):
    """Yang perlu diperhatikan Hermes muncul lebih dulu."""
    _tulis(repo, [_t("BAGUS/USDT", 6.0, ts=1), _t("BURUK/USDT", -3.0, ts=2)])
    ps = H._hasil_saya()["per_pair_terburuk_dulu"]
    assert ps[0]["pair"] == "BURUK/USDT"


def test_pengelompokan_keyakinan(repo):
    _tulis(repo, [
        _t("A/USDT", 6.0, conf=0.80, ts=1),
        _t("B/USDT", -3.0, conf=0.50, ts=2),
        _t("C/USDT", 6.0, conf=0.60, ts=3),
    ])
    pk = H._hasil_saya()["per_keyakinan"]
    assert "tinggi >=0,70" in pk and "rendah <0,55" in pk
    assert pk["tinggi >=0,70"]["n"] == 1


def test_dedupe_lintas_backup(repo):
    """Backup pra-reset memuat trade yang sama — jangan dihitung dua kali."""
    _tulis(repo, [_t("A/USDT", 5.0, cid="sama", ts=1)])
    _tulis(repo, [_t("A/USDT", 5.0, cid="sama", ts=1)],
           nama="hermes_brain_trades.jsonl.bak_reset_20260923_190800")
    assert H._hasil_saya()["count"] == 1


def test_baris_rusak_dilewati(repo):
    p = repo / "data" / "experiments" / "hermes_brain_trades.jsonl"
    p.write_text('{rusak\n' + json.dumps(_t("A/USDT", 5.0)) + "\n", encoding="utf-8")
    assert H._hasil_saya()["count"] == 1


def test_menyertakan_cara_membaca(repo):
    """
    Angka tanpa bingkai mudah disalahartikan LLM. Endpoint ini membawa
    penjelasannya sendiri.
    """
    _tulis(repo, [_t("A/USDT", 5.0)])
    assert H._hasil_saya()["cara_membaca"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
