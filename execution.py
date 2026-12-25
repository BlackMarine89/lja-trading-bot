"""
execution.py — Trade Execution Engine  (PATCHED: Tuple Fix + Safety + Adaptive TP)
═══════════════════════════════════════════════════════════════════════════════════
PATCH LOG:
  [BUG-FIX]  check_positions(): tuple unpack guard — Position object vs (pos, meta) tuple
  [BUG-FIX]  sell execution: order-status reconciliation after timeout
             prevents ghost positions and duplicate sells
  [NEW]      adaptive_tp(): regime-aware TP — sideways 0.7-1.5%, trending 3-5%
  [NEW]      dynamic_trailing_stop(): activates above round-trip taker fees + regime buffer
             trail distance = ATR-based, not fixed
  [NEW]      Position Quality Score (PQS): multi-factor 0..1 hold quality; time is ~10%
             weight with adaptive relief (swing-appropriate exits)
  [NEW]      confidence-weighted position sizing
  [NEW]      execution reconciliation: timeout → poll orders → balance delta check
  [IMPROVE]  detailed logging: PQS factors, trail activation

ARCHITECTURE (live Bybit):
  • Single live buy path: LiveExecutionEngine.open_position → bybit_executor.bybit_limit_buy
  • Exchange is source of truth for fills; executor reconciles balance + order API
    before BuyResult(success=False).
  • Do not add a second live order path — extend bybit_executor only.
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import logging
import math
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional, TYPE_CHECKING

import config

if TYPE_CHECKING:
    from strategy import Signal

log = logging.getLogger(__name__)


def _taker_fee_model_pnl_quote(
    entry_price: float,
    exit_price: float,
    qty: float,
) -> tuple[float, float, float, float, float]:
    """
    Model gross quote PnL and taker fee debit (buy + sell legs on notional).

    Returns (gross_pnl, fee_buy_quote, fee_sell_quote, total_fee_quote, net_pnl_quote).
    """
    q = max(0.0, float(qty or 0.0))
    entry_value = float(entry_price) * q
    exit_value = float(exit_price) * q
    gross_pnl = exit_value - entry_value
    fee_buy = entry_value * float(getattr(config, "FEE_TAKER_BUY", 0.00075) or 0.0)
    fee_sell = exit_value * float(getattr(config, "FEE_TAKER_SELL", 0.00075) or 0.0)
    total_fee = fee_buy + fee_sell
    net_pnl = gross_pnl - total_fee
    return gross_pnl, fee_buy, fee_sell, total_fee, net_pnl


# ══════════════════════════════════════════════════════════════════════════════
# TREASURY / DEPLOYABLE QUOTE (live capital protection)
# ══════════════════════════════════════════════════════════════════════════════


def effective_entry_quote_pool(free_quote: float) -> float:
    """
    Quote cash deployable for new buys after reserve + deployment cap.

    deployable = min(max(free_quote - reserve, 0), free_quote * ratio_cap)
    """
    fr = max(0.0, float(free_quote or 0.0))
    reserve = max(0.0, float(getattr(config, "MIN_CASH_RESERVE_QUOTE", 0) or 0))
    # 22 Okt 2026 (Pemilik: "reserve otomatis dari saldo terakhir, entah hasil penarikan atau deposit"): cadangan = persen dari EKUITAS
    # akun terkini (saldo x harga pasar, data._bybit_ekuitas_pasar; tanpa itu kas bebas), bukan angka tetap. Angka tetap $1.000 dulu
    # membuat akun kecil tidak bisa entry. MIN_CASH_RESERVE_PCT (bawaan 1%); 0 = pakai MIN_CASH_RESERVE_QUOTE lama.
    try:
        _pct = float(os.environ.get("MIN_CASH_RESERVE_PCT", "0.01") or 0)
        if _pct > 0:
            _eq = 0.0
            try:
                import data as _dt
                if time.time() - float(_dt._EKUITAS_PASAR.get("ts") or 0) < 300:
                    _eq = float(_dt._EKUITAS_PASAR.get("nilai") or 0)
            except Exception:
                _eq = 0.0
            reserve = _pct * (_eq if _eq > 0 else fr)
    except (TypeError, ValueError):
        pass
    ratio = float(getattr(config, "MAX_CAPITAL_DEPLOYMENT_RATIO", 1.0) or 1.0)
    ratio = max(0.0, min(ratio, 1.0))
    after_reserve = max(0.0, fr - reserve)
    capped = fr * ratio
    return max(0.0, min(after_reserve, capped))


def treasury_entry_blocked(free_quote: float) -> tuple[bool, str]:
    """
    Global new-entry gate (live). If True, skip sizing / open_position entirely.

    Blocks when:
      - free quote below MIN_FREE_QUOTE_FOR_NEW_ENTRY, or
      - deployable pool cannot reach MIN_ORDER_VALUE_QUOTE.
    """
    fr = max(0.0, float(free_quote or 0.0))
    min_free = max(0.0, float(getattr(config, "MIN_FREE_QUOTE_FOR_NEW_ENTRY", 0) or 0))
    if min_free > 0 and fr < min_free:
        return True, f"free_quote={fr:,.0f} < MIN_FREE_QUOTE_FOR_NEW_ENTRY={min_free:,.0f}"
    pool = effective_entry_quote_pool(fr)
    min_notional = float(getattr(config, "MIN_ORDER_VALUE_QUOTE", 10_000))
    if pool < min_notional:
        return (
            True,
            f"deployable_pool={pool:,.0f} < MIN_ORDER_VALUE_QUOTE={min_notional:,.0f}",
        )
    return False, ""


def collect_entry_context(pair: str, engine: Any = None) -> dict:
    """Kumpulkan konteks berita/flow/rotasi SAAT ENTRY. Fail-safe: never raise.

    PATCH-4: sebelumnya informasi ini hanya ada di file terpisah
    (news_intelligence_state.json, capital_flow_history.jsonl,
    sector_rotation_events.jsonl) sehingga join ke trade sangat rapuh
    (berita: 26/2212 = 1.2%). Dengan menyimpannya di TradeRecord,
    30 hari test run menghasilkan data yang bisa langsung diuji.

    Konvensi: nilai tidak tersedia = None (bukan 0.0), dan
    news_source_ok menandai apakah minimal satu sumber terbaca.
    """
    out: dict = {
        "news_macro_level": "",
        "news_macro_score": None,
        "news_adjustment_pct": None,
        "news_sector_score": None,
        "news_institutional": None,
        "news_narrative": "",
        "flow_bias_at_entry": "",
        "rotation_strength": None,
        "news_source_ok": False,
    }
    any_ok = False

    # ── 2a. berita: macro/sector/institutional/narrative + adjustment ──
    try:
        from core.news_intelligence.news_cache import load_state as _ls

        st = {}
        if engine is not None:
            st = dict(getattr(engine, "_news_intelligence", {}) or {})
        if not st:
            st = dict(_ls() or {})
        if st:
            mac = st.get("macro_risk") or {}
            if isinstance(mac, dict) and mac:
                out["news_macro_level"] = str(mac.get("risk_level") or "")
                out["news_macro_score"] = float(mac.get("macro_risk_score"))
                any_ok = True
            ss = st.get("sector_scores") or {}
            if isinstance(ss, dict) and ss:
                try:
                    from core.news_intelligence.news_scoring import _pair_sector
                    _sec = _pair_sector(pair)
                except Exception:
                    _sec = ""
                if _sec:
                    _v = ss.get(_sec)
                    if _v is not None:
                        out["news_sector_score"] = float(_v)
                any_ok = True
            inst = st.get("institutional_flow") or {}
            if isinstance(inst, dict) and inst:
                _ip = inst.get("institutional_flow_score")
                if _ip is not None:
                    out["news_institutional"] = float(_ip)
                any_ok = True
            narr = st.get("narrative_momentum") or {}
            nars = narr.get("narratives") if isinstance(narr, dict) else None
            if isinstance(nars, dict) and nars:
                try:
                    from core.news_intelligence.news_scoring import _pair_sector
                    _sec2 = _pair_sector(pair)
                except Exception:
                    _sec2 = ""
                row = nars.get(_sec2) if _sec2 else None
                if isinstance(row, dict):
                    out["news_narrative"] = str(row.get("strength") or "")
                    any_ok = True
    except Exception:
        pass

    # ── 2b. kontribusi news ke edge (kalau base_score tersedia) ────────
    try:
        from core.news_intelligence.news_scoring import news_confidence_adjustment
        _base = float(getattr(engine, "_last_base_edge", 0.5) or 0.5)
        _adj, _det = news_confidence_adjustment(_base, pair=pair, engine=engine)
        if isinstance(_det, dict) and _det.get("enabled"):
            _ap = _det.get("adjustment_pct")
            if _ap is not None:
                out["news_adjustment_pct"] = float(_ap)
                any_ok = True
    except Exception:
        pass

    # ── 2c. capital flow: bias saat entry ──────────────────────────────
    try:
        from core.capital_flow.sector_flow import tick_capital_flow_intelligence
        cf = {}
        if engine is not None:
            cf = dict(getattr(engine, "_capital_flow", {}) or {})
        _fb = cf.get("flow_bias")
        if _fb is None:
            # fallback: baca record terakhir dari file history
            import json as _json
            from pathlib import Path as _P
            _fp = _P(__file__).resolve().parent / "data" / "ops" / "capital_flow_history.jsonl"
            if _fp.exists():
                with _fp.open("rb") as _f:
                    try:
                        _f.seek(-4096, 2)
                    except Exception:
                        _f.seek(0)
                    _lines = _f.read().decode("utf-8", "replace").strip().splitlines()
                for _l in reversed(_lines):
                    try:
                        _r = _json.loads(_l)
                    except Exception:
                        continue
                    _fb = _r.get("flow_bias")
                    if _fb:
                        break
        if _fb:
            out["flow_bias_at_entry"] = str(_fb)
            any_ok = True
    except Exception:
        pass

    # ── 2d. rotasi sektor: kekuatan terkuat ke sektor pair (12 jam) ────
    try:
        import json as _json2
        import time as _time2
        from pathlib import Path as _P2
        _sp = _P2(__file__).resolve().parent / "data" / "analytics" / "sector_rotation_events.jsonl"
        if _sp.exists():
            try:
                from core.news_intelligence.news_scoring import _pair_sector as _ps2
                _sec3 = _ps2(pair)
            except Exception:
                _sec3 = ""
            if _sec3:
                _cut = _time2.time() - 12 * 3600
                _best = -1.0
                with _sp.open("rb") as _f2:
                    try:
                        _f2.seek(-200_000, 2)
                    except Exception:
                        _f2.seek(0)
                    _tail = _f2.read().decode("utf-8", "replace").splitlines()
                for _l in _tail:
                    try:
                        _r = _json2.loads(_l)
                    except Exception:
                        continue
                    if float(_r.get("ts") or 0) < _cut:
                        continue
                    if str(_r.get("destination_sector") or "").strip().upper()                             == str(_sec3).strip().upper():
                        _v = float(_r.get("strength") or 0)
                        if _v > _best:
                            _best = _v
                if _best >= 0:
                    out["rotation_strength"] = _best
                    any_ok = True
    except Exception:
        pass

    out["news_source_ok"] = bool(any_ok)
    # ── PATCH M2 (Marcus #3c): CATAT crowding (psikologi pasar) ──
    # HANYA MENCATAT. Tidak mempengaruhi keputusan apa pun.
    try:
        from core.analysis.crowding import crowding_context as _cc
        out.update(_cc(pair))
    except Exception:
        out.setdefault("funding_at_entry", None)
        out.setdefault("crowding_label", "")
    return out


def is_benign_open_position_skip(detail: str) -> bool:
    """True when open/commit returned None for expected gates — not API/execution failure."""
    if not detail:
        return False
    d = str(detail).lower()
    return d.startswith(("treasury:", "skip:", "precheck:", "reject:"))


def is_treasury_skip_detail(detail: str) -> bool:
    """Backward-compatible alias for treasury/min-notional/reentry skip details."""
    return is_benign_open_position_skip(detail)


# ─────────────────────────────────────────────────────────────────────────
# POSITION DATACLASS
# ─────────────────────────────────────────────────────────────────────────

def tangga_keluar(pos, ret: float, entry: float, tp: float) -> float | None:
    """Tangga keluar (17 Okt 2026, arahan Pemilik: "setelah posisi win ... sedikit demi sedikit exit mendekati peak").

    Saat untung mencapai anak tangga, jual sebagian (persen dari qty SAAT INI) — penjualan terjadi ketika harga sedang membuat puncak baru,
    jadi untung diambil mendekati puncak; sisa posisi dijaga trailing yang makin rapat. Anak tangga (jarak target = |TP/entry - 1|):
      1) untung >= max(1,5%, arm gaya, 35% target) -> jual TANGGA_JUAL_1 (30%)
      2) untung >= max(tangga1 + 1%, 65% target)  -> jual TANGGA_JUAL_2 (43% dari sisa ~ 30% dari awal)
    Sisa ~40% berjalan sampai TP atau lantai trailing. Mengembalikan persen yang dijual atau None. TANGGA_MODE=off mematikan."""
    if os.environ.get("TANGGA_MODE", "on").lower() == "off":
        return None
    try:
        e = float(entry or 0)
        if e <= 0 or ret is None:
            return None
        target = abs(float(tp) / e - 1.0) if tp and float(tp) > 0 else 0.0
        arm = 0.025
        try:
            from core.brain import gaya_adaptif as _gal
            g = getattr(pos, "gaya", None)
            if g in _gal.PROFIL:
                arm = _gal.PROFIL[g]["lock_arm"] / 100.0
        except Exception:
            pass
        t1 = max(0.015, arm, 0.35 * target)
        t2 = max(t1 + 0.01, 0.65 * target)
        lvl = int(getattr(pos, "tangga", 0) or 0)
        if lvl == 0 and ret >= t1:
            pos.tangga = 1
            return float(os.environ.get("TANGGA_JUAL_1", "30") or 30)
        if lvl == 1 and ret >= t2:
            pos.tangga = 2
            return float(os.environ.get("TANGGA_JUAL_2", "43") or 43)
    except Exception:
        return None
    return None


def lantai_trailing(peak: float, entry: float, tp: float, gaya: str | None, arah: str = "long") -> float | None:
    """Lantai untung + tingkat KUNCI DINI (30 Okt 2026, keputusan Pemilik; scripts/uji_kunci_impas.py: puncak >= 0,3% -> kunci 0,15%).
    TRAIL_DINI_PICU_PCT (0 = mati) & TRAIL_DINI_KUNCI_PCT, boleh akhiran _SHORT."""
    b = _lantai_inti(peak, entry, tp, gaya, arah)
    try:
        _sfx = "_SHORT" if str(arah or "long").lower() == "short" else ""
        picu = float(os.environ.get("TRAIL_DINI_PICU_PCT" + _sfx) or os.environ.get("TRAIL_DINI_PICU_PCT") or 0) / 100.0
        if picu > 0 and peak is not None and float(entry or 0) > 0 and peak >= picu:
            kunci = float(os.environ.get("TRAIL_DINI_KUNCI_PCT" + _sfx) or os.environ.get("TRAIL_DINI_KUNCI_PCT") or 0) / 100.0
            return max(b, kunci) if b is not None else kunci
    except Exception:
        pass
    return b


def _lantai_inti(peak: float, entry: float, tp: float, gaya: str | None, arah: str = "long") -> float | None:
    """Lantai untung (fraksi dari entry) untuk trailing stop long/short, atau None bila belum aktif.

    15 Okt 2026 (keluhan Pemilik: trailing memotong jauh di bawah target).
    Dulu trailing aktif di 1,8-3,5% tanpa melihat jarak target dan lantai minimum 1,4% habis dimakan biaya putaran (~1,3%).
    Sekarang: (1) aktif bila puncak >= max(arm gaya, TRAIL_ARM_FRAC_TARGET x jarak target) [bawaan 40%]; lantai = max(puncak x keep, TRAIL_MIN_LOCK_PCT
    [bawaan 2,3% = biaya + 1% bersih]); (2) sebelum itu, bila puncak >= max(3%, 25% jarak target), lantai impas (1,5%: tidak berubah jadi rugi bersih)."""
    try:
        e = float(entry or 0)
        if e <= 0 or peak is None:
            return None
        target = abs(float(tp) / e - 1.0) if tp and float(tp) > 0 else 0.0
        arm, keep = 0.025, 0.55
        try:
            from core.brain import gaya_adaptif as _gal
            if gaya in _gal.PROFIL:
                arm, keep = _gal.PROFIL[gaya]["lock_arm"] / 100.0, _gal.PROFIL[gaya]["lock_keep"]
        except Exception:
            pass
        arm = max(arm, float(os.environ.get("TRAIL_ARM_FRAC_TARGET", "0.4") or 0.4) * target)
        min_lock = float(os.environ.get("TRAIL_MIN_LOCK_PCT", "2.3") or 2.3) / 100.0
        if peak >= arm:
            return max(peak * keep, min_lock)
        be = max(0.03, 0.25 * target)
        if peak >= be:
            return float(os.environ.get("TRAIL_IMPAS_PCT", "1.5") or 1.5) / 100.0
        _sfx = "_SHORT" if str(arah or "long").lower() == "short" else ""

        def _ev(nama: str, bawaan: str) -> float:
            v = os.environ.get(nama + _sfx) or os.environ.get(nama) or bawaan
            return float(v)
        picu = _ev("TRAIL_IMPAS_PICU_PCT", "2.0") / 100.0
        if picu > 0 and peak >= picu:
            kunci = _ev("TRAIL_IMPAS_KUNCI_PCT", "0.5") / 100.0
            return max(kunci, peak * _ev("TRAIL_IMPAS_KEEP", "0"))
        return None
    except Exception:
        return None


@dataclass
class Position:
    """Represents one open trade position."""
    id:              str
    pair:            str
    direction:       str          # "long"
    entry_price:     float
    qty:             float
    real_qty:        float        # actual exchange balance (full, un-buffered)
    stop_loss:       float
    take_profit:     float
    atr:             float
    # Layered exit (v3+) — stop_loss mirrors hard_stop_loss for legacy readers
    hard_stop_loss:  float = 0.0
    profit_floor:    float = 0.0
    breakeven_floor: float = 0.0
    consensus_floor: float = 0.0
    opened_at:       float        = field(default_factory=time.time)
    registered:      bool         = False

    # ── MODE TAG: "live" or "paper" — CRITICAL FOR ISOLATION ──────────
    # All subsystems filter by this field.
    # PAPER positions must never enter risk state, recovery, or live counters.
    position_type:   str          = "live"   # "live" | "paper"

    # Strategy metadata — stored at open, used at close
    strategy_name:   str          = ""
    signal_source:   str          = ""   # originating signal (CONSENSUS_CONT/TREND/…)
    asym_source_strategy: str     = ""   # preserved when strategy_name → ASYM_GUARD
    asym_guard_phase_at_entry: str = ""
    legacy_pre_asym: bool         = False
    exit_stack:      str          = ""
    signal_score:    int          = 0
    regime:          str          = ""
    final_score:     float        = 0.0
    btc_bias:        str          = "neutral"
    continuation_quality: float   = 0.0
    regime_strength: int          = 0
    vol_ratio:       float        = 1.0
    entry_reason:    str          = ""    # FIX-5: alasan entry dari LLM
    confidence:      float        = 0.0   # FIX-5: confidence dari LLM
    why_holding:     str          = ""    # FIX-5: alasan hold dari LLM

    # Runtime tracking
    peak_profit_pct: float        = 0.0    # highest unrealised return seen
    mfe_pct:         float        = 0.0    # max favorable excursion (experiment lock)
    # ── PATCH 38: MAE (max adverse excursion) — SEBELUMNYA TIDAK PERNAH DIISI.
    # trade_memory.py mendeklarasikan mae_pct, dan 4 modul membacanya
    # (trade_quality_memory, lose_lesson_engine, historical_memory_sanitizer,
    # trade_memory:1023) TAPI TIDAK ADA YANG MENULIS -> selalu 0.0.
    # Akibat terukur: lose_lesson_engine.py:79 'if mae > 0 and
    # (mae >= mfe*1.35)' SELALU FALSE -> mesin belajar-dari-rugi MATI.
    # Konvensi: 0.0 = belum bergerak negatif (sah), None = tidak diukur.
    mae_pct:         float | None = None   # paling dalam minus (fraksi)
    mae_price:       float        = 0.0    # harga saat titik terendah
    mae_ts:          float        = 0.0    # waktu titik terendah
    profit_watch_active: bool     = False  # armed once peak/current >= PROFIT_WATCH_TRIGGER
    trailing_active: bool         = False
    trailing_stop:   float        = 0.0    # dynamic trail level (quote)
    last_rebound_check: float     = 0.0
    rebound_score:   int          = 0
    exit_reason:     str          = ""

    # Outcome (filled at close)
    exit_price:      float        = 0.0
    pnl:             float        = 0.0
    closed_at:       float        = 0.0

    # Order tracking
    order_id:        str          = ""
    pending:         bool         = False

    # Provenance / recovery (portfolio sync)
    position_source:          str   = "managed_bot"
    holding_classification: str   = "managed_position"
    recovery_confidence:     float = 1.0
    recovered_at:            float = 0.0
    # Wallet / registry sync (orphan recovery — observability; does not imply closed-trade PnL)
    recovered:               bool   = False
    recovery_source:         str    = ""
    entry_inference:         str    = ""
    orphan_detected_ts:      float  = 0.0
    recovery_cycle:          int    = 0
    recovery_grace_until:    float  = 0.0
    market_revalidated:      bool   = False
    recovery_market_updates: int    = 0
    recovery_trail_deferred: bool   = False
    recovery_protected:      bool   = False
    recovery_state:          str    = ""
    recovery_failsafe_active: bool  = False
    validation_fail_reasons: list  = field(default_factory=list)
    recovery_suppressed_exit_count: int = 0

    # Recovery / safe handling (persisted via live_positions + position_runtime_state)
    safe_mode:                 bool   = False
    metadata_reconstructed:   bool   = False
    partial_tp_done:          bool   = False
    highest_price_seen:       float  = 0.0
    lowest_price_seen:        float  = 0.0
    initial_take_profit:      float  = 0.0  # TP at open (extension vs current TP)

    # PQS runtime (not persisted to JSON — in-memory only)
    last_pqs_state:  str   = ""
    last_pqs_score:  float = -1.0
    # ── PATCH 36: jejak PQS TERENDAH selama posisi ditahan.
    # PQS dipakai untuk MEMUTUS keluar (PQS_EXIT_THRESHOLD=0.1) dan
    # membuang (ROTASI victim <= 0.35). Tanpa jejak terendah, tidak
    # mungkin mengukur apakah ambang itu memotong posisi yang akan pulih.
    # -1.0 = belum pernah diukur (BEDA dari 0.0).
    pqs_min_seen:    float = -1.0
    pqs_min_state:   str   = ""
    pqs_n_samples:   int   = 0
    # PATCH 36: jejak rotasi (diisi live_position_rotation sebelum exit)
    rotation_reason:      str   = ""
    rotation_victim_pqs:  float = -1.0
    rotation_incoming:    float = -1.0
    rotation_hold_min:    float = -1.0
    rotation_unreal_pct:  float = -99.0
    # PATCH 44: gate mana yang mengizinkan entry (dibawa dari Signal).
    entry_gate:           str   = ""

    # Entry feature snapshot correlation (same-session learning; optional on disk)
    feature_snapshot_id: str = ""
    feature_payload: dict | None = None
    asset_class: str = ""
    strategy_type: str = ""
    trap_at_entry: float = 0.0
    exec_quality_at_entry: float = 0.0
    spread_at_entry: float = 0.0
    # ── FIX: entry-time indicator snapshot ──────────────────────────────
    # Signal carries these, but Position did not declare them, so the values
    # were dropped on the floor at open. record_trade() reads them via
    # getattr(pos, ..., 0), which silently produced 0.0 for every trade and
    # left the trade history with no RSI/ADX context to audit.
    rsi_at_entry: float = 0.0
    adx_at_entry: float = 0.0
    ml_confidence: float = 0.0
    # Decision-time audit scores (see strategy.Signal) — persisted so the
    # trade history can be segmented by decision quality, not just outcome.
    final_edge_score: float = 0.0
    calibrated_confidence: float = 0.0
    trap_probability: float = 0.0
    structure_score: float = 0.0
    memory_adjustment: float = 0.0
    direction_bias: str = ""
    # ── PATCH-4: konteks berita/flow/rotasi SAAT ENTRY ────────────────
    # Disimpan di sini supaya 30 hari test run bisa diuji tanpa join file.
    # ATURAN null vs 0.0: sumber tidak tersedia -> None; tersedia tapi nol -> 0.0.
    # news_source_ok menandai apakah sumbernya benar-benar terbaca.
    news_macro_level: str = ""
    news_macro_score: float = -1.0
    news_adjustment_pct: float = -1.0
    news_sector_score: float = -1.0
    news_institutional: float = -1.0
    news_narrative: str = ""
    flow_bias_at_entry: str = ""
    rotation_strength: float = -1.0
    # ── PATCH M3 (20 Sep 2026): wadah field M2 ──
    # collect_entry_context() menghasilkan funding_at_entry/crowding_label,
    # tapi Position tidak punya bidangnya -> Position(**ctx) melempar
    # TypeError dan entry GAGAL. Terukur: 2 dari 11 kunci ctx tidak ada.
    funding_at_entry: float | None = None
    crowding_label: str = ""
    # A5d: gaya trading + timeframe gate saat entry (sebelumnya tidak ada slot)
    strategy_name: str = ""
    entry_tf: str = ""
    news_source_ok: bool = False
    continuation_exhausted: bool = False

    @property
    def hold_minutes(self) -> float:
        return (time.time() - self.opened_at) / 60.0

    def ensure_exit_layers(self) -> None:
        """Init/sync layered stops after load or open."""
        from core.execution.exit_layers import migrate_legacy_stop_fields, set_hard_stop_loss

        if self.hard_stop_loss <= 0 and self.stop_loss > 0:
            migrate_legacy_stop_fields(self)
        elif self.hard_stop_loss > 0 and self.stop_loss != self.hard_stop_loss:
            self.stop_loss = self.hard_stop_loss
        elif self.hard_stop_loss <= 0 and self.stop_loss > 0:
            set_hard_stop_loss(self, self.stop_loss, source="open_init")

    @property
    def cost_quote(self) -> float:
        return self.entry_price * self.qty

    @property
    def cost_idr(self) -> float:
        """Deprecated alias for ``cost_quote``."""
        return self.cost_quote

    @property
    def is_live(self) -> bool:
        return self.position_type == "live"

    @property
    def is_paper(self) -> bool:
        return self.position_type == "paper"


# ─────────────────────────────────────────────────────────────────────────
# TUPLE UNPACK GUARD
# ─────────────────────────────────────────────────────────────────────────

def _unwrap_position(obj) -> Optional[Position]:
    """
    Defensive unpack: handles Position object OR (Position, metadata) tuple.

    Root cause of 'tuple object has no attribute pnl':
      Some code paths (e.g. check_positions, sell wrappers) started returning
      (position, metadata_dict) tuples. Downstream code expected Position directly.

    This guard handles both transparently so we never crash on .pnl, .entry_price, etc.
    Returns None if obj is genuinely not a Position (not just wrapped).
    """
    if obj is None:
        return None
    if isinstance(obj, Position):
        return obj
    if isinstance(obj, tuple):
        # (Position, ...) — take the first element
        if len(obj) >= 1 and isinstance(obj[0], Position):
            log.debug(f"[UNWRAP] tuple→Position unpacked (meta discarded)")
            return obj[0]
        log.warning(f"[UNWRAP] tuple received but first element is not Position: {type(obj[0])}")
        return None
    log.warning(f"[UNWRAP] unexpected type {type(obj)} — expected Position")
    return None


# ─────────────────────────────────────────────────────────────────────────
# ADAPTIVE TP  (regime-aware)
# ─────────────────────────────────────────────────────────────────────────

def adaptive_tp_pct(
    regime:      str,
    atr_pct:     float,    # decimal, e.g. 0.008 = 0.8%
    btc_bias:    str   = "neutral",
    adx:         float = 0.0,
    vol_ratio:   float = 1.0,
    entry_score: float = 0.0,
) -> float:
    """
    Returns TP as decimal fraction of entry price.

    Sideways/choppy market: 0.007 – 0.015 (0.7% – 1.5%)
    Trending market:        0.025 – 0.055 (2.5% – 5.5%)
    High volatility:        0.015 – 0.035 (1.5% – 3.5%)

    Adjusted by:
      - ATR (wider ATR = can afford wider TP)
      - BTC bias (bullish = +boost, bearish = -cut)
      - ADX (strong trend = wider TP)
      - vol_ratio (weak volume = tighter TP)
    """
    # Base TP by regime
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        base_tp = 0.030          # 3.0% base for trending
        if adx >= 30:
            base_tp = 0.045      # strong trend
        elif adx >= 22:
            base_tp = 0.035
    elif regime == "HIGH_VOLATILITY":
        base_tp = 0.020          # 2.0% for breakout regime
    elif regime == "SIDEWAYS":
        base_tp = 0.010          # 1.0% base for sideways/choppy
    else:
        base_tp = 0.012          # conservative unknown

    # ATR adjustment: TP = max(base, 1.2 × ATR) capped at ceiling
    atr_based = atr_pct * 1.2
    tp = max(base_tp, atr_based)

    # Ceiling by regime to prevent unreachable targets
    if regime in ("TRENDING", "TRENDING_VOLATILE"):
        tp = min(tp, float(getattr(config, "MAJOR_MAX_TP_PCT", 0.20) or 0.20))   # PERBAIKAN-U: hardcode 0,055 -> ikut config
    elif regime == "SIDEWAYS":
        tp = min(tp, 0.015)       # hard ceiling for sideways
    else:
        tp = min(tp, 0.035)

    # BTC bias modifier
    if btc_bias == "bullish":
        tp *= 1.10
    elif btc_bias == "bearish":
        tp *= 0.85

    # Volume penalty: weak volume = tighter TP (less likely to reach target)
    if vol_ratio < 0.7:
        tp *= 0.85

    # Score quality boost: high-confidence entry can aim higher
    if entry_score >= 0.70:
        tp *= 1.05

    # Hard floor: must clear minimum net TP (fees + margin)
    tp = max(tp, float(getattr(config, "MIN_NET_TP_PCT", 0.008) or 0.008))

    return round(tp, 4)


# ─────────────────────────────────────────────────────────────────────────
# MONITOR PRICE + PROFIT LOCK
# ─────────────────────────────────────────────────────────────────────────

def _fmt_price(px: float) -> str:
    """Human-readable price for logs (USDT sub-dollar precision)."""
    v = float(px or 0)
    if v <= 0:
        return "0"
    if v < 1.0:
        return f"{v:.6f}"
    return f"{v:.2f}"


def _profit_lock_params() -> tuple[bool, float, float]:
    enabled = bool(getattr(config, "ENABLE_PROFIT_LOCK", True))
    trigger = float(getattr(config, "PROFIT_LOCK_TRIGGER", 0.012) or 0.012)
    retrace = float(getattr(config, "PROFIT_LOCK_RETRACE", 0.004) or 0.004)
    return enabled, trigger, retrace


def _is_consensus_cont(pos: Position) -> bool:
    return str(getattr(pos, "strategy_name", "") or "").strip().upper() == "CONSENSUS_CONT"


def _profit_lock_params_for(pos: Position) -> tuple[bool, float, float]:
    enabled, trigger, retrace = _profit_lock_params()
    if _is_consensus_cont(pos) and bool(getattr(config, "CONSENSUS_EARLY_LOCK_ENABLED", True)):
        trigger = float(getattr(config, "CONSENSUS_PROFIT_LOCK_TRIGGER", 0.010) or 0.010)
        retrace = float(getattr(config, "CONSENSUS_PROFIT_LOCK_RETRACE", retrace) or retrace)
        return enabled, trigger, retrace
    # ── PATCH T-B2 (20 Sep 2026): LOCK PROFIT PROPORSIONAL TP (PERBAIKAN AL) ──
    # Lock menyesuaikan jarak TP posisi supaya pair dengan TP jauh tetap bisa
    # mengunci profit secara wajar (sebelumnya nominal tetap -> 6/30 pair tak
    # pernah bisa lock).
    #
    # Fail-safe: TP tidak tersedia -> tp_pct = 0 -> fungsi mengembalikan
    # PROFIT_LOCK_TRIGGER (nominal lama). Fitur MATI -> juga nominal lama.
    # Nilai hasil selalu dijepit [EXIT_LOCK_MIN_PCT, EXIT_LOCK_MAX_PCT].
    try:
        _tp_val = float(getattr(pos, "take_profit", 0) or 0)
        _ep_val = float(getattr(pos, "entry_price", 0) or 0)
        _tp_pct = ((_tp_val - _ep_val) / _ep_val) if (_tp_val > 0 and _ep_val > 0) else 0.0
        _fn = getattr(config, "hitung_profit_lock_relatif", None)
        if callable(_fn):
            trigger = float(_fn(_tp_pct))
    except Exception:
        pass  # fail-safe: tetap pakai trigger dari _profit_lock_params()
    return enabled, trigger, retrace


def check_forensic_mfe_aggressive_lock_exit(pos: Position, current: float) -> str:
    """
    Experiment: lock profit aggressively once peak >= 0.5% (MFE threshold).

    Tighter retrace than default profit-lock to prevent giveback-to-SL pattern.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    try:
        from core.ops.forensic_experiment import mfe_aggressive_lock_params, record_mfe_aggressive_exit

        enabled, trigger, retrace = mfe_aggressive_lock_params()
    except Exception:
        return ""
    if not enabled:
        return ""
    peak = float(pos.peak_profit_pct or 0.0)
    if peak < trigger:
        return ""
    cur = _signed_profit_pct(pos, current)
    if cur <= 0:
        return ""
    be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    floor = peak - retrace
    if peak >= be_fee:
        floor = max(be_fee, floor)
    if cur <= floor:
        record_mfe_aggressive_exit(str(getattr(pos, "pair", "") or ""))
        return f"PROFIT LOCK (mfe>={trigger * 100:.2f}% peak={peak * 100:.2f}%)"
    return ""


def _attach_experiment_arm(signal: Any, pos: Position) -> None:
    arm = str(getattr(signal, "_experiment_arm", "") or "")
    if arm:
        setattr(pos, "experiment_arm", arm)


def check_consensus_micro_lock_exit(pos: Position, current: float) -> str:
    """
    Protect CONSENSUS peaks between micro trigger (~0.3%) and early lock (~0.8%).

    Covers the dead zone where SL-raise alone is too slow on fast givebacks.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    if not _is_consensus_cont(pos):
        return ""
    if not bool(getattr(config, "CONSENSUS_MICRO_LOCK_ENABLED", True)):
        return ""
    early_trigger = float(getattr(config, "CONSENSUS_EARLY_LOCK_TRIGGER", 0.008) or 0.008)
    micro_trigger = float(getattr(config, "CONSENSUS_MICRO_LOCK_TRIGGER", 0.003) or 0.003)
    micro_retrace = float(getattr(config, "CONSENSUS_MICRO_LOCK_RETRACE", 0.003) or 0.003)
    peak = float(pos.peak_profit_pct or 0.0)
    if peak < micro_trigger or peak >= early_trigger:
        return ""
    cur = _signed_profit_pct(pos, current)
    if cur <= 0:
        return ""
    be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    floor = peak - micro_retrace
    if peak >= be_fee:
        floor = max(be_fee, floor)
    if cur <= floor:
        return f"PROFIT LOCK (micro peak={peak * 100:.2f}%)"
    return ""


def check_consensus_early_lock_exit(pos: Position, current: float) -> str:
    """
    Protect CONSENSUS peaks between early trigger (0.8%) and full profit-lock trigger.

    Closes the LIT gap: peak ~1.1% never reached global 1.2% profit lock → full SL.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    if not _is_consensus_cont(pos):
        return ""
    if not bool(getattr(config, "CONSENSUS_EARLY_LOCK_ENABLED", True)):
        return ""
    enabled, full_trigger, _ = _profit_lock_params_for(pos)
    if not enabled:
        return ""
    early_trigger = float(getattr(config, "CONSENSUS_EARLY_LOCK_TRIGGER", 0.008) or 0.008)
    early_retrace = float(getattr(config, "CONSENSUS_EARLY_LOCK_RETRACE", 0.0035) or 0.0035)
    peak = float(pos.peak_profit_pct or 0.0)
    if peak < early_trigger or peak >= full_trigger:
        return ""
    cur = _signed_profit_pct(pos, current)
    be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    # Do not force breakeven exit — PEAK_SL_RAISE ratchets stop_loss instead (profit→SL guard).
    if cur <= 0:
        return ""
    floor = peak - early_retrace
    if peak >= be_fee:
        floor = max(be_fee, floor)
    if cur <= floor:
        return f"PROFIT LOCK (early peak={peak * 100:.2f}%)"
    return ""


def check_profit_lock_exit(pos: Position, current: float) -> str:
    """Exit when price gives back too much from recorded peak profit."""
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    enabled, trigger, retrace = _profit_lock_params_for(pos)
    if not enabled:
        return ""
    peak = float(pos.peak_profit_pct or 0.0)
    cur = _signed_profit_pct(pos, current)
    if peak < trigger:
        return ""
    if cur <= 0:
        return ""
    if cur <= peak - retrace:
        return f"PROFIT LOCK (peak={peak * 100:.2f}%)"
    return ""


def _profit_watch_params() -> tuple[bool, float, float, float]:
    enabled = bool(getattr(config, "PROFIT_WATCH_ENABLED", True))
    trigger = float(getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.005) or 0.005)
    retrace = float(getattr(config, "PROFIT_WATCH_RETRACE_PCT", 0.0025) or 0.0025)
    min_lock = float(getattr(config, "PROFIT_WATCH_MIN_LOCK_PCT", 0.001) or 0.001)
    return enabled, trigger, retrace, min_lock


def _profit_watch_giveback_pct(pos: Position, retrace_base: float) -> float:
    """Adaptive give-back: how far price may retrace from peak before the lock
    triggers. Scales with the pair's volatility (ATR%) so volatile pairs are
    locked LOOSER (won't be cut by normal noise) and calm pairs TIGHTER.
    Falls back to the fixed retrace when disabled or ATR unavailable.
    """
    giveback = retrace_base
    if bool(getattr(config, "PROFIT_WATCH_ADAPTIVE_ENABLED", True)):
        try:
            atr = float(getattr(pos, "atr", 0.0) or 0.0)
            entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
            if atr > 0 and entry > 0:
                atr_pct = atr / entry
                mult = float(getattr(config, "PROFIT_WATCH_ATR_GIVEBACK_MULT", 0.6) or 0.6)
                gmin = float(getattr(config, "PROFIT_WATCH_MIN_GIVEBACK", 0.004) or 0.004)
                gmax = float(getattr(config, "PROFIT_WATCH_MAX_GIVEBACK", 0.012) or 0.012)
                giveback = max(gmin, min(gmax, mult * atr_pct))
        except Exception:
            pass

    high_trigger = float(getattr(config, "PROFIT_WATCH_HIGH_MFE_TRIGGER", 0) or 0)
    high_retrace = float(getattr(config, "PROFIT_WATCH_HIGH_MFE_RETRACE", 0) or 0)
    peak = float(getattr(pos, "peak_profit_pct", 0.0) or 0.0)
    mfe = float(getattr(pos, "mfe_pct", 0.0) or 0.0)
    if high_trigger > 0 and high_retrace > 0 and max(peak, mfe) >= high_trigger:
        giveback = min(giveback, high_retrace)
    return giveback


def _breakeven_floor_pct() -> float:
    """Where a 'safe' stop is parked — at least fee + buffer so a stop-out there
    is a scratch PROFIT, not a fee/slippage loss (fixes 'breakeven lose')."""
    fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    floor = float(getattr(config, "BREAKEVEN_MIN_LOCK_PCT", fee) or fee)
    return max(fee, floor)


def _profit_watch_min_locked_pct(pos: Position, peak: float) -> float:
    """Floor locked profit so stop stays at least MIN_SL_ATR_MULT × ATR below peak."""
    mult = float(getattr(config, "PROFIT_WATCH_MIN_SL_ATR_MULT", 1.0) or 1.0)
    if mult <= 0 or peak <= 0:
        return 0.0
    atr = float(getattr(pos, "atr", 0.0) or 0.0)
    ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
    if atr <= 0 or ep <= 0:
        return 0.0
    atr_frac = atr / ep
    return max(0.0, peak - mult * atr_frac)


def _profit_watch_floor_pct(pos: Position, peak: float) -> float:
    """Locked gross profit floor once profit watch is active.

    Ratchets up at every new peak (lock-at-every-rise); the give-back distance
    is volatility-adaptive (see _profit_watch_giveback_pct).
    """
    _, _, retrace, min_lock = _profit_watch_params()
    giveback = _profit_watch_giveback_pct(pos, retrace)
    bef = _breakeven_floor_pct()
    floor = max(min_lock, peak - giveback)
    floor = max(floor, _profit_watch_min_locked_pct(pos, peak))
    if peak >= bef:
        floor = max(bef, floor)
    return floor


def _monitor_price_with_ws_tick(pos: Position, current_price: float) -> float:
    """Use the fresher of cycle ticker price and last WS tick for peak/exit math."""
    px = float(current_price or 0.0)
    try:
        from core.exchange.realtime_exit_signal import get_last_price

        ws_px = float(get_last_price(getattr(pos, "pair", "") or "") or 0.0)
        if ws_px > px:
            px = ws_px
    except Exception:
        pass
    return px


def _recovery_blocks_profit_sl_ratchet(
    pos: Position,
    *,
    current_price: float = 0.0,
    proposed_sl: float = 0.0,
) -> bool:
    """Block profit-floor / breakeven SL raises from stale persisted state after restart."""
    try:
        from core.recovery.recovery_stabilization import in_recovery_grace, protection_active

        if bool(getattr(pos, "recovered", False)) and (
            in_recovery_grace(pos) or protection_active(pos)
        ):
            return True
    except Exception:
        pass
    ep = float(pos.entry_price or 0.0)
    if (
        bool(getattr(pos, "recovered", False))
        and ep > 0
        and proposed_sl > ep
    ):
        px = float(current_price or 0.0)
        if px <= 0:
            try:
                from core.exchange.realtime_exit_signal import get_last_price

                px = float(get_last_price(getattr(pos, "pair", "") or "") or 0.0)
            except Exception:
                px = 0.0
        if px <= 0 or px < proposed_sl:
            return True
    return False


def sync_published_profit_floor_to_stop(
    pos: Position,
    *,
    current_price: float = 0.0,
) -> float:
    """Ratchet ``stop_loss`` to the same profit floor published to the WS bridge.

    Without this, ``REALTIME_EXIT_PUBLISH_PROFIT_FLOOR`` can wake the loop on a
    tight floor while ``check_positions`` still honors a wide hard stop below entry.

    Guards:
    - Skip during recovery grace (restart must not mass-tighten from stale peaks).
    - Require profit-watch trigger (or armed watch) before raising SL above entry.
    """
    if bool(getattr(pos, "safe_mode", False)):
        return float(pos.stop_loss or 0.0)
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return float(pos.stop_loss or 0.0)
    if not bool(getattr(config, "REALTIME_EXIT_PUBLISH_PROFIT_FLOOR", True)):
        return float(pos.stop_loss or 0.0)
    if not bool(getattr(config, "REALTIME_FLOOR_SYNC_STOP_ENABLED", True)):
        return float(pos.stop_loss or 0.0)

    px = _monitor_price_with_ws_tick(pos, current_price)

    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return float(pos.stop_loss or 0.0)

    # FIX: If price already below entry, don't publish profit floor as stop.
    # Profit floor only protects profit; when below entry, use hard stop.
    if px <= 0:
        # WS price not available yet — try realtime_exit_signal directly
        try:
            from core.exchange.realtime_exit_signal import get_last_price as _glp
            px = float(_glp(getattr(pos, "pair", "") or "") or 0.0)
        except Exception:
            pass
    if px > 0 and px < ep:
        return float(pos.stop_loss or 0.0)

    stop = float(pos.stop_loss or 0.0)
    if bool(getattr(pos, "trailing_active", False)):
        trail = float(getattr(pos, "trailing_stop", 0.0) or 0.0)
        if trail > 0:
            stop = max(stop, trail)

    peak = _effective_peak_profit_pct(pos)
    if peak <= 0:
        return stop

    _, trigger, _, _ = _profit_watch_params()
    if peak < trigger and not bool(getattr(pos, "profit_watch_active", False)):
        return stop

    floor_px = ep * (1.0 + _profit_watch_floor_pct(pos, peak))
    if floor_px <= 0:
        return stop
    if _recovery_blocks_profit_sl_ratchet(pos, current_price=px, proposed_sl=floor_px):
        return stop

    effective = max(stop, floor_px) if stop > 0 else floor_px
    from core.execution.exit_layers import get_profit_floor, set_profit_floor

    cur_pf = get_profit_floor(pos)
    if effective > cur_pf:
        set_profit_floor(pos, effective, source="realtime_floor_sync")
    return effective


def _apply_profit_watch_sl_lock(pos: Position) -> None:
    """Ratchet profit_floor so a watched position cannot settle below the profit floor."""
    if not bool(getattr(config, "PROFIT_WATCH_SL_LOCK_ENABLED", True)):
        return
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return
    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return
    peak = float(pos.peak_profit_pct or 0.0)
    locked_pct = _profit_watch_floor_pct(pos, peak)
    floor_sl = ep * (1.0 + locked_pct)
    if _recovery_blocks_profit_sl_ratchet(pos, proposed_sl=floor_sl):
        return
    from core.execution.exit_layers import get_profit_floor, set_profit_floor

    if floor_sl > get_profit_floor(pos):
        set_profit_floor(pos, floor_sl, source="profit_watch_sl_lock")
        log.info(
            "[PROFIT_WATCH_SL] pair=%s floor=%s lock=%.2f%% peak=%.2f%%",
            getattr(pos, "pair", "?"),
            _fmt_price(floor_sl),
            locked_pct * 100.0,
            peak * 100.0,
        )


def _effective_peak_profit_pct(pos: Position) -> float:
    """Best peak estimate — persisted peak plus any higher tick captured in highest_price_seen."""
    peak = float(pos.peak_profit_pct or 0.0)
    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return peak
    hi = float(getattr(pos, "highest_price_seen", 0) or 0)
    if hi > ep:
        peak = max(peak, (hi - ep) / ep)
    return peak


def _apply_breakeven_ratchet(pos: Position) -> None:
    """Dead-zone guard (below the profit-watch trigger).

    Once a long position has shown >= BREAKEVEN_RATCHET_ARM_PCT peak profit, raise
    its stop_loss to entry × (1 + LOCK) so a green trade can no longer decay into
    a full stop-loss. Does NOT exit on retrace — winners keep running until the
    >=trigger adaptive profit-watch takes over.
    """
    if not bool(getattr(config, "BREAKEVEN_RATCHET_ENABLED", False)):
        return
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return
    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return
    arm = float(getattr(config, "BREAKEVEN_RATCHET_ARM_PCT", 0.005) or 0.005)
    # During a black-swan crash, lock ANY green immediately (arm=0).
    try:
        from core.protection import black_swan_guard

        if black_swan_guard.aggressive_lock():
            arm = 0.0
    except Exception:
        pass
    peak = _effective_peak_profit_pct(pos)
    if peak < arm:
        return
    lock = float(
        getattr(config, "BREAKEVEN_RATCHET_LOCK_PCT",
                getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015)) or 0.002
    )
    lock = max(lock, _breakeven_floor_pct())  # never park at bare fee (would lose after slippage)
    floor_sl = ep * (1.0 + lock)
    from core.execution.exit_layers import set_breakeven_floor

    set_breakeven_floor(pos, floor_sl, source="breakeven_ratchet")
    log.info(
        "[BREAKEVEN_RATCHET] pair=%s floor=%s lock=%.2f%% peak=%.2f%%",
        getattr(pos, "pair", "?"),
        _fmt_price(floor_sl),
        lock * 100.0,
        peak * 100.0,
    )


def maybe_arm_profit_watch(pos: Position, current: float) -> None:
    """
    Arm profit watch when unrealized profit crosses PROFIT_WATCH_TRIGGER (default 1.2%).

    Once armed, SL is ratcheted toward a no-loss floor and retrace exits protect gains.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return
    enabled, trigger, _, _ = _profit_watch_params()
    cur = _signed_profit_pct(pos, current)
    peak = float(pos.peak_profit_pct or 0.0)
    if not enabled:
        return
    if peak < trigger and cur < trigger:
        return
    was_active = bool(getattr(pos, "profit_watch_active", False))
    if not was_active:
        pos.profit_watch_active = True
        setattr(pos, "_monitor_state_dirty", True)
        log.info(
            "[PROFIT_WATCH] armed pair=%s peak=%.2f%% cur=%.2f%% trigger=%.2f%%",
            getattr(pos, "pair", "?"),
            peak * 100.0,
            cur * 100.0,
            trigger * 100.0,
        )
    _apply_profit_watch_sl_lock(pos)


def check_profit_watch_exit(pos: Position, current: float) -> str:
    """
    Exit watched positions before profit flips to loss.

    - Anti-loss: current <= 0 while watch armed
    - Fee floor: peak cleared fees but price fell back below net breakeven
    - Retrace: giveback from peak exceeds PROFIT_WATCH_RETRACE while still in profit
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    if not bool(getattr(pos, "profit_watch_active", False)):
        return ""
    enabled, trigger, retrace, min_lock = _profit_watch_params()
    if not enabled:
        return ""
    peak = float(pos.peak_profit_pct or 0.0)
    if peak < trigger:
        return ""
    cur = _signed_profit_pct(pos, current)
    bef = _breakeven_floor_pct()
    if cur <= 0:
        return f"PROFIT WATCH (anti-loss peak={peak * 100:.2f}%)"
    if peak >= bef and cur < bef:
        return f"PROFIT WATCH (be floor {bef * 100:.2f}% peak={peak * 100:.2f}%)"
    floor = _profit_watch_floor_pct(pos, peak)
    if cur <= floor and cur > 0:
        return (
            f"PROFIT WATCH (retrace peak={peak * 100:.2f}% "
            f"floor={floor * 100:.2f}%)"
        )
    return ""


def _spike_giveback_params() -> tuple[bool, float, float, float, float]:
    enabled = bool(getattr(config, "SPIKE_GIVEBACK_EXIT_ENABLED", True))
    arm = float(getattr(config, "SPIKE_GIVEBACK_ARM_PEAK_PCT", 0.01) or 0.01)
    ladder = float(getattr(config, "SPIKE_GIVEBACK_LADDER_PEAK_PCT", 0.017) or 0.017)
    warn = float(getattr(config, "SPIKE_GIVEBACK_WARN_PROFIT_PCT", 0.017) or 0.017)
    exit_floor = float(getattr(config, "SPIKE_GIVEBACK_EXIT_PROFIT_PCT", 0.015) or 0.015)
    return enabled, arm, ladder, warn, exit_floor


def _spike_giveback_ladder_active(pos: Position) -> bool:
    """True when pair spiked enough that giveback ladder applies."""
    enabled, arm, ladder, _, _ = _spike_giveback_params()
    if not enabled:
        return False
    peak = float(pos.peak_profit_pct or 0.0)
    return peak >= max(arm, ladder)


def maybe_spike_giveback_warning(pos: Position, current: float) -> None:
    """
    Log warning and ratchet SL when profit falls to warn band after a spike peak.

    Example: peak 2.0% → cur 1.7% warns; SL locked toward 1.5% floor if configured.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return
    enabled, _, _, warn_floor, exit_floor = _spike_giveback_params()
    if not enabled or not _spike_giveback_ladder_active(pos):
        return
    cur = _signed_profit_pct(pos, current)
    if cur <= 0 or cur > warn_floor or cur <= exit_floor:
        return
    if bool(getattr(pos, "_spike_giveback_warned", False)):
        return
    peak = float(pos.peak_profit_pct or 0.0)
    setattr(pos, "_spike_giveback_warned", True)
    setattr(pos, "_monitor_state_dirty", True)
    log.warning(
        "[SPIKE_GIVEBACK_WARN] pair=%s peak=%.2f%% cur=%.2f%% "
        "exit_floor=%.2f%% — persiapan take profit jika turun lagi",
        getattr(pos, "pair", "?"),
        peak * 100.0,
        cur * 100.0,
        exit_floor * 100.0,
    )
    if not bool(getattr(config, "SPIKE_GIVEBACK_SL_LOCK_ON_WARN", True)):
        return
    ep = float(pos.entry_price or 0.0)
    if ep <= 0 or str(getattr(pos, "direction", "long") or "long").strip().lower() != "long":
        return
    fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    lock_pct = max(fee, exit_floor)
    floor_sl = ep * (1.0 + lock_pct)
    from core.execution.exit_layers import get_profit_floor, set_profit_floor

    if floor_sl > get_profit_floor(pos):
        set_profit_floor(pos, floor_sl, source="spike_giveback_sl_lock")
        log.warning(
            "[SPIKE_GIVEBACK_SL_LOCK] pair=%s floor=%.6f (lock ~%.2f%%)",
            getattr(pos, "pair", "?"),
            floor_sl,
            lock_pct * 100.0,
        )


def check_spike_giveback_exit(pos: Position, current: float) -> str:
    """
    Force take-profit when a spiked pair reverses into the exit floor band.

    Armed after peak >= 1%; ladder active after peak >= 1.7%.
    Exit when current profit <= 1.5% (configurable) — close in win, free slot.
    """
    if current <= 0 or bool(getattr(pos, "safe_mode", False)):
        return ""
    enabled, _, _, warn_floor, exit_floor = _spike_giveback_params()
    if not enabled or not _spike_giveback_ladder_active(pos):
        return ""
    cur = _signed_profit_pct(pos, current)
    if cur <= 0:
        return ""
    peak = float(pos.peak_profit_pct or 0.0)
    fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    if cur <= exit_floor and cur >= fee:
        return (
            f"SPIKE GIVEBACK TAKE PROFIT (peak={peak * 100:.2f}% "
            f"cur={cur * 100:.2f}% floor={exit_floor * 100:.2f}%)"
        )
    if cur <= warn_floor and cur > exit_floor:
        maybe_spike_giveback_warning(pos, current)
    return ""


def resolve_monitor_price(pair: str, coin_snap: dict, pos: Any | None = None) -> float:
    """Delegate to exchange-scoped monitor price resolver with jump sanity."""
    from core.exchange.monitor_price import resolve_monitor_price as _resolve

    return _resolve(pair, coin_snap, pos)


def _peak_profit_lock_floor_price(pos: Position, peak: float) -> float:
    """Minimum trail price from peak giveback budget (PROFIT_LOCK_* config)."""
    watch_trigger = float(getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.005) or 0.005)
    if bool(getattr(pos, "profit_watch_active", False)) and peak >= watch_trigger:
        ep = float(pos.entry_price or 0)
        if ep > 0:
            return ep * (1.0 + _profit_watch_floor_pct(pos, peak))
    enabled, trigger, retrace = _profit_lock_params_for(pos)
    if not enabled or peak < trigger:
        early_trigger = float(getattr(config, "CONSENSUS_EARLY_LOCK_TRIGGER", 0.008) or 0.008)
        early_retrace = float(getattr(config, "CONSENSUS_EARLY_LOCK_RETRACE", 0.0035) or 0.0035)
        micro_trigger = float(getattr(config, "CONSENSUS_MICRO_LOCK_TRIGGER", 0.003) or 0.003)
        micro_retrace = float(getattr(config, "CONSENSUS_MICRO_LOCK_RETRACE", 0.003) or 0.003)
        watch_trigger = float(getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.005) or 0.005)
        if _is_consensus_cont(pos):
            be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
            ep = float(pos.entry_price or 0)
            if ep <= 0:
                return 0.0
            if (
                bool(getattr(config, "CONSENSUS_EARLY_LOCK_ENABLED", True))
                and early_trigger <= peak < trigger
            ):
                locked_pct = max(be_fee, peak - early_retrace)
                return ep * (1.0 + locked_pct)
            if (
                bool(getattr(config, "CONSENSUS_MICRO_LOCK_ENABLED", True))
                and micro_trigger <= peak < early_trigger
            ):
                locked_pct = max(be_fee, peak - micro_retrace)
                return ep * (1.0 + locked_pct)
        return 0.0
    be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    tier_min = be_fee
    # ── PERBAIKAN-C2 (18 Sep 2026): TIER KUNCI PROFIT DINAIKKAN ──────
    # SEBELUM: tier_min hanya 0,5% saat peak >= 1%, jadi banyak exit terlalu dini.
    # Pemilik: "penjaga profit minimal kunci 3%".
    # SESUDAH: tier_min minimum 3% untuk peak >= 5%; di bawah 5% TIDAK
    # dipaksa tier apa pun (biarkan peak-retrace bekerja).
    p3 = float(getattr(config, "TRAIL_LOCK_TIGHTEN_PEAK_3", 0.10) or 0.10)
    p2 = float(getattr(config, "TRAIL_LOCK_TIGHTEN_PEAK_2", 0.07) or 0.07)
    p1 = float(getattr(config, "TRAIL_LOCK_FLOOR_PEAK_FRAC", 0.05) or 0.05)
    if peak >= p3:
        tier_min = max(tier_min, 0.050)
    elif peak >= p2:
        tier_min = max(tier_min, 0.040)
    elif peak >= p1:
        tier_min = max(tier_min, 0.030)
    locked_pct = max(tier_min, peak - retrace)
    ep = float(pos.entry_price or 0)
    if ep <= 0:
        return 0.0
    return ep * (1.0 + locked_pct)


# ─────────────────────────────────────────────────────────────────────────
# DYNAMIC TRAILING STOP
# ─────────────────────────────────────────────────────────────────────────

def compute_trailing_stop(
    pos:           Position,
    current_price: float,
    atr_val:       float,    # ATR in quote
    regime:        str,
) -> tuple[bool, float]:
    """
    Returns (trail_now_active, new_trail_stop_price).

    Activation (long): peak profit must reach at least ``FEE_BREAKEVEN_TAKER`` plus a
    regime buffer (see ``TRAIL_ACTIVATION_BUFFER_*`` in config). Trail distance uses
    ATR × multiplier by regime.

    Breakeven floor for the trail uses ``FEE_ROUND_TRIP_TAKER`` on entry (taker buy +
    taker sell model).

    Never moves trail backward (ratchet-only).
    """
    from core.execution.exit_layers import disable_trailing_stop, trailing_stop_allowed

    if not trailing_stop_allowed(pos):
        disable_trailing_stop(pos)
        return False, float(getattr(pos, "trailing_stop", 0) or 0)

    if getattr(pos, "safe_mode", False):
        return bool(pos.trailing_active), float(pos.trailing_stop or 0.0)

    if current_price <= 0 or pos.entry_price <= 0:
        return False, pos.trailing_stop

    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return bool(pos.trailing_active), float(pos.trailing_stop or 0.0)

    profit_pct = _signed_profit_pct(pos, current_price)

    fee_be = float(getattr(config, "FEE_BREAKEVEN_TAKER", 0.0091) or 0.0091)
    buf_sw = float(getattr(config, "TRAIL_ACTIVATION_BUFFER_SIDEWAYS", 0.005) or 0.005)
    buf_tr = float(getattr(config, "TRAIL_ACTIVATION_BUFFER_TRENDING", 0.010) or 0.010)
    buf_tv = float(
        getattr(config, "TRAIL_ACTIVATION_BUFFER_TRENDING_VOLATILE", 0.015) or 0.015
    )
    buf_def = float(getattr(config, "TRAIL_ACTIVATION_BUFFER_DEFAULT", 0.005) or 0.005)

    # CONSENSUS: arm trailing earlier — peak band is ~1–2%, not 3%+.
    if _is_consensus_cont(pos) and bool(getattr(config, "CONSENSUS_EARLY_LOCK_ENABLED", True)):
        buf_cc = float(getattr(config, "CONSENSUS_TRAIL_ACTIVATION_BUFFER", 0.005) or 0.005)
        activation = fee_be + buf_cc
        trail_mult = 1.0
    elif regime in ("SIDEWAYS", "CHOPPY"):
        activation = fee_be + buf_sw
        trail_mult = 0.50
    elif regime == "TRENDING":
        activation = fee_be + buf_tr
        trail_mult = 1.20
    elif regime == "TRENDING_VOLATILE":
        activation = fee_be + buf_tv
        trail_mult = 1.20
    else:
        activation = fee_be + buf_def
        trail_mult = 0.70

    rc = float(getattr(pos, "recovery_confidence", 1.0) or 1.0)
    if rc <= 0.56:
        trail_mult *= 0.78
        activation *= 0.88
    elif rc < 0.99:
        trail_mult *= 0.92

    pp0 = float(pos.peak_profit_pct or 0.0)
    if pp0 > 0.12:
        log.warning(
            "[TRAIL_DEBUG] %s peak_profit_pct mis-scaled (%.4f) — coercing toward fraction",
            getattr(pos, "pair", "?"),
            pp0,
        )
        pos.peak_profit_pct = min(pp0 * 0.01, 0.25)

    # Update peak profit (long-only branch above)
    if profit_pct > pos.peak_profit_pct:
        pos.peak_profit_pct = profit_pct

    # Stale peak: re-sync only when peak was never meaningful (preserve exit guards).
    min_prot = float(getattr(config, "PEAK_SL_RAISE_MIN_PCT", 0.003) or 0.003)
    ep = float(pos.entry_price or 0.0)
    fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    sl_raised = ep > 0 and float(pos.stop_loss or 0.0) >= ep * (1.0 + fee * 0.98)
    peak_now = float(pos.peak_profit_pct or 0.0)
    if (
        not pos.trailing_active
        and peak_now >= activation
        and profit_pct < activation * 0.35
        and peak_now < min_prot
        and not sl_raised
    ):
        log.info(
            "[TRAIL_DEBUG] %s stale_peak_reset peak=%.4f→%.4f act=%.4f cur=%.4f",
            pos.pair,
            peak_now,
            profit_pct,
            activation,
            profit_pct,
        )
        pos.peak_profit_pct = profit_pct
    elif (
        not pos.trailing_active
        and peak_now >= activation
        and profit_pct < activation * 0.35
        and (peak_now >= min_prot or sl_raised)
    ):
        log.debug(
            "[TRAIL_DEBUG] %s stale_peak_reset_skipped peak=%.4f cur=%.4f min_prot=%.4f sl_raised=%s",
            pos.pair,
            peak_now,
            profit_pct,
            min_prot,
            sl_raised,
        )

    # Not yet at activation threshold
    if pos.peak_profit_pct < activation and not pos.trailing_active:
        return False, pos.trailing_stop

    peak = float(pos.peak_profit_pct or 0.0)

    # Peak-aware trail distance (tighten as profit grows).
    trail_mult_eff = float(trail_mult)
    if getattr(pos, "shadow_trail_tighten", False) and bool(
        getattr(config, "SHADOW_DISAGREE_TRAIL_TIGHTEN", True)
    ):
        trail_mult_eff *= float(getattr(config, "SHADOW_DISAGREE_TRAIL_MULT", 0.82) or 0.82)
    p3 = float(getattr(config, "TRAIL_LOCK_TIGHTEN_PEAK_3", 0.03) or 0.03)
    p2 = float(getattr(config, "TRAIL_LOCK_TIGHTEN_PEAK_2", 0.02) or 0.02)
    p1f = float(getattr(config, "TRAIL_LOCK_FLOOR_PEAK_FRAC", 0.005) or 0.005)
    if peak >= p3:
        trail_mult_eff *= 0.84
    elif peak >= p2:
        trail_mult_eff *= 0.90
    elif peak >= p1f:
        trail_mult_eff *= 0.96

    trail_distance = atr_val * trail_mult_eff
    hmin = float(getattr(pos, "hold_minutes", 0.0) or 0.0)
    try:
        from core.risk.hold_quality_intel import time_trail_distance_multiplier

        t_mult, _, _ = time_trail_distance_multiplier(hmin)
        td0 = float(trail_distance)
        trail_distance = td0 * float(t_mult)
        if (
            t_mult < 0.97
            and hmin
            >= float(getattr(config, "TIME_TRAIL_LOG_MIN_MINUTES", 180) or 180)
        ):
            log.info(
                "[TIME_TRAIL] pair=%s hold_minutes=%.0f base_trail=%.0f adjusted_trail=%.0f mult=%.3f",
                pos.pair,
                hmin,
                td0,
                trail_distance,
                t_mult,
            )
    except Exception:
        log.debug("[TIME_TRAIL] skip pair=%s", getattr(pos, "pair", "?"), exc_info=True)
    be_fee = float(getattr(config, "FEE_ROUND_TRIP_TAKER", 0.0015) or 0.0091)
    be_price = float(pos.entry_price) * (1.0 + be_fee)
    new_trail = float(current_price) - float(trail_distance)
    peak_floor = _peak_profit_lock_floor_price(pos, peak)
    if peak >= p1f:
        nt0 = new_trail
        new_trail = max(new_trail, be_price, peak_floor)
        if new_trail > nt0 + 1e-6:
            locked_pct = max(0.0, (new_trail - pos.entry_price) / pos.entry_price)
            log.info(
                "[TRAIL_LOCK] pair=%s peak_profit=%.4f locked_profit_floor=%.4f "
                "trail_distance=%s entry=%s be=%s peak_floor=%s",
                pos.pair,
                peak,
                locked_pct,
                _fmt_price(trail_distance),
                _fmt_price(pos.entry_price),
                _fmt_price(be_price),
                _fmt_price(peak_floor),
            )

    if not pos.trailing_active:
        # Require current price to be in the profit zone, not only a stale peak
        if profit_pct < activation * 0.92:
            log.debug(
                "[TRAIL_DEBUG] %s activation_deferred cur=%.4f peak=%.4f need>=%.4f",
                pos.pair,
                profit_pct,
                float(pos.peak_profit_pct or 0),
                activation * 0.92,
            )
            return False, pos.trailing_stop
        # First activation
        pos.trailing_active = True
        pos.trailing_stop   = new_trail
        setattr(pos, "_monitor_state_dirty", True)
        log.info(
            "[TRAIL ACTIVATED] %s | "
            "current_profit_pct=%.2f%% peak_profit_pct=%.2f%% activation=%.2f%% | "
            "trail=%s regime=%s ATR×%.1f dist=%s",
            pos.pair,
            profit_pct * 100.0,
            float(pos.peak_profit_pct or 0) * 100.0,
            activation * 100.0,
            _fmt_price(new_trail),
            regime,
            trail_mult_eff,
            _fmt_price(trail_distance),
        )
        log.info(
            "[TRAIL_STATE] %s OFF -> ACTIVE (first trail stop set)",
            pos.pair,
        )
        return True, new_trail

    # Ratchet: only move trail up, never down
    if new_trail > pos.trailing_stop:
        log.debug(
            f"[TRAIL UPDATE] {pos.pair} trail {pos.trailing_stop:,.0f} → {new_trail:,.0f}"
        )
        pos.trailing_stop = new_trail
        setattr(pos, "_monitor_state_dirty", True)

    return True, pos.trailing_stop


# ─────────────────────────────────────────────────────────────────────────
# SCORE DECAY ENGINE  (legacy API — delegates to Position Quality Score)
# ─────────────────────────────────────────────────────────────────────────

def compute_effective_score(
    pos:             Position,
    current_price:   float,
    current_vol_ratio: float = 1.0,
    current_spread_pct: float = 0.0,
    momentum_slope:  float = 0.0,
    rebound_failed:  bool  = False,
) -> tuple[float, dict]:
    """
    Backward-compatible hook: returns (effective_quality, breakdown).

    Effective value is the **PQS** when a real ``current_price`` is supplied;
    otherwise a neutral mid-score. Callers should prefer
    ``position_quality_score.compute_position_quality`` with tickers for accuracy.

    ``current_vol_ratio`` / ``momentum_slope`` / ``rebound_failed`` are kept in the
    signature for compatibility; they lightly nudge the neutral ticker snapshot
    used when no order-book data is available.
    """
    from core.risk.position_quality_score import compute_position_quality

    c = float(current_price or 0.0)
    if c <= 0:
        c = float(pos.entry_price or 0.0) or 1.0
    hi = c * (1.0 + max(0.0, current_spread_pct) / 100.0)
    lo = c * (1.0 - max(0.0, abs(momentum_slope)))
    vol_hint = max(0.0, float(current_vol_ratio or 1.0)) * 1e9
    coin = {
        "last": c,
        "bid": c * 0.9995,
        "ask": hi,
        "volume": vol_hint,
        "high": max(hi, c * 1.002),
        "low": min(lo, c * 0.998),
    }
    if rebound_failed:
        coin["low"] = min(coin["low"], c * 0.992)
    btc = dict(coin)
    r = compute_position_quality(
        pos,
        c,
        btc_ticker=btc,
        coin_ticker=coin,
        btc_bias=str(getattr(pos, "btc_bias", "neutral") or "neutral"),
    )
    decay = max(0.0, round(float(pos.final_score) - r.pqs, 4))
    breakdown = {
        "raw_score":       pos.final_score,
        "total_decay":     decay,
        "effective_score": r.pqs,
        "reasons":         [f"PQS:{r.state}"],
        "pqs":             r.pqs,
        "pqs_state":       r.state,
        "pqs_factors":     r.factors,
    }
    return r.pqs, breakdown


# ─────────────────────────────────────────────────────────────────────────
# CONFIDENCE-WEIGHTED POSITION SIZING
# ─────────────────────────────────────────────────────────────────────────

# ── PATCH-10: peringatkan bila EXCHANGE kosong (fail-loud) ──
# Dulu default-nya 'binance' -> bot diam-diam jalan sebagai Binance.
if not str(getattr(config, 'EXCHANGE', '') or '').strip() \
        and not globals().get('_HERMES_WARNED_EMPTY_EXCHANGE'):
    globals()['_HERMES_WARNED_EMPTY_EXCHANGE'] = True
    log.error('[EXCHANGE_MISCONFIG] config.EXCHANGE KOSONG — memakai '
              'default bybit. Periksa .env! Jalur eksekusi bisa salah bursa.')

def confidence_weighted_allocation(
    balance_quote:   float,
    max_positions: int,
    portfolio_pct: float,    # e.g. 0.80
    final_score:   float,    # 0-1 signal quality
    btc_bias:      str   = "neutral",
    vol_ratio:     float = 1.0,
    spread_pct:    float = 0.0,
    regime:        str   = "UNKNOWN",
) -> float:
    """
    Returns the quote allocation for this trade.

    Base = balance × portfolio_pct / max_positions

    Confidence multiplier (0.6x – 1.3x):
      - High score (>= 0.70): 1.20x
      - Good score (>= 0.58): 1.00x (base)
      - Mediocre (>= 0.52):   0.80x
      - Low (<  0.52):        0.65x

    BTC bias:
      - Bullish: +10%
      - Bearish: -15%

    Volume:
      - Weak (< 0.7): -15%

    Spread:
      - Wide (> 0.40%): -10%

    Regime:
      - SIDEWAYS: -10% (conservative for choppy)

    Hard floor: MIN_ORDER_VALUE_QUOTE
    Hard cap:   50% of balance (safety)
    """
    base = (balance_quote * portfolio_pct) / max(max_positions, 1)

    # Score multiplier
    if final_score >= 0.70:
        mult = 1.20
    elif final_score >= 0.58:
        mult = 1.00
    elif final_score >= 0.52:
        mult = 0.80
    else:
        mult = 0.65

    # BTC modifier
    if btc_bias == "bullish":
        mult *= 1.10
    elif btc_bias == "bearish":
        mult *= 0.85

    # Volume modifier
    if vol_ratio < 0.70:
        mult *= 0.85

    # Spread modifier
    if spread_pct > 0.40:
        mult *= 0.90

    # Regime modifier
    if regime == "SIDEWAYS":
        mult *= 0.90

    allocation = base * mult
    # ── PATCH-7 (17 Sep 2026): 4 posisi x 25% modal ──────────────────
    # Permintaan pemilik: 4 slot, masing-masing 25% modal.
    # Rumus di atas (base x mult) bisa MELEBIHI 25% karena multiplier
    # confidence (x1.20) dan BTC bullish (x1.10) -> sampai 33%.
    # Baris berikut mengunci alokasi ke tepat 25% per slot:
    #   _slot_target = balance * portfolio_pct / max_positions
    #   alokasi TIDAK melebihi _slot_target (cap)
    # Catatan: bila multiplier menurunkan (skor rendah/BTC bearish),
    # alokasi tetap boleh lebih kecil -- itu pengaman, bukan bug.
    try:
        _slot_pct = float(getattr(config, "MAX_POSITION_PCT", 0.25) or 0.25)
    except Exception:
        _slot_pct = 0.25
    try:
        _slot_cap = float(balance_quote) * _slot_pct
        if _slot_cap > 0:
            allocation = min(allocation, _slot_cap)
    except Exception:
        pass

    # Hard cap: per-position limit (equity-based when balance ≈ equity; legacy path)
    max_pct = float(getattr(config, "MAX_POSITION_PCT", 0.02) or 0.02)
    hard_cap = balance_quote * max(max_pct, 0.0)
    if max_pct <= 0:
        hard_cap = balance_quote * 0.50
    allocation = min(allocation, hard_cap)

    # Hard floor
    min_order = getattr(config, "MIN_ORDER_VALUE_QUOTE", 10_000)
    if allocation < min_order:
        log.info(
            "[ENTRY_SKIPPED_LOW_CASH] allocation=%.0f IDR below minimum %.0f USDT | "
            "score=%.3f deployable_balance=%.0f",
            allocation,
            min_order,
            final_score,
            balance_quote,
        )
        return 0.0

    log.info(
        f"[SIZING] allocation={allocation:,.0f} USDT | "
        f"base={base:,.0f} mult={mult:.2f} | "
        f"score={final_score:.3f} btc={btc_bias} "
        f"vol_ratio={vol_ratio:.2f} spread={spread_pct:.2f}% regime={regime}"
    )
    return allocation


def _apply_strategy_size_mult(signal: Any, alloc: float, engine: Any | None = None) -> float:
    """Strategy weight multiplier (audit P2) + ASYM_GUARD streak halving."""
    try:
        from core.risk.strategy_sizing import strategy_size_multiplier

        mult = strategy_size_multiplier(str(getattr(signal, "strategy_name", "") or ""))
        if mult > 0 and mult != 1.0:
            alloc = max(0.0, alloc * mult)
    except Exception:
        log.debug("[STRATEGY_SIZING] skipped", exc_info=True)
    try:
        from core.strategy.asym_guard import entry_size_multiplier

        alloc *= entry_size_multiplier(engine)
    except Exception:
        pass
    return alloc


class _LewatiRR(Exception):
    """Penanda: sumber sinyal otak tidak memakai pengaman R:R strategi lama."""


def _asym_lewati_sumber(signal: Any) -> bool:
    """21 Okt 2026: entry OTAK (HERMES) tidak lewat ASYM_GUARD (pengaman strategi lama CONSENSUS_CONT/TREND/EARLY_MOMENTUM).
    Dulu SEMUA long otak di mode live ditolak 'asym_source_blocked:HERMES:phase_B' (3.760x dalam 24 jam) -> bot hanya bisa short.
    Mengizinkan HERMES di ASYM_GUARD juga akan mengganti SL & mengambil alih exit -> perilaku long live beda dengan paper.
    Short live sudah tidak lewat ASYM_GUARD (SL di bursa). ASYM_GUARD_SKIP_SOURCES mengatur daftarnya."""
    raw = str(os.environ.get("ASYM_GUARD_SKIP_SOURCES", "HERMES") or "")
    lewat = {x.strip().upper() for x in raw.replace(";", ",").split(",") if x.strip()}
    return str(getattr(signal, "strategy_name", "") or "").strip().upper() in lewat


def _prepare_asym_guard_for_open(engine: Any, signal: Any) -> tuple[bool, str]:
    try:
        from core.strategy.asym_guard import apply_entry_stops, enabled, entry_allowed

        if not enabled() or _asym_lewati_sumber(signal):
            return True, ""
        ok, reason = entry_allowed(engine, signal)
        if not ok:
            return False, reason
        if not getattr(signal, "_asym_guard_meta", None):
            meta = apply_entry_stops(signal)
            setattr(signal, "_asym_guard_meta", meta)
        return True, ""
    except Exception:
        log.debug("[ASYM_GUARD] open prep skipped", exc_info=True)
        return True, ""


def _tag_asym_guard_position(engine: Any, signal: Any, pos: Position) -> None:
    try:
        from core.strategy.asym_guard import enabled, on_entry_committed, tag_position

        if not enabled() or _asym_lewati_sumber(signal):
            return
        meta = getattr(signal, "_asym_guard_meta", None) or {}
        tag_position(pos, signal, meta if isinstance(meta, dict) else {})
        on_entry_committed(engine, signal)
    except Exception:
        log.debug("[ASYM_GUARD] position tag skipped", exc_info=True)


def compute_live_allocation_usdt(engine: Any, signal: Any) -> tuple[float, float, str]:
    """
    Mirror LiveExecutionEngine.open_position sizing (USDT on Bybit).
    Returns (alloc_usdt, pool_usdt, block_reason). block_reason set => do not commit.
    """
    quote_cash = float(engine.get_balance() or 0)
    pool = effective_entry_quote_pool(quote_cash)
    blocked, treason = treasury_entry_blocked(quote_cash)
    if blocked:
        return 0.0, pool, treason
    _ov = float(getattr(signal, "alloc_usdt_override", 0) or 0)       # 19 Okt 2026: ukuran pilihan Ketua (jalur otak, setelah pagar sizer)
    if _ov > 0:
        return min(_ov, pool), pool, ""

    try:
        from core.risk.portfolio_position_sizing import (
            compute_live_portfolio_allocation,
            portfolio_normalized_sizing_enabled,
        )

        if portfolio_normalized_sizing_enabled():
            result = compute_live_portfolio_allocation(engine, signal)
            if not result.ok:
                return 0.0, pool, result.blocked_reason or "allocation_zero"
            alloc = float(result.allocation_usdt)
            try:
                sw = float(getattr(signal, "sector_allocation_weight", 1.0) or 1.0)
                if sw > 0 and sw != 1.0:
                    alloc *= sw
            except Exception:
                pass
            if alloc <= 0:
                return 0.0, pool, "allocation_zero"
            try:
                from core.risk.conviction_sizing import apply_grade_position_sizing

                alloc = apply_grade_position_sizing(signal, alloc)
            except Exception:
                log.debug("[GRADE_SIZING] portfolio path skipped", exc_info=True)
            if alloc <= 0:
                return 0.0, pool, "allocation_zero"
            alloc = _apply_strategy_size_mult(signal, alloc, engine)
            if alloc <= 0:
                return 0.0, pool, "allocation_zero"
            alloc, block = _finalize_live_alloc_after_sizing(engine, signal, alloc, pool)
            return alloc, pool, block
    except Exception:
        log.warning("[PORTFOLIO_SIZING] fallback to legacy sizing", exc_info=True)

    from core.risk.exposure_governance import (
        sizing_divisor_for_live_entry,
        sizing_pressure_multiplier,
    )

    n_live = len(getattr(engine, "open_positions", []) or [])
    max_pos = sizing_divisor_for_live_entry(n_live)
    alloc = confidence_weighted_allocation(
        balance_quote=pool,
        max_positions=max_pos,
        portfolio_pct=getattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80),
        final_score=getattr(signal, "final_score", 0.55),
        btc_bias=getattr(engine, "current_btc_bias", "neutral"),
        regime=getattr(signal, "regime", "UNKNOWN"),
    )
    try:
        alloc *= sizing_pressure_multiplier(n_live)
    except Exception:
        pass

    # Breadth-adaptive sizing: smaller in a weak tape, full in a strong one
    # (below BREADTH_ENTRY_MIN the entry gate already blocks). Scales linearly
    # from BREADTH_SIZE_MIN_MULT at the floor to 1.0 at BREADTH_SIZE_FULL.
    try:
        if bool(getattr(config, "BREADTH_ENTRY_GATE_ENABLED", False)):
            _ms = getattr(engine, "_market_sentiment", {}) or {}
            _b = float(_ms.get("breadth_ratio", 1.0) or 1.0)
            _lo = float(getattr(config, "BREADTH_ENTRY_MIN", 0.08) or 0.08)
            _hi = float(getattr(config, "BREADTH_SIZE_FULL", 0.25) or 0.25)
            _mmin = float(getattr(config, "BREADTH_SIZE_MIN_MULT", 0.35) or 0.35)
            if _hi > _lo:
                frac = (_b - _lo) / (_hi - _lo)
                bmult = max(_mmin, min(1.0, _mmin + (1.0 - _mmin) * frac))
                if bmult < 1.0:
                    alloc *= bmult
    except Exception:
        pass

    try:
        mult_rc = float(getattr(signal, "risk_compression_mult", 1.0) or 1.0)
        alloc = min(alloc * mult_rc, pool)
    except Exception:
        pass

    try:
        from core.persistence.live_positions_persistence import (
            allocation_multiplier_from_recovery_confidence,
        )

        min_rc = 1.0
        for _raw in getattr(engine, "open_positions", []) or []:
            _p = _unwrap_position(_raw)
            if _p is None or not getattr(_p, "is_live", True):
                continue
            min_rc = min(min_rc, float(getattr(_p, "recovery_confidence", 1.0) or 1.0))
        mult = allocation_multiplier_from_recovery_confidence(min_rc)
        if mult < 1.0 and alloc > 0:
            alloc *= mult
    except Exception:
        pass

    try:
        sw = float(getattr(signal, "sector_allocation_weight", 1.0) or 1.0)
        if sw > 0 and sw != 1.0:
            alloc *= sw
    except Exception:
        pass

    if alloc <= 0:
        return 0.0, pool, "allocation_zero"

    try:
        from core.risk.conviction_sizing import apply_grade_position_sizing

        alloc = apply_grade_position_sizing(signal, alloc)
    except Exception:
        log.debug("[GRADE_SIZING] legacy path skipped", exc_info=True)
    if alloc <= 0:
        return 0.0, pool, "allocation_zero"

    alloc = _apply_strategy_size_mult(signal, alloc, engine)
    if alloc <= 0:
        return 0.0, pool, "allocation_zero"

    alloc, block = _finalize_live_alloc_after_sizing(engine, signal, alloc, pool)
    return alloc, pool, block


def _finalize_live_alloc_after_sizing(
    engine: Any,
    signal: Any,
    alloc: float,
    pool: float,
) -> tuple[float, str]:
    """Min-notional floor and exchange upsize — shared by portfolio + legacy paths."""
    min_trade = float(getattr(config, "MIN_ORDER_VALUE_QUOTE", 50_000) or 50_000)
    if str(getattr(config, "EXCHANGE", "")).lower() in ("bybit", "binance"):
        min_trade = max(
            min_trade,
            float(getattr(config, "LIVE_MIN_NOTIONAL_QUOTE", 5) or 5),
        )
    if alloc < min_trade:
        if pool >= min_trade:
            if alloc > 0:
                log.info(
                    "[LIVE_ALLOC_FLOOR] pair=%s from=%.2f to=%.2f pool=%.2f",
                    getattr(signal, "pair", "?"),
                    alloc,
                    min_trade,
                    pool,
                )
            alloc = min_trade
        else:
            return alloc, "below_min_notional_pool_insufficient"

    if str(getattr(config, "EXCHANGE", "")).lower() in ("bybit", "binance") and alloc > 0:
        try:
            from core.execution.live_min_notional_gate import resolve_live_order_usdt

            ok, adj, _why = resolve_live_order_usdt(
                str(getattr(signal, "pair", "") or ""),
                alloc,
                pool_usdt=pool,
                price=float(getattr(signal, "entry", 0) or 0),
            )
            if ok and adj > alloc:
                alloc = adj
            elif not ok:
                return alloc, _why
        except Exception:
            pass

    return alloc, ""


# ─────────────────────────────────────────────────────────────────────────
# EXECUTION RECONCILIATION  (timeout → poll → balance delta)
# ─────────────────────────────────────────────────────────────────────────

def reconcile_after_timeout(
    pair:       str,
    order_id:   str,
    exchange,               # ccxt exchange object
    balance_before: float,  # quote cash before order attempt
    qty_expected:   float,
) -> dict:
    """
    Called when a sell order times out. Determines whether the order filled
    without us knowing about it.

    Flow:
      1. Fetch open orders for pair → if none, order likely filled or cancelled
      2. Fetch order history → check if our order_id shows as filled
      3. Balance delta: if quote cash increased by ~(expected sell value), assume filled
      4. Return reconciliation verdict

    Returns:
        {
          "status":   "filled" | "cancelled" | "open" | "unknown",
          "order_id": str,
          "safe_to_retry": bool,
          "detail":   str,
        }

    safe_to_retry=True  → did NOT fill, ok to retry
    safe_to_retry=False → filled (don't double-sell) or status unknown (manual check needed)
    """
    result = {
        "status":        "unknown",
        "order_id":      order_id,
        "safe_to_retry": False,
        "detail":        "",
    }

    from exchange_executor import canonical_execution_pair

    sym = canonical_execution_pair(pair)

    try:
        # Step 1: check open orders
        try:
            open_orders = exchange.fetch_open_orders(sym)
            our_order_open = any(
                str(o.get("id") or "") == str(order_id) for o in (open_orders or [])
            )
            if our_order_open:
                result["status"]        = "open"
                result["safe_to_retry"] = False
                result["detail"]        = "order still open after timeout"
                log.warning(
                    f"[RECONCILE] {pair} order {order_id} still OPEN after timeout — "
                    f"do NOT retry, monitor"
                )
                return result
        except Exception as e:
            log.warning(f"[RECONCILE] fetch_open_orders failed: {e}")

        # Step 2: check order status directly
        if order_id:
            try:
                order = exchange.fetch_order(order_id, sym)
                status = order.get("status", "unknown")
                if status == "closed":
                    result["status"]        = "filled"
                    result["safe_to_retry"] = False
                    result["detail"]        = f"order {order_id} confirmed FILLED"
                    log.warning(
                        f"[RECONCILE] {pair} order {order_id} confirmed FILLED "
                        f"(timeout was network lag) — skip retry"
                    )
                    return result
                elif status == "canceled":
                    result["status"]        = "cancelled"
                    result["safe_to_retry"] = True
                    result["detail"]        = f"order {order_id} was cancelled"
                    log.info(f"[RECONCILE] {pair} order cancelled — safe to retry")
                    return result
            except Exception as e:
                log.warning(f"[RECONCILE] fetch_order failed: {e}")

        # Step 3: balance delta check
        try:
            quote_asset = str(getattr(config, "QUOTE_ASSET", "USDT") or "USDT").upper()
            balance_after = float(
                exchange.fetch_balance().get(quote_asset, {}).get("free", balance_before)
            )
            delta = balance_after - balance_before
            if delta > 0 and qty_expected > 0:
                result["status"]        = "filled"
                result["safe_to_retry"] = False
                result["detail"]        = (
                    f"balance delta +{delta:,.2f} {quote_asset} suggests fill "
                    f"(before={balance_before:,.2f})"
                )
                log.warning(
                    f"[RECONCILE] {pair} balance increased by {delta:,.2f} {quote_asset} "
                    f"after timeout — assuming FILLED, skip retry"
                )
                return result
        except Exception as e:
            log.warning(f"[RECONCILE] balance delta check failed: {e}")

        result["status"]        = "unknown"
        result["safe_to_retry"] = False
        result["detail"]        = "all reconciliation checks inconclusive — manual review needed"
        log.error(
            f"[RECONCILE] {pair} order {order_id} — status UNKNOWN after timeout. "
            f"Manual review required. NOT retrying to prevent double-sell."
        )

    except Exception as e:
        result["detail"] = f"reconciliation exception: {e}"
        log.error(f"[RECONCILE] {pair} unexpected error: {e}")

    return result


# ─────────────────────────────────────────────────────────────────────────
# POSITION MONITOR  (patched check_positions)
# ─────────────────────────────────────────────────────────────────────────

def safe_check_position(raw_pos_obj) -> Optional[Position]:
    """
    Entry point for any position object that may be a tuple.
    Use this everywhere instead of accessing pos.pnl directly.

    Example (replaces crash site):
      OLD: for pos in closed:
               record_trade(pos, ...)  ← crash if pos is tuple
      NEW: for raw in closed:
               pos = safe_check_position(raw)
               if pos is None: continue
               record_trade(pos, ...)
    """
    pos = _unwrap_position(raw_pos_obj)
    if pos is None:
        log.error(
            f"[SAFE_CHECK] Could not unwrap position from {type(raw_pos_obj).__name__}: "
            f"{repr(raw_pos_obj)[:120]} — skipping this position"
        )
    return pos


def check_positions_safe(raw_positions: list) -> list[Position]:
    """
    Given a list that may contain Position objects OR tuples,
    return only valid Position objects.

    Drop-in replacement for iterating engine.check_positions() results.
    """
    result = []
    for raw in (raw_positions or []):
        pos = safe_check_position(raw)
        if pos is not None:
            result.append(pos)
    return result


def _signed_profit_pct(pos: Position, current_price: float) -> float:
    """Long/short-aware unrealized return as a fraction (0.01 = 1%)."""
    ep = float(pos.entry_price or 0.0)
    if ep <= 0 or float(current_price or 0) <= 0:
        return 0.0
    cur = float(current_price)
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return (ep - cur) / ep
    return (cur - ep) / ep


def _short_track(pos: Position, current: float) -> None:
    """Pelacak posisi SHORT (pengganti _update_unrealized_peak/PQS yang mengasumsikan long): puncak untung, MAE, titik terendah harga."""
    ep = float(pos.entry_price or 0.0)
    cur = float(current or 0.0)
    if ep <= 0 or cur <= 0:
        return
    ret = (ep - cur) / ep
    pos.current_price = cur  # type: ignore[attr-defined]
    if ret > float(getattr(pos, "peak_profit_pct", 0.0) or 0.0):
        pos.peak_profit_pct = ret
        setattr(pos, "_monitor_state_dirty", True)
    if ret > float(getattr(pos, "mfe_pct", 0.0) or 0.0):
        pos.mfe_pct = ret
    tr = float(getattr(pos, "_trough", 0.0) or 0.0)
    if tr <= 0 or cur < tr:
        pos._trough = cur  # type: ignore[attr-defined]
    if ret < 0.0:
        prev = getattr(pos, "mae_pct", None)
        if prev is None or ret < float(prev):
            pos.mae_pct = ret


def _apply_experiment_mfe_profit_lock(pos: Position, current_price: float) -> None:
    """MFE profit lock — breakeven + 0.2% once MFE crosses experiment threshold."""
    if not bool(getattr(config, "MFE_PROFIT_LOCK_ENABLED", True)):
        return
    if not bool(getattr(config, "LIVE_EARLY_SL_RATCHET_ENABLED", True)):
        return
    try:
        from experiment_config import EXPERIMENT_CONFIG
    except Exception:
        return
    threshold = float(EXPERIMENT_CONFIG.get("mfe_profit_lock_pct", 0.005) or 0.005)
    ep = float(pos.entry_price or 0.0)
    if ep <= 0 or float(current_price or 0) <= 0:
        return
    cur_pnl = _signed_profit_pct(pos, current_price)
    mfe = float(getattr(pos, "mfe_pct", 0.0) or 0.0)
    if cur_pnl > mfe:
        pos.mfe_pct = cur_pnl
        mfe = cur_pnl
        setattr(pos, "_monitor_state_dirty", True)
    if mfe < threshold:
        return
    is_short = str(getattr(pos, "direction", "long") or "long").strip().lower() == "short"
    lock_sl = ep * 0.998 if is_short else ep * 1.002
    from core.execution.exit_layers import get_profit_floor, set_profit_floor

    if not is_short and lock_sl > get_profit_floor(pos):
        set_profit_floor(pos, lock_sl, source="mfe_profit_lock")
        log.info(
            "[MFE_LOCK] %s MFE=%.3%% → floor locked at %.6f",
            getattr(pos, "pair", "?"),
            mfe * 100,
            lock_sl,
        )


def _maybe_raise_stop_loss_after_peak(pos: Position) -> None:
    """Ratchet profit_floor to breakeven+fees after a meaningful peak — blocks profit→SL."""
    if not bool(getattr(config, "LIVE_EARLY_SL_RATCHET_ENABLED", True)):
        return
    peak = float(pos.peak_profit_pct or 0.0)
    if bool(getattr(config, "PROFIT_WATCH_ENABLED", True)):
        min_peak = float(getattr(config, "PROFIT_WATCH_TRIGGER_PCT", 0.005) or 0.005)
    else:
        min_peak = float(getattr(config, "PEAK_SL_RAISE_MIN_PCT", 0.005) or 0.005)
    if peak < min_peak:
        return
    if bool(getattr(pos, "profit_watch_active", False)):
        _apply_profit_watch_sl_lock(pos)
        return
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return
    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return
    floor_sl = ep * (1.0 + _breakeven_floor_pct())
    if _recovery_blocks_profit_sl_ratchet(pos, proposed_sl=floor_sl):
        return
    from core.execution.exit_layers import get_profit_floor, set_profit_floor

    if floor_sl > get_profit_floor(pos):
        set_profit_floor(pos, floor_sl, source="peak_breakeven_ratchet")


def _enforce_live_min_stop_width(pos: Position) -> None:
    """Keep hard stop at least LIVE_MIN_STOP_LOSS_PCT below entry (long)."""
    min_sl_pct = float(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0) or 0)
    if min_sl_pct <= 0:
        return
    if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
        return
    ep = float(pos.entry_price or 0.0)
    if ep <= 0:
        return
    from core.execution.exit_layers import get_hard_stop_loss, set_hard_stop_loss

    cur_sl = get_hard_stop_loss(pos)
    if cur_sl > ep:
        return
    widest_sl = ep * (1.0 - min_sl_pct)
    if cur_sl <= 0 or cur_sl > widest_sl:
        set_hard_stop_loss(pos, widest_sl, source="min_sl_width")
        log.info(
            "[MIN_SL_WIDTH] pair=%s hard_sl→%s min_room=%.1f%%",
            getattr(pos, "pair", "?"),
            _fmt_price(widest_sl),
            min_sl_pct * 100.0,
        )


def _update_unrealized_peak(pos: Position, current_price: float) -> None:
    """Track peak unrealized return for drawdown-from-peak (PQS factor)."""
    px = _monitor_price_with_ws_tick(pos, current_price)
    profit_pct = _signed_profit_pct(pos, px)
    prev_peak = float(pos.peak_profit_pct or 0.0)
    if profit_pct > prev_peak:
        pos.peak_profit_pct = profit_pct
        setattr(pos, "_monitor_state_dirty", True)

    # ── PATCH 38/38B: MAE (max adverse excursion).
    # Sebelum patch ini mae_pct SELALU 0.0 -> lose_lesson_engine tidak
    # pernah belajar dari kerugian, dan tidak bisa dibedakan "kena stop
    # karena noise" vs "arah salah".
    #
    # PENTING (temuan uji 38B): MAE DIHITUNG DARI HARGA NYATA
    # (current_price), BUKAN dari `px` yang sudah dipaksa naik oleh
    # _monitor_price_with_ws_tick(). Fungsi itu memilih harga TERBESAR
    # (dirancang untuk peak), sehingga profit_pct tak pernah negatif dan
    # MAE jadi positif -- mustahil. Bukti: uji px=101 -> mae 0.01.
    #
    # Hanya mencatat saat NEGATIF (MAE = kerugian maksimum).
    # mae_pct None = belum pernah minus (BEDA dari 0.0).
    try:
        _ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
        _raw = float(current_price or 0.0)
        if _ep > 0 and _raw > 0:
            _dir = str(getattr(pos, "direction", "long") or "long").lower()
            _cur = ((_ep - _raw) / _ep) if _dir == "short" else ((_raw - _ep) / _ep)
            if _cur < 0.0:
                _prev_mae = getattr(pos, "mae_pct", None)
                if _prev_mae is None or _cur < float(_prev_mae):
                    pos.mae_pct = _cur
                    pos.mae_price = float(_raw)
                    pos.mae_ts = float(time.time())
                    setattr(pos, "_monitor_state_dirty", True)
    except Exception:
        pass
    _apply_experiment_mfe_profit_lock(pos, px)
    _apply_breakeven_ratchet(pos)
    maybe_arm_profit_watch(pos, px)
    _maybe_raise_stop_loss_after_peak(pos)
    _enforce_live_min_stop_width(pos)
    sync_published_profit_floor_to_stop(pos, current_price=px)
    if px > 0:
        hi = float(getattr(pos, "highest_price_seen", 0) or 0)
        if px > hi:
            pos.highest_price_seen = px
            setattr(pos, "_monitor_state_dirty", True)


def _tembus_stop_darurat(pos: Position, current: float) -> bool:
    """Rugi posisi tanpa stop sudah mencapai batas darurat (long maupun short)."""
    batas = float(getattr(config, "H48_STOP_DARURAT_PCT", 0.15) or 0.15)
    return float(pos.entry_price or 0) > 0 and _signed_profit_pct(pos, current) <= -batas


def _is_non_suppressible_exit(reason: str, pos: Position | None = None) -> bool:
    """Peak-profit, emergency-stop and user-close exits must never be blocked by recovery grace."""
    u = (reason or "").upper()
    if "STOP_DARURAT" in u or "OWNER_CLOSE" in u:
        return True
    if "PROFIT FLOOR" in u and str(getattr(pos, "direction", "") or "").lower() == "short":
        return True                       # kunci untung short; padanannya di long ("PROFIT LOCK") sudah bebas
    if "PROFIT LOCK" in u:
        return True
    if "PROFIT WATCH" in u:
        return True
    if "SPIKE GIVEBACK" in u:
        return True
    if "TRAILING STOP" in u and pos is not None:
        peak = float(getattr(pos, "peak_profit_pct", 0) or 0)
        trigger = float(getattr(config, "PROFIT_LOCK_TRIGGER", 0.012) or 0.012)
        if peak >= trigger:
            return True
    return False


def _aggressive_exit_reason(reason: str) -> bool:
    """Widen limit offset for exits that must not stall on spread (TP/SL/trail/time)."""
    u = (reason or "").upper()
    return any(
        k in u
        for k in (
            "DEADLOCK",
            "MAX SWING",
            "FUSE",
            "TAKE PROFIT",
            "TRAILING",
            "STOP LOSS",
            "PROFIT LOCK",
            "PROFIT WATCH",
            "SPIKE GIVEBACK",
            "TIME EXIT",
            "ROTATION",
            "QUALITY",
            "ADAPTIVE",
        )
    )


# ─────────────────────────────────────────────────────────────────────────
# SELL WITH RECONCILIATION
# ─────────────────────────────────────────────────────────────────────────

def sell_with_reconciliation(
    exchange,
    pair:               str,
    qty:                float,
    order_type:         str   = "limit",
    reason:             str   = "",
    quote_cash_before: float = 0.0,
    max_retries:        int   = 3,
    retry_delay:        float = 4.0,
    aggressive_exit:    bool  = False,
) -> dict:
    """
    Execute a sell order — exchange-aware: Bybit or Indodax.
    Returns backward-compatible dict.
    """
    _exchange_mode = str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower()

    from exchange_executor import limit_sell

    last_raw: dict = {}
    for attempt in range(max(1, int(max_retries or 1))):
        raw = limit_sell(pair=pair, qty=qty)
        last_raw = raw
        success = raw.get("status") == "filled"
        if success and float(raw.get("filled_qty") or 0) > 0:
            fill_price = float(raw.get("fill_price", 0) or 0)
            filled_qty = float(raw.get("filled_qty", 0) or 0)
            notional = float(raw.get("notional_usdt", 0) or 0)
            return {
                "success": True,
                "order_id": str(raw.get("order_id") or ""),
                "filled": True,
                "retried": attempt > 0,
                "detail": f"{_exchange_mode}_filled",
                "filled_qty": filled_qty,
                "fill_price": fill_price,
                "received_quote": notional,
                "partial": False,
                "fill_count": int(raw.get("fill_count") or 1),
            }
        detail = str(raw.get("reason") or "")
        retriable = any(
            k in detail
            for k in ("170131", "Insufficient balance", "sell_qty_zero_after_clamp", "Account has insufficient")
        )
        if retriable and attempt + 1 < max_retries:
            log.warning(
                "[SELL_RETRY] pair=%s attempt=%s/%s reason=%r",
                pair,
                attempt + 1,
                max_retries,
                detail[:120],
            )
            time.sleep(retry_delay)
            continue
        break
    raw = last_raw
    success = raw.get("status") == "filled"
    fill_price = float(raw.get("fill_price", 0) or 0)
    filled_qty = float(raw.get("filled_qty", 0) or 0)
    notional = float(raw.get("notional_usdt", 0) or 0)
    return {
        "success": success,
        "order_id": str(raw.get("order_id") or ""),
        "filled": success and filled_qty > 0,
        "retried": max_retries > 1,
        "detail": raw.get("reason", f"{_exchange_mode}_filled") if not success else f"{_exchange_mode}_filled",
        "filled_qty": filled_qty,
        "fill_price": fill_price,
        "received_quote": notional,
        "partial": False,
        "fill_count": int(raw.get("fill_count") or (1 if filled_qty > 0 else 0)),
    }

# ─────────────────────────────────────────────────────────────────────────
# PAPER EXECUTION ENGINE
# ─────────────────────────────────────────────────────────────────────────

class PaperExecutionEngine:
    """
    Simulated execution for paper trading mode.

    ISOLATED: Paper positions have position_type="paper" and are stored in
    paper_positions.json. They NEVER affect:
      - live risk state (open_positions counter)
      - live recovery
      - live capital tracker
      - live max_positions gate

    The live trading loop checks risk.state.open_positions, which only
    counts LIVE positions. Paper engine is invisible to that counter.
    """

    def __init__(self) -> None:
        # Paper-only counters — completely separate from live risk state
        self.open_positions: list[Position] = []  # PAPER positions only
        self.pending_orders: list = []
        self._balance: float = getattr(config, "PAPER_STARTING_BALANCE_QUOTE", 10_000_000)
        self._trade_log: list = []
        self._paper_pnl: float = 0.0
        self._last_open_position_detail: str = ""
        self.mode = "paper"
        self.current_btc_bias = "neutral"
        # Hybrid screening uses Binance/WS — no live exchange orders required.
        self._exchange_ready = True
        log.info(
            f"[PAPER ENGINE] started | balance={self._balance:,.0f} USDT | "
            f"ISOLATED from live trading state"
        )

    def get_balance(self) -> float:
        """Returns PAPER cash balance — never affects live capital."""
        return self._balance

    def paper_open_mtm(self) -> tuple[float, float]:
        """
        Compute mark-to-market value of all open paper positions.

        Returns:
            (open_value, unrealized_pnl)
            open_value    = sum of current market value (qty × current_price)
            unrealized_pnl = open_value - sum of cost basis (qty × entry_price)

        Used by _update_equity() to compute full economic equity:
            total_equity = cash + open_value
        """
        open_value = 0.0
        unrealized = 0.0
        for pos in self.open_positions:
            p = _unwrap_position(pos)
            if p is None:
                continue
            qty = float(getattr(p, "qty", 0) or 0)
            entry = float(getattr(p, "entry_price", 0) or 0)
            if qty <= 0:
                continue
            # Get current price from ticker (best-effort; fall back to entry)
            try:
                tick = self._ticker_snapshot(p.pair)
                current = float(tick.get("last") or tick.get("bid") or 0)
            except Exception:
                current = 0.0
            if current <= 0:
                current = entry  # no price change assumed
            try:
                from core.short.shortlib import is_short as _is_sh, nilai_posisi as _nv
                _sh = _is_sh(p)
            except Exception:
                _sh, _nv = False, None
            market_val = _nv(entry, qty, current, True) if _sh and entry > 0 else qty * current      # short: margin + pnl (qty*(2*entry-harga))
            cost_basis = qty * entry if entry > 0 else market_val
            open_value += market_val
            unrealized += market_val - cost_basis
        return round(open_value, 4), round(unrealized, 4)

    def paper_total_equity(self) -> float:
        """Full economic equity: cash + market value of open positions."""
        open_val, _ = self.paper_open_mtm()
        return round(self._balance + open_val, 4)

    def live_position_count(self) -> int:
        """Returns 0 — paper engine has no live positions."""
        return 0

    def _ticker_snapshot(self, pair: str) -> dict:
        """Lightweight ticker dict for PQS (WS realtime first, then REST)."""
        try:
            from core.exchange.bybit_public_ws_hybrid import fetch_ticker_from_public_ws
            from core.exchange.realtime_tier3_fallback import tier3_fallback_active

            if not tier3_fallback_active():
                ws_t = fetch_ticker_from_public_ws(pair, realtime=True)
                if ws_t and float(ws_t.get("last") or 0) > 0:
                    return dict(ws_t)
        except Exception:
            pass
        try:
            import data as d

            t = d.fetch_ticker(pair)
            if isinstance(t, dict) and t:
                return dict(t)
        except Exception:
            pass
        return {
            "last":   0.0,
            "bid":    0.0,
            "ask":    0.0,
            "volume": 0.0,
            "high":   0.0,
            "low":    0.0,
        }

    def open_position(self, signal, qty: float = 0.0) -> Optional[Position]:
        """Open a simulated paper position. Tagged position_type='paper'."""
        self._last_open_position_detail = ""
        try:
            from strategy import Signal as _Signal
        except ImportError:
            _Signal = None

        if _Signal and not isinstance(signal, _Signal):
            self._last_open_position_detail = "error:invalid_signal_type"
            log.error(f"[PAPER] open_position: not a Signal: {type(signal)}")
            return None

        ok_asym, asym_reason = _prepare_asym_guard_for_open(self, signal)
        if not ok_asym:
            self._last_open_position_detail = f"reject:asym_guard:{asym_reason}"
            return None

        from core.risk.risk import effective_max_open_positions as _eff_max
        alloc = confidence_weighted_allocation(
            balance_quote   = self._balance,
            max_positions = _eff_max(),
            portfolio_pct = getattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80),
            final_score   = getattr(signal, "final_score", 0.55),
            btc_bias      = self.current_btc_bias,
            regime        = getattr(signal, "regime", "UNKNOWN"),
        )
        if alloc <= 0:
            self._last_open_position_detail = "treasury:allocation_zero_or_below_minimum"
            return None

        cost       = min(alloc, self._balance)
        mid_entry  = float(signal.entry or 0)
        actual_qty = cost / mid_entry if mid_entry > 0 else 0.0
        if actual_qty <= 0:
            return None

        try:
            from core.risk.signal_rr_guard import validate_long_entry_rr

            _strat = str(getattr(signal, "strategy_name", "") or "")
            _ep = float(signal.entry)
            _atr = float(getattr(signal, "atr", 0) or 0)
            _atr_pct = (_atr / _ep) if _ep > 0 else 0.0
            _rr_ok, _, _rr_reason = validate_long_entry_rr(
                pair=signal.pair,
                entry=_ep,
                stop_loss=float(signal.stop_loss),
                take_profit=float(signal.take_profit),
                strategy_name=_strat,
                regime=str(getattr(signal, "regime", "") or ""),
                atr_pct=_atr_pct,
            )
            if not _rr_ok:
                self._last_open_position_detail = f"reject:planned_rr:{_rr_reason}"
                return None
        except Exception:
            log.debug("[PAPER_RR_GUARD] skipped", exc_info=True)

        entry_ticker = self._ticker_snapshot(signal.pair)
        fee_entry = 0.0
        mid_entry_stored = mid_entry
        effective_entry = mid_entry
        try:
            from core.execution.paper_cost_model import paper_costs_enabled, paper_entry_fill

            if paper_costs_enabled():
                ent = paper_entry_fill(
                    mid_entry,
                    actual_qty,
                    pair=str(signal.pair),
                    ticker=entry_ticker,
                )
                actual_qty = float(ent["qty"])
                effective_entry = float(ent["effective_price"])
                cost = float(ent["entry_notional"])
                fee_entry = float(ent["fee_entry_quote"])
                mid_entry_stored = mid_entry
        except Exception:
            log.debug("[PAPER COST] entry fill skipped", exc_info=True)

        if cost + fee_entry > self._balance:
            self._last_open_position_detail = "treasury:insufficient_balance_for_entry_and_fee"
            return None

        self._balance -= cost + fee_entry

        pos = Position(
            id            = uuid.uuid4().hex[:8],
            pair          = signal.pair,
            direction     = signal.direction,
            entry_price   = effective_entry,
            qty           = actual_qty,
            real_qty      = actual_qty,
            stop_loss     = signal.stop_loss,
            take_profit   = signal.take_profit,
            initial_take_profit=float(signal.take_profit),
            atr           = signal.atr,
            strategy_name = getattr(signal, "strategy_name", ""),
            entry_tf = str(getattr(signal, "entry_tf", "") or ""),
            signal_score  = getattr(signal, "signal_score",  0),
            regime        = getattr(signal, "regime", ""),
            final_score   = getattr(signal, "final_score", 0.0),
            btc_bias      = self.current_btc_bias,
            position_type = "paper",   # ← CRITICAL: tagged as paper
            feature_snapshot_id=str(getattr(signal, "feature_snapshot_id", "") or ""),
            feature_payload=getattr(signal, "feature_payload", None),
            asset_class=str(getattr(signal, "asset_class", "") or ""),
            strategy_type=str(getattr(signal, "strategy_type", "") or ""),
            trap_at_entry=float(getattr(signal, "trap_at_entry", 0) or 0),
            exec_quality_at_entry=float(getattr(signal, "exec_quality_at_entry", 0) or 0),
            spread_at_entry=float(getattr(signal, "spread_at_entry", 0) or 0),
            direction_bias=str(getattr(signal, "direction_bias", "") or ""),
            continuation_exhausted=bool(getattr(signal, "continuation_exhausted", False)),
            # ── FIX: carry decision-time features onto the Position ──────
            # These exist on Signal (strategy.Signal) but were never copied,
            # so record_trade()'s getattr(pos, ...) silently returned 0.0 for
            # every trade. That starved the setup-cluster key (_cluster_key),
            # which then collapsed every trade into one bucket, and left the
            # trade history with no entry-quality data to audit.
            rsi_at_entry=float(getattr(signal, "rsi_at_entry", 0) or 0),
            adx_at_entry=float(getattr(signal, "adx_at_entry", 0) or 0),
            ml_confidence=float(getattr(signal, "ml_confidence", 0) or 0),
            final_edge_score=float(getattr(signal, "final_edge_score", 0) or 0),
            calibrated_confidence=float(
                getattr(signal, "calibrated_confidence", 0) or 0
            ),
            trap_probability=float(getattr(signal, "trap_probability", 0) or 0),
            structure_score=float(getattr(signal, "structure_score", 0) or 0),
            memory_adjustment=float(getattr(signal, "memory_adjustment", 0) or 0),
            **collect_entry_context(str(getattr(signal, "pair", "") or ""), self),
            continuation_quality=float(
                getattr(signal, "continuation_quality", 0) or 0
            ),
            regime_strength=int(getattr(signal, "regime_strength", 0) or 0),
            vol_ratio=float(getattr(signal, "vol_ratio", 1.0) or 1.0),
            # PATCH 44: gate mana yang mengizinkan entry (stoch /
            # oversold_reversal / both / breakout). Dipakai untuk mengukur
            # alpha per-gate dari trade history.
            entry_gate=str(getattr(signal, "entry_gate", "") or ""),
        )
        pos.hard_stop_loss = float(signal.stop_loss or 0)
        pos.ensure_exit_layers()
        pos.last_good_mark = float(effective_entry or 0)
        try:
            pos.paper_mid_entry = float(mid_entry_stored)  # type: ignore[attr-defined]
            pos.fee_entry_quote = float(fee_entry)  # type: ignore[attr-defined]
        except Exception:
            pass
        _attach_experiment_arm(signal, pos)
        self.open_positions.append(pos)
        _tag_asym_guard_position(self, signal, pos)
        try:
            from core.execution.live_min_notional_gate import record_live_entry_opened

            record_live_entry_opened(self)
        except Exception:
            log.debug("[DAILY_ENTRY_CAP] paper record skipped", exc_info=True)
        try:
            from core.ops.wallet_monitoring import on_position_opened

            on_position_opened(self, str(pos.pair))
        except Exception:
            pass

        try:
            from core.persistence.live_trade_ledger import append_live_history_event

            append_live_history_event(
                timestamp=time.time(),
                cycle=int(getattr(self, "_runtime_cycle", 0) or 0),
                trade_uuid=str(pos.id),
                position_uuid=str(pos.id),
                pair=str(pos.pair),
                side="LONG" if str(pos.direction).lower() != "short" else "SHORT",
                strategy=str(pos.strategy_name or ""),
                policy=str(getattr(signal, "policy_id", "") or pos.strategy_name or ""),
                entry_price=float(pos.entry_price or 0.0),
                exit_price=0.0,
                size=float(pos.qty or 0.0),
                notional=float((pos.entry_price or 0.0) * (pos.qty or 0.0)),
                pnl=0.0,
                pnl_pct=0.0,
                hold_seconds=0.0,
                exit_reason="ENTRY",
                market_regime=str(pos.regime or ""),
                expectancy=float(getattr(signal, "continuation_quality", 0) or 0.0),
                confidence=float(getattr(signal, "ml_confidence", 0) or getattr(signal, "final_score", 0) or 0.0),
                live_or_shadow="live",
                status="ENTRY",
            )
        except Exception:
            log.debug("[LIVE_HISTORY_APPEND] entry append failed", exc_info=True)

        # Save to paper_positions.json only — never to live_positions.json
        try:
            from core.recovery.position_recovery import save_position_on_open as _save
            _save(
                pair=pos.pair, entry_price=pos.entry_price, qty=pos.qty,
                position_id=pos.id, opened_at=pos.opened_at,
                stop_loss=pos.stop_loss, take_profit=pos.take_profit,
                atr=pos.atr, strategy_name=pos.strategy_name, regime=pos.regime,
                mode="paper",   # ← explicit paper mode → paper_positions.json
                position=pos,
            )
        except Exception as e:
            log.debug(f"[PAPER] position save failed (non-critical): {e}")

        try:
            from core.persistence.paper_wallet_state import persist_paper_engine_balance

            persist_paper_engine_balance(self)
        except Exception:
            log.debug("[PAPER] wallet persist on open skipped", exc_info=True)

        log.info(
            f"[PAPER POSITION] OPEN {pos.pair} | "
            f"mid={mid_entry_stored:,.6f} fill={pos.entry_price:,.6f} qty={pos.qty:.6f} "
            f"cost={cost:,.2f} fee={fee_entry:.4f} USDT | "
            f"sl={pos.stop_loss:,.0f} tp={pos.take_profit:,.0f} | "
            f"score={pos.final_score:.3f} regime={pos.regime} | "
            f"fill=monitor price at cycle poll (inherent paper latency gap) | "
            f"[ISOLATED — does NOT affect live max_positions]"
        )
        return pos

    def check_positions(self) -> list[Position]:
        """
        Poll all PAPER open positions against current prices.
        Returns list of CLOSED paper positions (never tuples, never live).
        """
        closed: list[Position] = []
        still_open: list[Position] = []

        btc_pair = str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT")
        btc_snap = self._ticker_snapshot(btc_pair)

        from core.risk.position_quality_score import compute_position_quality

        for raw_pos in self.open_positions:
            pos = _unwrap_position(raw_pos)
            if pos is None:
                log.error(f"[CHECK_POS] Skipping unparseable paper position: {type(raw_pos)}")
                continue

            try:
                coin_snap = self._ticker_snapshot(pos.pair)
                current = resolve_monitor_price(pos.pair, coin_snap, pos)
                if current <= 0:
                    still_open.append(pos)
                    continue

                _is_short_pos = str(getattr(pos, "direction", "long") or "long").strip().lower() == "short"
                if _is_short_pos:
                    # SHORT (13 Okt 2026): mesin PQS/trailing/peak di bawah mengasumsikan long -> short memakai pelacak sendiri
                    _short_track(pos, current)
                    pqs_result = None
                else:
                    _update_unrealized_peak(pos, current)

                    pqs_result = compute_position_quality(
                        pos,
                        current,
                        btc_ticker=btc_snap,
                        coin_ticker=coin_snap,
                        btc_bias=self.current_btc_bias,
                    )
                    atr_val = float(pos.atr or 0.0)
                    if atr_val <= 0 and current > 0:
                        atr_val = current * 0.01
                    if not getattr(pos, "safe_mode", False):
                        compute_trailing_stop(
                            pos,
                            current,
                            atr_val,
                            pos.regime or "UNKNOWN",
                        )

                exit_reason = self._check_exit(pos, current, pqs_result)

                if exit_reason:
                    # PARTIAL EXIT: kurangi qty SEBELUM pnl & kas dihitung (18 Okt 2026: dulu sesudahnya, sehingga pnl/kas
                    # porsi 30% dihitung dari seluruh posisi lalu sisa dibuka lagi -> untung tercatat ganda), sisa dibuka ulang
                    _partial_remainder = 0.0
                    _fee_entry_sisa = 0.0
                    if str(exit_reason).startswith(("HERMES_PARTIAL_EXIT:", "TANGGA_PARTIAL_EXIT:")):
                        try:
                            _pct = float(exit_reason.split(":")[1])
                            _orig_qty = float(pos.qty or 0)
                            _sell_qty = _orig_qty * (_pct / 100.0)
                            _partial_remainder = _orig_qty - _sell_qty
                            if _sell_qty > 0 and _partial_remainder > 0:
                                _fee_e = float(getattr(pos, "fee_entry_quote", 0) or 0)
                                _fee_entry_sisa = _fee_e * (_partial_remainder / _orig_qty)
                                pos.fee_entry_quote = _fee_e - _fee_entry_sisa  # type: ignore[attr-defined]
                                pos.qty = _sell_qty
                                pos._partial_remainder_qty = _partial_remainder
                                pos._partial_fee_entry_sisa = _fee_entry_sisa
                                log.info("[PARTIAL] %s: sell %.2f%% (%.4f of %.4f)",
                                         pos.pair, _pct, _sell_qty, _orig_qty)
                        except Exception as _pe:
                            log.warning("[PARTIAL] parse error: %s", _pe)
                    exit_ticker = coin_snap
                    mid_exit = float(current)
                    mid_entry = float(getattr(pos, "paper_mid_entry", 0) or pos.entry_price or 0)
                    fee_entry_preset = float(getattr(pos, "fee_entry_quote", 0) or 0)
                    try:
                        from core.execution.paper_cost_model import (
                            log_paper_cost_summary,
                            paper_close_economics,
                            paper_costs_enabled,
                        )

                        if paper_costs_enabled():
                            bd = paper_close_economics(
                                entry_mid=mid_entry,
                                exit_mid=mid_exit,
                                qty=float(pos.qty),
                                pair=str(pos.pair),
                                exit_ticker=exit_ticker,
                                fee_entry_preset=fee_entry_preset,
                                direction="short" if _is_short_pos else "long",
                                hold_s=max(0.0, time.time() - float(getattr(pos, "opened_at", 0) or time.time())),
                            )
                            pnl = float(bd["pnl_quote"])
                            gross_pnl = float(bd["pnl_gross_mid_quote"])
                            total_fee = float(bd["fee_paid_quote"])
                            exit_effective = float(bd["exit_effective"])
                            pos.exit_price = exit_effective
                            pos.pnl = pnl
                            pos.pnl_gross_quote = gross_pnl
                            # FIX: set pnl_pct so memory/exit review can read it
                            if mid_entry > 0:
                                pos.pnl_pct = ((mid_entry - mid_exit) if _is_short_pos else (mid_exit - mid_entry)) / mid_entry * 100.0
                            else:
                                pos.pnl_pct = 0.0  # type: ignore[attr-defined]
                            pos.fee_paid_quote = total_fee  # type: ignore[attr-defined]
                            pos.fee_exit_quote = float(bd["fee_exit_quote"])  # type: ignore[attr-defined]
                            pos.slippage_cost_quote = float(bd["slippage_cost_quote"])  # type: ignore[attr-defined]
                            pos.spread_cost_quote = float(bd["spread_cost_quote"])  # type: ignore[attr-defined]
                            pos.total_execution_drag_quote = float(  # type: ignore[attr-defined]
                                bd["total_execution_drag_quote"]
                            )
                            # 7 Okt 2026: SALINAN TETAP hasil bersih mesin biaya penuh. pos.pnl/fee_* bisa ditimpa belakangan oleh
                            # apply_fees_to_position (mis. exit_failure_classifier) dengan hitungan fee-saja; record_trade membaca atribut
                            # *_net_paper ini agar catatan trade selalu sama dengan dompet dan Telegram.
                            pos.pnl_net_paper = pnl  # type: ignore[attr-defined]
                            pos.pnl_gross_mid_net_paper = gross_pnl  # type: ignore[attr-defined]
                            pos.pnl_pct_mid_net_paper = float(pos.pnl_pct)  # type: ignore[attr-defined]
                            pos.fee_paid_net_paper = total_fee  # type: ignore[attr-defined]
                            pos.fee_exit_net_paper = float(bd["fee_exit_quote"])  # type: ignore[attr-defined]
                            if _is_short_pos:                                         # short: kas menerima margin + pnl bersih (biaya sudah termasuk)
                                self._balance += float(bd["cash_credit"])  # type: ignore[index]
                            else:
                                self._balance += float(bd["exit_notional"]) - float(bd["fee_exit_quote"])  # type: ignore[index]
                            # v3.1-cost-aware: pajak final atas NILAI JUAL (bukan untung), termasuk saat rugi — hanya posisi BERTANDA (dibuka sesudah profil aktif)
                            try:
                                from core.risk.cost_profile import pajak_jual as _pajak_jual
                                _tax = float(_pajak_jual(pos, float(bd.get("tax_base", bd["exit_notional"]))))
                                if _tax > 0:
                                    pnl -= _tax
                                    self._balance -= _tax
                                    pos.pnl = pnl
                                    pos.pnl_net_paper = pnl  # type: ignore[attr-defined]
                                    pos.tax_paid_quote = _tax  # type: ignore[attr-defined]
                                    pos.cost_profile = "v3.1-cost-aware"  # type: ignore[attr-defined]
                                    log.info("[COST_PROFILE] %s pajak jual %.4f USDT (nilai jual %.2f) -> pnl bersih %.4f", pos.pair, _tax, float(bd["exit_notional"]), pnl)
                            except Exception:
                                log.debug("[COST_PROFILE] pajak gagal dihitung", exc_info=True)
                            log_paper_cost_summary(str(pos.pair), bd)
                        else:
                            raise RuntimeError("paper_costs_disabled")
                    except Exception:
                        if _is_short_pos:                                  # fallback short: pnl = (entry-exit)*qty - fee; kas = margin + pnl
                            _q = float(pos.qty)
                            _fee = (float(pos.entry_price) + float(current)) * _q * 0.001
                            gross_pnl, total_fee = (float(pos.entry_price) - float(current)) * _q, _fee
                            fee_buy = fee_sell = _fee / 2.0
                            net_pnl = gross_pnl - _fee
                            self._balance += float(pos.entry_price) * _q + net_pnl
                        else:
                            gross_pnl, fee_buy, fee_sell, total_fee, net_pnl = _taker_fee_model_pnl_quote(
                                float(pos.entry_price),
                                float(current),
                                float(pos.qty),
                            )
                        pnl = net_pnl
                        pos.exit_price = current
                        pos.pnl = pnl
                        pos.pnl_pct = ((float(pos.entry_price or 0) - current if _is_short_pos else current - float(pos.entry_price or 0)) / float(pos.entry_price or 1)) * 100.0 if float(pos.entry_price or 0) > 0 else 0.0
                        if not _is_short_pos:
                            self._balance += current * pos.qty - fee_sell
                        total_fee = total_fee
                        log.info(
                            "[PAPER COST] %s fee=%.4f slippage=0 spread=0 total_drag=%.4f USDT (legacy fee-only)",
                            pos.pair,
                            total_fee,
                            gross_pnl - pnl,
                        )

                    pos.exit_reason = exit_reason
                    # Tandai perintah exit otak sebagai TERPAKAI — hanya
                    # setelah posisi benar-benar ditutup. Tanpa ini, satu
                    # perintah exit akan dieksekusi berulang tiap siklus.
                    try:
                        _bx = getattr(pos, "_brain_exit_id", "")
                        if _bx:
                            from core.brain import exits as _be
                            _be.tandai_terpakai(_bx)
                    except Exception:
                        pass
                    # Tandai perintah exit otak sebagai TERPAKAI — hanya
                    # setelah posisi BENAR-BENAR ditutup. Tanpa ini, satu
                    # perintah exit akan dieksekusi berulang tiap siklus.
                    try:
                        _bx = getattr(pos, "_brain_exit_id", "")
                        if _bx:
                            from core.brain import exits as _be
                            _be.tandai_terpakai(_bx)
                    except Exception:
                        pass

                    # ── KRITIS (fix 25 Sep 2026): blok penutupan posisi HARUS
                    # di luar try/except. Sebelumnya blok ini terjebak DI DALAM
                    # `except` (unreachable), sehingga closed.append(pos) dan
                    # penghapusan posisi tidak pernah jalan. Akibatnya posisi
                    # tetap ada di open_positions dan `self._balance +=
                    # exit_notional` (baris ~2754) mengkredit ulang tiap
                    # siklus -> kas simulasi meledak.
                    pos.closed_at = time.time()
                    self._paper_pnl += pnl
                    self._trade_log.append(pos)
                    closed.append(pos)

                    # Umpan balik ke jurnal kandidat. Murni pencatatan —
                    # tidak melempar, tidak mengubah pos. Lihat
                    # core/ai_journal/outcome_hook.py untuk alasannya.
                    try:
                        from core.ai_journal.outcome_hook import catat_hasil

                        catat_hasil(pos, pnl_quote=pnl, exit_reason=str(exit_reason))
                    except Exception:
                        pass
                    try:                                                   # hasil trade eksplorasi (untuk menutup eksplorasi bila terbukti rugi)
                        from core.risk import eksplorasi as _eks_m

                        _eks_m.catat_hasil_eksplor(pos)
                    except Exception:
                        pass
                    try:                                                   # hasil trade belajar (data pembelajaran rutin)
                        from core.brain import trade_belajar as _tb_m

                        _tb_m.catat_hasil_belajar(pos)
                    except Exception:
                        pass
                    try:                                                   # hasil per gaya trading (belajar gaya mana cocok)
                        from core.brain import gaya_adaptif as _gaya_m

                        _gaya_m.catat_hasil_trade(pos, pnl_quote=pnl)
                    except Exception:
                        pass

                    # WAJIB: hapus dari penyimpanan paper.
                    try:
                        from core.recovery.position_recovery import remove_position_on_close as _rm

                        _rm(pos.pair, position_id=pos.id, mode="paper")
                    except Exception:
                        pass

                    log.info(
                        "[PAPER POSITION] CLOSE %s | reason=%s | mid_entry=%.6f mid_exit=%.6f | "
                        "gross_pnl=%+.2f fee=%.4f net_pnl=%+.2f USDT | hold=%.0fmin | "
                        "exit=monitor/candle price at cycle poll (not signal-fire tick) | arah=%s | "
                        "[ISOLATED — does NOT affect live risk state]",
                        pos.pair,
                        exit_reason,
                        mid_entry,
                        mid_exit,
                        gross_pnl,
                        total_fee,
                        pnl,
                        pos.hold_minutes,
                        "SHORT" if _is_short_pos else "LONG",
                    )
                else:
                    still_open.append(pos)

            except Exception as e:
                log.error(f"[PAPER CHECK_POS] {getattr(pos, 'pair', '?')} error: {e}", exc_info=True)
                still_open.append(pos)

        # PARTIAL EXIT: re-open with remainder qty
        for _closed_pos in list(closed):
            _rem = float(getattr(_closed_pos, "_partial_remainder_qty", 0) or 0)
            if _rem > 0:
                try:
                    from execution import Position as _Pos
                    import uuid as _uuid
                    _rp = _Pos(
                        id=str(_uuid.uuid4())[:12],
                        pair=_closed_pos.pair,
                        direction=getattr(_closed_pos, "direction", "long"),
                        entry_price=_closed_pos.entry_price,
                        qty=_rem,
                        real_qty=_rem,
                        stop_loss=_closed_pos.stop_loss,
                        take_profit=_closed_pos.take_profit,
                        atr=getattr(_closed_pos, "atr", 0),
                        opened_at=getattr(_closed_pos, "opened_at", time.time()),
                        registered=False,
                        position_type="paper",
                        strategy_name=getattr(_closed_pos, "strategy_name", "HERMES"),
                        signal_source="PARTIAL_REMAIN",
                    )
                    _rp.hard_stop_loss = getattr(_closed_pos, "hard_stop_loss", 0)
                    _rp.fee_entry_quote = float(getattr(_closed_pos, "_partial_fee_entry_sisa", 0) or 0)   # biaya masuk porsi sisa
                    if getattr(_closed_pos, "paper_mid_entry", 0):
                        _rp.paper_mid_entry = _closed_pos.paper_mid_entry
                    for _atr_k in ("gaya", "trail_peak", "tangga", "profit_floor", "peak_profit_pct", "eksplorasi", "entry_reason",
                                   "mfe_pct", "cost_tagged", "trading_style"):                                 # sisa posisi mewarisi keadaan exit
                        if hasattr(_closed_pos, _atr_k):
                            try:
                                setattr(_rp, _atr_k, getattr(_closed_pos, _atr_k))
                            except Exception:
                                pass
                    still_open.append(_rp)
                    log.info("[PARTIAL] %s: re-opened %.4f qty (remainder)", _closed_pos.pair, _rem)
                except Exception as _pre:
                    log.warning("[PARTIAL] re-open failed: %s", _pre)

        self.open_positions = still_open
        if closed:
            try:
                from core.persistence.paper_wallet_state import persist_paper_engine_balance

                persist_paper_engine_balance(self)
            except Exception:
                log.debug("[PAPER] wallet persist on close skipped", exc_info=True)
        return closed

    def _check_exit(self, pos: Position, current: float, pqs_result=None) -> str:
        _tangga_awal = int(getattr(pos, "tangga", 0) or 0)
        reason = self._check_exit_core(pos, current, pqs_result)

        # ── EXIT DARI OTAK (25 Sep 2026) ──────────────────────────────
        #
        # Ditempatkan SETELAH pemeriksaan lokal, dan hanya berlaku kalau
        # lokal tidak punya alasan sendiri. Urutan ini disengaja:
        #
        #   stop lokal menang  -> perlindungan modal tidak boleh ditunda
        #                         oleh pendapat LLM
        #   otak menambah      -> Hermes boleh menutup posisi yang menurut
        #                         mesin lokal masih layak ditahan
        #
        # Asimetrinya yang menentukan: menutup lebih awal maksimal
        # kehilangan peluang; menunda stop bisa kehilangan akun.
        #
        # Hermes TIDAK bisa membatalkan atau memperlebar stop — modul
        # exits.py hanya mengembalikan perintah tutup, tidak pernah
        # menyentuh level stop.
        if not reason:
            try:
                from core.brain import exits as _brain_exits

                _perintah = _brain_exits.periksa_posisi(pos)
                if _perintah is not None:
                    log.info(
                        "[%s] EXIT OTAK — %s (conf=%.2f)",
                        getattr(pos, "pair", "?"),
                        _perintah.alasan[:80],
                        _perintah.confidence,
                    )
                    try:
                        setattr(pos, "_brain_exit_id", _perintah.candidate_id)
                    except Exception:
                        pass
                    return _brain_exits.ALASAN_EXIT
            except Exception:
                # Kegagalan di sini = tidak ada perintah exit. Stop/target
                # lokal tetap berlaku sepenuhnya.
                log.debug("[BRAIN_EXIT] pemeriksaan gagal", exc_info=True)

        # PEMBATAL TESIS (21 Okt 2026): rugi + RSI 1 jam berbalik melawan arah setelah >= 2 jam -> keluar (core/strategy/pembatal_tesis.py)
        if not reason:
            try:
                from core.strategy import pembatal_tesis as _pt

                _alasan_pt = _pt.periksa(pos, current)
                if _alasan_pt:
                    log.info("[%s] %s", getattr(pos, "pair", "?"), _alasan_pt)
                    return _alasan_pt
            except Exception:
                log.debug("[PEMBATAL_TESIS] dilewati", exc_info=True)

        if not reason:
            return ""
        if _is_non_suppressible_exit(reason, pos):
            return reason
        try:
            from core.recovery.recovery_stabilization import evaluate_exit_suppression

            suppress, _detail = evaluate_exit_suppression(
                pos,
                reason,
                current=current,
                pqs_result=pqs_result,
            )
            if suppress:
                if reason.startswith("TANGGA_PARTIAL_EXIT"):
                    pos.tangga = _tangga_awal     # belum terjual: anak tangga ini harus dicoba lagi
                return ""
        except Exception:
            log.debug("[RECOVERY] exit suppression check skipped", exc_info=True)
        return reason

    def _exit_short_core(self, pos: Position, current: float) -> str:
        """Exit untuk posisi SHORT (cermin H48): stop di ATAS entry, target di BAWAH, kunci untung bertahap, perintah exit Hermes.

        Urutan: hard stop > perintah Pemilik > target > kunci untung > stop darurat > exit Hermes (dengan penjaga durasi) > kunci darurat saat LLM mati."""
        _pair = str(getattr(pos, "pair", "") or "")
        _entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
        _hs = float(getattr(pos, "hard_stop_loss", 0.0) or getattr(pos, "stop_loss", 0.0) or 0.0)
        _tp = float(getattr(pos, "take_profit", 0.0) or 0.0)
        try:
            if _hs > 0 and current >= _hs:
                log.info("[SHORT] HARD STOP: %s current=%.6f >= hs=%.6f", _pair, current, _hs)
                return "HARD STOP LOSS"
            _oc = getattr(self, "_owner_close", None)
            if _oc and _pair in _oc:
                _oc.discard(_pair)
                log.info("[OWNER_CLOSE] %s (short) ditutup atas perintah Pemilik", _pair)
                return "OWNER_CLOSE"
            _ret = (_entry - current) / _entry if _entry > 0 else 0.0
            _peak = float(getattr(pos, "peak_profit_pct", 0.0) or 0.0)
            if _tp > 0 and current <= _tp:
                log.info("[SHORT] TARGET: %s current=%.6f <= tp=%.6f", _pair, current, _tp)
                return "TAKE PROFIT"
            # kunci untung bertahap: setelah untung >= arm, simpan bagian `keep` dari puncak; harga naik kembali melewati lantai -> keluar
            _arm = float(os.environ.get("SHORT_PROFIT_LOCK_ARM_PCT", "2.0") or 2.0) / 100.0
            _keep = float(os.environ.get("SHORT_PROFIT_LOCK_KEEP", "0.65") or 0.65)
            try:                                                           # gaya adaptif: swing diberi ruang lebih (arm lebih tinggi, simpan bagian puncak lebih kecil)
                from core.brain import gaya_adaptif as _gal
                _gp = getattr(pos, "gaya", None) or _gal.gaya_pair(_pair)
                if _gp in _gal.PROFIL and not os.environ.get("SHORT_PROFIT_LOCK_ARM_PCT"):
                    _arm, _keep = _gal.PROFIL[_gp]["lock_arm"] / 100.0, _gal.PROFIL[_gp]["lock_keep"]
            except Exception:
                pass
            _min_lock = float(os.environ.get("SHORT_PROFIT_LOCK_MIN_PCT", "1.4") or 1.4) / 100.0     # lantai tidak boleh di bawah biaya putaran (~1,3%): kunci untung selalu bersih >= 0
            _jual = tangga_keluar(pos, _ret, _entry, _tp)
            if _jual:
                log.info("[SHORT] TANGGA %d: %s untung %.2f%% -> jual %.0f%%", int(getattr(pos, "tangga", 0)), _pair, _ret * 100, _jual)
                return f"TANGGA_PARTIAL_EXIT:{_jual}"
            _floor_ret = lantai_trailing(_peak, _entry, _tp, getattr(pos, "gaya", None), "short") if not os.environ.get("SHORT_PROFIT_LOCK_ARM_PCT") else (
                max(_peak * _keep, _min_lock) if _peak >= _arm else None)
            if _floor_ret is not None and int(getattr(pos, "tangga", 0) or 0) >= 2:
                _floor_ret = max(_floor_ret, _peak * float(os.environ.get("TANGGA_KEEP_AKHIR", "0.75") or 0.75))   # sisa terakhir: kunci lebih rapat
            if _floor_ret is not None and _entry > 0:
                pos.profit_floor = _entry * (1.0 - _floor_ret)           # tampilan: harga tertinggi yang masih menjaga untung terkunci
                if _ret <= _floor_ret:
                    log.info("[SHORT] PROFIT FLOOR: %s ret=%.2f%% <= floor=%.2f%% (peak=%.2f%%)", _pair, _ret * 100, _floor_ret * 100, _peak * 100)
                    return "PROFIT FLOOR STOP"
            if _hs <= 0 and _entry > 0 and current >= _entry * (1.0 + float(getattr(config, "H48_STOP_DARURAT_PCT", 0.15) or 0.15)):
                log.error("[SHORT] STOP DARURAT: %s tanpa stop, rugi %.1f%% — ditutup", _pair, (current / _entry - 1.0) * 100.0)
                return "STOP_DARURAT_TANPA_SL"
            _hermes_exits = set(getattr(self, "_hermes_exits", None) or set())
            if _pair in _hermes_exits:
                _hermes_holds = set(getattr(self, "_hermes_holds", None) or set())
                if _pair in _hermes_holds:
                    log.info("[SHORT] LLM HOLD overrides EXIT: %s", _pair)
                else:
                    try:
                        from core.brain.hold_duration import should_allow_exit
                        _hold_min = (time.time() - float(getattr(pos, "opened_at", 0) or 0)) / 60
                        _hc = should_allow_exit(_pair, _hold_min, _ret * 100.0, _peak * 100.0)
                        if not _hc["allow_exit"]:
                            log.info("[SHORT] HOLD_DURATION: %s — %s", _pair, _hc["reason"])
                            return ""
                    except Exception:
                        pass
                    if os.environ.get("HERMES_EXIT_MODE", "on").strip().lower() == "off":
                        # 27 Okt 2026 (Pemilik): vonis uji pra-daftar 24 Okt — lanjut ke lapisan exit mekanis (kunci darurat dst.)
                        log.info("[SHORT] HERMES EXIT %s dilewati (HERMES_EXIT_MODE=off): exit mekanis yang menentukan", _pair)
                    else:
                        log.info("[SHORT] HERMES EXIT: %s", _pair)
                        return "HERMES_EXIT"
            if hasattr(self, "_hermes_partial") and _pair in (self._hermes_partial or {}):
                return f"HERMES_PARTIAL_EXIT:{self._hermes_partial[_pair]}"
            # lapisan cadangan saat LLM diam >= 20 menit dan posisi pernah untung >= 3%: jangan menyerahkan kembali > 40% dari puncak
            _last = float(getattr(self, "_llm_last_decision_ts", 0.0) or 0.0)
            _diam = (time.time() - _last) if _last > 0 else 1e9
            if _diam >= 1200 and _peak >= 0.03 and (_peak - _ret) >= 0.4 * _peak:
                log.info("[SHORT] KUNCI DARURAT: %s peak=%.2f%% ret=%.2f%% (LLM diam %.0f dtk)", _pair, _peak * 100, _ret * 100, _diam)
                return "SHORT_KUNCI_DARURAT"
            return ""
        except Exception as _e:
            try:
                if _hs > 0 and current >= _hs:
                    return "HARD STOP LOSS"
                if _hs <= 0 and _tembus_stop_darurat(pos, current):
                    return "STOP_DARURAT_TANPA_SL"
            except Exception:
                pass
            log.warning("[SHORT] error exit: %s — hold (stop dicek terpisah)", _e)
            return ""

    @property
    def equity(self) -> float:
        """Ekuitas dompet simulasi; tanpa ini jalur AI menghitung ukuran posisi dari cadangan 10.000."""
        e = float(getattr(self, "_dashboard_equity", 0) or 0)
        return e if e > 0 else float(getattr(self, "_balance", 0) or 0)

    def _check_exit_core(self, pos: Position, current: float, pqs_result=None) -> str:
        if not current or current <= 0:      # harga tidak tersedia: tanpa ini 0 <= stop dibaca sebagai stop loss
            return ""
        if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short":
            return self._exit_short_core(pos, current)
        # ── H56: Grid+DCA max hold timeout ─────────────────────────────────
        if getattr(pos, "grid_dca", False):
            _grid_opened = getattr(pos, "grid_opened_at", 0) or 0
            _grid_max_days = getattr(pos, "grid_max_hold_days", 5) or 5
            if _grid_opened > 0:
                _grid_hold_hours = (time.time() - _grid_opened) / 3600
                if _grid_hold_hours > _grid_max_days * 24:
                    return ("GRID_TIMEOUT", f"held {_grid_hold_hours:.0f}h > {_grid_max_days}d")

        # ── H48 (25 Sep 2026): HERMES FULL CONTROL ─────────────────────
        # Semua exit logic lama DIMATIKAN. Exit HANYA dari:
        #   1. Hermes bilang EXIT (via _hermes_exits di engine)
        #   2. Hard stop loss (safety net — SL dari keputusan Hermes saat entry)
        # Mekanisme lama (trail, profit lock, spike, consensus, dll) hanya
        # PENGUMPUL DATA — tidak boleh mengatur exit.
        try:
            _pair = str(getattr(pos, "pair", "") or "")
            _entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
            _hs = float(getattr(pos, "hard_stop_loss", 0.0) or getattr(pos, "stop_loss", 0.0) or 0.0)

            # Safety net: hard stop loss TETAP aktif
            if _hs > 0 and current <= _hs and _entry > 0:
                log.info("[H48] HARD STOP: %s current=%.6f <= hs=%.6f", _pair, current, _hs)
                return "HARD STOP LOSS"

            # PERINTAH PEMILIK (9 Okt 2026): tutup manual lewat data/owner_close.json (dibaca main.py) — melewati penjaga hold-duration
            _oc = getattr(self, "_owner_close", None)
            if _oc and _pair in _oc:
                _oc.discard(_pair)
                log.info("[OWNER_CLOSE] %s ditutup atas perintah Pemilik (current=%.6f entry=%.6f)", _pair, current, _entry)
                return "OWNER_CLOSE"

            # TRAILING STOP LONG (15 Okt 2026, permintaan Pemilik): cermin kunci untung bertahap short. Setelah untung puncak >= arm (per gaya:
            # intraday 1,8% / swing pendek 2,5% / swing panjang 3,5%), simpan bagian `keep` dari puncak (min 1,4% = di atas biaya putaran);
            # harga turun ke lantai -> keluar. Mekanis: TIDAK bisa diveto LLM dan TIDAK ditahan hold minimum.
            if _entry > 0 and current > 0 and os.environ.get("LONG_TRAIL_MODE", "on").lower() != "off":
                _ret_l = current / _entry - 1.0
                _pk = max(float(getattr(pos, "trail_peak", 0.0) or 0.0), _ret_l)
                pos.trail_peak = _pk
                _arm = float(os.environ.get("LONG_TRAIL_ARM_PCT", "0") or 0) / 100.0
                _keep = float(os.environ.get("LONG_TRAIL_KEEP", "0") or 0)
                if _arm <= 0 or _keep <= 0:
                    _arm, _keep = 0.025, 0.55
                    try:
                        from core.brain import gaya_adaptif as _gal
                        _gp = getattr(pos, "gaya", None) or _gal.gaya_pair(_pair)
                        if _gp in _gal.PROFIL:
                            _arm, _keep = _gal.PROFIL[_gp]["lock_arm"] / 100.0, _gal.PROFIL[_gp]["lock_keep"]
                    except Exception:
                        pass
                _min_lock = float(os.environ.get("LONG_TRAIL_MIN_PCT", "1.4") or 1.4) / 100.0
                _jual = tangga_keluar(pos, _ret_l, _entry, float(getattr(pos, "take_profit", 0.0) or 0.0))
                if _jual:
                    log.info("[H48] TANGGA %d: %s untung %.2f%% -> jual %.0f%%", int(getattr(pos, "tangga", 0)), _pair, _ret_l * 100, _jual)
                    return f"TANGGA_PARTIAL_EXIT:{_jual}"
                _floor_ret = (max(_pk * _keep, _min_lock) if _pk >= _arm else None) if os.environ.get("LONG_TRAIL_ARM_PCT") else \
                    lantai_trailing(_pk, _entry, float(getattr(pos, "take_profit", 0.0) or 0.0), getattr(pos, "gaya", None), "long")
                if _floor_ret is not None and int(getattr(pos, "tangga", 0) or 0) >= 2:
                    _floor_ret = max(_floor_ret, _pk * float(os.environ.get("TANGGA_KEEP_AKHIR", "0.75") or 0.75))   # sisa terakhir: kunci lebih rapat
                if _floor_ret is not None:
                    _floor_px = _entry * (1.0 + _floor_ret)
                    if _floor_px > float(getattr(pos, "profit_floor", 0.0) or 0.0):
                        pos.profit_floor = _floor_px                       # tampilan dashboard: lantai untung terkunci
                    if _ret_l <= _floor_ret:
                        log.info("[H48] TRAILING STOP: %s ret=%.2f%% <= lantai=%.2f%% (puncak=%.2f%%, arm=%.1f%%)",
                                 _pair, _ret_l * 100, _floor_ret * 100, _pk * 100, _arm * 100)
                        return "PROFIT LOCK TRAILING"

            # STYLE-AWARE HOLD DURATION CHECK
            try:
                from core.brain.hold_duration import should_allow_exit
                _hold_min = (time.time() - float(getattr(pos, "opened_at", 0) or 0)) / 60
                _pnl_pct = ((current - _entry) / _entry * 100) if _entry > 0 else 0
                _peak_raw = float(getattr(pos, "peak_profit_pct", 0) or 0)
                _peak_pct = _peak_raw * 100 if _peak_raw < 1 else _peak_raw
                _hold_check = should_allow_exit(_pair, _hold_min, _pnl_pct, _peak_pct)
                if not _hold_check["allow_exit"]:
                    log.info("[H48] HOLD_DURATION: %s %s — %s",
                             _pair, _hold_check["style"], _hold_check["reason"])
                    return ""  # Don't exit yet
            except Exception:
                pass  # Fail-safe: don't block exit on error

            # PROFIT FLOOR EXIT: kunci profit yang sudah tercapai
            # SYARAT: current > entry (posisi masih profit) DAN floor > entry
            # Floor TIDAK berlaku untuk posisi rugi
            from core.execution.exit_layers import get_profit_floor, profit_floor_exit_allowed
            _pf = get_profit_floor(pos)
            _floor_trigger_pct = float(getattr(config, "PROFIT_FLOOR_ACTIVATE_PCT", 0.5) or 0.5) / 100
            _current_pnl_pct = ((current - _entry) / _entry) if _entry > 0 else 0
            if (_pf > 0 and _entry > 0 and current <= _pf and _pf > _entry
                    and current > _entry and _current_pnl_pct >= _floor_trigger_pct):
                if profit_floor_exit_allowed(pos):
                    # ADAPTIVE OVERRIDE: LLM can veto profit floor exit
                    try:
                        from core.brain.adaptive_exit import should_hold_longer
                        _peak_raw = float(getattr(pos, "peak_profit_pct", 0) or 0)
                        _peak_pct = _peak_raw * 100 if _peak_raw < 1 else _peak_raw
                        _hold_min = (time.time() - float(getattr(pos, "opened_at", 0) or 0)) / 60
                        if should_hold_longer(_pair, _current_pnl_pct * 100, _peak_pct, _hold_min):
                            log.info("[H48] PROFIT FLOOR VETOED by LLM: %s pnl=%.2f%% peak=%.2f%% — hold longer",
                                     _pair, _current_pnl_pct * 100, _peak_pct)
                            # Don't exit — LLM says hold
                        else:
                            log.info("[H48] PROFIT FLOOR: %s current=%.6f <= floor=%.6f (entry=%.6f pnl=%.2f%%)",
                                     _pair, current, _pf, _entry, _current_pnl_pct * 100)
                            return "PROFIT FLOOR STOP"
                    except Exception:
                        log.info("[H48] PROFIT FLOOR: %s current=%.6f <= floor=%.6f (entry=%.6f pnl=%.2f%%)",
                                 _pair, current, _pf, _entry, _current_pnl_pct * 100)
                        return "PROFIT FLOOR STOP"

            # ── LUBANG 1 (30 Sep 2026): POSISI TANPA STOP ───────────────
            # Syarat `_hs > 0` berarti posisi yang stop-nya nol TIDAK
            # diperiksa sama sekali — dan karena H48 mematikan seluruh exit
            # lain, ia jadi posisi tanpa batas kerugian, diam-diam.
            #
            # Saat ini ketujuh posisi punya stop, jadi jalur ini belum
            # pernah aktif. Tapi "belum pernah terjadi" bukan pengaman;
            # satu entry tanpa stop sudah cukup.
            #
            # Fallback: pakai batas darurat terhadap harga entry. Angkanya
            # sengaja longgar (di atas stop normal mana pun) supaya ia tidak
            # pernah mendahului stop yang sah — ia hanya menangkap kasus
            # "tidak ada stop sama sekali".
            if _hs <= 0 and _entry > 0 and current > 0:
                _darurat_pct = float(
                    getattr(config, "H48_STOP_DARURAT_PCT", 0.15) or 0.15
                )
                if current <= _entry * (1.0 - _darurat_pct):
                    log.error(
                        "[H48] STOP DARURAT: %s tidak punya stop_loss, rugi "
                        "%.1f%% — ditutup paksa. Selidiki kenapa posisi ini "
                        "dibuka tanpa stop.",
                        _pair, (current / _entry - 1.0) * 100.0,
                    )
                    return "STOP_DARURAT_TANPA_SL"

            # Hermes exit: cek apakah Hermes menyuruh keluar
            _hermes_exits = set()
            try:
                if hasattr(self, "_hermes_exits"):
                    _hermes_exits = self._hermes_exits or set()
            except Exception:
                pass
            if _pair in _hermes_exits:
                # H-LLM-HOLD: kalau LLM juga bilang HOLD, jangan exit
                _hermes_holds = set()
                try:
                    if hasattr(self, "_hermes_holds"):
                        _hermes_holds = self._hermes_holds or set()
                except Exception:
                    pass
                if _pair in _hermes_holds:
                    log.info("[H48] LLM HOLD overrides EXIT: %s — tetap hold", _pair)
                    # Jangan return HERMES_EXIT, lanjut ke exit logic lain
                elif os.environ.get("HERMES_EXIT_MODE", "on").strip().lower() == "off":
                    # 27 Okt 2026 (Pemilik): vonis uji pra-daftar 24 Okt — exit LLM dimatikan, SL/lantai/pembatal tesis yang menutup
                    log.info("[H48] HERMES EXIT %s dilewati (HERMES_EXIT_MODE=off): exit mekanis yang menentukan", _pair)
                else:
                    log.info("[H48] HERMES EXIT: %s", _pair)
                    return "HERMES_EXIT"

            # PARTIAL EXIT: LLM jual sebagian posisi
            if hasattr(self, "_hermes_partial") and _pair in (self._hermes_partial or {}):
                _partial_pct = self._hermes_partial[_pair]
                log.info("[H48] HERMES PARTIAL EXIT: %s %.0f%%", _pair, _partial_pct)
                return f"HERMES_PARTIAL_EXIT:{_partial_pct}"

            # ── LAPISAN CADANGAN: hanya saat otak TIDAK ADA ─────────────
            # H48 benar selama LLM hadir. Saat ia mati — dan Hermes pernah
            # mati 12 jam, serta mengeluarkan NOL exit sepanjang riwayat —
            # tidak ada apa pun yang menahan profit yang sudah terjadi.
            # Untung yang sudah terjadi bisa habis kembali.
            #
            # Lapisan ini TIDAK bersaing dengan LLM: ia hanya menyala kalau
            # LLM diam >= 20 menit DAN posisi pernah naik >= 8%. Selama LLM
            # memutuskan, ia tidak pernah mengembalikan apa pun.
            try:
                from core.strategy import kunci_profit_darurat as _kpd

                _last = float(getattr(self, "_llm_last_decision_ts", 0.0) or 0.0)
                _diam = (time.time() - _last) if _last > 0 else 1e9
                _kunci = _kpd.periksa(pos, current, llm_diam_s=_diam)
                if _kunci:
                    return _kunci
            except Exception:
                log.debug("[H48] kunci darurat dilewati", exc_info=True)

            # Semua exit lain = TIDAK ADA (hold sampai Hermes putuskan)
            return ""
        except Exception as _e:
            # fail-OPEN: hold tanpa evaluasi = risiko. Periksa stop lagi.
            try:
                _hs2 = float(getattr(pos, "hard_stop_loss", 0.0)
                             or getattr(pos, "stop_loss", 0.0) or 0.0)
                if _hs2 > 0 and current > 0 and current <= _hs2:
                    log.error("[H48] error (%s) tapi harga tembus stop — ditutup", _e)
                    return "HARD STOP LOSS"
                if _hs2 <= 0 and _tembus_stop_darurat(pos, current):
                    log.error("[H48] error (%s) dan posisi tanpa stop — stop darurat", _e)
                    return "STOP_DARURAT_TANPA_SL"
            except Exception:
                pass
            log.warning("[H48] error: %s — hold (fail-OPEN, stop dicek terpisah)", _e)
            return ""

        # ── KODE LAMA DI BAWAH INI TIDAK AKAN PERNAH JALAN ──────────
        # H48 (25 Sep 2026)

    def _check_exit_core_ORIGINAL(self, pos: Position, current: float, pqs_result=None) -> str:
        try:
            _mh_s = float(getattr(config, "MIN_HOLD_BEFORE_EXIT_S", 60) or 0)
            if _mh_s > 0:
                _e = float(getattr(pos, "entry_price", 0.0) or 0.0)
                _held_s = float(getattr(pos, "hold_minutes", 0.0) or 0.0) * 60.0
                if _e > 0 and _held_s < _mh_s:
                    _pnl = (current - _e) / _e
                    _sl = abs(float(getattr(pos, "sl_pct", 0.0) or 0.0))
                    if _sl <= 0:
                        _sl = float(getattr(config, "LIVE_MIN_STOP_LOSS_PCT", 0.03) or 0.03)
                    if _pnl <= -2.0 * _sl:
                        log.warning(
                            "[%s] MIN_HOLD_BYPASS bahaya nyata pnl=%.3f%% <= -2xSL %.3f%%",
                            getattr(pos, "pair", "?"), _pnl * 100, _sl * 100)
                    else:
                        log.debug(
                            "[%s] MIN_HOLD tahan %.0fs/%.0fs pnl=%.3f%%",
                            getattr(pos, "pair", "?"), _held_s, _mh_s, _pnl * 100)
                        return None
        except Exception:
            pass
        # ── PERBAIKAN-B/B2 (18 Sep 2026): HOLD MINIMUM untuk posisi PROFIT ───
        # Pemilik: "kalau posisi profit >=2% dan belum kena SL, JANGAN keluar
        # sebelum 4 jam" + "Saya tidak ingin bot menjual posisi sehat."
        #
        # Alasan: posisi yang dijual terlalu dini sering masih lanjut naik.
        #
        # ⚠️ B2: hard stop WAJIB menang. Uji kasus E menemukan bug di B:
        #    profit 3% tapi harga sudah di bawah hard stop -> TETAP DITAHAN.
        #    Sekarang: baca hard stop dari DUA sumber, dan JANGAN tahan kalau
        #    (a) harga <= hard stop, (b) pnl < trigger, (c) pnl <= 0.
        if bool(getattr(config, "PROFIT_HOLD_MIN_ENABLED", True)):
            try:
                _min_h = float(getattr(config, "PROFIT_HOLD_MIN_HOURS", 4.0) or 0.0)
                _trig = float(getattr(config, "PROFIT_HOLD_MIN_TRIGGER_PCT", 0.02) or 0.0)
                _entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
                _cur_pnl = ((current - _entry) / _entry) if _entry > 0 else 0.0
                _held_h = float(getattr(pos, "hold_minutes", 0.0) or 0.0) / 60.0
                if _min_h > 0 and _cur_pnl >= _trig and _held_h < _min_h:
                    # baca hard stop dari DUA sumber; ambil yang > 0
                    _hs_vals = []
                    try:
                        from core.execution.exit_layers import get_hard_stop_loss
                        _hs_vals.append(float(get_hard_stop_loss(pos) or 0.0))
                    except Exception:
                        pass
                    _hs_vals.append(float(getattr(pos, "hard_stop_loss", 0.0) or 0.0))
                    _hs_vals.append(float(getattr(pos, "stop_loss", 0.0) or 0.0))
                    _hs_pos = [v for v in _hs_vals if v > 0]
                    _hs = max(_hs_pos) if _hs_pos else 0.0   # SL long: yang tertinggi
                    _hs_hit = bool(_hs > 0 and current <= _hs)
                    # catastrophe & profit floor juga risiko -> hormati
                    _cat = float(getattr(config, "ASYM_GUARD_CATASTROPHE_STOP_PCT", 0.024) or 0.024)
                    _cat_hit = bool(_entry > 0 and current <= _entry * (1.0 - _cat))
                    _pf = 0.0
                    try:
                        from core.execution.exit_layers import get_profit_floor
                        _pf = float(get_profit_floor(pos) or 0.0)
                    except Exception:
                        _pf = float(getattr(pos, "profit_floor", 0.0) or 0.0)
                    _pf_hit = bool(_pf > 0 and current <= _pf)
                    if _hs_hit:
                        return "HARD STOP LOSS"
                    if _cat_hit:
                        return "CATASTROPHE_STOP"
                    if _pf_hit:
                        return "PROFIT FLOOR STOP"
                    # benar-benar aman & masih profit -> TAHAN exit profit
                    return ""
            except Exception:
                pass  # fail-open: kalau error, lanjutkan evaluasi normal
        safe = bool(getattr(pos, "safe_mode", False))
        if current <= 0:
            return ""

        # ── P1 (A3): hitung tesis SEBELUM semua return hard stop ──────
        # Sebelumnya blok P1 ada di baris ~3057, SETELAH 4 jalur return
        # "HARD STOP LOSS" (2912/2914/2916/2938) -> TIDAK PERNAH jalan
        # (log: [P1_THESIS*] 0x). Sekarang dihitung di sini.
        # FAIL-SAFE: gagal baca -> _p1_tahan_awal = False (exit seperti biasa).
        _p1_tahan_awal = False
        try:
            if (
                not safe
                and bool(getattr(config, "P1_THESIS_BEFORE_PRICE_ENABLED", False))
                and pqs_result is not None
            ):
                from core.execution.exit_layers import get_hard_stop_loss as _p1_geths

                _p1_hs_a = float(_p1_geths(pos) or 0.0)
                _p1_ep_a = float(getattr(pos, "entry_price", 0.0) or 0.0)
                _p1_arah_a = str(getattr(pos, "direction", "long") or "long").lower()
                _p1_pqs_a = float(getattr(pqs_result, "pqs", 0.0) or 0.0)
                _p1_min_a = float(getattr(config, "P1_THESIS_HOLD_PQS_MIN", 0.53) or 0.53)
                _p1_mult_a = float(
                    getattr(config, "P1_THESIS_HARD_FLOOR_SL_MULT", 2.0) or 2.0)
                _p1_sl_rel = (((_p1_ep_a - _p1_hs_a) / _p1_ep_a)
                              if (_p1_ep_a > 0 and _p1_hs_a > 0) else 0.0)
                _p1_batas_a = abs(_p1_sl_rel) * _p1_mult_a
                _p1_rugi_a = (((current - _p1_ep_a) / _p1_ep_a)
                              if _p1_ep_a > 0 else 0.0)
                _p1_tahan_awal = bool(
                    _p1_arah_a == "long"
                    and _p1_pqs_a >= _p1_min_a
                    and _p1_batas_a > 0
                    and abs(_p1_rugi_a) < _p1_batas_a
                )
                if _p1_tahan_awal:
                    log.info(
                        f"[P1_THESIS_HOLD] {pos.pair} tahan walau sentuh stop | "
                        f"pqs={_p1_pqs_a:.3f} (min {_p1_min_a:.2f}) | "
                        f"rugi={_p1_rugi_a*100:.2f}% (batas {-_p1_batas_a*100:.2f}%)"
                    )
                else:
                    log.info(
                        f"[P1_THESIS_CHECK] {pos.pair} stop dijalankan | "
                        f"pqs={_p1_pqs_a:.3f} rugi={_p1_rugi_a*100:.2f}% "
                        f"batas={-_p1_batas_a*100:.2f}%"
                    )
        except Exception:
            _p1_tahan_awal = False
            log.debug("[P1_THESIS] hitung awal gagal (fail-safe)", exc_info=True)

        try:
            from core.ml.full_ml_exit_model import enabled as full_ml_exit_on
            from core.ml.full_ml_exit_model import evaluate_full_ml_exit, is_full_ml_position

            if full_ml_exit_on() and is_full_ml_position(pos):
                ml_exit = evaluate_full_ml_exit(pos, current)
                if ml_exit:
                    return ml_exit
                if bool(getattr(config, "FULL_ML_EXIT_RULES_ONLY", True)):
                    from core.execution.exit_layers import classify_stop_touch, get_hard_stop_loss

                    hs = get_hard_stop_loss(pos)
                    if not safe and hs > 0 and current <= hs and not _p1_tahan_awal:
                        touch = classify_stop_touch(pos, current)
                        if touch == "PROFIT_FLOOR_STOP":
                            return "PROFIT FLOOR STOP"
                        return "HARD STOP LOSS"
                    return ""
        except Exception:
            log.debug("[FULL_ML_EXIT] check skipped", exc_info=True)

        # PATCH-AD (20 Sep 2026): lantai trailing HARUS berlaku sebelum cabang
        # ASYM_GUARD, karena cabang itu `return ""` dan membuat blok ini tak pernah
        # jalan untuk posisi ASYM.
        try:
            if bool(getattr(pos, "trailing_active", False)):
                _ep_d = float(getattr(pos, "entry_price", 0.0) or 0.0)
                _floor_d = float(getattr(
                    config, "ASYM_GUARD_TRAIL_MIN_PROFIT_PCT", 0.03) or 0.03)
                if _ep_d > 0 and _floor_d > 0:
                    _floor_px = _ep_d * (1.0 + _floor_d)
                    _cur_tr = float(getattr(pos, "trailing_stop", 0.0) or 0.0)
                    if _cur_tr < _floor_px:
                        pos.trailing_stop = _floor_px
                        setattr(pos, "_trailing_floor_recalc", True)
        except Exception:
            pass

        try:
            from core.strategy.asym_guard import check_exit as asym_check_exit
            from core.strategy.asym_guard import is_asym_guard_position

            if is_asym_guard_position(pos):
                asym_reason = asym_check_exit(pos, current)
                if asym_reason:
                    return asym_reason
                return ""
        except Exception:
            log.debug("[ASYM_GUARD] exit check skipped", exc_info=True)

        _maybe_raise_stop_loss_after_peak(pos)
        maybe_arm_profit_watch(pos, current)

        # ── Soft profit exits (unchanged semantics; canonical reason at close) ──
        spike_exit = check_spike_giveback_exit(pos, current)
        if spike_exit:
            return spike_exit
        profit_watch = check_profit_watch_exit(pos, current)
        if profit_watch:
            return profit_watch
        mfe_lock = check_forensic_mfe_aggressive_lock_exit(pos, current)
        if mfe_lock:
            return mfe_lock
        profit_lock = check_consensus_micro_lock_exit(pos, current)
        if profit_lock:
            return profit_lock
        profit_lock = check_consensus_early_lock_exit(pos, current)
        if profit_lock:
            return profit_lock
        profit_lock = check_profit_lock_exit(pos, current)
        if profit_lock:
            return profit_lock

        # ── Price-touch layers (new priority) ─────────────────────────
        if current >= pos.take_profit:
            return "TAKE PROFIT"
        # ── PERBAIKAN-D (18 Sep 2026): lantai trailing harus ikut aturan BARU ──
        # trailing_stop dari aturan lama TERSIMPAN di posisi. Setelah restart
        # dengan lantai baru, nilai lama TETAP dipakai karena
        # asym_trail_armed sudah True -> keluar terlalu dini.
        # Sekarang: naikkan trailing_stop ke lantai aturan SEKARANG.
        # Hanya MELEBARKAN (tidak pernah memperketat) -> aman.
        if (
            not safe
            and pos.trailing_active
            and pos.trailing_stop > 0
            and current <= pos.trailing_stop
        ):
            from core.execution.exit_layers import trailing_stop_allowed

            if trailing_stop_allowed(pos):
                return f"TRAILING STOP (peak={pos.peak_profit_pct*100:.2f}%)"

        from core.execution.exit_layers import (
            classify_stop_touch,
            get_profit_floor,
            get_hard_stop_loss,
            profit_floor_exit_allowed,
        )

        pf = get_profit_floor(pos)
        ep = float(pos.entry_price or 0.0)
        hierarchy_v2 = bool(getattr(config, "EXIT_LAYER_HIERARCHY_V2", False))
        defer_profit_floor = hierarchy_v2 and (
            bool(getattr(pos, "trailing_active", False))
            or bool(getattr(pos, "profit_watch_active", False))
        )
        if not profit_floor_exit_allowed(pos):
            defer_profit_floor = True
        if (
            not safe
            and pf > 0
            and ep > 0
            and str(getattr(pos, "direction", "long") or "long").strip().lower() != "short"
            and pf > ep
            and current <= pf
            and not defer_profit_floor
        ):
            return "PROFIT FLOOR STOP"

        # ── PATCH P1 (20 Sep 2026): BACA TESIS SEBELUM HARGA ──────────────
        # Filosofi pemilik: tahan kalau tesis masih sehat, jual kalau tesis lemah.
        # Sebelum patch ini, HARD STOP dicek lebih dulu sehingga tesis tidak pernah
        # terdengar (THESIS_REVAL aktif tapi 0x menyala).
        #
        # Dasar: banyak posisi yang kena stop kembali ke harga masuk setelahnya.
        #
        # PENGAMAN (semua kondisi harus terpenuhi baru boleh menahan):
        #   1. fitur aktif
        #   2. PQS tersedia & >= P1_THESIS_HOLD_PQS_MIN  -> tesis masih SEHAT
        #   3. rugi belum melewati P1_THESIS_HARD_FLOOR_SL_MULT x SL -> batas KERAS
        #   4. arah long (tidak menyentuh logika short)
        # Fail-safe: pembacaan gagal -> JANGAN menahan (exit seperti biasa).
        _p1_hs0 = get_hard_stop_loss(pos)
        _p1_tahan = False   # default: hard stop berlaku (diubah True di dalam if)
        if (
            not safe
            and _p1_hs0 > 0
            and current <= _p1_hs0
            and pqs_result is not None
            and bool(getattr(config, "P1_THESIS_BEFORE_PRICE_ENABLED", False))
        ):
            _p1_arah = str(getattr(pos, "direction", "long") or "long").strip().lower()
            _p1_pqs = float(getattr(pqs_result, "pqs", 0.0) or 0.0)
            _p1_pqs_min = float(getattr(config, "P1_THESIS_HOLD_PQS_MIN", 0.53) or 0.53)
            _p1_mult = float(getattr(config, "P1_THESIS_HARD_FLOOR_SL_MULT", 2.0) or 2.0)
            _p1_ep = float(getattr(pos, "entry_price", 0) or 0)
            _p1_rugi_pct = 0.0
            if _p1_ep > 0 and current > 0:
                _p1_rugi_pct = (current - _p1_ep) / _p1_ep
            # jarak SL relatif terhadap entry (sl_pct tersimpan = lantai; pakai selisih nyata)
            _p1_sl_rel = 0.0
            if _p1_ep > 0 and _p1_hs0 > 0:
                _p1_sl_rel = (_p1_ep - _p1_hs0) / _p1_ep
            _p1_batas = abs(_p1_sl_rel) * _p1_mult
            _p1_boleh_tahan = (
                _p1_arah == "long"
                and _p1_pqs >= _p1_pqs_min
                and _p1_batas > 0
                and abs(_p1_rugi_pct) < _p1_batas
            )
            if _p1_boleh_tahan:
                log.info(
                    f"[P1_THESIS_HOLD] {pos.pair} tahan walau menyentuh stop | "
                    f"pqs={_p1_pqs:.3f} (min {_p1_pqs_min:.2f}) | "
                    f"rugi={_p1_rugi_pct*100:.2f}% (batas {-_p1_batas*100:.2f}%) | "
                    f"alasan=tesis masih sehat"
                )
                # PERBAIKAN P1B: JANGAN tulis ulang `hs` — baris asli di bawah
                # menimpanya (hs = get_hard_stop_loss(pos)). Pakai bendera.
                _p1_tahan = True
            else:
                log.info(
                    f"[P1_THESIS_CHECK] {pos.pair} stop tetap dijalankan | "
                    f"pqs={_p1_pqs:.3f} rugi={_p1_rugi_pct*100:.2f}% "
                    f"batas={-_p1_batas*100:.2f}%"
                )

        # ── Hard risk stop ────────────────────────────────────────────
        hs = get_hard_stop_loss(pos)
        # P1B: bendera _p1_tahan mencegah hard stop keluar kalau tesis masih sehat.
        # (Sebelumnya blok P1 menulis `hs = 0.0`, tapi baris di atas menimpanya.)
        if not safe and hs > 0 and current <= hs and not _p1_tahan:
            touch = classify_stop_touch(pos, current)
            if touch == "PROFIT_FLOOR_STOP" and profit_floor_exit_allowed(pos):
                return "PROFIT FLOOR STOP"
            return "HARD STOP LOSS"

        # ── Time / quality exits ──────────────────────────────────────
        loser_days = float(getattr(config, "LOSER_MAX_HOLD_DAYS", 7.0) or 0.0)
        if not safe and loser_days > 0 and pos.hold_minutes >= loser_days * 1440.0:
            if _signed_profit_pct(pos, current) < 0:
                return f"MAX HOLD LOSER ({loser_days:.0f}d)"
        if (
            not safe
            and pqs_result is not None
            and bool(getattr(config, "THESIS_REVAL_EXIT_ENABLED", False))
        ):
            _cur_pp = _signed_profit_pct(pos, current)
            _min_loss = float(getattr(config, "THESIS_REVAL_MIN_LOSS_PCT", 0.01) or 0.01)
            _cut_pqs = float(getattr(config, "THESIS_REVAL_CUT_PQS", 0.25) or 0.25)
            if _cur_pp <= -_min_loss and float(getattr(pqs_result, "pqs", 1.0)) <= _cut_pqs:
                return (
                    f"THESIS INVALIDATED (PQS={pqs_result.pqs:.2f} "
                    f"pnl={_cur_pp * 100:.1f}%)"
                )
        pqs_exit_threshold = float(getattr(config, "PQS_EXIT_THRESHOLD", 0.10) or 0.10)
        if (
            not safe
            and pqs_result is not None
            and pqs_result.pqs < pqs_exit_threshold
        ):
            return f"POSITION QUALITY EXIT (PQS={pqs_result.pqs:.2f})"
        return ""

    def _get_current_price(self, pair: str) -> float:
        try:
            import data as d
            ticker = d.fetch_ticker(pair)
            return float(ticker.get("last", 0) or ticker.get("bid", 0) or 0)
        except Exception:
            return 0.0

    def performance(self) -> dict:
        wins  = sum(1 for p in self._trade_log if getattr(p, "pnl", 0) > 0)
        total = len(self._trade_log)
        return {
            "mode":           "paper",
            "balance":        round(self._balance, 2),
            "total_trades":   total,
            "win_rate":       f"{wins/total*100:.1f}%" if total else "n/a",
            "total_pnl":      round(self._paper_pnl, 2),
            "open_positions": len(self.open_positions),
            "note":           "PAPER — isolated from live trading state",
        }


# ─────────────────────────────────────────────────────────────────────────
# EXECUTION ENGINE FACADE
# ─────────────────────────────────────────────────────────────────────────

class ExecutionEngine:
    """
    Facade — returns PaperExecutionEngine in paper mode,
    LiveExecutionEngine in live mode.

    Both engines return Position objects (never tuples) from check_positions().
    """

    def __new__(cls):
        mode = getattr(config, "TRADING_MODE", "paper").strip().lower()
        if mode == "live":
            try:
                return LiveExecutionEngine()
            except Exception as e:
                raise RuntimeError(f"LiveExecutionEngine init failed: {e}")
        else:
            return PaperExecutionEngine()


# ─────────────────────────────────────────────────────────────────────────
# LIVE ENGINE STUB  (real implementation in live_engine.py or inline)
# ─────────────────────────────────────────────────────────────────────────

_LONG_ASING_TS: dict[str, float] = {}

class LiveExecutionEngine(PaperExecutionEngine):
    """
    Live trading engine.

    PATCHED:
      - Startup validation sequence: exchange initialized FIRST
      - Positions tagged position_type="live"
      - get_balance() reads ONLY from real exchange (not paper balance)
      - open_positions list contains ONLY live positions
      - save to live_positions.json only
      - ghost cleanup after each sell
    """

    def __init__(self) -> None:
        # Don't call super().__init__() — we want a clean slate, not paper state
        self.open_positions: list[Position] = []
        self.pending_orders: list = []
        self._balance: float = 0.0
        self._trade_log: list = []
        self._live_pnl: float = 0.0
        self.mode = "live"
        self.current_btc_bias = "neutral"
        self._exchange = None
        self._quote_cash_cache: float = 0.0
        self._all_balances_cache: dict[str, float] = {}
        self._all_balances_cache_ts: float = 0.0
        self._exchange_ready: bool = False
        self._last_open_position_detail: str = ""
        self._ops_alerts: list[str] = []
        self._last_started_sell: dict[str, float] = {}

        # Startup validation — exchange MUST be initialized before anything else
        self._init_exchange()

    def pop_ops_alerts(self) -> list[str]:
        """Short dashboard/reconcile notes (manual exit, fast reconcile)."""
        out = list(self._ops_alerts or [])
        self._ops_alerts.clear()
        return out

    def _init_exchange(self) -> None:
        """
        Initialize exchange connection — exchange-aware: Bybit or Indodax.

        STARTUP SEQUENCE:
          1. Build exchange client (Bybit or Indodax depending on config.EXCHANGE)
          2. Fetch balance to verify API works
          3. Set _balance from real exchange free balance
          4. Set _exchange_ready = True
          5. Only then allow any other operations

        Raises RuntimeError if exchange cannot be reached — bot will not start.
        """
        _exchange_mode = str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower()

        try:
            from exchange_executor import fetch_balance, get_live_exchange

            self._exchange = get_live_exchange()
            bal = fetch_balance()
            usdt_free = float(bal.get("USDT", 0) or 0)
            self._balance           = usdt_free
            self._quote_cash_cache = usdt_free
            self._exchange_ready    = True
            log.warning(
                "[LIVE ENGINE] ✅ Exchange initialized (%s) | "
                "USDT_free=%.2f | mode=LIVE",
                _exchange_mode.upper(),
                usdt_free,
            )
        except Exception as e:
            raise RuntimeError(
                f"[LIVE ENGINE] {_exchange_mode} exchange init failed — bot will NOT start: {e}"
            )
        return

    @property
    def equity(self) -> float:
        """19 Okt 2026 (Pemilik: "perhatikan modal live, bot harus menyesuaikan"): ekuitas akun NYATA (totalEquity Bybit, diperbarui
        tiap siklus oleh main lewat _dashboard_equity). Sebelumnya atribut ini tidak ada -> jalur otak memakai cadangan 10.000 sehingga
        ukuran posisi dihitung dari baseline paper walau modal demo berbeda. Cadangan: kas USDT bebas."""
        e = float(getattr(self, "_dashboard_equity", 0) or 0)
        return e if e > 0 else float(getattr(self, "_balance", 0) or 0)

    def get_balance(self) -> float:
        """
        Fetch LIVE free balance from exchange — exchange-aware (Bybit: USDT).
        Falls back to cache on error.
        """
        if not self._exchange_ready:
            log.error("[LIVE ENGINE] get_balance called before exchange ready — returning 0")
            return 0.0

        _exchange_mode = str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower()

        try:
            from exchange_executor import fetch_balance

            bal = fetch_balance()
            usdt_free = float(bal.get("USDT", 0) or 0)
            self._balance           = usdt_free
            self._quote_cash_cache = usdt_free
            return usdt_free
        except Exception as e:
            log.warning("[LIVE] get_balance (%s) failed: %s — using cached %.2f", _exchange_mode, e, self._quote_cash_cache)
            return self._quote_cash_cache

    def fetch_all_balances(self) -> dict:
        """
        Fetch all asset balances — exchange-aware (Bybit: USDT + spot tokens).
        Returns {ASSET: free_qty} for non-quote assets.
        """
        if not self._exchange_ready:
            return {}

        import time as _time

        _exchange_mode = str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower()
        cache_ttl = 90.0 if _exchange_mode == "binance" else 15.0
        now = _time.time()
        if self._all_balances_cache and (now - self._all_balances_cache_ts) < cache_ttl:
            return dict(self._all_balances_cache)

        try:
            from core.data import api_budget as _api_budget
            from core.data.api_budget import PRIORITY_HIGH as _PRIO_HI

            if _api_budget.is_ip_banned() and self._all_balances_cache:
                return dict(self._all_balances_cache)
            if not _api_budget.can_request(_PRIO_HI, "fetch_balance"):
                if self._all_balances_cache:
                    return dict(self._all_balances_cache)
        except Exception:
            pass

        try:
            from exchange_executor import get_live_exchange

            ex = get_live_exchange()
            raw = ex.fetch_balance()
            # Use per-asset total (free+used). Prioritizing `free` alone hid holdings
            # locked in exchange TP/SL orders (`used`), making orphans look like dust.
            _skip = frozenset(
                ("free", "used", "total", "info", "timestamp", "datetime", "USDT", "USDC")
            )
            result = {}
            for asset, info in (raw or {}).items():
                au = str(asset)
                if au in _skip:
                    continue
                try:
                    if isinstance(info, dict):
                        q = float(info.get("total") or 0)
                        if q <= 0:
                            q = float(info.get("free") or 0) + float(info.get("used") or 0)
                    else:
                        q = float(info or 0)
                except (TypeError, ValueError):
                    continue
                if q > 0:
                    result[au] = q
            if _exchange_mode in ("bybit", "binance"):
                try:
                    from core.recovery.position_recovery import filter_dust_wallet_balances

                    result, _dust_n = filter_dust_wallet_balances(result, engine=self)
                except Exception:
                    log.debug("[BALANCE_DUST_FILTER] skipped", exc_info=True)
            self._all_balances_cache = dict(result)
            self._all_balances_cache_ts = now
            return result
        except Exception as e:
            log.warning("[LIVE] fetch_all_balances (%s) failed: %s", _exchange_mode, e)
            try:
                from data import _binance_retry_after_seconds, _is_rate_limit_error
                from core.data import api_budget as _ab

                if _is_rate_limit_error(e):
                    retry_s = _binance_retry_after_seconds(e)
                    if "418" in str(e) or "ip banned" in str(e).lower():
                        _ab.record_ip_ban(retry_s)
                    else:
                        _ab.record_throttle(retry_s)
            except Exception:
                pass
            if self._all_balances_cache:
                return dict(self._all_balances_cache)
            return {}

    def open_position(self, signal, qty: float = 0.0) -> Optional[Position]:
        """
        Open a LIVE position on Bybit spot.

        Uses bybit_executor.bybit_limit_buy(): aggressive limit near best ask,
        liquidity check, fill reconciliation, partial-fill handling.
        """
        self._last_open_position_detail = ""

        if str(getattr(signal, "direction", "long") or "long").strip().lower() == "short":
            # 19 Okt 2026: SHORT LIVE lewat perpetual linear Bybit (core/exchange/bybit_linear_short.py) bila dua kunci aktif; selain itu ditolak.
            from core.short import shortlib as _shl_o
            if not _shl_o.live_diizinkan():
                self._last_open_position_detail = "reject:short_live_kunci_mati"
                log.warning("[LIVE] open_position: SHORT %s ditolak — butuh SHORT_LIVE_ENABLED=1 dan BYBIT_LINEAR_CONFIRMED=1", getattr(signal, "pair", "?"))
                return None
            return self._open_short_live(signal)

        try:
            from core.short import shortlib as _shl_v
            if _shl_v.long_perpetual():                                # 5 Nov 2026 (Pemilik): kanal spot dimatikan untuk entry baru
                return self._open_short_live(signal, arah="long")
        except ImportError:
            pass

        if not self._exchange_ready:
            self._last_open_position_detail = "error:exchange_not_ready"
            log.error("[LIVE] open_position: exchange not ready")
            return None

        try:
            from strategy import Signal as _Signal
            if not isinstance(signal, _Signal):
                self._last_open_position_detail = "error:invalid_signal_type"
                log.error(f"[LIVE] open_position: not a Signal: {type(signal)}")
                return None
        except ImportError:
            pass

        entry = signal.entry
        if entry <= 0:
            self._last_open_position_detail = "error:entry_zero"
            log.error(f"[LIVE] open_position: entry=0 for {signal.pair}")
            return None

        ok_asym, asym_reason = _prepare_asym_guard_for_open(self, signal)
        if not ok_asym:
            self._last_open_position_detail = f"reject:asym_guard:{asym_reason}"
            return None

        # 21 Okt 2026: entry OTAK (HERMES) sudah lewat gerbang biaya (net R:R setelah fee) — pengaman R:R strategi lama (min 2,0) menolak 107 long
        # otak dalam 1 jam; jalur short dan paper tidak memakainya.
        try:
            from core.risk.signal_rr_guard import validate_long_entry_rr

            if _asym_lewati_sumber(signal):
                raise _LewatiRR
            _strat = str(getattr(signal, "strategy_name", "") or "")
            _atr = float(getattr(signal, "atr", 0) or 0)
            _atr_pct = (_atr / entry) if entry > 0 else 0.0
            _rr_ok, _rr_val, _rr_reason = validate_long_entry_rr(
                pair=signal.pair,
                entry=entry,
                stop_loss=float(signal.stop_loss),
                take_profit=float(signal.take_profit),
                strategy_name=_strat,
                regime=str(getattr(signal, "regime", "") or ""),
                atr_pct=_atr_pct,
            )
            if not _rr_ok:
                self._last_open_position_detail = f"reject:planned_rr:{_rr_reason}"
                return None
        except _LewatiRR:
            pass
        except Exception:
            log.debug("[LIVE_RR_GUARD] precheck skipped", exc_info=True)

        # ── Compute quote allocation (deployable pool only) ─────────────
        alloc, pool, alloc_block = compute_live_allocation_usdt(self, signal)
        if alloc_block:
            self._last_open_position_detail = f"treasury:{alloc_block}"
            if alloc_block not in ("allocation_zero",):
                log.info(
                    "[CAPITAL_GATE] %s | pair=%s pool=%.2f",
                    alloc_block,
                    signal.pair,
                    pool,
                )
            else:
                log.info(
                    "[ENTRY_SKIPPED_LOW_CASH] allocation=0 after sizing | pair=%s pool=%.2f",
                    signal.pair,
                    pool,
                )
            return None
        if pool + 1e-6 < float(self.get_balance() or 0):
            log.info(
                "[RESERVE_PROTECTION] free=%.2f deployable_pool=%.2f",
                float(self.get_balance() or 0),
                pool,
            )

        # ── Liquidity filter + buy execution — exchange-aware ──────────
        _exchange_mode = str(getattr(config, "EXCHANGE", "bybit") or "bybit").lower()

        from exchange_executor import BuyResult, fetch_orderbook, limit_buy
        from core.execution.live_min_notional_gate import precheck_live_entry_allowed

        ok_pre, pre_reason, alloc = precheck_live_entry_allowed(
            self,
            signal.pair,
            alloc_usdt=alloc,
            pool_usdt=pool,
            price=float(entry),
        )
        if not ok_pre:
            self._last_open_position_detail = f"precheck:{pre_reason}"
            log.info(
                "[LIVE_MIN_NOTIONAL_SKIP] pair=%s alloc=%.2f pool=%.2f reason=%s",
                signal.pair,
                alloc,
                pool,
                pre_reason,
            )
            return None
        if pre_reason == "upsize_to_min":
            log.info(
                "[LIVE_UPSIZE] pair=%s effective_alloc=%.2f pool=%.2f",
                signal.pair,
                alloc,
                pool,
            )

        ob = fetch_orderbook(signal.pair)
        if ob.get("best_ask", 0) <= 0 or ob.get("best_bid", 0) <= 0:
            self._last_open_position_detail = f"skip:liquidity:{_exchange_mode}_no_orderbook"
            log.warning("[LIVE] %s SKIP — %s orderbook empty", signal.pair, _exchange_mode.upper())
            return None

        raw_result = limit_buy(
            pair=signal.pair,
            usdt_amount=alloc,
        )
        if raw_result.get("status") != "filled":
            fail_reason = str(raw_result.get("reason") or raw_result.get("status") or "")
            self._last_open_position_detail = f"execution:buy_failed:{fail_reason}"
            if fail_reason == "below_min_notional":
                from core.execution.live_min_notional_gate import record_min_notional_reject

                record_min_notional_reject(self, signal.pair, detail=fail_reason)
                log.info(
                    "[LIVE_MIN_NOTIONAL_SKIP] pair=%s usdt=%.2f effective_min=%s",
                    signal.pair,
                    float(raw_result.get("usdt_amount") or 0),
                    raw_result.get("effective_min"),
                )
            else:
                log.error("[LIVE] %s %s buy failed | %s", signal.pair, _exchange_mode.upper(), raw_result)
            return None
        buy_result = BuyResult(
            success    = True,
            order_id   = str(raw_result.get("order_id") or ""),
            filled_qty = float(raw_result.get("filled_qty") or 0),
            fill_price = float(raw_result.get("fill_price") or 0),
            spent_quote  = float(raw_result.get("notional_usdt") or alloc),
            partial    = False,
            detail     = f"{_exchange_mode}_filled",
            raw_order  = raw_result,
        )

        # ── Post-execution validation ──────────────────────────────────
        # Don't save position if fill data is invalid
        if buy_result.fill_price <= 0:
            self._last_open_position_detail = "error:fill_price_zero"
            log.error(
                f"[LIVE] {signal.pair} buy: fill_price=0 — position NOT saved"
            )
            return None

        try:
            from core.ops.live_monitoring import log_order_fill

            log_order_fill(
                self,
                pair=signal.pair,
                filled_qty=float(buy_result.filled_qty),
                fill_price=float(buy_result.fill_price),
                partial=bool(buy_result.partial),
                order_id=str(buy_result.order_id or ""),
            )
        except Exception:
            pass

        # ── Build Position ────────────────────────────────────────────
        pos = Position(
            id            = uuid.uuid4().hex[:8],
            pair          = signal.pair,
            direction     = signal.direction,
            entry_price   = buy_result.fill_price,
            qty           = buy_result.filled_qty,
            real_qty      = buy_result.filled_qty,
            stop_loss     = signal.stop_loss,
            take_profit   = signal.take_profit,
            initial_take_profit=float(signal.take_profit),
            atr           = signal.atr,
            strategy_name = getattr(signal, "strategy_name", ""),
            entry_tf = str(getattr(signal, "entry_tf", "") or ""),
            signal_score  = getattr(signal, "signal_score",  0),
            regime        = getattr(signal, "regime", ""),
            final_score   = getattr(signal, "final_score", 0.0),
            btc_bias      = self.current_btc_bias,
            order_id      = buy_result.order_id,
            position_type = "live",
            feature_snapshot_id=str(getattr(signal, "feature_snapshot_id", "") or ""),
            feature_payload=getattr(signal, "feature_payload", None),
            asset_class=str(getattr(signal, "asset_class", "") or ""),
            strategy_type=str(getattr(signal, "strategy_type", "") or ""),
            trap_at_entry=float(getattr(signal, "trap_at_entry", 0) or 0),
            exec_quality_at_entry=float(getattr(signal, "exec_quality_at_entry", 0) or 0),
            spread_at_entry=float(getattr(signal, "spread_at_entry", 0) or 0),
            direction_bias=str(getattr(signal, "direction_bias", "") or ""),
            continuation_exhausted=bool(getattr(signal, "continuation_exhausted", False)),
            # ── FIX: carry decision-time features onto the Position ──────
            # Same fix as the paper path above. Without these, live trades
            # were recorded with rsi/adx/vol all zero and could not be
            # segmented by setup quality in the trade history.
            rsi_at_entry=float(getattr(signal, "rsi_at_entry", 0) or 0),
            adx_at_entry=float(getattr(signal, "adx_at_entry", 0) or 0),
            ml_confidence=float(getattr(signal, "ml_confidence", 0) or 0),
            final_edge_score=float(getattr(signal, "final_edge_score", 0) or 0),
            calibrated_confidence=float(
                getattr(signal, "calibrated_confidence", 0) or 0
            ),
            trap_probability=float(getattr(signal, "trap_probability", 0) or 0),
            structure_score=float(getattr(signal, "structure_score", 0) or 0),
            memory_adjustment=float(getattr(signal, "memory_adjustment", 0) or 0),
            **collect_entry_context(str(getattr(signal, "pair", "") or ""), self),
            continuation_quality=float(
                getattr(signal, "continuation_quality", 0) or 0
            ),
            regime_strength=int(getattr(signal, "regime_strength", 0) or 0),
            vol_ratio=float(getattr(signal, "vol_ratio", 1.0) or 1.0),
            # PATCH 44: gate mana yang mengizinkan entry (stoch /
            # oversold_reversal / both / breakout). Dipakai untuk mengukur
            # alpha per-gate dari trade history.
            entry_gate=str(getattr(signal, "entry_gate", "") or ""),
        )
        pos.hard_stop_loss = float(signal.stop_loss or 0)
        pos.ensure_exit_layers()
        pos.last_good_mark = float(signal.entry or 0)
        _attach_experiment_arm(signal, pos)
        self.open_positions.append(pos)
        _tag_asym_guard_position(self, signal, pos)
        try:
            from core.execution.live_min_notional_gate import record_live_entry_opened

            record_live_entry_opened(self)
        except Exception:
            log.debug("[DAILY_ENTRY_CAP] live record skipped", exc_info=True)
        try:
            from core.intelligence.cross_sectional_alpha import attach_alpha_to_position
            from core.intelligence.cross_sectional_alpha_forensics import record_alpha_entry

            _alpha_ctx = getattr(signal, "alpha_context", None)
            if isinstance(_alpha_ctx, dict) and _alpha_ctx:
                attach_alpha_to_position(pos, _alpha_ctx)
                record_alpha_entry(
                    pair=str(pos.pair),
                    strategy=str(pos.strategy_name or ""),
                    regime=str(pos.regime or ""),
                    ctx=_alpha_ctx,
                    trade_uuid=str(pos.id),
                )
        except Exception:
            log.debug("[LIVE] alpha forensics attach skipped", exc_info=True)
        try:
            from core.ops.wallet_monitoring import on_position_opened

            on_position_opened(self, str(pos.pair))
        except Exception:
            pass

        # ── Save to live_positions.json ───────────────────────────────
        try:
            from core.recovery.position_recovery import save_position_on_open as _save
            _save(
                pair=pos.pair, entry_price=pos.entry_price, qty=pos.qty,
                position_id=pos.id, opened_at=pos.opened_at,
                stop_loss=pos.stop_loss, take_profit=pos.take_profit,
                atr=pos.atr, strategy_name=pos.strategy_name, regime=pos.regime,
                order_id=buy_result.order_id, mode="live",
                position=pos,
            )
        except Exception as e:
            log.error(f"[LIVE] position save failed: {e}")

        try:
            from core.persistence.live_positions_persistence import persist_open_positions_from_engine

            persist_open_positions_from_engine(self.open_positions, log_tag="[PERSISTENCE]")
        except Exception as e2:
            log.debug("[PERSISTENCE] post-open snapshot skipped: %s", e2)

        log.info(
            f"[LIVE POSITION] OPEN {pos.pair} | "
            f"entry={pos.entry_price:,.0f} qty={pos.qty:.6f} | "
            f"sl={pos.stop_loss:,.0f} tp={pos.take_profit:,.0f} | "
            f"order_id={buy_result.order_id} partial={buy_result.partial} "
            f"score={pos.final_score:.3f}"
        )
        return pos

    # ── SHORT LIVE (perpetual linear Bybit) — 19 Okt 2026 ─────────────────────────────────────────────────────────
    def _open_short_live(self, signal, arah: str = "short") -> Optional[Position]:
        """Buka posisi di perpetual linear (short, atau long bila LONG_VENUE=linear): order pasar + SL sisi bursa; posisi bot = qty & harga rata-rata bursa."""
        if not self._exchange_ready:
            self._last_open_position_detail = "error:exchange_not_ready"
            return None
        pair = str(getattr(signal, "pair", "") or "")
        entry = float(getattr(signal, "entry", 0) or 0)
        sl, tp = float(signal.stop_loss or 0), float(signal.take_profit or 0)
        if entry <= 0 or not ((sl > entry > tp > 0) if arah == "short" else (tp > entry > sl > 0)):
            self._last_open_position_detail = "error:level_short"
            log.error("[SHORT_LIVE] %s %s level salah entry=%s sl=%s tp=%s", pair, arah, entry, sl, tp)
            return None
        if any(str(getattr(_unwrap_position(x) or x, "pair", "")) == pair for x in self.open_positions):
            self._last_open_position_detail = "reject:pair_sudah_terbuka"
            return None
        alloc = float(getattr(signal, "alloc_usdt_override", 0) or 0)
        if alloc <= 0:
            alloc, _pool, _blk = compute_live_allocation_usdt(self, signal)
            if _blk:
                self._last_open_position_detail = f"treasury:{_blk}"
                return None
        free = float(self.get_balance() or 0)
        alloc = min(alloc, free * 0.95)                                # leverage 1x: margin = notional
        try:
            from core.exchange import bybit_linear_short as _bls
            if _bls.sedang_jeda(pair):                                 # 21 Okt 2026: gagal buka baru-baru ini -> jangan diulang tiap siklus (PEPE 123x)
                self._last_open_position_detail = "reject:short_gagal_baru_baru_ini"
                return None
        except Exception:
            pass
        try:
            from core.exchange.bybit_linear_short import BybitLinearShort
            if pair in BybitLinearShort(self._exchange).semua_posisi():  # sudah ada di bursa (mode one-way akan MENGGABUNG) -> jangan buka lagi
                self._last_open_position_detail = "reject:sudah_ada_di_bursa"
                _bls.catat_gagal(pair)                                     # 5 Nov 2026: tanpa jeda, keputusan yang sama ditolak tiap siklus (PC: 201x dalam 13 menit)
                log.warning("[SHORT_LIVE] %s sudah punya posisi perpetual di bursa — entry baru dibatalkan (akan diadopsi)", pair)
                return None
            res = BybitLinearShort(self._exchange).buka(pair, arah, alloc, entry, sl, tp)
        except Exception as e:                                         # noqa: BLE001
            self._last_open_position_detail = f"execution:short_failed:{type(e).__name__}"
            log.error("[SHORT_LIVE] %s buka gagal: %s (dijeda 30 menit)", pair, e)
            try:
                from core.exchange import bybit_linear_short as _bls
                _bls.catat_gagal(pair)
            except Exception:
                pass
            return None
        fill, qty = float(res.get("harga_isi") or 0), float(res.get("qty") or 0)
        if fill <= 0 or qty <= 0:
            self._last_open_position_detail = "error:short_fill_kosong"
            log.error("[SHORT_LIVE] %s order terkirim tapi isi tidak terbaca: %s — cek akun Bybit", pair, res)
            return None
        pos = Position(
            id=uuid.uuid4().hex[:8], pair=pair, direction=arah, entry_price=fill, qty=qty, real_qty=qty,
            stop_loss=sl, take_profit=tp, initial_take_profit=tp, atr=float(getattr(signal, "atr", 0) or 0),
            strategy_name=str(getattr(signal, "strategy_name", "") or ""), signal_score=getattr(signal, "signal_score", 0),
            regime=str(getattr(signal, "regime", "") or ""), final_score=float(getattr(signal, "final_score", 0) or 0),
            btc_bias=self.current_btc_bias, order_id=str(res.get("id") or ""), position_type="live",
        )
        pos.hard_stop_loss = sl
        pos.venue = "linear"  # type: ignore[attr-defined]
        pos.leverage = float(res.get("leverage") or 1)  # type: ignore[attr-defined]
        pos.ensure_exit_layers()
        pos.last_good_mark = fill
        self.open_positions.append(pos)
        try:
            from core.recovery.position_recovery import save_position_on_open as _save
            _save(pair=pos.pair, entry_price=pos.entry_price, qty=pos.qty, position_id=pos.id, opened_at=pos.opened_at,
                  stop_loss=pos.stop_loss, take_profit=pos.take_profit, atr=pos.atr, strategy_name=pos.strategy_name,
                  regime=pos.regime, order_id=pos.order_id, mode="live", position=pos)
        except Exception as e:                                         # noqa: BLE001
            log.error("[SHORT_LIVE] simpan posisi gagal: %s", e)
        try:
            from core.persistence.live_positions_persistence import persist_open_positions_from_engine
            persist_open_positions_from_engine(self.open_positions, log_tag="[PERSISTENCE]")
        except Exception:
            pass
        log.info("[LIVE POSITION] OPEN %s %s (perpetual) | entry=%.6f qty=%.6f notional=%.2f | lev=%sx liq=%s | sl=%.6f (bursa) tp=%.6f (bot) | order_id=%s",
                 arah.upper(), pair, fill, qty, fill * qty, res.get("leverage"), res.get("liq"), sl, tp, pos.order_id)
        return pos

    def _adopsi_short_bursa(self) -> int:
        """Short perpetual di bursa yang TIDAK dikenal bot -> diadopsi (qty, harga rata-rata, SL dari bursa). Posisi bot = posisi bursa.
        Dicek tiap 60 dtk. Kasus: restart gagal memulihkan, order tanpa catatan, posisi dibuka manual di aplikasi Bybit."""
        now = time.time()
        if now - float(getattr(self, "_adopsi_short_ts", 0) or 0) < 60:
            return 0
        self._adopsi_short_ts = now
        try:
            from core.exchange.bybit_linear_short import BybitLinearShort
            bursa = BybitLinearShort(self._exchange).semua_posisi()
        except Exception as e:                                         # noqa: BLE001
            log.debug("[SHORT_LIVE] adopsi: baca posisi gagal: %s", e)
            try:
                from core.exchange.bybit_rekonsiliasi import catat as _rk
                _rk("posisi_short", "gagal", f"baca posisi perpetual gagal: {type(e).__name__}")
            except Exception:
                pass
            return 0
        dikenal = {str(getattr(_unwrap_position(x) or x, "pair", "")) for x in self.open_positions}
        from core.short import shortlib as _shl_ad
        n = 0
        for pair, b in bursa.items():
            _sisi = str(b.get("side") or "")
            if pair in dikenal or float(b.get("avg") or 0) <= 0 or _sisi not in ("buy", "sell"):
                continue
            if _sisi == "buy" and not _shl_ad.long_perpetual():
                if now - _LONG_ASING_TS.get(pair, 0.0) >= 3600:          # LONG_VENUE bukan linear: long perpetual tidak dikelola, jangan diam-diam
                    _LONG_ASING_TS[pair] = now
                    log.warning("[POSISI_ASING] %s LONG perpetual qty=%s di bursa tidak tercatat di bot dan tidak dijaga bot; periksa/tutup di Bybit", pair, b.get("qty"))
                continue
            avg, qty = float(b["avg"]), float(b["qty"])
            _arah = "short" if _sisi == "sell" else "long"
            _punya_sl = float(b.get("sl") or 0) > 0
            sl = float(b.get("sl") or 0) or (avg * 1.05 if _arah == "short" else avg * 0.95)
            tp = max(avg * 0.5, avg - 2.0 * (sl - avg)) if _arah == "short" else avg + 2.0 * (avg - sl)   # target bawaan = 2R
            pos = Position(id=uuid.uuid4().hex[:8], pair=pair, direction=_arah, entry_price=avg, qty=qty, real_qty=qty,
                           stop_loss=sl, take_profit=tp, initial_take_profit=tp, atr=avg * 0.02, strategy_name="HERMES",
                           regime="ADOPSI_BURSA", btc_bias=self.current_btc_bias, position_type="live", registered=True)
            pos.hard_stop_loss = sl
            pos.venue = "linear"  # type: ignore[attr-defined]
            pos.leverage = float(b.get("leverage") or 1)  # type: ignore[attr-defined]
            pos.entry_reason = "diadopsi dari posisi perpetual di Bybit (tidak tercatat di bot)"  # type: ignore[attr-defined]
            pos.ensure_exit_layers()
            self.open_positions.append(pos)
            if not _punya_sl:
                try:                                                   # 5 Nov 2026: posisi asing tanpa SL -> pengaman bila bot mati
                    BybitLinearShort(self._exchange).pasang_sl(pair, sl)
                except Exception as e:                                 # noqa: BLE001
                    log.warning("[SHORT_LIVE] ADOPSI %s: pasang SL bursa gagal (%s), SL hanya dijaga bot", pair, type(e).__name__)
            n += 1
            log.warning("[SHORT_LIVE] ADOPSI %s %s dari bursa: qty=%.6f avg=%.6f sl=%.6f tp=%.6f lev=%s", _arah.upper(), pair, qty, avg, sl, tp, b.get("leverage"))
        if n:
            try:
                from core.persistence.live_positions_persistence import persist_open_positions_from_engine
                persist_open_positions_from_engine(self.open_positions, log_tag="[SHORT_ADOPSI]")
            except Exception:
                pass
        try:
            from core.exchange.bybit_rekonsiliasi import catat as _rk
            _n_short = len(bursa)
            _rk("posisi_short", "diperbaiki" if n else "ok",
                f"{n} posisi perpetual Bybit diadopsi (tidak tercatat di bot)" if n else f"{_n_short} posisi perpetual di Bybit, semua dikenal bot")
        except Exception:
            pass
        return n

    def _cek_short_live(self, pos: Position) -> bool:
        """Kelola satu posisi perpetual (short, atau long venue=linear). True = posisi tertutup (siap difinalisasi), False = masih terbuka."""
        _pos_short = str(getattr(pos, "direction", "long") or "long").strip().lower() == "short"
        _tanda = -1.0 if _pos_short else 1.0
        from core.exchange.bybit_linear_short import BybitLinearShort
        ad = BybitLinearShort(self._exchange)
        coin_snap = self._ticker_snapshot(pos.pair)
        current = resolve_monitor_price(pos.pair, coin_snap, pos)
        now = time.time()
        # 1) posisi masih ada di bursa? (SL bursa kena / ditutup manual) — dicek tiap ~20 dtk, setelah 30 dtk umur posisi
        if now - float(pos.opened_at or now) > 30:                     # tiap siklus; REST hanya bila cache posisi kotor/kedaluwarsa (WS privat)
            pos._cek_bursa_ts = now  # type: ignore[attr-defined]
            try:
                ada = ad.semua_posisi().get(pos.pair)
            except Exception as e:                                     # noqa: BLE001
                ada = {"qty": pos.qty}                                 # gagal baca = anggap masih ada (jangan menutup karena galat jaringan)
                log.warning("[SHORT_LIVE] %s cek posisi bursa gagal: %s", pos.pair, type(e).__name__)
            if not ada or ada.get("side") == ("buy" if _pos_short else "sell"):
                tp_ = None
                try:
                    tp_ = ad.pnl_tertutup(pos.pair, float(pos.opened_at or now) - 5)
                except Exception:
                    pass
                exit_px = float((tp_ or {}).get("exit") or current or pos.entry_price)
                pnl = float((tp_ or {}).get("pnl")) if tp_ and tp_.get("pnl") is not None else _tanda * (exit_px - float(pos.entry_price)) * float(pos.qty)
                _sl_b = float(getattr(pos, "hard_stop_loss", 0) or pos.stop_loss or 0)
                sl_kena = exit_px >= _sl_b * 0.995 if _pos_short else exit_px <= _sl_b * 1.005
                return self._selesaikan_short(pos, exit_px, pnl, "STOP LOSS (bursa)" if sl_kena else "DITUTUP DI BURSA (manual/eksternal)", "")
            if ada.get("qty") and abs(float(ada["qty"]) - float(pos.qty)) / float(pos.qty) > 0.01:
                log.warning("[SHORT_LIVE] %s qty bot %.6f -> bursa %.6f (disamakan)", pos.pair, pos.qty, ada["qty"])
                pos.qty = pos.real_qty = float(ada["qty"])
        if current <= 0:
            return False
        if _pos_short:
            _short_track(pos, current)
        else:
            pos.current_price = current  # type: ignore[attr-defined]
            _update_unrealized_peak(pos, current)
        exit_reason = self._check_exit(pos, current, None)
        if not exit_reason:
            return False
        if str(exit_reason).startswith(("HERMES_PARTIAL_EXIT:", "TANGGA_PARTIAL_EXIT:")):
            log.info("[SHORT_LIVE] %s exit sebagian belum didukung di live — posisi ditahan (%s)", pos.pair, exit_reason)
            return False
        log.info("[EXIT_TRIGGERED] %s pair=%s id=%s reason=%r qty=%.6f last=%s", "SHORT" if _pos_short else "LONG", pos.pair, pos.id, exit_reason, pos.qty, _fmt_price(current))
        try:
            res = ad.tutup(pos.pair, float(pos.qty), "short" if _pos_short else "long")
        except Exception as e:                                         # noqa: BLE001
            log.error("[EXIT_FAILED] %s pair=%s reason=%r: %s", "SHORT" if _pos_short else "LONG", pos.pair, exit_reason, e)
            return False
        exit_px = float(res.get("harga_isi") or current)
        pnl = res.get("pnl")
        if pnl is None:                                                # fallback: selisih harga - fee taker perpetual dua sisi
            fee = float(os.environ.get("SHORT_LIVE_FEE_PCT", "0.055") or 0.055) / 100.0
            pnl = _tanda * (exit_px - float(pos.entry_price)) * float(pos.qty) - fee * float(pos.qty) * (float(pos.entry_price) + exit_px)
        return self._selesaikan_short(pos, exit_px, float(pnl), str(exit_reason), str(res.get("id") or ""))

    def _selesaikan_short(self, pos: Position, exit_px: float, pnl: float, exit_reason: str, order_id: str) -> bool:
        _arah = "SHORT" if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short" else "LONG"  # jalur ini juga menutup long perpetual
        pos.exit_price = exit_px
        pos.pnl = pnl
        try:                                                           # 20 Okt 2026: angka RESMI Bybit (closed-pnl + funding) sebelum dicatat
            from core.exchange.bybit_riwayat import angka_penutupan, terapkan_ke_posisi
            _k = angka_penutupan(self._exchange, pos, order_id)
            if _k:
                terapkan_ke_posisi(pos, _k)
                exit_px, pnl = float(pos.exit_price), float(pos.pnl)
                log.info("[BYBIT_ANGKA] %s %s: pnl %+.4f fee %.4f funding %+.4f exit %.6f (resmi Bybit)", _arah, pos.pair, pnl,
                         _k.get("fee", 0), _k.get("funding", 0), exit_px)
                from core.exchange.bybit_rekonsiliasi import catat as _rk
                _rk("angka_penutupan", "ok", f"{_arah} {pos.pair}: angka resmi Bybit dipakai sejak awal (pnl {pnl:+.2f})")
            else:
                log.warning("[BYBIT_ANGKA] %s %s: angka Bybit belum tersedia — pakai perkiraan, dikoreksi penyelaras", _arah, pos.pair)
                from core.exchange.bybit_rekonsiliasi import catat as _rk
                _rk("angka_penutupan", "perkiraan", f"{_arah} {pos.pair}: angka Bybit belum tersedia, perkiraan dikoreksi penyelaras")
        except Exception:
            log.debug("[BYBIT_ANGKA] short dilewati", exc_info=True)
        _t_sel = -1.0 if str(getattr(pos, "direction", "long") or "long").strip().lower() == "short" else 1.0
        pos.pnl_pct = _t_sel * (exit_px - float(pos.entry_price)) / float(pos.entry_price) * 100.0 if pos.entry_price else 0.0  # type: ignore[attr-defined]
        pos.exit_reason = exit_reason
        pos.closed_at = time.time()
        if order_id:
            pos.order_id = order_id
        try:
            _bx = getattr(pos, "_brain_exit_id", "")
            if _bx:
                from core.brain import exits as _be
                _be.tandai_terpakai(_bx)
        except Exception:
            pass
        try:
            from core.ml.exit_finalization import register_pair_close
            register_pair_close(self, str(pos.pair))
        except Exception:
            pass
        self._live_pnl += pnl
        self._trade_log.append(pos)
        try:
            from core.ai_journal.outcome_hook import catat_hasil
            catat_hasil(pos, pnl_quote=pnl, exit_reason=exit_reason)
        except Exception:
            pass
        log.info("[LIVE_SELL] %s tertutup pair=%s id=%s reason=%s exit=%.6f pnl_net=%+.2f USDT", _arah, pos.pair, pos.id, exit_reason, exit_px, pnl)
        return True

    def force_deadlock_exit(self, target) -> Optional[Position]:
        """
        Place a real sell for time-deadlock (does not rely on opened_at hacks).

        On confirmed fill: removes the position from ``open_positions``, updates
        trade log / pnl fields; caller must run ``main._finalize_closed_positions``.
        """
        pos = _unwrap_position(target) or target
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            return None
        if not self._exchange_ready:
            log.error(
                "[DEADLOCK_EXIT_FAILED] exchange not ready pair=%s",
                getattr(pos, "pair", "?"),
            )
            return None
        try:
            from core.execution.live_exchange_reconciliation import prepare_live_sell_qty

            sell_qty = prepare_live_sell_qty(self, pos, persist=True, aggressive_exit=True)
        except Exception:
            sell_qty = float(getattr(pos, "real_qty", 0) or 0) or float(pos.qty or 0)
        if sell_qty <= 0:
            log.error(
                "[DEADLOCK_EXIT_FAILED] sell_qty=0 pair=%s",
                getattr(pos, "pair", "?"),
            )
            return None
        snap = self._ticker_snapshot(pos.pair)
        current = resolve_monitor_price(pos.pair, snap, pos)
        reason = "DEADLOCK TIME EXIT"
        t0 = time.time()
        log.warning(
            "[DEADLOCK_EXIT] pair=%s id=%s qty=%.8f last=%s",
            pos.pair,
            pos.id,
            sell_qty,
            _fmt_price(current),
        )
        log.info(
            "[EXIT_TRIGGERED] pair=%s id=%s reason=%r qty=%.8f last=%s aggressive=True",
            pos.pair,
            pos.id,
            reason,
            sell_qty,
            _fmt_price(current),
        )
        quote_cash_before = self.get_balance()
        log.info("[SELL_ORDER_SENT] pair=%s qty=%.8f quote_cash_before=%.0f", pos.pair, sell_qty, quote_cash_before)
        try:
            self._last_started_sell[str(pos.pair)] = time.monotonic()
            sell_res = sell_with_reconciliation(
                self._exchange,
                pos.pair,
                sell_qty,
                "limit",
                reason,
                quote_cash_before,
                aggressive_exit=True,
            )
        finally:
            self._last_started_sell.pop(str(pos.pair), None)
        lat_ms = (time.time() - t0) * 1000.0
        if not sell_res.get("success") or not sell_res.get("filled"):
            log.error(
                "[EXIT_FAILED] pair=%s reason=%r detail=%r latency_ms=%.0f",
                pos.pair,
                reason,
                sell_res.get("detail"),
                lat_ms,
            )
            return None
        log.info(
            "[SELL_ORDER_ACCEPTED] pair=%s order_id=%s latency_ms=%.0f",
            pos.pair,
            sell_res.get("order_id", ""),
            lat_ms,
        )
        fill_px = float(sell_res.get("fill_price") or current or 0.0)
        filled_q = float(sell_res.get("filled_qty") or sell_qty)
        recv_quote = float(
            sell_res.get("received_quote")
            or sell_res.get("received_idr")
            or (filled_q * fill_px)
        )
        gross_pnl, fee_buy, fee_sell, total_fee, net_pnl = _taker_fee_model_pnl_quote(
            float(pos.entry_price),
            fill_px,
            filled_q,
        )
        pnl = net_pnl
        pos.exit_price = fill_px
        pos.qty = filled_q
        pos.pnl = pnl
        pos.exit_reason = reason
        pos.closed_at = time.time()
        pos.order_id = str(sell_res.get("order_id") or getattr(pos, "order_id", "") or "")
        pos.fill_count = int(sell_res.get("fill_count") or 1)
        try:
            from core.ml.exit_finalization import register_pair_close

            register_pair_close(self, str(pos.pair))
        except Exception:
            pass
        self._live_pnl += pnl
        self._trade_log.append(pos)
        pid = getattr(pos, "id", "")
        self.open_positions = [
            x
            for x in self.open_positions
            if getattr(_unwrap_position(x) or x, "id", None) != pid
        ]
        log.info(
            "[SELL_FILLED] pair=%s id=%s order_id=%s exit=%.0f recv_quote=%.0f pnl_net=%+.0f USDT latency_ms=%.0f",
            pos.pair,
            pos.id,
            sell_res.get("order_id", ""),
            fill_px,
            recv_quote,
            pnl,
            lat_ms,
        )
        log.info(
            "[REALIZED] pair=%s gross_pnl=%+.0f USDT fee=%.0f USDT (buy=%.0f sell=%.0f) "
            "net_pnl=%+.0f USDT reason=%r recv_quote=%.0f",
            pos.pair,
            gross_pnl,
            total_fee,
            fee_buy,
            fee_sell,
            net_pnl,
            reason,
            recv_quote,
        )
        log.info(
            "[REALIZED_PNL_RECORDED] pair=%s pnl_quote=%.2f reason=%r (via record_trade next)",
            pos.pair,
            pnl,
            reason,
        )

        # Umpan balik ke jurnal kandidat — JALUR KETIGA (30 Sep 2026).
        #
        # Audit menemukan force_deadlock_exit menutup posisi lengkap dengan
        # pos.pnl / exit_price / closed_at dan menulis [REALIZED_PNL_RECORDED],
        # tapi TIDAK memanggil catat_hasil. Dua jalur tutup lain memanggilnya
        # (paper ~2816, live ~4300); yang ini terlewat.
        #
        # Akibatnya kandidat yang posisinya ditutup lewat jalur deadlock tetap
        # ber-"outcome": null selamanya — persis kegagalan yang modul
        # outcome_hook.py dibuat untuk mengakhiri. Hermes tidak bisa belajar
        # dari trade yang hasilnya tidak pernah sampai kepadanya.
        #
        # Jalur ini live-only, jadi tidak aktif pada uji paper — diperbaiki
        # sekarang supaya cakupannya lengkap sebelum mode live dipakai.
        try:
            from core.ai_journal.outcome_hook import catat_hasil

            catat_hasil(pos, pnl_quote=pnl, exit_reason=str(reason))
        except Exception:
            pass

        return pos

    def check_positions(self) -> list[Position]:
        """
        Live: when SL/TP/trail/time exit triggers, place a real exchange sell
        (sell_with_reconciliation). Only removes the position from memory after a
        confirmed fill so main._monitor_positions can run record_trade + JSON cleanup.
        """
        closed: list[Position] = []
        still_open: list[Position] = []

        btc_pair = str(getattr(config, "BTC_PAIR", "BTC/USDT") or "BTC/USDT")
        btc_snap = self._ticker_snapshot(btc_pair)

        from core.risk.position_quality_score import compute_position_quality

        try:
            from core.short import shortlib as _shl_a
            if _shl_a.live_diizinkan() and self._exchange_ready:
                self._adopsi_short_bursa()
        except Exception:
            log.debug("[SHORT_LIVE] adopsi dilewati", exc_info=True)

        for raw_pos in self.open_positions:
            pos = _unwrap_position(raw_pos)
            if pos is None:
                log.error(
                    "[LIVE CHECK_POS] Skipping unparseable position: %s",
                    type(raw_pos).__name__,
                )
                continue

            if (di_perpetual(pos)
                    and getattr(pos, "position_type", "live") == "live"):
                try:                                                   # short live = perpetual linear (jalur sendiri)
                    (closed if self._cek_short_live(pos) else still_open).append(pos)
                except Exception as e:                                 # noqa: BLE001
                    log.error("[SHORT_LIVE] %s: %s", getattr(pos, "pair", "?"), e, exc_info=True)
                    still_open.append(pos)
                continue

            try:
                coin_snap = self._ticker_snapshot(pos.pair)
                current = resolve_monitor_price(pos.pair, coin_snap, pos)
                if current <= 0:
                    log.warning(
                        "[MONITOR_PRICE_MISSING] pair=%s — holding position (no exit)",
                        pos.pair,
                    )
                    still_open.append(pos)
                    continue

                _update_unrealized_peak(pos, current)

                try:
                    from core.recovery.recovery_stabilization import (
                        log_grace_heartbeat,
                        protection_active,
                        tick_market_revalidation,
                    )

                    tick_market_revalidation(pos, coin_snap)
                    setattr(pos, "recovery_protected", protection_active(pos))
                    if int(getattr(pos, "_recovery_log_bucket", -1)) != int(
                        time.time() // 30
                    ):
                        setattr(pos, "_recovery_log_bucket", int(time.time() // 30))
                        log_grace_heartbeat(pos)
                except Exception:
                    log.debug("[RECOVERY] revalidation tick skipped", exc_info=True)

                pqs_result = compute_position_quality(
                    pos,
                    current,
                    btc_ticker=btc_snap,
                    coin_ticker=coin_snap,
                    btc_bias=self.current_btc_bias,
                )
                atr_val = float(pos.atr or 0.0)
                if atr_val <= 0 and current > 0:
                    atr_val = current * 0.01
                if not getattr(pos, "safe_mode", False):
                    compute_trailing_stop(
                        pos,
                        current,
                        atr_val,
                        pos.regime or "UNKNOWN",
                    )

                exit_reason = self._check_exit(pos, current, pqs_result)
                if exit_reason:
                    try:
                        from core.exchange.bybit_exchange_sltp import bot_exit_blocked_for_pair

                        if bot_exit_blocked_for_pair(pos.pair):
                            log.info(
                                "[EXCHANGE_SLTP] skip bot exit pair=%s reason=%s (exchange armed)",
                                pos.pair,
                                exit_reason,
                            )
                            still_open.append(pos)
                            continue
                    except Exception:
                        log.debug("[EXCHANGE_SLTP] exit guard skipped", exc_info=True)

                if not exit_reason:
                    still_open.append(pos)
                    continue

                if getattr(pos, "position_type", "live") != "live":
                    still_open.append(pos)
                    continue

                if not self._exchange_ready:
                    log.warning(
                        "[LIVE CHECK_POS] exchange not ready — holding %s",
                        pos.pair,
                    )
                    still_open.append(pos)
                    continue

                aggressive = _aggressive_exit_reason(exit_reason)
                try:
                    from core.execution.live_exchange_reconciliation import (
                        prepare_live_sell_qty,
                    )

                    sell_qty = prepare_live_sell_qty(
                        self, pos, persist=True, aggressive_exit=aggressive
                    )
                except Exception:
                    sell_qty = float(getattr(pos, "real_qty", 0) or 0) or float(
                        pos.qty or 0
                    )
                if sell_qty <= 0:
                    log.error("[LIVE CHECK_POS] %s sell_qty=0 — cannot sell", pos.pair)
                    still_open.append(pos)
                    continue

                quote_cash_before = self.get_balance()
                log.info(
                    "[EXIT_TRIGGERED] pair=%s id=%s reason=%r qty=%.8f last=%s aggressive=%s",
                    pos.pair,
                    pos.id,
                    exit_reason,
                    sell_qty,
                    _fmt_price(current),
                    aggressive,
                )
                log.info(
                    "[SELL_ORDER_SENT] pair=%s qty=%.8f quote_cash_before=%.0f",
                    pos.pair,
                    sell_qty,
                    quote_cash_before,
                )
                t_sell = time.time()
                try:
                    self._last_started_sell[str(pos.pair)] = time.monotonic()
                    sell_res = sell_with_reconciliation(
                        self._exchange,
                        pos.pair,
                        sell_qty,
                        "limit",
                        exit_reason,
                        quote_cash_before,
                        aggressive_exit=aggressive,
                    )
                finally:
                    self._last_started_sell.pop(str(pos.pair), None)
                lat_ms = (time.time() - t_sell) * 1000.0
                detail = str(sell_res.get("detail") or "")
                if (
                    (not sell_res.get("success") or not sell_res.get("filled"))
                    and aggressive
                    and "minimum amount precision" in detail.lower()
                ):
                    try:
                        from core.exchange.bybit_exchange_sltp import (
                            release_locked_balance_for_exit,
                        )

                        release_locked_balance_for_exit(
                            pos.pair, internal_qty=sell_qty, ex=self._exchange
                        )
                        sell_qty = prepare_live_sell_qty(
                            self, pos, persist=True, aggressive_exit=True
                        )
                        if sell_qty > 0:
                            log.warning(
                                "[EXIT_UNLOCK_RETRY] pair=%s reason=%r qty=%.8f",
                                pos.pair,
                                exit_reason,
                                sell_qty,
                            )
                            t_retry = time.time()
                            try:
                                self._last_started_sell[str(pos.pair)] = time.monotonic()
                                sell_res = sell_with_reconciliation(
                                    self._exchange,
                                    pos.pair,
                                    sell_qty,
                                    "limit",
                                    exit_reason,
                                    quote_cash_before,
                                    aggressive_exit=True,
                                )
                            finally:
                                self._last_started_sell.pop(str(pos.pair), None)
                            lat_ms = (time.time() - t_retry) * 1000.0
                            detail = str(sell_res.get("detail") or "")
                    except Exception:
                        log.debug("[EXIT_UNLOCK_RETRY] failed %s", pos.pair, exc_info=True)
                if not sell_res.get("success") or not sell_res.get("filled"):
                    log.error(
                        "[EXIT_FAILED] pair=%s reason=%r detail=%r latency_ms=%.0f",
                        pos.pair,
                        exit_reason,
                        sell_res.get("detail"),
                        lat_ms,
                    )
                    log.error(
                        "[LIVE CHECK_POS] sell failed %s reason=%s detail=%r",
                        pos.pair,
                        exit_reason,
                        sell_res.get("detail"),
                    )
                    still_open.append(pos)
                    continue

                log.info(
                    "[SELL_ORDER_ACCEPTED] pair=%s order_id=%s latency_ms=%.0f",
                    pos.pair,
                    sell_res.get("order_id", ""),
                    lat_ms,
                )

                fill_px = float(sell_res.get("fill_price") or current or 0.0)
                filled_q = float(sell_res.get("filled_qty") or sell_qty)
                recv_quote = float(
            sell_res.get("received_quote")
            or sell_res.get("received_idr")
            or (filled_q * fill_px)
        )
                gross_pnl, fee_buy, fee_sell, total_fee, net_pnl = _taker_fee_model_pnl_quote(
                    float(pos.entry_price),
                    fill_px,
                    filled_q,
                )
                pnl = net_pnl

                pos.exit_price = fill_px
                pos.qty = filled_q
                pos.pnl = pnl
                pos.exit_reason = exit_reason
                # Tandai perintah exit otak sebagai TERPAKAI — hanya setelah
                # posisi benar-benar ditutup. Tanpa ini, satu perintah exit
                # akan dieksekusi berulang tiap siklus.
                try:
                    _bx = getattr(pos, "_brain_exit_id", "")
                    if _bx:
                        from core.brain import exits as _be

                        _be.tandai_terpakai(_bx)
                except Exception:
                    pass
                pos.closed_at = time.time()
                pos.order_id = str(sell_res.get("order_id") or getattr(pos, "order_id", "") or "")
                pos.fill_count = int(sell_res.get("fill_count") or 1)
                try:
                    from core.ml.exit_finalization import register_pair_close

                    register_pair_close(self, str(pos.pair))
                except Exception:
                    pass
                try:                                                   # 20 Okt 2026: angka RESMI Bybit (eksekusi beli/jual + fee) sebelum dicatat
                    from core.exchange.bybit_riwayat import angka_penutupan, terapkan_ke_posisi
                    _k = angka_penutupan(self._exchange, pos, str(pos.order_id or ""), tunggu=6.0)
                    if _k:
                        terapkan_ke_posisi(pos, _k)
                        pnl, fill_px = float(pos.pnl), float(pos.exit_price)
                        log.info("[BYBIT_ANGKA] LONG %s: pnl %+.4f fee %.4f exit %.6f (resmi Bybit)", pos.pair, pnl, _k.get("fee", 0), fill_px)
                        from core.exchange.bybit_rekonsiliasi import catat as _rk
                        _rk("angka_penutupan", "ok", f"LONG {pos.pair}: angka resmi Bybit dipakai sejak awal (pnl {pnl:+.2f})")
                    else:
                        log.warning("[BYBIT_ANGKA] LONG %s: angka Bybit belum tersedia — pakai perkiraan, dikoreksi penyelaras", pos.pair)
                        from core.exchange.bybit_rekonsiliasi import catat as _rk
                        _rk("angka_penutupan", "perkiraan", f"LONG {pos.pair}: angka Bybit belum tersedia, perkiraan dikoreksi penyelaras")
                except Exception:
                    log.debug("[BYBIT_ANGKA] long dilewati", exc_info=True)
                self._live_pnl += pnl
                self._trade_log.append(pos)
                closed.append(pos)

                # Umpan balik ke jurnal kandidat (jalur live). Murni
                # pencatatan — lihat core/ai_journal/outcome_hook.py.
                try:
                    from core.ai_journal.outcome_hook import catat_hasil

                    catat_hasil(pos, pnl_quote=pnl, exit_reason=str(exit_reason))
                except Exception:
                    pass
                try:
                    from core.execution.live_min_notional_gate import record_live_reentry_cooldown

                    record_live_reentry_cooldown(self, pos.pair, reason=str(exit_reason))
                except Exception:
                    pass

                log.info(
                    "[SELL_FILLED] pair=%s id=%s order_id=%s exit=%.0f recv_quote=%.0f pnl_net=%+.0f USDT latency_ms=%.0f",
                    pos.pair,
                    pos.id,
                    sell_res.get("order_id", ""),
                    fill_px,
                    recv_quote,
                    pnl,
                    lat_ms,
                )
                log.info(
                    "[REALIZED] pair=%s gross_pnl=%+.0f USDT fee=%.0f USDT (buy=%.0f sell=%.0f) "
                    "net_pnl=%+.0f USDT reason=%r recv_quote=%.0f",
                    pos.pair,
                    gross_pnl,
                    total_fee,
                    fee_buy,
                    fee_sell,
                    net_pnl,
                    exit_reason,
                    recv_quote,
                )
                log.info(
                    "[REALIZED_PNL_RECORDED] pair=%s pnl_quote=%.2f reason=%r (persisted via record_trade)",
                    pos.pair,
                    pnl,
                    exit_reason,
                )
                log.info(
                    "[LIVE_SELL] filled pair=%s id=%s reason=%s order_id=%s exit=%.0f pnl_net=%+.0f USDT",
                    pos.pair,
                    pos.id,
                    exit_reason,
                    sell_res.get("order_id", ""),
                    fill_px,
                    pnl,
                )
            except Exception as e:
                log.error(
                    "[LIVE CHECK_POS] %s: %s",
                    getattr(pos, "pair", "?"),
                    e,
                    exc_info=True,
                )
                still_open.append(pos)

        self.open_positions = still_open
        try:
            dirty = any(
                bool(getattr(_unwrap_position(p) or p, "_monitor_state_dirty", False))
                for p in still_open
            )
            if dirty and still_open:
                from core.persistence.live_positions_persistence import (
                    persist_open_positions_from_engine,
                )

                persist_open_positions_from_engine(
                    still_open, log_tag="[PEAK_PERSIST]"
                )
                for raw in still_open:
                    p = _unwrap_position(raw) or raw
                    if p is not None:
                        setattr(p, "_monitor_state_dirty", False)
        except Exception:
            log.debug("[PEAK_PERSIST] skipped", exc_info=True)
        return closed

    def _stale_order_registry(self) -> dict[str, str]:
        """
        Map exchange ``order_id`` → canonical ``BASE/QUOTE`` for bot-tracked orders only.

        Excludes ``exchange_recovery`` wallet holdings (no order_id / not exchange orders).
        Includes ``pending_orders`` entries when present.
        """
        from exchange_executor import canonical_execution_pair

        reg: dict[str, str] = {}
        for raw in self.open_positions:
            pos = _unwrap_position(raw) or raw
            if getattr(pos, "recovered", False):
                continue
            src = str(getattr(pos, "position_source", "") or "")
            if "exchange_recovery" in src or "wallet_inventory_audit" in src:
                continue
            oid = str(getattr(pos, "order_id", "") or "").strip()
            if not oid:
                continue
            reg[oid] = canonical_execution_pair(getattr(pos, "pair", ""))
        for entry in getattr(self, "pending_orders", None) or []:
            if not isinstance(entry, dict):
                continue
            oid = str(entry.get("id") or entry.get("order_id") or "").strip()
            if not oid:
                continue
            p = str(entry.get("pair") or "").strip()
            if p:
                reg[oid] = canonical_execution_pair(p)
        return reg

    def cleanup_stale_orders(self) -> None:
        """Bybit manages open-order lifecycle natively (GTC + TTL) — no local stale sweep."""
        if not self._exchange_ready:
            return
        log.debug("[STALE ORDER] Bybit — exchange-managed order lifecycle; skip local cleanup")

    def performance(self) -> dict:
        wins  = sum(1 for p in self._trade_log if getattr(p, "pnl", 0) > 0)
        total = len(self._trade_log)
        return {
            "mode":           "live",
            "balance":        round(self._balance, 2),
            "total_trades":   total,
            "win_rate":       f"{wins/total*100:.1f}%" if total else "n/a",
            "total_pnl":      round(self._live_pnl, 2),
            "open_positions": len(self.open_positions),
        }


# Deprecated aliases — use *_quote names in new code
effective_entry_idr_pool = effective_entry_quote_pool