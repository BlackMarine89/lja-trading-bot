"""PnL trade paper = BERSIH model biaya penuh (selaras Telegram/dompet), bukan harga-keluar-dikurangi-fee."""
from types import SimpleNamespace as NS

from core.recovery.trade_memory import _paper_full_cost_pnl


def _pos(**kw):
    base = dict(pnl=6.2735, pnl_gross_quote=12.29, pnl_pct=1.37, fee_paid_quote=1.8122, fee_exit_quote=0.9102,
                total_execution_drag_quote=6.0125, pnl_net_paper=6.2735, pnl_gross_mid_net_paper=12.29, pnl_pct_mid_net_paper=1.37,
                fee_paid_net_paper=1.8122, fee_exit_net_paper=0.9102)
    base.update(kw)
    return NS(**base)


def test_memakai_pnl_bersih_mesin_dan_persen_bersih():
    r = _paper_full_cost_pnl(_pos(), 4.615, 195.0163, 0.95)
    pnl, gross, f_buy, f_sell, f_total, pct_net, pct_gross = r
    assert pnl == 6.2735 and gross == 12.29 and f_total == 1.8122
    assert abs(f_buy - 0.902) < 1e-3 and abs(pct_net - 0.697) < 0.01 and pct_gross == 1.37     # bersih ~0.70%, kotor 1.37%


def test_tidak_berlaku_tanpa_model_biaya_atau_qty_nol():
    assert _paper_full_cost_pnl(NS(pnl=5.0, total_execution_drag_quote=3.0), 4.6, 100, 1.0) is None          # tanpa salinan *_net_paper
    assert _paper_full_cost_pnl(_pos(), 4.6, 0, 1.0) is None
    assert _paper_full_cost_pnl(NS(), 4.6, 100, 1.0) is None


def test_telegram_menampilkan_bersih_kotor_dan_biaya(monkeypatch):
    from core.ops import telegram_notifier as tn
    sent = []
    monkeypatch.setattr(tn, "telegram_enabled", lambda: True)
    monkeypatch.setattr(tn, "send_telegram_message", lambda m, *a, **k: sent.append(m))
    tn.notify_trade_exit(pair="AR/USDT", pnl_quote=6.27, pnl_pct=0.70, result="win", exit_reason="PROFIT FLOOR STOP",
                         hold_minutes=143, peak_pct=1.52, gross_quote=12.29, gross_pct=1.37)
    t = sent[0]
    assert "PnL bersih: <b>+6.27 USDT</b> (+0.70%)" in t and "Kotor: +12.29 USDT (+1.37%)" in t and "Biaya: -6.02 USDT" in t


def test_tidak_terpengaruh_bila_pos_pnl_ditimpa_hitungan_fee_saja():
    """Regresi 7 Okt 2026: apply_fees_to_position menimpa pos.pnl/pos.fee_* sebelum record_trade -> catatan 9.94 vs mesin 8.38."""
    pos = _pos(pnl=9.94, pnl_gross_quote=11.5308, fee_exit_quote=0.5, pnl_net_paper=8.38, pnl_gross_mid_net_paper=12.89,
               fee_paid_net_paper=1.8129, fee_exit_net_paper=0.9, total_execution_drag_quote=4.5155, pnl_pct_mid_net_paper=1.43)
    pnl, gross, f_buy, f_sell, f_total, pct_net, pct_gross = _paper_full_cost_pnl(pos, 2.1849, 411.9, 1.4)
    assert pnl == 8.38 and gross == 12.89 and f_total == 1.8129 and f_sell == 0.9 and pct_gross == 1.43
    assert abs(pct_net - 8.38 / (2.1849 * 411.9) * 100) < 1e-9
