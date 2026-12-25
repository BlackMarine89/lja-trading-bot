"""Divisi Keuangan v3.1: Akuntan pasca-trade, laporan biaya, statistik bersih vs kotor.

- rincian(trade): fee beli/jual, slippage, spread, pajak, total biaya (USDT), cost_R, gross_R, net_R.
- proses_baru(): untuk tiap trade tertutup BERTANDA (cost_profile) yang belum diproses: rincian + satu pelajaran dari Akuntan (LLM) ke memori.
- laporan(): ringkasan harian (pajak, fee, slippage, biaya % ekuitas, WR/PF bersih vs kotor, statistik gerbang biaya) -> data/brain/v2_laporan_biaya.json.
Hanya MEMBACA trades.jsonl dan MENULIS berkas laporan/memori; tidak mengubah posisi atau parameter.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)
_REPO = Path(__file__).resolve().parents[2]
TRADES = Path(os.environ.get("V2_TRADES_PATH", str(_REPO / "data/trades.jsonl")))
STATE = Path(os.environ.get("V2_AKUNTAN_STATE", str(_REPO / "data/brain/v2_akuntan_state.json")))
LOG_AKUNTAN = Path(os.environ.get("V2_AKUNTAN_LOG", str(_REPO / "data/brain/v2_akuntan.jsonl")))
LAPORAN = Path(os.environ.get("V2_LAPORAN_BIAYA", str(_REPO / "data/brain/v2_laporan_biaya.json")))
GATE_LOG = Path(os.environ.get("COST_GATE_LOG", str(_REPO / "data/analytics/cost_gate_log.jsonl")))
PROFIL = "v3.1-cost-aware"


def _f(x, d=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def _baca_trades() -> list[dict]:
    out = []
    try:
        for ln in TRADES.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                out.append(json.loads(ln))
            except json.JSONDecodeError:
                continue
    except OSError:
        pass
    if not os.environ.get("V2_TRADES_PATH"):                           # jalur bawaan: laporan keuangan mulai dari baseline reset (trades.jsonl tetap utuh untuk belajar)
        try:
            from core.ops.paper_baseline import sejak_baseline
            out = [t for t in out if sejak_baseline(t)]
        except Exception:                                              # noqa: BLE001
            pass
    return out


def rincian(t: dict) -> dict:
    notional = _f(t.get("notional")) or (_f(t.get("entry_price")) * _f(t.get("qty")))
    fee_buy = _f(t.get("fee_entry_quote"))
    fee_sell = _f(t.get("fee_exit_quote"))
    slip = _f(t.get("slippage_cost_quote"))
    spread = _f(t.get("spread_cost_quote"))
    tax = _f(t.get("tax_paid_quote"))
    total = fee_buy + fee_sell + slip + spread + tax
    sl = _f(t.get("sl_pct"))
    sl = sl if sl < 1 else sl / 100.0                                # tersimpan sebagai pecahan (0,0951) atau persen
    risiko = notional * sl if sl > 0 else 0.0
    gross = _f(t.get("pnl_gross_quote"))
    net = _f(t.get("pnl_quote"))
    return {"trade_id": t.get("trade_id"), "pair": t.get("pair"), "exit_reason": t.get("exit_reason"), "notional": round(notional, 2),
            "fee_buy": round(fee_buy, 4), "fee_sell": round(fee_sell, 4), "slippage": round(slip, 4), "spread": round(spread, 4), "tax": round(tax, 4),
            "total_cost_usdt": round(total, 4), "cost_R": round(total / risiko, 3) if risiko else None,
            "gross_R": round(gross / risiko, 3) if risiko else None, "net_R": round(net / risiko, 3) if risiko else None,
            "pnl_gross": round(gross, 4), "pnl_net": round(net, 4)}


def _bertanda(t: dict) -> bool:
    return str(t.get("cost_profile") or "") == PROFIL


def _muat_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:                                                  # noqa: BLE001
        return {"done": []}


def _simpan(path: Path, data) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except Exception:                                                  # noqa: BLE001
        pass


def _stat(trades: list[dict], kunci: str) -> dict:
    v = [_f(t.get(kunci)) for t in trades]
    w = [x for x in v if x > 0]
    l = [x for x in v if x <= 0]
    return {"n": len(v), "win": len(w), "wr": round(100 * len(w) / len(v), 1) if v else None, "sum": round(sum(v), 2),
            "pf": round(sum(w) / abs(sum(l)), 2) if l and sum(l) else None}


def laporan(equity: float | None = None) -> dict:
    tr = [t for t in _baca_trades() if _bertanda(t)]
    hari = time.strftime("%Y-%m-%d")
    h = [t for t in tr if time.strftime("%Y-%m-%d", time.localtime(_f(t.get("closed_at")))) == hari]
    def jumlah(L, k):
        return round(sum(_f(t.get(k)) for t in L), 4)
    if equity is None:
        try:
            equity = _f(json.loads((_REPO / "data/paper_wallet_state.json").read_text()).get("cash_quote"), 10000.0)
        except Exception:                                              # noqa: BLE001
            equity = 10000.0
    rows = [rincian(t) for t in h]
    gate = {"lolos": 0, "ditolak": 0, "alasan": {}}
    try:
        t0 = time.time() - 86400
        for ln in GATE_LOG.read_text(encoding="utf-8").splitlines()[-4000:]:
            r = json.loads(ln)
            if r.get("ts", 0) < t0:
                continue
            gate["lolos" if r.get("lolos") else "ditolak"] += 1
            if not r.get("lolos"):
                gate["alasan"][r.get("alasan") or "?"] = gate["alasan"].get(r.get("alasan") or "?", 0) + 1
    except Exception:                                                  # noqa: BLE001
        pass
    total_biaya = sum(x["total_cost_usdt"] for x in rows)
    out = {"ts": time.time(), "tanggal": hari, "profil": PROFIL, "n_trade_bertanda_total": len(tr), "n_trade_hari_ini": len(h),
           "pajak": jumlah(h, "tax_paid_quote"), "fee": round(sum(x["fee_buy"] + x["fee_sell"] for x in rows), 4),
           "slippage": round(sum(x["slippage"] + x["spread"] for x in rows), 4), "total_biaya": round(total_biaya, 4),
           "biaya_pct_ekuitas": round(100 * total_biaya / equity, 3) if equity else None,
           "bersih": _stat(h, "pnl_quote"), "kotor": _stat(h, "pnl_gross_quote"),
           "bersih_total": _stat(tr, "pnl_quote"), "kotor_total": _stat(tr, "pnl_gross_quote"),
           "gerbang_24j": gate, "trade_terakhir": rows[-5:]}
    _simpan(LAPORAN, out)
    return out


def laporan_ringkas() -> dict:
    try:
        d = json.loads(LAPORAN.read_text(encoding="utf-8"))
        return {"n_trade_bertanda": d.get("n_trade_hari_ini", 0), "pajak": d.get("pajak", 0), "fee": d.get("fee", 0), "slippage": d.get("slippage", 0),
                "biaya_pct_ekuitas": d.get("biaya_pct_ekuitas") or 0.0}
    except Exception:                                                  # noqa: BLE001
        return {"n_trade_bertanda": 0}


async def _pelajaran(r: dict) -> str:
    """Satu pelajaran dari Akuntan (LLM). Kosong bila gagal."""
    try:
        import aiohttp
        from core.brain import orchestrator_v2 as o2
        if not o2.AKUNTAN:
            return ""
        asyncio_sem = asyncio.Semaphore(1)
        from core.brain import v2_office as _vo
        async with aiohttp.ClientSession() as s:
            if _vo.lokal_ringan_aktif():                                # tugas ringan: LLM lokal (hemat token); gagal -> cloud
                _r = await o2._call_local(s, os.environ.get("ORCH_V2_LOKAL_MODEL", "qwen3:8b").strip(),
                                          "RINCIAN TRADE (angka dari Python): " + json.dumps(r, ensure_ascii=False) +
                                          "\nTulis SATU pelajaran keuangan (maks 30 kata): seberapa besar biaya menggerus hasil dan apa yang harus diubah pada trade berikutnya. Jangan mengubah angka.",
                                          "Kamu Akuntan perusahaan trading. Jawab satu kalimat Indonesia, tanpa JSON.", 120, "rendah")
                if _r.get("ok"):
                    return " ".join(str(_r.get("response", "")).split())[:300]
            res = await o2._call_cloud(
                s, asyncio_sem, o2.AKUNTAN["name"],
                "RINCIAN TRADE (angka dari Python): " + json.dumps(r, ensure_ascii=False) +
                "\nTulis SATU pelajaran keuangan (maks 30 kata): seberapa besar biaya menggerus hasil dan apa yang harus diubah pada trade berikutnya. Jangan mengubah angka.",
                "Kamu Akuntan perusahaan trading. Jawab satu kalimat Indonesia, tanpa JSON.", 30)
        return " ".join(str(res.get("response", "")).split())[:300] if res.get("ok") else ""
    except Exception:                                                  # noqa: BLE001
        return ""


def proses_baru(maks: int = 3) -> int:
    """Akuntan memproses trade bertanda baru: rincian + pelajaran -> v2_akuntan.jsonl dan memori Akuntan/Ketua."""
    st = _muat_state()
    done = set(st.get("done", []))
    baru = [t for t in _baca_trades() if _bertanda(t) and str(t.get("trade_id")) not in done][:maks]
    n = 0
    for t in baru:
        r = rincian(t)
        r["pelajaran"] = asyncio.run(_pelajaran(r))
        r["ts"] = time.time()
        try:
            LOG_AKUNTAN.parent.mkdir(parents=True, exist_ok=True)
            with LOG_AKUNTAN.open("a", encoding="utf-8") as f:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        except OSError:
            pass
        try:
            from core.brain import v2_office
            teks = (f"Trade {r['pair']} ({r['exit_reason']}): biaya ${r['total_cost_usdt']:.2f} (pajak ${r['tax']:.2f}), gross {r['gross_R']}R -> net {r['net_R']}R. "
                    f"{r['pelajaran']}")
            v2_office.ingat("keuangan|deepseek-v4.1-flash", "pelajaran", teks, penting=5.0)
        except Exception:                                              # noqa: BLE001
            pass
        done.add(str(t.get("trade_id")))
        n += 1
    if n:
        st["done"] = sorted(done)[-2000:]
        _simpan(STATE, st)
    return n


def tick() -> list[str]:
    """Dipanggil scheduler kantor (tiap beberapa menit). Tidak melempar."""
    did = []
    try:
        if proses_baru():
            did.append("akuntan")
        laporan()
        did.append("laporan_biaya")
    except Exception:                                                  # noqa: BLE001
        log.debug("[KEUANGAN] tick gagal", exc_info=True)
    return did
