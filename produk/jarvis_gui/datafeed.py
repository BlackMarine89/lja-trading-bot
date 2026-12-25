"""
Pembaca state bot — sumber yang sama dengan dashboard HTML.

DISIPLIN YANG DIWARISI DARI AUDIT
════════════════════════════════════════════════════════════════════════
 1. SUMBER KEBENARAN PnL adalah `closed_positions.json` +
    `paper_wallet_state.json`, BUKAN `trade_history.json`.

    `trade_history.json` disaring untuk tampilan sehingga statistiknya
    bisa bias.

    Di produk yang dijual, angka yang terlalu bagus jauh lebih berbahaya
    daripada angka yang jelek — pembeli mengambil keputusan berdasarkan
    apa yang mereka lihat.

 2. None != 0.0. Data tidak tersedia ditampilkan sebagai "—", tidak
    pernah sebagai angka nol. Nol adalah pernyataan; tidak tahu bukan.

 3. Semua pembacaan gagal-diam. File bisa sedang ditulis bot saat kita
    membacanya; UI tidak boleh mati karena itu.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)


def _baca_json(p: Path) -> Any:
    try:
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        log.debug("gagal membaca %s", p, exc_info=True)
    return None


def _f(v: Any) -> float | None:
    """None kalau bukan angka. Jangan pernah mengarang 0.0."""
    try:
        if v is None:
            return None
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


@dataclass
class Ringkasan:
    berjalan: bool = False
    umur_heartbeat: float | None = None
    cycle: Any = None
    mode: str = "paper"
    ekuitas: float | None = None
    kas: float | None = None
    modal_awal: float | None = None
    posisi_terbuka: int = 0

    # Dihitung dari closed_positions — sumber kebenaran.
    trade_total: int = 0
    pnl_bersih: float | None = None
    win_rate: float | None = None
    profit_factor: float | None = None

    @property
    def pnl_pct(self) -> float | None:
        if self.pnl_bersih is None or not self.modal_awal:
            return None
        return self.pnl_bersih / self.modal_awal * 100.0


@dataclass
class Posisi:
    pair: str = ""
    qty: float | None = None
    entry: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    umur_jam: float | None = None
    exit_stack: str = ""


@dataclass
class Trade:
    waktu: float | None = None
    pair: str = ""
    pnl_quote: float | None = None
    pnl_pct: float | None = None
    exit_reason: str = ""
    hold_detik: float | None = None


@dataclass
class Snapshot:
    ringkasan: Ringkasan = field(default_factory=Ringkasan)
    posisi: list[Posisi] = field(default_factory=list)
    trade: list[Trade] = field(default_factory=list)


def akun_demo(repo: Path) -> bool:
    """Akun demo menurut pilihan di aplikasi (Ganti API Key); pemasangan lama memakai BYBIT_DEMO di .env."""
    try:
        from . import keystore
        j = keystore.jenis_aktif()
        if j:
            return j == "demo"
    except Exception:
        pass
    return str(baca_env(repo).get("BYBIT_DEMO", "0")).lower() in ("1", "true", "on", "yes")


def baca_env(repo: Path) -> dict[str, str]:
    """Nilai .env repo (tanpa kunci rahasia dipakai di sini: hanya LIVE_SEJAK_TS, BYBIT_DEMO, TRADING_MODE)."""
    out: dict[str, str] = {}
    try:
        for ln in (Path(repo) / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            ln = ln.strip()
            if ln and not ln.startswith("#") and "=" in ln:
                k, v = ln.split("=", 1)
                if k.strip() in ("LIVE_SEJAK_TS", "BYBIT_DEMO", "TRADING_MODE"):
                    out[k.strip()] = v.split("#", 1)[0].strip().strip('"')
    except Exception:
        log.debug("gagal membaca .env", exc_info=True)
    return out


class DataFeed:
    """21 Okt 2026: mode LIVE membaca posisi live (live_positions.json), trade live (trades.jsonl, trading_mode=live sejak
    LIVE_SEJAK_TS, angka Bybit) dan PnL akuntansi bot (ekuitas Bybit - modal - setoran + penarikan) — sama dengan dashboard web.
    Mode paper tetap seperti semula."""

    def __init__(self, repo_dir: str | Path):
        self.repo = Path(repo_dir)

    def mode_live(self) -> bool:
        hb = _baca_json(self._heartbeat) or {}
        if hb.get("mode"):
            return str(hb.get("mode")).lower() == "live"
        rs = _baca_json(self._runtime) or {}
        return str(rs.get("mode") or "").lower() == "live"

    def _trade_live(self) -> list[dict]:
        env = baca_env(self.repo)
        try:
            sejak = float(env.get("LIVE_SEJAK_TS") or 0)
        except ValueError:
            sejak = 0.0
        out = []
        try:
            for ln in (self.repo / "data" / "trades.jsonl").read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                try:
                    t = json.loads(ln)
                except ValueError:
                    continue
                if (str(t.get("trading_mode") or "") == "live" and t.get("trade_outcome_class") != "system_failure"
                        and (_f(t.get("closed_at")) or 0) >= sejak):
                    out.append(t)
        except OSError:
            pass
        return out

    # ── jalur file ───────────────────────────────────────────────────
    @property
    def _runtime(self) -> Path:
        return self.repo / "data" / "live" / "runtime_state.json"

    @property
    def _heartbeat(self) -> Path:
        return self.repo / "data" / "live" / "heartbeat.json"

    @property
    def _closed(self) -> Path:
        return self.repo / "data" / "live" / "closed_positions.json"

    @property
    def _wallet(self) -> Path:
        return self.repo / "data" / "paper_wallet_state.json"

    @property
    def _posisi_paper(self) -> Path:
        return self.repo / "data" / "paper_positions.json"

    # ── pembacaan ────────────────────────────────────────────────────
    def snapshot(self, batas_trade: int = 200) -> Snapshot:
        snap = Snapshot()
        if self.mode_live():
            tl = self._trade_live()
            snap.ringkasan = self._ringkasan_live(tl)
            snap.posisi = self._posisi_live()
            snap.trade = self._trade_dari_live(tl, batas_trade)
            snap.ringkasan.posisi_terbuka = len(snap.posisi)
            return snap
        snap.ringkasan = self._ringkasan()
        snap.posisi = self._posisi()
        snap.trade = self._trade(batas_trade)
        snap.ringkasan.posisi_terbuka = len(snap.posisi)
        return snap

    def _ringkasan(self) -> Ringkasan:
        r = Ringkasan()
        hb = _baca_json(self._heartbeat) or {}
        rs = _baca_json(self._runtime) or {}
        w = _baca_json(self._wallet) or {}

        diperbarui = _f(hb.get("updated_at"))
        if diperbarui:
            r.umur_heartbeat = time.time() - diperbarui
            r.berjalan = r.umur_heartbeat < 300
        r.cycle = hb.get("cycle")
        r.ekuitas = _f(rs.get("equity_quote"))
        r.kas = _f(w.get("cash_quote"))
        r.modal_awal = _f(w.get("starting_balance"))

        # PnL dari closed_positions — SUMBER KEBENARAN, bukan trade_history.
        tutup = (_baca_json(self._closed) or {}).get("closed_positions") or []
        pnl = [x for x in (_f(p.get("pnl")) for p in tutup) if x is not None]
        if pnl:
            menang = [x for x in pnl if x > 0]
            kalah = [x for x in pnl if x < 0]
            r.trade_total = len(pnl)
            r.pnl_bersih = sum(pnl)
            r.win_rate = len(menang) / len(pnl) * 100.0
            if kalah:
                r.profit_factor = sum(menang) / abs(sum(kalah))
            # PF tanpa kerugian sengaja dibiarkan None, bukan "tak hingga".
            # Menampilkan inf ke pembeli memberi kesan sistem sempurna,
            # padahal artinya cuma "belum pernah rugi" — sementara.
        return r

    def _ringkasan_live(self, tl: list[dict]) -> Ringkasan:
        r = Ringkasan(mode="live")
        hb = _baca_json(self._heartbeat) or {}
        rs = _baca_json(self._runtime) or {}
        diperbarui = _f(hb.get("updated_at"))
        if diperbarui:
            r.umur_heartbeat = time.time() - diperbarui
            r.berjalan = r.umur_heartbeat < 300
        r.cycle = hb.get("cycle")
        r.ekuitas = _f(rs.get("equity_quote")) or _f(hb.get("equity_quote"))
        r.kas = _f(hb.get("cash_quote"))
        ca = _baca_json(self.repo / "data" / "capital_accounting.json") or {}
        modal = (_f(ca.get("starting_capital")) or 0.0) + (_f(ca.get("total_deposit")) or 0.0) - (_f(ca.get("total_withdrawal")) or 0.0)
        r.modal_awal = modal if modal > 0 else None
        r.pnl_bersih = _f(rs.get("trading_pnl_quote"))               # ekuitas Bybit - modal - setoran + penarikan (akuntansi bot)
        pnl = [x for x in (_f(t.get("pnl_quote") if t.get("pnl_quote") is not None else t.get("realized_pnl_quote")) for t in tl) if x is not None]
        if pnl:
            menang = [x for x in pnl if x > 0]
            kalah = [x for x in pnl if x < 0]
            r.trade_total = len(pnl)
            r.win_rate = len(menang) / len(pnl) * 100.0
            if kalah:
                r.profit_factor = sum(menang) / abs(sum(kalah))
        return r

    def _posisi_live(self) -> list[Posisi]:
        baris = _baca_json(self.repo / "data" / "live_positions.json")
        if isinstance(baris, dict):
            baris = baris.get("positions") or []
        if isinstance(baris, dict):
            baris = list(baris.values())
        keluar: list[Posisi] = []
        sekarang = time.time()
        for b in baris if isinstance(baris, list) else []:
            if not isinstance(b, dict):
                continue
            dibuka = _f(b.get("opened_at"))
            arah = str(b.get("direction") or "long").lower()
            keluar.append(Posisi(
                pair=str(b.get("pair") or "") + (" (SHORT)" if arah == "short" else ""),
                qty=_f(b.get("real_qty")) or _f(b.get("qty")),
                entry=_f(b.get("entry_price")),
                stop_loss=_f(b.get("stop_loss")),
                take_profit=_f(b.get("take_profit")),
                umur_jam=((sekarang - dibuka) / 3600.0) if dibuka else None,
                exit_stack=str(b.get("exit_stack") or ""),
            ))
        return keluar

    @staticmethod
    def _trade_dari_live(tl: list[dict], batas: int) -> list[Trade]:
        keluar = [Trade(
            waktu=_f(t.get("closed_at")),
            pair=str(t.get("pair") or "") + (" (SHORT)" if str(t.get("direction") or "") == "short" else ""),
            pnl_quote=_f(t.get("pnl_quote") if t.get("pnl_quote") is not None else t.get("realized_pnl_quote")),
            pnl_pct=_f(t.get("pnl_pct")),
            exit_reason=str(t.get("exit_reason") or ""),
            hold_detik=(_f(t.get("closed_at")) or 0) - (_f(t.get("opened_at")) or 0) or None,
        ) for t in tl[-max(1, batas):]]
        keluar.reverse()
        return keluar

    def _posisi(self) -> list[Posisi]:
        baris = _baca_json(self._posisi_paper)
        if not isinstance(baris, list):
            return []
        keluar: list[Posisi] = []
        sekarang = time.time()
        for b in baris:
            if not isinstance(b, dict):
                continue
            dibuka = _f(b.get("opened_at"))
            keluar.append(Posisi(
                pair=str(b.get("pair") or ""),
                qty=_f(b.get("qty")),
                entry=_f(b.get("entry_price")),
                stop_loss=_f(b.get("stop_loss")),
                take_profit=_f(b.get("take_profit")),
                umur_jam=((sekarang - dibuka) / 3600.0) if dibuka else None,
                exit_stack=str(b.get("exit_stack") or ""),
            ))
        return keluar

    def _trade(self, batas: int) -> list[Trade]:
        tutup = (_baca_json(self._closed) or {}).get("closed_positions") or []
        keluar: list[Trade] = []
        for p in tutup[-max(1, batas):]:
            if not isinstance(p, dict):
                continue
            keluar.append(Trade(
                waktu=_f(p.get("timestamp")),
                pair=str(p.get("pair") or ""),
                pnl_quote=_f(p.get("pnl")),
                pnl_pct=_f(p.get("pnl_pct")),
                exit_reason=str(p.get("exit_reason") or ""),
                hold_detik=_f(p.get("hold_seconds")),
            ))
        keluar.reverse()          # terbaru di atas
        return keluar


def fmt(v: float | None, satuan: str = "", desimal: int = 2) -> str:
    """Format angka untuk UI. None -> '—', BUKAN '0,00'."""
    if v is None:
        return "—"
    return f"{v:,.{desimal}f}{satuan}"
