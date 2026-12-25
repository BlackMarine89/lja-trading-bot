"""
position_manager.py — Authoritative Position Registry
═══════════════════════════════════════════════════════
DESIGN PRINCIPLE:
  LIVE and PAPER positions are completely isolated.
  Exchange balance is the only source of truth for LIVE positions.
  PAPER positions never touch any LIVE counter, file, or risk state.

Storage:
  data/live_positions.json   — LIVE positions only
  data/paper_positions.json  — PAPER positions only (never loaded by recovery)

Key guarantees:
  • max_positions counter counts LIVE positions only
  • Recovery only loads validated LIVE positions
  • Ghost positions (no exchange asset, dust, zero qty) are auto-deleted
  • PAPER engine is fully isolated: own registry, own balance, own counters
  • All positions tagged with "mode": "live" | "paper"

Public API:
  PositionRegistry(mode)          — get the right registry for current mode
  registry.save(pos)              — persist position
  registry.remove(pair, pos_id)   — remove on close
  registry.load_all()             — load validated positions (recovery path)
  registry.flush_ghost()          — delete ghost positions
  validate_against_exchange(...)  — reconcile local vs exchange
  is_dust(qty, price)             — True if notional value is too small
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Optional, List, Dict

import config

log = logging.getLogger("position_manager")

# ── File paths — strictly separated (repo root / data/) ─────────────────
_ROOT                = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA_DIR            = os.path.join(_ROOT, "data")
_LIVE_POSITIONS_FILE = os.path.join(_DATA_DIR, "live_positions.json")
_PAPER_POSITIONS_FILE = os.path.join(_DATA_DIR, "paper_positions.json")

# Minimum notional value (quote) to be considered a real position (not dust)
# Prefer config.MIN_POSITION_VALUE_QUOTE when set.
DUST_THRESHOLD_QUOTE = 25_000   # legacy default; overridden by dust_threshold_quote()


def dust_threshold_quote() -> float:
    """Minimum position notional (quote) from config (stabilization)."""
    v = float(getattr(config, "MIN_POSITION_VALUE_QUOTE", DUST_THRESHOLD_QUOTE) or 0)
    return v if v > 0 else float(DUST_THRESHOLD_QUOTE)


def _ensure_data_dir() -> None:
    os.makedirs(_DATA_DIR, exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────
# DUST / VALIDITY CHECKS
# ─────────────────────────────────────────────────────────────────────────

def is_dust(qty: float, price: float, threshold_quote: Optional[float] = None) -> bool:
    """
    Returns True if this position is dust — too small to be a real active trade.

    Examples of dust:
      - tiny quote residual from fees
      - 0.000001 BTC left after rounding

    Dust positions are NOT recovered. They are logged and discarded.
    """
    thr = float(threshold_quote) if threshold_quote is not None else dust_threshold_quote()
    if qty <= 0 or price <= 0:
        return True
    notional = qty * price
    return notional < thr


def is_valid_position_record(rec: dict) -> bool:
    """
    Validate a position record dict before recovery.
    Returns False if any critical field is missing, zero, or invalid.
    """
    try:
        from core.persistence.live_positions_persistence import normalize_position_record

        rec = normalize_position_record(rec or {})
        entry = float(rec.get("entry_price", 0))
        qty   = float(rec.get("qty",         0))
        if entry <= 0:
            return False
        if qty <= 0:
            return False
        if not rec.get("pair"):
            return False
        if not rec.get("id"):
            return False
        # Must be tagged as LIVE or have no mode tag (legacy — treat as live)
        mode = rec.get("mode", "live")
        if mode == "paper":
            return False   # never recover paper positions
        return True
    except Exception:
        return False


# ─────────────────────────────────────────────────────────────────────────
# EXCHANGE RECONCILIATION
# ─────────────────────────────────────────────────────────────────────────

def validate_against_exchange(
    positions: list,
    exchange_balances: dict,
    current_prices:    dict,
    dust_threshold:    float | None = None,
) -> tuple[list, list]:
    """
    Reconcile local position list against live exchange balances.

    Args:
        positions:          list of Position objects or dicts
        exchange_balances:  {asset: qty} from exchange.fetch_balance()["total"]
        current_prices:     {pair: price_quote} e.g. {"BTC/IDR": 1_500_000_000}
        dust_threshold:     minimum notional IDR to keep position

    Returns:
        (valid_positions, ghost_positions)

        valid_positions:  positions confirmed by exchange balance
        ghost_positions:  positions with no/insufficient exchange balance
                          → should be deleted from storage

    Rules:
        1. exchange asset qty > 0 AND notional > dust_threshold → valid
        2. exchange asset qty = 0 or dust → ghost (delete local record)
        3. entry_price = 0 or qty = 0 in record → invalid (delete)
        4. exchange balance not found for asset → ghost
    """
    valid  = []
    ghosts = []
    dt = float(dust_threshold) if dust_threshold is not None else dust_threshold_quote()

    for pos in positions:
        try:
            # Handle both Position objects and dicts
            if hasattr(pos, "pair"):
                pair       = pos.pair
                entry_price = getattr(pos, "entry_price", 0)
                local_qty   = getattr(pos, "qty",         0)
                pos_id      = getattr(pos, "id",          "?")
            else:
                pair       = pos.get("pair", "")
                entry_price = float(pos.get("entry_price", 0))
                local_qty   = float(pos.get("qty",         0))
                pos_id      = pos.get("id", "?")

            # Validate local record itself
            if entry_price <= 0 or local_qty <= 0 or not pair:
                log.warning(
                    f"[INVALID POSITION REMOVED] id={pos_id} pair={pair} "
                    f"entry={entry_price} qty={local_qty} — zero/missing fields"
                )
                ghosts.append(pos)
                continue

            # 19 Okt 2026: short live ada di perpetual linear, bukan di dompet spot -> tidak dinilai dari saldo spot
            # (diperiksa terhadap fetch_positions oleh LiveExecutionEngine._cek_short_live).
            _dir = getattr(pos, "direction", None) if hasattr(pos, "pair") else pos.get("direction")
            if str(_dir or "long").lower() == "short" or str((getattr(pos, "venue", "") if hasattr(pos, "pair") else pos.get("venue")) or "") == "linear":
                valid.append(pos)
                continue

            # Extract asset from pair (e.g. "BTC/IDR" → "BTC")
            asset = pair.split("/")[0].upper() if "/" in pair else pair.upper()

            # Check exchange balance
            ex_qty = float(exchange_balances.get(asset, 0) or 0)

            # Get current price
            price = float(current_prices.get(pair, entry_price) or entry_price)

            # Check notional
            notional = ex_qty * price

            if ex_qty <= 0:
                log.warning(
                    f"[GHOST CLEANUP] {pair} id={pos_id} — "
                    f"exchange has NO {asset} balance (ex_qty=0) → removing ghost"
                )
                ghosts.append(pos)
            elif price <= 0 and ex_qty > 0:
                # Price feed missing — do not drop a funded wallet line as dust.
                log.warning(
                    f"[GHOST CLEANUP] {pair} id={pos_id} — price=0 but exchange_qty={ex_qty:.8f}; "
                    f"keeping position (awaiting price)"
                )
                valid.append(pos)
            elif notional < dt:
                log.warning(
                    f"[GHOST CLEANUP] {pair} id={pos_id} — "
                    f"dust asset: {ex_qty:.8f} {asset} × {price:,.0f} = {notional:,.0f} IDR "
                    f"< threshold {dt:,.0f} IDR → removing"
                )
                ghosts.append(pos)
            else:
                log.info(
                    f"[EXCHANGE RECONCILIATION] {pair} id={pos_id} ✅ confirmed | "
                    f"exchange_qty={ex_qty:.6f} notional={notional:,.0f} IDR"
                )
                valid.append(pos)

        except Exception as e:
            log.error(f"[RECONCILE] Error validating position: {e} | pos={repr(pos)[:80]}")
            ghosts.append(pos)

    return valid, ghosts


# ─────────────────────────────────────────────────────────────────────────
# POSITION REGISTRY
# ─────────────────────────────────────────────────────────────────────────

class PositionRegistry:
    """
    Handles persistence of positions — strictly separated by mode.

    LIVE registry:   reads/writes data/live_positions.json
    PAPER registry:  reads/writes data/paper_positions.json

    The LIVE registry is the authoritative source for recovery.
    The PAPER registry is never loaded by the recovery system.
    """

    def __init__(self, mode: str = "live") -> None:
        self.mode  = mode.lower()
        self._file = _LIVE_POSITIONS_FILE if self.mode == "live" else _PAPER_POSITIONS_FILE
        _ensure_data_dir()

    def save(self, pos) -> None:
        """Persist a position to the mode-appropriate file."""
        try:
            records = self._load_raw()

            from execution import Position as _ExecPosition
            from core.persistence.live_positions_persistence import normalize_position_record, position_to_snapshot_record

            # Build record dict — full crash-safe snapshot for Position objects
            if isinstance(pos, _ExecPosition):
                rec = position_to_snapshot_record(
                    pos, file_mode="paper" if self.mode == "paper" else "live"
                )
            elif isinstance(pos, dict):
                rec = normalize_position_record(dict(pos))
            else:
                rec = {
                    "id":          getattr(pos, "id", ""),
                    "pair":        getattr(pos, "pair", ""),
                    "entry_price": getattr(pos, "entry_price", 0),
                    "qty":         getattr(pos, "qty", 0),
                    "real_qty":    getattr(pos, "real_qty", 0),
                    "stop_loss":   getattr(pos, "stop_loss", 0),
                    "take_profit": getattr(pos, "take_profit", 0),
                    "atr":         getattr(pos, "atr", 0),
                    "opened_at":   getattr(pos, "opened_at", time.time()),
                    "strategy_name": getattr(pos, "strategy_name", ""),
                    "regime":      getattr(pos, "regime", ""),
                    "final_score": getattr(pos, "final_score", 0.0),
                    "order_id":    getattr(pos, "order_id", ""),
                }

            # Tag with mode — critical for isolation
            rec["mode"] = self.mode

            # Upsert: MERGE if id exists, else append.
            #
            # ── BUG H14 (23 Sep 2026) ────────────────────────────────────
            # Dulu baris ini mengganti record LAMA secara UTUH. Setiap
            # pemanggil yang mengirim baris tipis (cabang `dict` dan
            # cabang `else` di atas sama-sama tidak membawa field asym_*
            # maupun exit_stack) otomatis menghapus state yang sudah
            # tersimpan.
            #
            # Terbukti di produksi: S/USDT kehilangan
            # exit_stack=ASYM_GUARD di tengah sesi, tanpa posisinya
            # pernah ditutup. Efek berantainya sampai ke H12 — tanpa
            # kepemilikan ASYM_GUARD, R dihitung dari stop berjalan dan
            # BE arm hampir di nol.
            #
            # `_merge_upsert_record` melindungi field kaya dari tulisan
            # tipis; dipakai bersama supaya aturannya cuma ada di SATU
            # tempat dan tidak berbeda antar jalur tulis.
            existing_ids = {r.get("id") for r in records}
            if rec.get("id") and rec["id"] in existing_ids:
                try:
                    from core.recovery.position_recovery import _merge_upsert_record

                    records = [
                        r if r.get("id") != rec["id"] else _merge_upsert_record(r, rec)
                        for r in records
                    ]
                except Exception:
                    # Fail-safe: kalau merge tidak tersedia, JANGAN diam-diam
                    # kembali ke perilaku merusak — pertahankan field kaya
                    # yang tidak dibawa record baru.
                    def _jaga(prev: dict, new: dict) -> dict:
                        out = dict(prev)
                        out.update(new)
                        for k, v in prev.items():
                            if new.get(k) in (None, "") and v not in (None, ""):
                                out[k] = v
                        return out

                    records = [
                        r if r.get("id") != rec["id"] else _jaga(r, rec)
                        for r in records
                    ]
            else:
                records.append(rec)

            self._write_raw(records)
            log.debug(
                f"[{'LIVE' if self.mode == 'live' else 'PAPER'} POSITION] "
                f"saved {rec.get('pair', '?')} id={rec.get('id', '?')} → {self._file}"
            )
        except Exception as e:
            log.error(f"[POSITION REGISTRY] save failed: {e}")

    def remove(self, pair: str = "", pos_id: str = "") -> bool:
        """Remove a position by id or pair."""
        try:
            records = self._load_raw()
            before  = len(records)

            if pos_id:
                records = [r for r in records if r.get("id") != pos_id]
            elif pair:
                records = [r for r in records if r.get("pair") != pair]

            after = len(records)
            if after < before:
                self._write_raw(records)
                log.info(
                    f"[{'LIVE' if self.mode == 'live' else 'PAPER'} POSITION] "
                    f"removed pair={pair} id={pos_id} | "
                    f"{before}→{after} positions"
                )
                return True
            return False
        except Exception as e:
            log.error(f"[POSITION REGISTRY] remove failed: {e}")
            return False

    def load_all(self) -> list[dict]:
        """
        Load all valid position records.

        For LIVE registry: applies full validation (entry_price, qty, mode tag).
        For PAPER registry: returns raw records.
        """
        records = self._load_raw()
        if self.mode == "paper":
            return records

        # LIVE: validate each record
        valid   = []
        removed = 0
        for rec in records:
            if is_valid_position_record(rec):
                valid.append(rec)
            else:
                removed += 1
                log.warning(
                    f"[RECOVERY SKIPPED] Invalid record removed: "
                    f"pair={rec.get('pair','?')} "
                    f"entry={rec.get('entry_price',0)} "
                    f"qty={rec.get('qty',0)} "
                    f"mode={rec.get('mode','?')} "
                    f"id={rec.get('id','?')}"
                )

        if removed:
            # Rewrite file with only valid records
            self._write_raw(valid)
            log.warning(
                f"[POSITION REGISTRY] Cleaned {removed} invalid record(s) "
                f"from {self._file}"
            )

        return valid

    def flush_ghost(
        self,
        exchange_balances: dict,
        current_prices:    dict,
    ) -> int:
        """
        Remove ghost positions: local records with no matching exchange asset.
        Returns count of ghosts removed.
        """
        records = self.load_all()
        if not records:
            return 0

        # Build Position-like objects from dicts for validate_against_exchange
        valid, ghosts = validate_against_exchange(
            records, exchange_balances, current_prices
        )

        ghost_count = len(ghosts)
        if ghost_count:
            ghost_ids = {g.get("id", "") if isinstance(g, dict) else getattr(g, "id", "") for g in ghosts}
            surviving = [r for r in records
                         if r.get("id", "") not in ghost_ids]
            self._write_raw(surviving)
            log.warning(
                f"[GHOST CLEANUP] Removed {ghost_count} ghost position(s) from {self._file} | "
                f"ghost_ids={ghost_ids}"
            )
        else:
            log.info(f"[GHOST CLEANUP] No ghosts found in {self._file}")

        return ghost_count

    def count(self) -> int:
        """Return number of stored positions."""
        return len(self._load_raw())

    def clear_all(self) -> None:
        """Wipe all stored positions (paper mode only — safety guard)."""
        if self.mode == "live":
            log.error("[POSITION REGISTRY] clear_all() blocked for LIVE mode")
            return
        self._write_raw([])
        log.info(f"[PAPER POSITION] cleared all positions in {self._file}")

    # ── Internal I/O ──────────────────────────────────────────────────────

    def _load_raw(self) -> list[dict]:
        if not os.path.exists(self._file):
            return []
        try:
            from core.persistence.live_positions_persistence import normalize_position_record

            with open(self._file, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, list):
                return []
            return [normalize_position_record(r) for r in data if isinstance(r, dict)]
        except Exception as e:
            log.error(f"[POSITION REGISTRY] load failed from {self._file}: {e}")
            return []

    def _write_raw(self, records: list) -> None:
        from core.persistence.live_positions_persistence import atomic_write_position_file

        expect_live = self.mode == "live"
        ok = atomic_write_position_file(
            self._file,
            records,
            expect_live_file=expect_live,
            log_tag="[PERSISTENCE]",
        )
        if not ok:
            log.error(
                "[POSITION REGISTRY] atomic write refused for %s — keeping prior file",
                self._file,
            )


# ─────────────────────────────────────────────────────────────────────────
# SINGLETON ACCESSORS
# ─────────────────────────────────────────────────────────────────────────

_live_registry:  Optional[PositionRegistry] = None
_paper_registry: Optional[PositionRegistry] = None


def get_live_registry() -> PositionRegistry:
    global _live_registry
    if _live_registry is None:
        _live_registry = PositionRegistry("live")
    return _live_registry


def get_paper_registry() -> PositionRegistry:
    global _paper_registry
    if _paper_registry is None:
        _paper_registry = PositionRegistry("paper")
    return _paper_registry


def get_registry(mode: str = "live") -> PositionRegistry:
    """Get the correct registry based on mode."""
    return get_live_registry() if mode == "live" else get_paper_registry()


def dust_threshold_idr() -> float:
    """Deprecated alias — use ``dust_threshold_quote``."""
    return dust_threshold_quote()


DUST_THRESHOLD_IDR = DUST_THRESHOLD_QUOTE
