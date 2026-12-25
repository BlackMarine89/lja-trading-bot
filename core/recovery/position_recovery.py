"""
position_recovery.py — LIVE Position Recovery  (PATCHED: Exchange-First, LIVE-Only)
═════════════════════════════════════════════════════════════════════════════════════
DESIGN RULES:
  1. Exchange balance is the ONLY source of truth.
  2. PAPER positions are never loaded, never recovered, never saved here.
  3. Ghost positions (no exchange asset, dust, zero fields) are deleted.
  4. Recovery only registers positions with real exchange asset value.
  5. max_positions counter only counts LIVE positions.

Recovery flow:
  1. Fetch live exchange balances
  2. Load data/live_positions.json (LIVE only)
  3. Validate every record against exchange balance
  4. Discard ghosts, dust, invalid records
  5. Re-register valid positions with engine + risk manager
  6. Save clean file back

PATCHED from previous version:
  • Removed: loading from generic "positions.json" (caused paper contamination)
  • Removed: recovering positions with entry_price=0 or qty=0
  • Added:   exchange balance reconciliation before any recovery
  • Added:   dust filter (< 25,000 IDR notional = ignored)
  • Added:   mode tag validation (reject mode="paper")
  • Added:   [LIVE POSITION] / [RECOVERY SKIPPED] / [GHOST CLEANUP] logs
"""

from __future__ import annotations
from core.short.shortlib import di_perpetual

import json
import logging
import math
import os
import time
from typing import Any, Optional

log = logging.getLogger("position_recovery")


def _balance_field_qty(info: Any) -> float:
    """Parse ccxt balance field — skip ISO timestamps and other non-numeric strings."""
    if isinstance(info, dict):
        for key in ("total", "free", "used"):
            raw = info.get(key)
            if raw is None or raw == "":
                continue
            try:
                val = float(raw)
            except (TypeError, ValueError):
                continue
            if val > 0:
                return val
        try:
            free = float(info.get("free") or 0)
            used = float(info.get("used") or 0)
            return free + used
        except (TypeError, ValueError):
            return 0.0
    try:
        return float(info or 0)
    except (TypeError, ValueError):
        return 0.0


def exchange_recovery_live_enabled() -> bool:
    """Live wallet orphan adoption (EXCHANGE_RECOVERY). Off by default in live (audit P0)."""
    import os

    import config as _cfg

    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return True
    raw = os.getenv("EXCHANGE_RECOVERY_LIVE_ENABLED")
    if raw is not None and str(raw).strip() != "":
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    return bool(getattr(_cfg, "EXCHANGE_RECOVERY_LIVE_ENABLED", False))
_WALLET_RECON_STATE: dict[str, tuple[bool, bool]] = {}
_UNTRACKED_LOG_LAST: dict[str, float] = {}
_UNTRACKED_LOG_DEDUPE_S = 120.0
_WALLET_RECON_FLIP_LAST_TS: dict[str, float] = {}
_GHOST_ZERO_STREAK: dict[str, int] = {}

# ── Storage paths — LIVE only (repo root / data/, not cwd) ───────────────
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA_DIR = os.path.join(_REPO_ROOT, "data")
_LIVE_POSITIONS_FILE = os.path.join(_DATA_DIR, "live_positions.json")
# Legacy file to migrate if it exists
_LEGACY_POSITIONS_FILE = os.path.join(_DATA_DIR, "positions.json")


def _ensure_data_dir() -> None:
    os.makedirs(_DATA_DIR, exist_ok=True)


# ─────────────────────────────────────────────────────────────────────────
# SAVE / REMOVE  (called from main.py on every open/close)
# ─────────────────────────────────────────────────────────────────────────

def save_position_on_open(
    pair:         str,
    entry_price:  float,
    qty:          float,
    position_id:  str   = "",
    opened_at:    float = 0.0,
    stop_loss:    float = 0.0,
    take_profit:  float = 0.0,
    atr:          float = 0.0,
    strategy_name: str  = "",
    regime:       str   = "",
    order_id:     str   = "",
    mode:         str   = "live",
    *,
    position_source: str = "",
    holding_classification: str = "",
    recovery_confidence: Optional[float] = None,
    recovered_at: Optional[float] = None,
    position: Any = None,
) -> None:
    """
    Persist a newly opened position.

    PAPER positions: saved to paper_positions.json (isolated).
    LIVE positions:  saved to live_positions.json.

    Validates entry_price and qty before saving — no ghost seeds.
    """
    _ensure_data_dir()

    # Validate before saving — refuse to save ghost seeds
    if entry_price <= 0 or qty <= 0:
        log.error(
            f"[INVALID POSITION REMOVED] save_position_on_open: "
            f"pair={pair} entry={entry_price} qty={qty} — refusing to save invalid position"
        )
        return

    record = {
        "id":            position_id or f"pos_{int(time.time())}",
        "pair":          pair,
        "entry_price":   entry_price,
        "qty":           qty,
        "stop_loss":     stop_loss,
        "take_profit":   take_profit,
        "atr":           atr,
        "opened_at":     opened_at or time.time(),
        "strategy_name": strategy_name,
        "regime":        regime,
        "order_id":      order_id,
        "mode":          mode,
        "saved_at":      time.time(),
    }
    # Persist LLM decision fields from position object
    if position is not None:
        for _field in ("entry_reason", "confidence", "profit_floor",
                       "trading_style", "peak_profit_pct", "mfe_pct"):
            _val = getattr(position, _field, None)
            if _val is not None:
                record[_field] = _val
    try:
        from core.persistence.live_positions_persistence import SNAPSHOT_VERSION, STRATEGY_VERSION

        record["snapshot_version"] = SNAPSHOT_VERSION
        record["strategy_version"] = STRATEGY_VERSION
        record["updated_at"] = record["saved_at"]
    except Exception:
        pass
    record["recovery_confidence"] = (
        float(recovery_confidence) if recovery_confidence is not None else 1.0
    )
    if position_source:
        record["position_source"] = position_source
    if holding_classification:
        record["holding_classification"] = holding_classification
    if recovered_at is not None:
        record["recovered_at"] = float(recovered_at)

    # Route to correct file
    if mode == "paper":
        file_path = os.path.join(_DATA_DIR, "paper_positions.json")
        log.debug(f"[PAPER POSITION] save {pair} → {file_path}")
    else:
        file_path = _LIVE_POSITIONS_FILE
        log.info(f"[LIVE POSITION] save {pair} entry={entry_price:,.0f} qty={qty:.6f} → {file_path}")

    if position is not None:
        try:
            from core.persistence.live_positions_persistence import (
                normalize_position_record,
                position_to_snapshot_record,
            )
            from core.persistence.position_state_store import enrich_row_for_extended_store

            fm = "paper" if mode == "paper" else "live"
            pr = position_to_snapshot_record(position, file_mode=fm)
            record = enrich_row_for_extended_store(normalize_position_record(pr))
            _upsert_record(file_path, record)
            log.info(
                "[POSITION] full snapshot upserted | pair=%s id=%s",
                record.get("pair"),
                record.get("id"),
            )
            return
        except Exception as e:
            log.warning(
                "[POSITION] full snapshot upsert failed — falling back to thin row | %s",
                e,
                exc_info=True,
            )

    _upsert_record(file_path, record)


def remove_position_on_close(
    pair:        str,
    position_id: str  = "",
    mode:        str  = "live",
) -> None:
    """
    Remove a closed position from storage.

    Routes to the correct file based on mode.
    Also verifies cleanup succeeded (logs warning if not found).
    """
    file_path = (_LIVE_POSITIONS_FILE if mode == "live"
                 else os.path.join(_DATA_DIR, "paper_positions.json"))

    records_before = _load_file(file_path)
    records_after  = [
        r for r in records_before
        if r.get("id") != position_id and r.get("pair") != pair
    ] if (position_id or pair) else records_before

    removed = len(records_before) - len(records_after)

    if removed > 0:
        _write_file(file_path, records_after)
        log.info(
            f"[{'LIVE' if mode == 'live' else 'PAPER'} POSITION] "
            f"removed pair={pair} id={position_id} | {removed} record(s) deleted"
        )
        if mode == "live":
            try:
                from core.persistence.position_state_store import remove_position_from_store

                remove_position_from_store(position_id=position_id or "", pair=pair or "")
            except Exception:
                log.debug(
                    "[POSITION_STATE_STORE] remove on close skipped",
                    exc_info=True,
                )
    else:
        log.warning(
            f"[POSITION CLEANUP] pair={pair} id={position_id} not found in {file_path} — "
            f"may already be removed"
        )

    # Verify cleanup
    verify = _load_file(file_path)
    still_there = [r for r in verify if r.get("id") == position_id or r.get("pair") == pair]
    if still_there:
        log.error(
            f"[GHOST POSITION] {pair} id={position_id} still in {file_path} after removal! "
            f"Force-removing now."
        )
        clean = [r for r in verify if r.get("id") != position_id and r.get("pair") != pair]
        _write_file(file_path, clean)


# ─────────────────────────────────────────────────────────────────────────
# RECOVERY  (startup — LIVE only)
# ─────────────────────────────────────────────────────────────────────────

def run_recovery(engine, risk=None) -> None:
    """
    LIVE position recovery at bot startup.

    PATCHED flow:
      1. Attempt to fetch live exchange balances (source of truth)
      2. Fetch current prices for all tracked pairs
      3. Load live_positions.json
      4. Migrate legacy positions.json if present (one-time migration)
      5. Validate each record against exchange balance
      6. Register valid positions with engine and risk manager
      7. Write clean validated list back to live_positions.json

    PAPER positions are completely ignored by this function.
    If TRADING_MODE is "paper", recovery is skipped entirely.
    """
    import config

    mode = getattr(config, "TRADING_MODE", "paper").strip().lower()

    if mode != "live":
        log.info(
            f"[RECOVERY] mode={mode} — recovery skipped for non-live mode | "
            f"[PAPER POSITION] paper engine uses isolated in-memory state"
        )
        return

    log.warning("[RECOVERY] Starting LIVE position recovery...")
    _ensure_data_dir()

    # ── Step 1: One-time migration from legacy positions.json ───────────
    _migrate_legacy_positions()

    # ── Step 2: Load live_positions.json (needed before balance filter) ─
    from core.persistence.live_positions_persistence import load_live_positions_json_with_fallback

    raw_records, _live_load_src = load_live_positions_json_with_fallback(_LIVE_POSITIONS_FILE)
    if _live_load_src == "shadow_fallback":
        log.warning(
            "[RECOVERY] live_positions loaded from shadow copy (checksum repair path) rows=%d",
            len(raw_records),
        )
    if not raw_records:
        log.info(
            "[RECOVERY] live_positions.json empty — no saved rows "
            "(wallet reconstruction may still create positions)"
        )

    log.info(f"[RECOVERY] Loaded {len(raw_records)} record(s) from {_LIVE_POSITIONS_FILE}")

    tracked_pairs = {
        str(r.get("pair", "") or "").strip()
        for r in raw_records
        if r.get("pair")
    }
    persisted_bases = {
        str(p).split("/")[0].upper()
        for p in tracked_pairs
        if "/" in str(p)
    }

    # ── Step 3: Fetch exchange balances (dust-filtered) ───────────────────
    exchange_balances: dict = {}
    current_prices:    dict = {}

    try:
        exchange_balances = fetch_material_wallet_balances(
            engine,
            extra_held_bases=persisted_bases,
            apply_dust_filter=True,
        )
        log.info(
            "[EXCHANGE RECONCILIATION] fetched balances for %s assets (dust-filtered): %s",
            len(exchange_balances),
            list(exchange_balances.keys()),
        )
    except Exception as e:
        log.error(
            f"[RECOVERY] fetch_balance failed: {e} — "
            f"proceeding with empty balance (all positions will be treated as ghosts)"
        )

    # ── Step 4: Wallet price map (bulk-first; avoids 88× REST on dust-heavy wallets) ──
    try:
        current_prices = build_wallet_price_map(
            exchange_balances,
            extra_pairs=list(tracked_pairs),
        )
        log.info(
            "[RECOVERY] price_map ready priced_pairs=%d tracked=%d wallet_assets=%d",
            len(current_prices),
            len(tracked_pairs),
            len(exchange_balances),
        )
    except Exception as e:
        log.warning("[RECOVERY] price fetch failed: %s", e)
        current_prices = {}

    # ── Step 5: Validate and filter records ─────────────────────────────
    valid_records   = []
    skipped_records = []

    from core.execution.position_manager import (
        is_valid_position_record, is_dust, DUST_THRESHOLD_QUOTE,
        validate_against_exchange,
    )

    # First pass: basic field validation
    field_valid = []
    try:
        import config as _cfg_sv
        _stable_skip = set(getattr(_cfg_sv, "STABLECOIN_FX_BASES", ("USDT","USDC","BUSD","DAI","FDUSD")) or ())
        _disabled_skip = set(p.split("/")[0].upper() for p in (getattr(_cfg_sv, "DISABLED_PAIRS", set()) or set()))
        _skip_bases = _stable_skip | _disabled_skip
    except Exception:
        _skip_bases = {"USDT", "USDC", "BUSD", "DAI", "FDUSD"}

    for rec in raw_records:
        # Reject stablecoins and disabled pairs — held as reserve, not trading positions
        _rec_base = str(rec.get("pair", "") or "").split("/")[0].upper()
        if _rec_base in _skip_bases:
            log.info(
                "[RECOVERY SKIPPED] pair=%s — stablecoin/disabled, held as reserve not position",
                rec.get("pair", "?"),
            )
            skipped_records.append(rec)
            continue

        # Reject paper-tagged records
        if rec.get("mode") == "paper":
            log.warning(
                f"[RECOVERY SKIPPED] pair={rec.get('pair','?')} — "
                f"mode=paper, not a live position"
            )
            skipped_records.append(rec)
            continue

        if not is_valid_position_record(rec):
            log.warning(
                f"[RECOVERY SKIPPED] pair={rec.get('pair','?')} id={rec.get('id','?')} — "
                f"invalid fields: entry={rec.get('entry_price',0)} qty={rec.get('qty',0)}"
            )
            skipped_records.append(rec)
            continue

        field_valid.append(rec)

    # Second pass: exchange reconciliation (if balances available)
    if exchange_balances:
        confirmed, ghosts = validate_against_exchange(
            field_valid, exchange_balances, current_prices
        )
        for ghost in ghosts:
            log.warning(
                f"[GHOST CLEANUP] {ghost.get('pair','?')} id={ghost.get('id','?')} — "
                f"no matching exchange balance → skipping recovery"
            )
            skipped_records.append(ghost)
        valid_records = confirmed
    else:
        # No balance available — use field-validated records but warn
        log.warning(
            "[RECOVERY] Cannot verify against exchange (balance fetch failed) — "
            "using field-validated records only. Ghost positions may persist."
        )
        valid_records = field_valid

    # ── Step 6: Register valid positions ────────────────────────────────
    recovered_count = 0
    from core.persistence.live_positions_persistence import restoration_confidence_tier
    from core.persistence.position_state_store import (
        assess_post_merge_metadata,
        load_snapshot,
        merge_store_into_record,
        attempt_metadata_reconstruction,
    )

    runtime_snap = load_snapshot()

    for rec in valid_records:
        try:
            rec = merge_store_into_record(dict(rec), runtime_snap)
            rec = attempt_metadata_reconstruction(rec)
            pair = rec["pair"]

            try:
                from core.execution.live_min_notional_gate import live_pair_quarantined

                q_blocked, q_reason = live_pair_quarantined(engine, pair)
                if q_blocked:
                    log.warning(
                        "[RECOVERY SKIPPED] %s — post-loss quarantine (%s)",
                        pair,
                        q_reason,
                    )
                    skipped_records.append(rec)
                    continue
            except Exception:
                log.debug("[RECOVERY] quarantine check skipped pair=%s", pair, exc_info=True)

            oe = float(rec.get("original_entry") or 0)
            ae = float(rec.get("avg_entry") or 0)
            ep = float(rec.get("entry_price") or 0)
            entry_price = ae if ae > 0 else (oe if oe > 0 else ep)
            qty = float(rec["qty"])
            pos_id = rec.get("id", "")
            opened_at = float(rec.get("opened_at", time.time()))
            stop_loss = float(rec.get("stop_loss", entry_price * 0.985))
            take_profit = float(rec.get("take_profit", entry_price * 1.030))
            atr = float(rec.get("atr", 0.0))
            order_id = rec.get("order_id", "")
            pos_src = rec.get("position_source", "managed_bot")
            hold_cls = rec.get("holding_classification", "managed_position")
            rec_conf = restoration_confidence_tier(rec)
            rec_at = float(rec.get("recovered_at", 0.0))

            assess_rec = {
                **rec,
                "entry_price": entry_price,
                "stop_loss": stop_loss,
                "take_profit": take_profit,
                "direction": str(rec.get("direction", "long") or "long"),
            }
            unsafe, unsafe_reason = assess_post_merge_metadata(assess_rec)
            if unsafe:
                rec["safe_mode"] = True
                log.critical(
                    "[CRITICAL][POSITION_RECOVERY] Recovered position without usable TP/SL "
                    "metadata | symbol=%s id=%s reason=%s — Entering SAFE MODE",
                    pair,
                    pos_id,
                    unsafe_reason,
                )
            if (
                "exchange_recovery" in str(pos_src).lower()
                or "wallet_inventory_audit" in str(pos_src).lower()
            ) and not bool(
                rec.get("metadata_reconstructed")
            ):
                rec["safe_mode"] = True
                log.critical(
                    "[CRITICAL][POSITION_RECOVERY] exchange_recovery position — "
                    "TP/SL are heuristic estimates | symbol=%s id=%s — Entering SAFE MODE",
                    pair,
                    pos_id,
                )

            # Final dust check with current price
            price_now = current_prices.get(pair, entry_price)
            if is_dust(qty, price_now):
                log.warning(
                    f"[RECOVERY SKIPPED] {pair} id={pos_id} — "
                    f"dust asset: qty={qty:.8f} × price={price_now:,.0f} = "
                    f"{qty*price_now:,.0f} IDR < {DUST_THRESHOLD_QUOTE:,.0f} IDR"
                )
                continue

            if rec_conf >= 0.995:
                log.info(
                    "[PERSISTENCE] restored exact session state | pair=%s id=%s confidence=%.2f",
                    pair,
                    pos_id,
                    rec_conf,
                )
            elif rec_conf >= 0.75:
                log.info(
                    "[PERSISTENCE] restored persisted state (legacy snapshot) | pair=%s id=%s confidence=%.2f",
                    pair,
                    pos_id,
                    rec_conf,
                )

            # Build Position object and register with engine
            from execution import Position

            rq = float(rec.get("real_qty", 0) or 0) or qty
            pos = Position(
                id=pos_id,
                pair=pair,
                direction=str(rec.get("direction", "long") or "long"),
                entry_price=entry_price,
                qty=qty,
                real_qty=rq,
                stop_loss=stop_loss,
                take_profit=take_profit,
                initial_take_profit=float(rec.get("initial_take_profit", 0) or take_profit),
                atr=atr,
                opened_at=opened_at,
                registered=True,  # already registered — don't double-count
                position_type=str(rec.get("position_type", "live") or "live"),
                strategy_name=str(rec.get("strategy_name", "RECOVERED") or "RECOVERED"),
                signal_score=int(rec.get("signal_score", 0) or 0),
                regime=str(rec.get("regime", "") or ""),
                final_score=float(rec.get("final_score", 0.0) or 0.0),
                btc_bias=str(rec.get("btc_bias", "neutral") or "neutral"),
                continuation_quality=float(rec.get("continuation_quality", 0.0) or 0.0),
                regime_strength=int(rec.get("regime_strength", 0) or 0),
                vol_ratio=float(rec.get("vol_ratio", 1.0) or 1.0),
                peak_profit_pct=float(rec.get("peak_profit_pct", 0.0) or 0.0),
                entry_reason=str(rec.get("entry_reason", "") or ""),
                confidence=float(rec.get("confidence", 0.0) or 0.0),
                profit_floor=float(rec.get("profit_floor", 0.0) or 0.0),
                profit_watch_active=bool(rec.get("profit_watch_active", False)),
                trailing_active=bool(rec.get("trailing_active", False)),
                trailing_stop=float(rec.get("trailing_stop", 0.0) or 0.0),
                last_rebound_check=float(rec.get("last_rebound_check", 0.0) or 0.0),
                rebound_score=int(rec.get("rebound_score", 0) or 0),
                order_id=str(order_id or ""),
                pending=bool(rec.get("pending", False)),
                position_source=str(pos_src or "managed_bot"),
                holding_classification=str(hold_cls or "managed_position"),
                recovery_confidence=rec_conf,
                recovered_at=rec_at,
                last_pqs_score=float(rec.get("last_pqs_score", -1.0) or -1.0),
                last_pqs_state=str(rec.get("last_pqs_state", "") or ""),
                safe_mode=bool(rec.get("safe_mode", False)),
                metadata_reconstructed=bool(rec.get("metadata_reconstructed", False)),
                partial_tp_done=bool(rec.get("partial_tp_done", False)),
                highest_price_seen=float(rec.get("highest_price_seen") or 0.0) or 0.0,
                lowest_price_seen=float(rec.get("lowest_price_seen") or 0.0) or 0.0,
                recovered=bool(rec.get("recovered", True)),
                recovery_source=str(rec.get("recovery_source") or "persistence"),
            )

            # 19 Okt 2026: `trading_style` BUKAN argumen Position -> dulu SEMUA posisi live gagal dipulihkan saat restart
            # ("unexpected keyword argument 'trading_style'"). Keadaan exit dipulihkan lewat setattr (sama dengan jalur paper).
            try:
                from core.persistence.live_positions_persistence import POSISI_KEADAAN_EXIT
                for _k in tuple(POSISI_KEADAAN_EXIT) + ("venue", "size_pct", "signal_source"):
                    if rec.get(_k) is not None:
                        setattr(pos, _k, rec.get(_k))
                pos.hard_stop_loss = float(rec.get("hard_stop_loss", 0) or pos.stop_loss or 0)
            except Exception:
                log.warning("[RECOVERY] pemulihan keadaan exit gagal pair=%s", pair, exc_info=True)

            # ── BUG H13 (22 Sep 2026): kembalikan kepemilikan ASYM_GUARD ──
            #
            # Konstruktor di atas adalah WHITELIST kwargs, dan `exit_stack`
            # tidak ada di dalamnya. `is_asym_guard_position()` menilai
            # kepemilikan HANYA dari `exit_stack`, jadi tanpa blok ini
            # setiap posisi yang dipulihkan jatuh dari pengelolaan
            # ASYM_GUARD secara senyap — tidak ada log, tidak ada error,
            # posisi hanya diam-diam berpindah ke mesin exit lama.
            #
            # Gejalanya terlihat di data: label bergaya
            # "TRAILING STOP (peak=0,36%)" (mesin lama) exit di peak
            # 0,35–0,40%, padahal ambang ASYM_GUARD sendiri 4%.
            #
            # `asym_initial_sl` yang ikut dipulihkan juga menutup bug H12:
            # tanpa stop AWAL, R dihitung dari stop berjalan yang sudah
            # diketatkan, dan BE arm jauh terlalu dini.
            try:
                _es = str(rec.get("exit_stack") or "").strip()
                if _es:
                    pos.exit_stack = _es
                for _f_name, _caster in (
                    ("asym_initial_sl", float),
                    ("asym_trail_floor", float),
                    ("asym_catastrophe_sl", float),
                    ("asym_be_armed", bool),
                    ("asym_trail_armed", bool),
                    ("asym_source_strategy", str),
                    ("mfe_pct", float),
                ):
                    _v = rec.get(_f_name)
                    if _v is None:
                        continue          # None = tidak pernah direkam, bukan 0
                    try:
                        setattr(pos, _f_name, _caster(_v))
                    except (TypeError, ValueError):
                        continue
            except Exception:
                log.warning(
                    "[RECOVERY] pemulihan state asym gagal pair=%s", pair, exc_info=True
                )

            try:
                from core.recovery.recovery_stabilization import stamp_recovered_position

                boot_cycle = int(getattr(engine, "_recovery_boot_cycle", 0) or 0)
                stamp_recovered_position(
                    pos,
                    recovery_source=str(rec.get("recovery_source") or "persistence"),
                    recovery_cycle=boot_cycle,
                )
            except Exception:
                log.warning(
                    "[RECOVERY] stabilization stamp failed pair=%s",
                    pair,
                    exc_info=True,
                )

            engine.open_positions.append(pos)

            if risk is not None:
                # Only call on_position_open if we haven't already counted it
                # registered=True means it was already counted in a previous session
                risk.state.open_positions += 1
                log.info(
                    f"[LIVE POSITION] recovered {pair} | "
                    f"entry={entry_price:,.0f} qty={qty:.6f} "
                    f"notional={qty*price_now:,.0f} IDR | "
                    f"sl={stop_loss:,.0f} tp={take_profit:,.0f} | "
                    f"open_positions={risk.state.open_positions}"
                )

            recovered_count += 1

        except Exception as e:
            log.error(f"[RECOVERY] Failed to restore position {rec}: {e}")

    # ── Step 7: Wallet reconstruction + write live_positions.json ────────
    wallet_records: list = []
    if (
        exchange_balances
        and getattr(config, "WALLET_RECOVERY_ENABLED", True)
        and exchange_recovery_live_enabled()
    ):
        try:
            wallet_records = reconstruct_positions_from_exchange_wallet(
                engine,
                risk,
                exchange_balances,
                current_prices,
                backup_rows=raw_records,
                recovery_source="wallet_inventory_audit",
            )
        except Exception as we:
            log.error("[RECOVERY] Wallet reconstruction failed: %s", we, exc_info=True)

    merged_file = valid_records + wallet_records
    _write_file(_LIVE_POSITIONS_FILE, merged_file)

    if wallet_records:
        from core.persistence.live_positions_persistence import CONFIDENCE_WALLET_APPROX

        log.warning(
            "[PERSISTENCE] fallback wallet reconstruction used | positions=%d confidence=%.2f",
            len(wallet_records),
            CONFIDENCE_WALLET_APPROX,
        )

    min_rc = 1.0
    for p in getattr(engine, "open_positions", []) or []:
        min_rc = min(min_rc, float(getattr(p, "recovery_confidence", 1.0) or 1.0))
    log.info(
        "[PERSISTENCE] portfolio restore complete | open=%d min_recovery_confidence=%.2f",
        len(engine.open_positions),
        min_rc,
    )

    log.warning(
        f"[RECOVERY] Complete | "
        f"recovered={recovered_count} | "
        f"wallet_new={len(wallet_records)} | "
        f"skipped={len(skipped_records)} | "
        f"total_loaded={len(raw_records)} | "
        f"live_positions_now={len(engine.open_positions)}"
    )

    try:
        sync_wallet_exposure_to_engine(
            engine,
            risk,
            exchange_balances=exchange_balances,
            persist=True,
            max_new_positions=None,
            recovery_source="wallet_reconstruction",
            backup_rows=merged_file,
        )
    except Exception as e:
        log.warning("[RECOVERY] wallet exposure sync failed: %s", e)

    sync_risk_exposure_counter(engine, risk)

    try:
        n_entry = sync_exchange_entry_prices_for_tracked_positions(
            engine, exchange_balances, persist=True
        )
        if n_entry:
            log.info("[RECOVERY] bybit entry sync applied positions=%s", n_entry)
            try:
                from core.recovery.wallet_recovery_sltp import refresh_wallet_recovered_sltp

                refresh_wallet_recovered_sltp(engine, current_prices, persist=True)
            except Exception:
                log.debug("[RECOVERY] sltp refresh after entry sync skipped", exc_info=True)
    except Exception as e:
        log.warning("[RECOVERY] bybit entry sync failed: %s", e)

    try:
        fin = wallet_inventory_audit(
            engine,
            exchange_balances,
            current_prices,
            persisted_rows=merged_file,
        )
        fin["live_positions_load_source"] = _live_load_src
        setattr(engine, "_last_wallet_inventory", fin)
    except Exception as e:
        log.debug("[RECOVERY] final wallet_inventory_audit skipped: %s", e)


def _position_from_snapshot_record(
    rec: dict,
    *,
    position_type: str = "paper",
) -> Any | None:
    """Rebuild a Position from a persisted snapshot row."""
    try:
        from execution import Position

        pair = str(rec.get("pair") or "").strip()
        entry_price = float(rec.get("entry_price") or rec.get("avg_entry") or 0)
        qty = float(rec.get("qty") or 0)
        if not pair or entry_price <= 0 or qty <= 0:
            return None
        opened_at = float(rec.get("opened_at") or 0) or time.time()
        pt = str(position_type or rec.get("position_type") or "paper").lower()
        pos = Position(
            id=str(rec.get("id") or f"paper_{pair}_{int(time.time())}"),
            pair=pair,
            direction=str(rec.get("direction", "long") or "long"),
            entry_price=entry_price,
            qty=qty,
            real_qty=float(rec.get("real_qty", 0) or qty),
            stop_loss=float(rec.get("stop_loss", entry_price * 0.985) or entry_price * 0.985),
            take_profit=float(rec.get("take_profit", entry_price * 1.03) or entry_price * 1.03),
            initial_take_profit=float(
                rec.get("initial_take_profit", 0) or rec.get("take_profit", 0) or 0
            ),
            atr=float(rec.get("atr", 0.0) or 0.0),
            opened_at=opened_at,
            registered=False,
            position_type=pt,
            strategy_name=str(rec.get("strategy_name", "") or ""),
            signal_score=int(rec.get("signal_score", 0) or 0),
            regime=str(rec.get("regime", "") or ""),
            final_score=float(rec.get("final_score", 0.0) or 0.0),
            btc_bias=str(rec.get("btc_bias", "neutral") or "neutral"),
            continuation_quality=float(rec.get("continuation_quality", 0.0) or 0.0),
            regime_strength=int(rec.get("regime_strength", 0) or 0),
            vol_ratio=float(rec.get("vol_ratio", 1.0) or 1.0),
            peak_profit_pct=float(rec.get("peak_profit_pct", 0.0) or 0.0),
            profit_watch_active=bool(rec.get("profit_watch_active", False)),
            trailing_active=bool(rec.get("trailing_active", False)),
            trailing_stop=float(rec.get("trailing_stop", 0.0) or 0.0),
            last_rebound_check=float(rec.get("last_rebound_check", 0.0) or 0.0),
            rebound_score=int(rec.get("rebound_score", 0) or 0),
            order_id=str(rec.get("order_id", "") or ""),
            pending=bool(rec.get("pending", False)),
            highest_price_seen=float(rec.get("highest_price_seen") or 0.0) or 0.0,
            lowest_price_seen=float(rec.get("lowest_price_seen") or 0.0) or 0.0,
        )
        # PATCH-HERMES-RECOVERY-AUDIT (24 Sep 2026): snapshot tidak pernah
        # menyimpan field audit entry sehingga posisi hasil pemulihan ditutup
        # dengan nilai 0.0/"". Salin dari record bila
        # ada; biarkan kosong bila memang tidak tersimpan — JANGAN diisi 0.0
        # supaya "tidak diukur" tetap bisa dibedakan dari "nol".
        for _k in (
            "rsi_at_entry", "adx_at_entry", "ml_confidence", "final_edge_score",
            "calibrated_confidence", "trap_probability", "structure_score",
            "memory_adjustment", "entry_gate", "entry_tf", "strategy_name",
            "funding_at_entry", "crowding_label", "news_macro_level",
            "news_macro_score", "news_sector_score", "news_institutional",
            "news_adjustment_pct", "news_narrative", "news_source_ok",
            "flow_bias_at_entry", "rotation_strength",
        ):
            if _k in rec and rec.get(_k) is not None:
                try:
                    setattr(pos, _k, rec.get(_k))
                except Exception:
                    pass
        # Tesis entry dan lantai profit TERSIMPAN di snapshot
        # (position_to_snapshot_record) tapi dulu tidak dibaca balik, jadi tiap
        # restart posisi kehilangan tesisnya (Hermes membaca "tanpa tesis" lalu
        # menutup posisi) dan profit_floor kembali 0. Nilai yang tidak ada di
        # record dibiarkan memakai default Position.
        for _k, _cast in (
            ("entry_reason", str),
            ("why_holding", str),
            ("confidence", float),
            ("profit_floor", float),
            ("breakeven_floor", float),
            ("consensus_floor", float),
            ("mfe_pct", float),
        ):
            if _k in rec and rec.get(_k) is not None:
                try:
                    setattr(pos, _k, _cast(rec.get(_k)))
                except Exception:
                    pass
        # Keadaan exit Python (tangga, gaya, puncak trailing, biaya masuk sisa) — tanpa ini restart
        # membuat tangga tahap 1 terjual ulang. Field yang tidak tersimpan (None) dibiarkan.
        from core.persistence.live_positions_persistence import POSISI_KEADAAN_EXIT
        for _k in POSISI_KEADAAN_EXIT:
            if rec.get(_k) is not None:
                try:
                    setattr(pos, _k, rec.get(_k))
                except Exception:
                    pass
        pos.hard_stop_loss = float(rec.get("hard_stop_loss", 0) or pos.stop_loss or 0)
        pos.ensure_exit_layers()
        return pos
    except Exception:
        log.warning(
            "[PAPER RECOVERY] position rebuild failed pair=%s",
            rec.get("pair"),
            exc_info=True,
        )
        return None


def run_paper_recovery(engine, risk=None) -> int:
    """
    Restore paper positions and cash from ``paper_positions.json`` + wallet state.

    Called on boot when TRADING_MODE=paper so open paper trades survive restart.
    """
    import config

    mode = str(getattr(config, "TRADING_MODE", "paper") or "paper").strip().lower()
    if mode != "paper":
        return 0

    from core.persistence.live_positions_persistence import load_paper_positions_json
    from core.persistence.paper_wallet_state import restore_paper_engine_balance

    _ensure_data_dir()
    raw_records = load_paper_positions_json()
    engine.open_positions = []
    restored = 0
    for rec in raw_records:
        pos = _position_from_snapshot_record(rec, position_type="paper")
        if pos is None:
            continue
        engine.open_positions.append(pos)
        restored += 1

    restore_paper_engine_balance(engine)

    try:
        from core.ops.trading_mode import count_book_positions, paper_simulates_live

        if risk is not None and paper_simulates_live():
            risk.state.open_positions = count_book_positions(engine)
    except Exception:
        log.debug("[PAPER RECOVERY] risk counter sync skipped", exc_info=True)

    if restored or raw_records:
        log.warning(
            "[PAPER RECOVERY] restored=%d cash=%.2f risk_open=%s",
            restored,
            float(getattr(engine, "_balance", 0) or 0),
            int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0)
            if risk is not None
            else 0,
        )
    else:
        log.info("[PAPER RECOVERY] no persisted paper positions — wallet seeded")
    return restored


def _tradeable_pair_set() -> set[str]:
    import config as _cfg

    pairs = set(getattr(_cfg, "TRADE_PAIRS", []) or [])
    pairs |= set(getattr(_cfg, "FALLBACK_PAIRS", []) or [])
    return {str(p).strip() for p in pairs if p}


def _quote_asset() -> str:
    import config as _cfg

    return str(getattr(_cfg, "QUOTE_ASSET", "USDT") or "USDT").upper()


def _wallet_material_floor() -> float:
    import config as _cfg

    ex = str(getattr(_cfg, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex in ("bybit", "binance"):
        return float(getattr(_cfg, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0) or 1.0)
    return max(
        float(getattr(_cfg, "MIN_ORPHAN_NOTIONAL_QUOTE", 0) or 0),
        float(getattr(_cfg, "MIN_POSITION_VALUE_QUOTE", 25000) or 0),
    )


def _pair_for_asset(asset: str, tradeable: set[str]) -> Optional[str]:
    a = (asset or "").upper().strip()
    q = _quote_asset()
    if not a or a == q:
        return None
    cand = f"{a}/{q}"
    if cand in tradeable:
        return cand
    # Common alias
    if a == "MATIC":
        alias = f"POL/{q}"
        if alias in tradeable:
            return alias
    return None


def _wallet_equity_estimate(
    engine: Any,
    exchange_balances: dict | None,
    prices: dict | None,
) -> float:
    """Best-effort quote equity for wallet-adopt notional caps."""
    import config as _cfg

    dash = float(getattr(engine, "_dashboard_equity", 0) or 0)
    if dash > 50.0:
        return dash
    for attr in ("_last_total_equity", "_equity_quote"):
        cached = float(getattr(engine, attr, 0) or 0)
        if cached > 50.0:
            return cached
    q = _quote_asset()
    exb = exchange_balances or {}
    px = prices or {}
    cash = float(exb.get(q) or exb.get(q.lower()) or 0)
    total = max(0.0, cash)
    for asset, qty_raw in exb.items():
        asset_u = str(asset).upper()
        if asset_u in (q, "IDR"):
            continue
        qty = float(qty_raw or 0)
        if qty <= 0:
            continue
        pair = _pair_for_asset(asset_u, _tradeable_pair_set()) or f"{asset_u}/{q}"
        price = float(px.get(pair) or 0)
        if price > 0:
            total += qty * price
    floor = float(getattr(_cfg, "LIVE_WALLET_MATERIAL_MIN_USDT", 50) or 50)
    return max(total, floor)


def _pair_has_trade_history(pair: str) -> bool:
    """True if any closed bot trade exists for ``pair`` (qty-agnostic)."""
    want = str(pair or "").strip()
    if not want:
        return False
    try:
        from core.persistence.trade_history_json import load_trade_history_json

        for row in load_trade_history_json() or []:
            if isinstance(row, dict) and str(row.get("pair", "")).strip() == want:
                return True
    except Exception:
        pass
    try:
        import json
        from pathlib import Path

        import config as _cfg

        p = Path(getattr(_cfg, "TRADES_JSONL_PATH", "data/trades.jsonl"))
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[2] / p
        if p.exists():
            for line in p.read_text().splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                if str(row.get("pair", "")).strip() == want:
                    return True
    except Exception:
        pass
    return False


def _engine_has_prior_track(
    pair: str,
    qty: float,
    *,
    covered: set[str],
    backup_rows: list[dict] | None,
) -> bool:
    if pair in covered:
        return True
    want = str(pair or "").strip()
    for row in backup_rows or []:
        if not isinstance(row, dict):
            continue
        if str(row.get("pair", "")).strip() == want:
            return True
    import config as _cfg

    if bool(getattr(_cfg, "WALLET_ADOPT_PAIR_HISTORY_RELAXED", True)):
        if _pair_has_trade_history(pair):
            return True
    _ep, tag = _infer_entry_from_trade_history(pair, qty)
    return tag not in ("no_history", "no_matching_trade")


def wallet_adopt_allowed(
    engine: Any,
    pair: str,
    qty: float,
    price: float,
    *,
    covered: set[str] | None = None,
    backup_rows: list[dict] | None = None,
    exchange_balances: dict | None = None,
    prices: dict | None = None,
) -> tuple[bool, str]:
    """
    Guard wallet→engine adoption (audit P1).

    Rejects notional above equity cap and unknown pairs without prior bot track.
    Trap pairs (ADA, MOVR, …) use a tighter cap — not a blacklist.
    """
    import config as _cfg

    if qty <= 0 or price <= 0:
        return False, "invalid_qty_or_price"
    try:
        from core.execution.live_min_notional_gate import live_pair_quarantined

        q_blocked, q_reason = live_pair_quarantined(engine, pair)
        if q_blocked:
            return False, f"quarantine:{q_reason}"
    except Exception:
        log.debug("[WALLET_ADOPT] quarantine check skipped", exc_info=True)
    notional = qty * price
    material_floor = float(getattr(_cfg, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0) or 1.0)
    if exchange_balances is not None and notional >= material_floor:
        asset_u = str(pair).split("/")[0].upper()
        ex_qty = float(_flatten_exchange_balances(exchange_balances).get(asset_u, 0) or 0)
        if ex_qty > 0 and min(ex_qty, qty) / max(ex_qty, qty) >= 0.85:
            return True, "exchange_material_holding"
    equity = _wallet_equity_estimate(engine, exchange_balances, prices)
    standard_pct = float(getattr(_cfg, "WALLET_ADOPT_MAX_NOTIONAL_PCT", 0.15) or 0.15)
    try:
        from core.risk.trap_pair_scrutiny import trap_pair_wallet_adopt_max_pct

        max_pct = trap_pair_wallet_adopt_max_pct(pair)
    except Exception:
        max_pct = standard_pct
    trap_tight = max_pct + 1e-9 < standard_pct
    cap = equity * max_pct
    if notional > cap:
        if trap_tight:
            return False, (
                f"notional_cap exceeded notional={notional:.2f} cap={cap:.2f} equity={equity:.2f}"
            )
        recovery_pct = float(
            getattr(_cfg, "WALLET_ADOPT_RECOVERY_MAX_NOTIONAL_PCT", 0.35) or 0.35
        )
        recovery_cap = equity * recovery_pct
        if notional <= recovery_cap and _pair_has_trade_history(pair):
            cap = recovery_cap
        else:
            return False, (
                f"notional_cap exceeded notional={notional:.2f} cap={cap:.2f} equity={equity:.2f}"
            )
    if bool(getattr(_cfg, "WALLET_ADOPT_REQUIRE_PRIOR_TRACK", True)):
        cov = covered if covered is not None else _engine_live_pairs(engine)
        if not _engine_has_prior_track(pair, qty, covered=cov, backup_rows=backup_rows):
            floor = max(
                float(getattr(_cfg, "MIN_ORPHAN_NOTIONAL_QUOTE", 0) or 0),
                float(getattr(_cfg, "MIN_POSITION_VALUE_QUOTE", 0) or 0),
            )
            recovery_pct = float(
                getattr(_cfg, "WALLET_ADOPT_RECOVERY_MAX_NOTIONAL_PCT", 0.35) or 0.35
            )
            recovery_cap = equity * recovery_pct
            material_ok = bool(
                getattr(_cfg, "WALLET_ADOPT_MATERIAL_WITHOUT_HISTORY", True)
            )
            if not (
                material_ok
                and not trap_tight
                and notional >= floor
                and notional <= recovery_cap
            ):
                return False, "no_prior_bot_track"
    return True, "ok"


def _orphan_excluded_assets() -> set[str]:
    import config as _cfg

    raw = str(getattr(_cfg, "ORPHAN_EXCLUDE_ASSETS", "IDR") or "IDR")
    out = {x.strip().upper() for x in raw.split(",") if x.strip()}
    out.add(_quote_asset())
    # 19 Okt 2026: stablecoin = cadangan kas, BUKAN posisi (akun demo: 50.000 USDC sempat diadopsi sebagai long USDC/USDT + order
    # perlindungan jual 50.000 USDC dipasang saat shutdown).
    out |= {str(x).upper() for x in (getattr(_cfg, "STABLECOIN_FX_BASES", None) or ("USDT", "USDC", "BUSD", "DAI", "FDUSD"))}
    out |= {"USDC", "USDT", "BUSD", "DAI", "FDUSD", "TUSD", "USDE", "USD1", "PYUSD", "USDD"}
    return out


def _is_ignored_wallet_asset(asset: str) -> bool:
    """Binance Simple Earn (LDUSDT, LDBTC, …) — not spot markets like LDO."""
    from core.exchange.binance_wallet import is_ignored_wallet_asset

    return is_ignored_wallet_asset(asset)


def _flatten_exchange_balances(raw: dict) -> dict[str, float]:
    """Normalize exchange balance dict to {ASSET: total_qty}."""
    out: dict[str, float] = {}
    skip_meta = frozenset(
        {"FREE", "USED", "TOTAL", "INFO", "TIMESTAMP", "DATETIME", "EQUITY", "USDT_WALLET_BALANCE"}
    )
    # data.fetch_balance() nests full totals under the "total" key.
    nested = raw.get("total")
    if isinstance(nested, dict):
        for asset, qty_raw in nested.items():
            au = str(asset).upper().strip()
            if not au or au in skip_meta:
                continue
            qty = float(qty_raw or 0)
            if qty > 0:
                out[au] = qty
    for asset, amounts in (raw or {}).items():
        au = str(asset).upper().strip()
        if not au or au in skip_meta:
            continue
        if isinstance(amounts, dict):
            qty = float(amounts.get("total", amounts.get("free", 0)) or 0)
            if qty <= 0:
                qty = float(amounts.get("free") or 0) + float(amounts.get("used") or 0)
        else:
            qty = float(amounts or 0)
        if qty > 0:
            out[au] = max(float(out.get(au, 0) or 0), qty)
    return out


def fetch_material_wallet_balances(
    engine: Any,
    *,
    extra_held_bases: set[str] | None = None,
    apply_dust_filter: bool = True,
) -> dict[str, float]:
    """Wallet totals (free+used) from the live exchange — correct ccxt shape."""
    flat: dict[str, float] = {}
    try:
        from exchange_executor import get_live_exchange

        ex = get_live_exchange()
        raw = ex.fetch_balance() or {}
        skip = frozenset(("free", "used", "total", "info", "timestamp", "datetime"))
        for asset, info in raw.items():
            au = str(asset).upper()
            if au in skip:
                continue
            q = _balance_field_qty(info)
            if q > 0 and not _is_ignored_wallet_asset(au):
                flat[au] = q
    except Exception as e:
        log.warning("[WALLET_BALANCE_FETCH] exchange totals failed: %s", e)
        if hasattr(engine, "fetch_all_balances"):
            return dict(engine.fetch_all_balances() or {})
        return {}
    if apply_dust_filter:
        flat, _ = filter_dust_wallet_balances(
            flat,
            engine=engine,
            extra_held_bases=extra_held_bases,
        )
    return flat


def filter_dust_wallet_balances(
    balances: dict[str, float],
    *,
    prices: dict[str, float] | None = None,
    engine: Any | None = None,
    min_usdt: float | None = None,
    fetch_prices_if_missing: bool = True,
    extra_held_bases: set[str] | None = None,
) -> tuple[dict[str, float], int]:
    """
    Drop spot holdings below ``min_usdt`` notional after Bybit/Binance balance fetch.

    Open live positions are always kept (SL/TP may lock qty in ``used``).
    """
    import config as _cfg

    ex = str(getattr(_cfg, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex not in ("bybit", "binance"):
        return dict(balances or {}), 0
    if not bool(getattr(_cfg, "WALLET_BALANCE_DUST_FILTER_ENABLED", True)):
        return dict(balances or {}), 0

    floor = float(
        min_usdt
        if min_usdt is not None
        else getattr(_cfg, "LIVE_WALLET_MATERIAL_MIN_USDT", 1.0) or 1.0
    )
    if floor <= 0:
        return dict(balances or {}), 0

    flat = _flatten_exchange_balances(balances)
    if not flat:
        return {}, 0

    held_bases: set[str] = set(extra_held_bases or ())
    if engine is not None:
        for pair in _engine_live_pairs(engine):
            base = str(pair).split("/")[0].upper()
            if base:
                held_bases.add(base)

    quote_skip = frozenset({"USDT", "USDC", "BUSD", "FDUSD", "IDR", "DAI"})
    tradeable = _tradeable_pair_set()
    px = dict(prices or {})
    if fetch_prices_if_missing:
        # Bulk ticker cache only — avoid want=178 WALLET_PRICE_MAP + individual REST
        # when classifying dust. Unpriced non-held assets are treated as dust below.
        try:
            import data as d
            from core.data import market_cache
            from core.data.api_budget import PRIORITY_HIGH

            bulk = market_cache.get_bulk_tickers_stale()
            if not bulk:
                bulk = d.fetch_all_tickers_quote(priority=PRIORITY_HIGH) or {}
            for asset in flat:
                au = str(asset).upper()
                adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
                pair = _pair_for_asset(au, tradeable)
                if pair is None and adopt:
                    pair = f"{au}/{_quote_asset()}"
                if not pair or pair in px:
                    continue
                t = bulk.get(pair)
                if not isinstance(t, dict):
                    continue
                mark = float(t.get("last") or t.get("bid") or 0)
                if mark > 0:
                    px[pair] = mark
        except Exception:
            log.debug("[BALANCE_DUST_FILTER] bulk price lookup skipped", exc_info=True)

    kept: dict[str, float] = {}
    dropped = 0
    for asset, qty in flat.items():
        au = str(asset).upper()
        if au in quote_skip:
            kept[au] = float(qty)
            continue
        if au in held_bases:
            kept[au] = float(qty)
            continue
        if _is_ignored_wallet_asset(au):
            dropped += 1
            continue
        adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
        pair = _pair_for_asset(au, tradeable)
        if pair is None and adopt:
            pair = f"{au}/{_quote_asset()}"
        if not pair:
            dropped += 1
            continue
        price = float(px.get(pair) or 0)
        notional = float(qty) * price if price > 0 else 0.0
        # Dust = proven notional below floor only. Unknown price is kept for wallet recon.
        if price > 0 and notional < floor:
            dropped += 1
            continue
        kept[au] = float(qty)

    if dropped:
        log.info(
            "[BALANCE_DUST_FILTER] dropped=%s kept=%s min_usdt=%.2f",
            dropped,
            len(kept),
            floor,
        )
    return kept, dropped


def _clear_recent_pair_close(engine: Any, pair: str) -> None:
    """Allow wallet re-adopt when exchange still holds a balance after a registry-only close."""
    if engine is None or not pair:
        return
    try:
        from core.ml.exit_finalization import register_pair_close  # noqa: F401

        closes = getattr(engine, "_recent_pair_closes", None)
        if isinstance(closes, dict) and str(pair) in closes:
            closes.pop(str(pair), None)
    except Exception:
        pass


def _engine_live_pairs(engine: Any) -> set[str]:
    """Pairs currently on engine.open_positions (live)."""
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore
    pairs: set[str] = set()
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        if getattr(p, "position_type", "live") != "live" or di_perpetual(p):   # short = perpetual linear, bukan dompet spot
            continue
        if getattr(p, "is_paper", False):
            continue
        pr = str(getattr(p, "pair", "") or "").strip()
        if pr:
            pairs.add(pr)
    return pairs


def count_live_open_positions(engine: Any) -> int:
    return len(_engine_live_pairs(engine))


def sync_risk_exposure_counter(engine: Any, risk: Any | None) -> tuple[int, int]:
    """
    Align risk.state.open_positions with engine book (capital safety).

    Paper / paper-as-live uses count_book_positions; live uses live-only pairs.

    Returns (engine_count, risk_count_before).
    """
    try:
        from core.ops.trading_mode import count_book_positions, is_live_trading
    except Exception:
        is_live_trading = lambda: True  # type: ignore
        count_book_positions = count_live_open_positions  # type: ignore

    if is_live_trading():
        eng_n = count_live_open_positions(engine)
    else:
        eng_n = count_book_positions(engine)
    if risk is None:
        return eng_n, eng_n
    old = int(getattr(getattr(risk, "state", None), "open_positions", 0) or 0)
    if old != eng_n:
        log.warning(
            "[EXPOSURE_SYNC] risk.open_positions %s → %s (engine is source of truth)",
            old,
            eng_n,
        )
        risk.state.open_positions = eng_n
    return eng_n, old


def _collect_wallet_price_pairs(
    exchange_balances: dict,
    *,
    engine: Any | None = None,
    extra_pairs: list[str] | None = None,
) -> set[str]:
    """Pairs needing a mark price for wallet reconcile / orphan scan."""
    import config as _cfg

    tradeable = _tradeable_pair_set()
    adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
    want_pairs: set[str] = {str(p).strip() for p in (extra_pairs or []) if p}
    want_pairs |= _engine_live_pairs(engine) if engine is not None else set()

    for asset_u in _flatten_exchange_balances(exchange_balances).keys():
        if asset_u in _orphan_excluded_assets() or _is_ignored_wallet_asset(asset_u):
            continue
        pq = _pair_for_asset(asset_u, tradeable)
        if pq is None and adopt:
            pq = f"{asset_u}/{_quote_asset()}"
        if pq:
            want_pairs.add(pq)
    return want_pairs


def build_wallet_price_map(
    exchange_balances: dict,
    *,
    engine: Any | None = None,
    extra_pairs: list[str] | None = None,
) -> dict[str, float]:
    """
    Resolve wallet mark prices.

    Uses one bulk ticker snapshot first (Jun 2026 boot fix: dust wallets had 88 assets
    and N sequential REST calls hung/killed the process). Individual fetch is capped.
    """
    import config as _cfg

    want_pairs = _collect_wallet_price_pairs(
        exchange_balances,
        engine=engine,
        extra_pairs=extra_pairs,
    )
    if not want_pairs:
        return {}

    prices: dict[str, float] = {}
    bulk_hits = 0
    bulk_first = bool(getattr(_cfg, "WALLET_PRICE_BULK_FIRST_ENABLED", True))
    max_individual = max(
        1,
        int(getattr(_cfg, "WALLET_PRICE_MAX_INDIVIDUAL_FETCH", 16) or 16),
    )

    if bulk_first:
        try:
            import data as d
            from core.data import market_cache
            from core.data.api_budget import PRIORITY_HIGH

            bulk = d.fetch_all_tickers_quote(priority=PRIORITY_HIGH) or {}
            if not bulk:
                bulk = market_cache.get_bulk_tickers_stale() or {}
            for pair in want_pairs:
                t = bulk.get(pair)
                if not isinstance(t, dict):
                    continue
                px = float(t.get("last") or t.get("bid") or 0)
                if px > 0:
                    prices[pair] = px
                    bulk_hits += 1
        except Exception:
            log.debug("[WALLET_PRICE_MAP] bulk fetch failed", exc_info=True)

    priority_pairs = _engine_live_pairs(engine) if engine is not None else set()
    priority_pairs |= {str(p).strip() for p in (extra_pairs or []) if p}
    flip_pairs = set(getattr(engine, "_ownership_flip_adopt_pairs", None) or set()) if engine else set()
    priority_pairs |= flip_pairs
    flat_bal = _flatten_exchange_balances(exchange_balances)

    def _fetch_rank(pair: str) -> tuple:
        base = pair.split("/")[0].upper()
        qty = float(flat_bal.get(base) or 0)
        pri = 0 if pair in priority_pairs else 1
        return (pri, -qty, pair)

    missing = [p for p in want_pairs if float(prices.get(p) or 0) <= 0]
    missing.sort(key=_fetch_rank)

    engine_open = len(_engine_live_pairs(engine)) if engine is not None else 0
    fetch_cap = max_individual
    if engine_open == 0 and len(flat_bal) > max_individual:
        fetch_cap = min(
            len(missing),
            max(max_individual, 64),
        )

    individual = 0
    for pair in missing[:fetch_cap]:
        try:
            import data as d

            t = d.fetch_ticker(pair)
            px = float(t.get("last") or t.get("bid") or 0)
            if px > 0:
                prices[pair] = px
                individual += 1
        except Exception:
            pass

    if len(missing) > fetch_cap:
        log.warning(
            "[WALLET_PRICE_MAP] individual_fetch_capped want=%d bulk_hit=%d "
            "individual=%d missing_after_cap=%d cap=%d",
            len(want_pairs),
            bulk_hits,
            individual,
            len(missing) - fetch_cap,
            fetch_cap,
        )
    else:
        log.info(
            "[WALLET_PRICE_MAP] want=%d bulk_hit=%d individual=%d",
            len(want_pairs),
            bulk_hits,
            individual,
        )
    return prices


def _log_wallet_balance_rows(
    exchange_balances: dict,
    prices: dict[str, float],
    engine_pairs: set[str],
    *,
    floor_quote: float,
    source: str = "unknown",
    engine: Any | None = None,
) -> tuple[int, int, int]:
    """Emit [WALLET_BALANCE] lines; return (material_assets, tracked_material, ignored_dust)."""
    import config as _cfg

    tradeable = _tradeable_pair_set()
    adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
    detail = bool(getattr(_cfg, "WALLET_RECON_LOG_DETAIL", True))
    material = tracked = ignored_dust = 0

    for asset_u, qty in _flatten_exchange_balances(exchange_balances).items():
        if asset_u in _orphan_excluded_assets() or _is_ignored_wallet_asset(asset_u):
            continue
        pair = _pair_for_asset(asset_u, tradeable)
        if pair is None and adopt:
            pair = f"{asset_u}/{_quote_asset()}"
        if pair is None:
            if detail:
                log.info(
                    "[WALLET_BALANCE] asset=%s qty=%.8f idr_value=0 tracked=False "
                    "reconstructed=False reason=no_pair_mapping source=%s",
                    asset_u,
                    qty,
                    source,
                )
            continue
        px = float(prices.get(pair, 0) or 0)
        idr_val = qty * px if px > 0 else 0.0
        is_tracked = pair in engine_pairs
        if px <= 0:
            if detail:
                log.info(
                    "[WALLET_BALANCE] asset=%s qty=%.8f idr_value=0 tracked=%s "
                    "reconstructed=False reason=no_price source=%s",
                    asset_u,
                    qty,
                    is_tracked,
                    source,
                )
            continue
        if idr_val < floor_quote:
            ignored_dust += 1
            if detail:
                log.info(
                    "[WALLET_BALANCE] asset=%s qty=%.8f idr_value=%.0f tracked=%s "
                    "reconstructed=False reason=dust floor=%.0f source=%s",
                    asset_u,
                    qty,
                    idr_val,
                    is_tracked,
                    floor_quote,
                    source,
                )
            continue
        material += 1
        if is_tracked:
            tracked += 1
        if detail:
            log.info(
                "[WALLET_BALANCE] asset=%s qty=%.8f idr_value=%.0f tracked=%s "
                "reconstructed=%s source=%s",
                asset_u,
                qty,
                idr_val,
                is_tracked,
                not is_tracked,
                source,
            )
        prev = _WALLET_RECON_STATE.get(asset_u)
        cur = (is_tracked, not is_tracked)
        if prev is not None and prev != cur:
            now_ts = time.time()
            debounce_s = float(
                getattr(_cfg, "WALLET_RECON_OWNERSHIP_FLIP_DEBOUNCE_S", 90) or 90
            )
            last_ts = float(_WALLET_RECON_FLIP_LAST_TS.get(asset_u) or 0.0)
            if (now_ts - last_ts) >= debounce_s:
                log.warning(
                    "[WALLET_RECON_OWNERSHIP_FLIP] asset=%s prev_tracked=%s prev_reconstructed=%s "
                    "now_tracked=%s now_reconstructed=%s pair=%s idr_value=%.0f source=%s "
                    "debounce_s=%.0f",
                    asset_u,
                    prev[0],
                    prev[1],
                    cur[0],
                    cur[1],
                    pair,
                    idr_val,
                    source,
                    debounce_s,
                )
                _WALLET_RECON_FLIP_LAST_TS[asset_u] = now_ts
                if engine is not None and not cur[0]:
                    flips = getattr(engine, "_ownership_flip_adopt_pairs", None)
                    if not isinstance(flips, set):
                        flips = set()
                    flips.add(pair)
                    setattr(engine, "_ownership_flip_adopt_pairs", flips)
                    setattr(engine, "_urgent_wallet_sync", True)
                    _clear_recent_pair_close(engine, pair)
                    log.warning(
                        "[OWNERSHIP_FLIP_ADOPT] pair=%s queued for forced re-adopt",
                        pair,
                    )
        _WALLET_RECON_STATE[asset_u] = cur
    return material, tracked, ignored_dust


def log_wallet_reconciliation_summary(
    *,
    exchange_balances: dict,
    engine: Any,
    tracked_before: int,
    tracked_after: int,
    synthetic_restored: int,
    ignored_dust: int,
    registry_hydrated: int = 0,
    material_assets: int = 0,
) -> None:
    """Startup / cycle audit banner — exchange wallet vs tracked book."""
    ex_n = len(_flatten_exchange_balances(exchange_balances))
    log.warning(
        "[WALLET_RECON] exchange_assets=%s tracked_positions_before=%s "
        "tracked_positions_after=%s synthetic_restored=%s registry_hydrated=%s "
        "ignored_dust=%s material_wallet_assets=%s",
        ex_n,
        tracked_before,
        tracked_after,
        synthetic_restored,
        registry_hydrated,
        ignored_dust,
        material_assets,
    )


def sync_wallet_exposure_to_engine(
    engine: Any,
    risk: Any | None,
    *,
    exchange_balances: dict | None = None,
    persist: bool = True,
    max_new_positions: int | None = None,
    recovery_source: str = "wallet_reconstruction",
    reconcile_risk: bool = True,
    backup_rows: list[dict] | None = None,
    bypass_recent_close_grace: bool = False,
) -> dict[str, Any]:
    """
  Exchange wallet is source of truth: adopt missing holdings into engine + persistence.

  Priority: balances → hydrate JSON/engine gaps → wallet reconstruction → risk counter sync.
  """
    import config as _cfg

    summary: dict[str, Any] = {
        "engine_open_before": count_live_open_positions(engine),
        "engine_open_after": 0,
        "synthetic_restored": 0,
        "registry_hydrated": 0,
        "ignored_dust": 0,
        "material_assets": 0,
    }
    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return summary
    if not getattr(engine, "_exchange_ready", False):
        return summary
    if not bool(getattr(_cfg, "WALLET_RECOVERY_ENABLED", True)):
        return summary
    er_live = exchange_recovery_live_enabled()

    exb = exchange_balances
    if exb is None:
        try:
            exb = engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
        except Exception as e:
            log.warning("[WALLET_RECON] balance fetch failed: %s", e)
            return summary
    exb = _flatten_exchange_balances(exb or {})
    if not exb:
        return summary

    floor = _wallet_material_floor()
    prices = build_wallet_price_map(exb, engine=engine)
    engine_pairs = _engine_live_pairs(engine)
    mat, trk, dust = _log_wallet_balance_rows(
        exb,
        prices,
        engine_pairs,
        floor_quote=floor,
        source=recovery_source,
        engine=engine,
    )
    summary["material_assets"] = mat
    summary["ignored_dust"] = dust

    if backup_rows is None:
        backup_rows = _load_file(_LIVE_POSITIONS_FILE)

    tracked_before = count_live_open_positions(engine)
    registry_hydrated = 0
    synthetic_restored = 0

    audit = wallet_inventory_audit(engine, exb, prices, persisted_rows=backup_rows)
    for div in list(audit.get("registry_divergences") or []):
        if max_new_positions is not None and synthetic_restored >= max_new_positions:
            break
        asset = str(div.get("asset") or "").upper()
        qty = float(div.get("exchange_qty") or 0)
        if not asset or qty <= 0:
            continue
        # Skip stablecoins — not trading positions
        try:
            _sb = set(getattr(__import__("config"), "STABLECOIN_FX_BASES", ("USDT","USDC","BUSD","DAI")) or ())
        except Exception:
            _sb = {"USDT", "USDC", "BUSD", "DAI"}
        if asset in _sb:
            continue
        pair_u = str(div.get("pair") or config.normalize_pair(f"{asset}/USDT"))
        if _hydrate_engine_from_persisted_row(
            engine, risk, pair_u, qty, backup_rows, prices=prices
        ):
            registry_hydrated += 1
            continue
        partial = {asset: qty}
        rows = (
            reconstruct_positions_from_exchange_wallet(
                engine,
                risk,
                partial,
                prices,
                backup_rows=backup_rows,
                recovery_source=recovery_source,
                bypass_recent_close_grace=bypass_recent_close_grace,
            )
            if er_live
            else []
        )
        registry_hydrated += len(rows)
        synthetic_restored += len(rows)

    audit2 = wallet_inventory_audit(engine, exb, prices, persisted_rows=backup_rows)
    # Stablecoin bases to exclude from position reconstruction (held as reserve, not traded)
    try:
        import config as _cfg2
        _stable_bases = set(getattr(_cfg2, "STABLECOIN_FX_BASES", ("USDT", "USDC", "BUSD", "DAI", "FDUSD")) or ())
        _disabled = set(p.split("/")[0].upper() for p in (getattr(_cfg2, "DISABLED_PAIRS", set()) or set()))
        _excluded_bases = _stable_bases | _disabled
    except Exception:
        _excluded_bases = {"USDT", "USDC", "BUSD", "DAI", "FDUSD"}

    flip_adopt = set(getattr(engine, "_ownership_flip_adopt_pairs", None) or set())
    adopt_bypass_grace = bool(bypass_recent_close_grace) or bool(flip_adopt)
    if flip_adopt and not bypass_recent_close_grace:
        log.warning(
            "[WALLET_RECON] ownership_flip_adopt active pairs=%s — bypassing recent-close grace",
            sorted(flip_adopt)[:8],
        )

    untracked = list(audit2.get("untracked_assets") or [])
    for row in untracked:
        if max_new_positions is not None and synthetic_restored >= max_new_positions:
            log.info(
                "[WALLET_RECON] max_new_positions=%s reached — deferring further adoption",
                max_new_positions,
            )
            break
        asset = str(row.get("asset") or "").upper()
        qty = float(row.get("exchange_qty") or 0)
        if not asset or qty <= 0:
            continue
        pair_u = str(row.get("pair") or config.normalize_pair(f"{asset}/USDT"))
        if pair_u in flip_adopt:
            _clear_recent_pair_close(engine, pair_u)
        # Skip stablecoins and disabled pairs — held as reserve, not trading positions
        if asset in _excluded_bases:
            log.info("[WALLET_RECON] skipping stablecoin/disabled asset=%s qty=%.4f (reserve)", asset, qty)
            continue
        partial = {asset: qty}
        row_bypass = adopt_bypass_grace or pair_u in flip_adopt
        new_rows = (
            reconstruct_positions_from_exchange_wallet(
                engine,
                risk,
                partial,
                prices,
                backup_rows=backup_rows,
                recovery_source=recovery_source,
                bypass_recent_close_grace=row_bypass,
            )
            if er_live
            else []
        )
        synthetic_restored += len(new_rows)
        if new_rows:
            try:
                from core.execution.live_min_notional_gate import record_live_orphan_adoption_cooldown

                pair_u = config.normalize_pair(f"{asset}/USDT")
                record_live_orphan_adoption_cooldown(
                    engine,
                    pair_u,
                    recovery_source=recovery_source,
                )
            except Exception:
                log.debug("[WALLET_RECON] orphan cooldown skipped", exc_info=True)

    if reconcile_risk:
        sync_risk_exposure_counter(engine, risk)

    tracked_after = count_live_open_positions(engine)
    summary["engine_open_before"] = tracked_before
    summary["engine_open_after"] = tracked_after
    summary["synthetic_restored"] = synthetic_restored
    summary["registry_hydrated"] = registry_hydrated

    audit_final = wallet_inventory_audit(engine, exb, prices, persisted_rows=backup_rows)
    audit_final["synthetic_restored"] = synthetic_restored
    audit_final["registry_hydrated"] = registry_hydrated
    audit_final["engine_open_count"] = tracked_after
    setattr(engine, "_last_wallet_inventory", audit_final)
    setattr(engine, "_last_wallet_inventory_ts", time.time())

    log_wallet_reconciliation_summary(
        exchange_balances=exb,
        engine=engine,
        tracked_before=tracked_before,
        tracked_after=tracked_after,
        synthetic_restored=synthetic_restored,
        ignored_dust=dust,
        registry_hydrated=registry_hydrated,
        material_assets=mat,
    )

    if persist and (synthetic_restored > 0 or registry_hydrated > 0):
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[WALLET_RECON]",
            )
        except Exception as e:
            log.warning("[WALLET_RECON] persist failed: %s", e)

    if reconcile_risk:
        sync_risk_exposure_counter(engine, risk)

    return summary


def adopt_all_untracked_wallet_positions(
    engine: Any,
    risk: Any | None,
    *,
    persist: bool = True,
    recovery_source: str = "startup_wallet_orphan_adoption",
) -> dict[str, Any]:
    """
    One-shot adoption of every material untracked wallet holding into live registry.

    Used at startup after wallet-desync fixes so orphans get SL/TP and managed exit.
    """
    import config as _cfg

    pairs_before = set(_engine_live_pairs(engine))
    summary = sync_wallet_exposure_to_engine(
        engine,
        risk,
        persist=persist,
        max_new_positions=None,
        recovery_source=recovery_source,
        reconcile_risk=True,
        bypass_recent_close_grace=False,
    )
    pairs_after = set(_engine_live_pairs(engine))
    new_pairs = sorted(pairs_after - pairs_before)
    adopted_rows: list[dict[str, Any]] = []
    try:
        from execution import _unwrap_position
    except Exception:
        _unwrap_position = lambda x: x  # type: ignore

    def _row_from_pos(p: Any) -> dict[str, Any]:
        return {
            "pair": str(getattr(p, "pair", "") or "").strip(),
            "qty": float(getattr(p, "qty", 0) or 0),
            "entry_price": float(getattr(p, "entry_price", 0) or 0),
            "recovery_source": str(getattr(p, "recovery_source", recovery_source) or recovery_source),
            "entry_inference": str(getattr(p, "entry_inference", "") or ""),
            "recovery_confidence": float(getattr(p, "recovery_confidence", 0) or 0),
        }

    seen_pairs: set[str] = set()
    for raw in getattr(engine, "open_positions", []) or []:
        p = _unwrap_position(raw) or raw
        if p is None:
            continue
        pr = str(getattr(p, "pair", "") or "").strip()
        if not pr or pr in seen_pairs:
            continue
        is_new = pr in new_pairs
        is_recovered = bool(getattr(p, "recovered", False) or getattr(p, "metadata_reconstructed", False))
        if not is_new and not is_recovered:
            continue
        adopted_rows.append(_row_from_pos(p))
        seen_pairs.add(pr)

    learned = 0
    if adopted_rows and bool(getattr(_cfg, "WALLET_ORPHAN_LEARNING_ENABLED", True)):
        try:
            from core.recovery.wallet_orphan_learning import ingest_adoption_batch

            learned = ingest_adoption_batch(adopted_rows)
        except Exception:
            log.debug("[WALLET_ORPHAN_ADOPT] learning skipped", exc_info=True)

    summary["adopted_pairs"] = new_pairs
    summary["adopted_rows"] = adopted_rows
    summary["lessons_recorded"] = learned
    if new_pairs:
        try:
            from core.execution.live_min_notional_gate import record_live_orphan_adoption_cooldown

            for pr in new_pairs:
                record_live_orphan_adoption_cooldown(
                    engine,
                    pr,
                    recovery_source=recovery_source,
                )
        except Exception:
            log.debug("[WALLET_ORPHAN_ADOPT] cooldown skipped", exc_info=True)
        log.warning(
            "[WALLET_ORPHAN_ADOPT] adopted=%s pairs=%s lessons=%s open_after=%s",
            len(new_pairs),
            new_pairs,
            learned,
            summary.get("engine_open_after"),
        )
    else:
        log.info(
            "[WALLET_ORPHAN_ADOPT] no new adoptions synthetic=%s open=%s",
            summary.get("synthetic_restored"),
            summary.get("engine_open_after"),
        )
    return summary


def build_wallet_orphan_dashboard_rows(engine: Any) -> list[dict[str, Any]]:
    """
    Dashboard fallback rows when engine registry is empty but wallet still holds tokens.

    Uses cached bulk tickers only — no extra exchange REST from the emit path.
    """
    import config as _cfg

    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return []
    try:
        from core.execution.live_exchange_reconciliation import get_cycle_exchange_balances
    except Exception:
        return []

    exb = get_cycle_exchange_balances(engine, flat=True)
    if not exb:
        return []

    try:
        from core.data import market_cache

        bulk = market_cache.get_bulk_tickers_stale() or market_cache.get_bulk_tickers() or {}
    except Exception:
        bulk = {}

    floor = _wallet_material_floor()
    tradeable = _tradeable_pair_set()
    adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
    tracked = _engine_live_pairs(engine)
    rows: list[dict[str, Any]] = []

    for asset_u, qty_raw in _flatten_exchange_balances(exb).items():
        if asset_u in _orphan_excluded_assets() or _is_ignored_wallet_asset(asset_u):
            continue
        qty = float(qty_raw or 0)
        if qty <= 0:
            continue
        pair = _pair_for_asset(asset_u, tradeable)
        if pair is None and adopt:
            pair = f"{asset_u}/{_quote_asset()}"
        if not pair or pair in tracked:
            continue
        t = bulk.get(pair) if isinstance(bulk, dict) else None
        px = float((t or {}).get("last") or (t or {}).get("bid") or 0) if isinstance(t, dict) else 0.0
        notional = qty * px if px > 0 else 0.0
        if px <= 0 or notional < floor:
            continue
        rows.append(
            {
                "pair": pair,
                "qty": round(qty, 8),
                "real_qty": round(qty, 8),
                "entry": None,
                "entry_price": None,
                "last": round(px, 8) if px > 0 else None,
                "unrealized_pnl_pct": None,
                "unrealized_pnl_quote": None,
                "entry_amount_quote": round(notional, 2),
                "orphan_untracked": True,
                "health": "ORPHAN",
                "health_label": "wallet untracked",
                "recovery_state": "wallet_untracked",
                "exit_reason": "",
                "duration_minutes": None,
            }
        )

    rows.sort(key=lambda r: float(r.get("entry_amount_quote") or 0), reverse=True)
    return rows


def merge_untracked_wallet_dashboard_rows(
    pos_rows: list[dict[str, Any]] | None,
    engine: Any,
) -> list[dict[str, Any]]:
    """
    Append wallet holdings not in engine registry (e.g. quarantined post-HARD_STOP dust).

    Previously orphans only appeared when the position table was empty — wrong when
    other pairs are open.
    """
    base = list(pos_rows or [])
    tracked = {
        str(r.get("pair") or "").strip().upper()
        for r in base
        if isinstance(r, dict) and str(r.get("pair") or "").strip()
    }
    orphans = build_wallet_orphan_dashboard_rows(engine)
    if not orphans:
        return base
    merged = list(base)
    for row in orphans:
        if not isinstance(row, dict):
            continue
        pair = str(row.get("pair") or "").strip().upper()
        if not pair or pair in tracked:
            continue
        try:
            from core.execution.live_min_notional_gate import live_pair_quarantined

            q_blocked, q_reason = live_pair_quarantined(engine, str(row.get("pair") or ""))
            if q_blocked:
                row = dict(row)
                row["wallet_quarantined"] = True
                row["quarantine_reason"] = str(q_reason or "")[:96]
                row["health_label"] = "wallet holding (entry blocked)"
                row["health"] = "QUARANTINE"
        except Exception:
            pass
        merged.append(row)
        tracked.add(pair)
    merged.sort(
        key=lambda r: float(r.get("entry_amount_quote") or r.get("current_notional_quote") or 0),
        reverse=True,
    )
    return merged


def collect_material_wallet_pairs(engine: Any) -> list[str]:
    """Open engine pairs + urgent flip pairs — excludes post-close debris tier."""
    pairs: set[str] = set(_engine_live_pairs(engine))
    try:
        from core.ops.wallet_monitoring import is_debris_pair
    except Exception:
        is_debris_pair = None  # type: ignore
    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    for row in inv.get("untracked_assets") or []:
        pr = str(row.get("pair") or "").strip().upper()
        if not pr:
            continue
        if is_debris_pair is not None and is_debris_pair(engine, pr):
            continue
        pairs.add(pr)
    flip = getattr(engine, "_ownership_flip_adopt_pairs", None) or set()
    for pr in flip:
        ps = str(pr or "").strip().upper()
        if ps:
            pairs.add(ps)
    return sorted(pairs)


def force_adopt_untracked_wallet_positions(
    engine: Any,
    risk: Any | None,
    *,
    persist: bool = True,
    recovery_source: str = "force_orphan_adopt",
    cycle: int = 0,
    exchange_balances: dict | None = None,
    prices: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Adopt every material untracked wallet holding (no per-cycle cap)."""
    import config as _cfg

    pairs_before = set(_engine_live_pairs(engine))
    summary = sync_wallet_exposure_to_engine(
        engine,
        risk,
        exchange_balances=exchange_balances,
        persist=persist,
        max_new_positions=None,
        recovery_source=recovery_source,
        reconcile_risk=True,
        bypass_recent_close_grace=True,
    )
    pairs_after = set(_engine_live_pairs(engine))
    adopted = sorted(pairs_after - pairs_before)
    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    remaining = len(inv.get("untracked_assets") or [])
    summary["force_adopted"] = adopted
    summary["untracked_remaining"] = remaining

    if remaining > 0:
        streak = int(getattr(engine, "_untracked_adopt_fail_streak", 0) or 0) + 1
        setattr(engine, "_untracked_adopt_fail_streak", streak)
        unt_pairs = [u.get("pair") for u in (inv.get("untracked_assets") or [])[:8]]
        log.warning(
            "[FORCE_ORPHAN_ADOPT] cycle=%s adopted=%s remaining=%s streak=%s pairs=%s",
            cycle,
            adopted,
            remaining,
            streak,
            unt_pairs,
        )
    else:
        setattr(engine, "_untracked_adopt_fail_streak", 0)
        if adopted:
            log.warning(
                "[FORCE_ORPHAN_ADOPT] cycle=%s adopted=%s open=%s",
                cycle,
                adopted,
                summary.get("engine_open_after"),
            )
    if persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []) or [],
                log_tag="[FORCE_ORPHAN_ADOPT]",
            )
        except Exception:
            log.debug("[FORCE_ORPHAN_ADOPT] persist skipped", exc_info=True)
    return summary


def run_position_plane_tick(
    engine: Any,
    risk: Any | None,
    cycle: int,
    *,
    persist: bool = True,
) -> dict[str, Any]:
    """
    Fast position plane: wallet reconcile, forced orphan adopt, atomic persist.

    Runs independently of the screening cycle (see POSITION_PLANE_INTERVAL_S).
    """
    import config as _cfg

    out: dict[str, Any] = {"cycle": int(cycle), "ran": False}
    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return out
    if not getattr(engine, "_exchange_ready", False):
        return out

    urgent = bool(getattr(engine, "_urgent_wallet_sync", False))
    if urgent:
        setattr(engine, "_urgent_wallet_sync", False)

    try:
        from core.ops.boot_api_grace import (
            note_position_plane_ran,
            should_throttle_position_plane,
        )

        if should_throttle_position_plane(engine, urgent=urgent):
            return out
    except Exception:
        log.debug("[POSITION_PLANE] throttle check skipped", exc_info=True)

    flip_pairs = set(getattr(engine, "_ownership_flip_adopt_pairs", None) or set())
    if flip_pairs:
        setattr(engine, "_ownership_flip_adopt_pairs", set())

    try:
        from core.execution.live_exchange_reconciliation import (
            get_cycle_exchange_balances,
            get_cycle_wallet_prices,
        )

        exb = get_cycle_exchange_balances(engine, flat=False)
    except Exception:
        try:
            exb = engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
        except Exception:
            return out

    open_pairs = sorted(_engine_live_pairs(engine))
    try:
        px = get_cycle_wallet_prices(engine, extra_pairs=open_pairs)
    except Exception:
        px = build_wallet_price_map(_flatten_exchange_balances(exb or {}), engine=engine)

    if bool(getattr(_cfg, "WALLET_FORCE_ADOPT_UNTRACKED_ENABLED", True)) and (
        urgent or flip_pairs
    ):
        force_adopt_untracked_wallet_positions(
            engine,
            risk,
            persist=persist,
            recovery_source="ownership_flip_adopt" if flip_pairs else "force_orphan_adopt",
            cycle=cycle,
            exchange_balances=exb,
            prices=px,
        )

    sync_out = run_periodic_wallet_position_sync(
        engine,
        risk,
        cycle,
        exchange_balances=exb,
        prices=px,
        persist=False,
    )
    out.update(sync_out)

    inv = getattr(engine, "_last_wallet_inventory", None) or {}
    unt = len(inv.get("untracked_assets") or [])
    if unt > 0 and bool(getattr(_cfg, "WALLET_FORCE_ADOPT_UNTRACKED_ENABLED", True)):
        force_adopt_untracked_wallet_positions(
            engine,
            risk,
            persist=False,
            recovery_source="position_plane_adopt",
            cycle=cycle,
            exchange_balances=exb,
            prices=build_wallet_price_map(exb, engine=engine, extra_pairs=open_pairs),
        )

    if persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []) or [],
                log_tag="[POSITION_PLANE]",
            )
        except Exception:
            log.debug("[POSITION_PLANE] persist skipped", exc_info=True)

    if bool(getattr(_cfg, "WS_SUBSCRIBE_MATERIAL_WALLET_PAIRS", True)):
        try:
            from core.exchange.exchange_ws_facade import sync_public_ws_subscriptions
            from core.ops.wallet_monitoring import active_ws_pairs

            sync_public_ws_subscriptions(
                engine=engine,
                watchlist=active_ws_pairs(engine),
                cycle=int(cycle),
            )
        except Exception:
            log.debug("[POSITION_PLANE] public ws sync skipped", exc_info=True)

    try:
        from core.ops.wallet_monitoring import run_debris_sweep

        debris_out = run_debris_sweep(engine, cycle, exb or {}, px or {})
        if debris_out.get("checked"):
            out["debris_sweep"] = debris_out
    except Exception:
        log.debug("[POSITION_PLANE] debris sweep skipped", exc_info=True)

    out["ran"] = True
    out["untracked_remaining"] = len(
        (getattr(engine, "_last_wallet_inventory", None) or {}).get("untracked_assets") or []
    )
    try:
        from core.ops.boot_api_grace import note_position_plane_ran

        note_position_plane_ran(engine)
    except Exception:
        pass
    return out


def _infer_entry_from_trade_history(pair: str, qty: float) -> tuple[float | None, str]:
    """
    Best-effort entry from last closed trade for ``pair`` (qty sanity check).

    Returns (entry_price_or_none, reason_tag).
    """
    try:
        from core.persistence.trade_history_json import load_trade_history_json

        trades = load_trade_history_json()
    except Exception:
        return None, "no_history"
    if not trades or qty <= 0:
        return None, "no_history"
    want = str(pair or "").strip()
    for t in reversed(trades):
        if not isinstance(t, dict):
            continue
        if str(t.get("pair", "")).strip() != want:
            continue
        ep = float(t.get("entry_price") or 0)
        qn = float(t.get("quantity") or 0)
        if ep <= 0 or qn <= 0:
            continue
        ratio = qty / max(qn, 1e-12)
        if 0.45 <= ratio <= 1.55:
            return ep, "trade_history"
    return None, "no_matching_trade"


def _qty_near_match(q_wallet: float, q_row: float) -> bool:
    if q_wallet <= 0 or q_row <= 0:
        return False
    r = q_wallet / q_row
    return 0.45 <= r <= 1.55


def _best_persisted_row_for_pair(
    pair: str,
    qty: float,
    backup_rows: list[dict] | None,
) -> dict[str, Any] | None:
    """Best matching live_positions row for a wallet qty (preserves id/opened_at)."""
    from core.persistence.live_positions_persistence import restoration_confidence_tier

    want = str(pair or "").strip()
    best: dict[str, Any] | None = None
    best_conf = -1.0
    for r in backup_rows or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("pair", "")).strip() != want:
            continue
        rq = float(r.get("real_qty") or r.get("qty") or 0)
        if rq <= 0 or not _qty_near_match(qty, rq):
            continue
        tier = restoration_confidence_tier(r)
        if best is None or tier >= best_conf:
            best, best_conf = dict(r), tier
    return best


def _resolve_opened_at_from_persistence(
    pair: str,
    qty: float,
    backup_rows: list[dict] | None,
) -> tuple[float, str]:
    """Original open time — never reset hold age on wallet re-hydrate."""
    row = _best_persisted_row_for_pair(pair, qty, backup_rows)
    if row:
        oa = float(row.get("opened_at") or 0)
        if oa > 0:
            return oa, "live_positions_backup"
    from core.persistence.position_state_store import load_snapshot

    want = str(pair or "").strip()
    for snap_row in load_snapshot().values():
        if not isinstance(snap_row, dict):
            continue
        if str(snap_row.get("pair", "")).strip() != want:
            continue
        rq = float(snap_row.get("real_qty") or snap_row.get("qty") or 0)
        if rq <= 0 or not _qty_near_match(qty, rq):
            continue
        oa = float(snap_row.get("opened_at") or 0)
        if oa > 0:
            return oa, "runtime_snapshot_store"
    return time.time(), "now_fallback"


def _hydrate_engine_from_persisted_row(
    engine: Any,
    risk: Any | None,
    pair: str,
    qty: float,
    backup_rows: list[dict] | None,
    *,
    prices: dict[str, float],
) -> bool:
    """Re-register a persisted row on the engine without resetting opened_at."""
    if pair in _engine_live_pairs(engine):
        return False
    row = _best_persisted_row_for_pair(pair, qty, backup_rows)
    if not row:
        return False
    try:
        from core.execution.position_manager import is_dust
        from core.persistence.live_positions_persistence import restoration_confidence_tier
        from core.persistence.position_state_store import (
            attempt_metadata_reconstruction,
            load_snapshot,
            merge_store_into_record,
        )
        from execution import Position

        rec = attempt_metadata_reconstruction(
            merge_store_into_record(dict(row), load_snapshot())
        )
        oe = float(rec.get("original_entry") or 0)
        ae = float(rec.get("avg_entry") or 0)
        ep = float(rec.get("entry_price") or 0)
        entry_price = ae if ae > 0 else (oe if oe > 0 else ep)
        rq = float(rec.get("real_qty", 0) or 0) or float(rec.get("qty") or qty)
        qty_use = float(rec.get("qty") or qty)
        opened_at = float(rec.get("opened_at") or 0)
        if opened_at <= 0:
            opened_at, _ = _resolve_opened_at_from_persistence(pair, qty_use, backup_rows)
        price_now = float(prices.get(pair, entry_price) or entry_price)
        if is_dust(qty_use, price_now):
            return False
        pos = Position(
            id=str(rec.get("id") or f"hydrate_{pair}_{int(time.time())}"),
            pair=pair,
            direction=str(rec.get("direction", "long") or "long"),
            entry_price=entry_price,
            qty=qty_use,
            real_qty=rq,
            stop_loss=float(rec.get("stop_loss", entry_price * 0.985)),
            take_profit=float(rec.get("take_profit", entry_price * 1.03)),
            initial_take_profit=float(rec.get("initial_take_profit", 0) or rec.get("take_profit", 0)),
            atr=float(rec.get("atr", 0.0)),
            opened_at=opened_at,
            registered=True,
            position_type=str(rec.get("position_type", "live") or "live"),
            strategy_name=str(rec.get("strategy_name", "RECOVERED") or "RECOVERED"),
            signal_score=int(rec.get("signal_score", 0) or 0),
            regime=str(rec.get("regime", "") or ""),
            final_score=float(rec.get("final_score", 0.0) or 0.0),
            btc_bias=str(rec.get("btc_bias", "neutral") or "neutral"),
            continuation_quality=float(rec.get("continuation_quality", 0.0) or 0.0),
            regime_strength=int(rec.get("regime_strength", 0) or 0),
            vol_ratio=float(rec.get("vol_ratio", 1.0) or 1.0),
            peak_profit_pct=float(rec.get("peak_profit_pct", 0.0) or 0.0),
            profit_watch_active=bool(rec.get("profit_watch_active", False)),
            trailing_active=bool(rec.get("trailing_active", False)),
            trailing_stop=float(rec.get("trailing_stop", 0.0) or 0.0),
            last_rebound_check=float(rec.get("last_rebound_check", 0.0) or 0.0),
            rebound_score=int(rec.get("rebound_score", 0) or 0),
            order_id=str(rec.get("order_id", "") or ""),
            pending=bool(rec.get("pending", False)),
            position_source=str(rec.get("position_source", "managed_bot") or "managed_bot"),
            holding_classification=str(
                rec.get("holding_classification", "managed_position") or "managed_position"
            ),
            recovery_confidence=restoration_confidence_tier(rec),
            recovered_at=float(rec.get("recovered_at", 0.0) or 0.0),
            last_pqs_score=float(rec.get("last_pqs_score", -1.0) or -1.0),
            last_pqs_state=str(rec.get("last_pqs_state", "") or ""),
            safe_mode=bool(rec.get("safe_mode", False)),
            metadata_reconstructed=bool(rec.get("metadata_reconstructed", False)),
            partial_tp_done=bool(rec.get("partial_tp_done", False)),
            highest_price_seen=float(rec.get("highest_price_seen") or 0.0) or 0.0,
            lowest_price_seen=float(rec.get("lowest_price_seen") or 0.0) or 0.0,
            recovered=bool(rec.get("recovered", False)),
            recovery_source=str(rec.get("recovery_source") or "persistence"),
        )
        if bool(rec.get("recovered", False)) or bool(rec.get("metadata_reconstructed", False)):
            try:
                from core.recovery.recovery_stabilization import stamp_recovered_position

                stamp_recovered_position(
                    pos,
                    recovery_source=str(rec.get("recovery_source") or "registry_hydrate"),
                    recovery_cycle=int(getattr(engine, "_recovery_boot_cycle", 0) or 0),
                )
            except Exception:
                log.debug("[REGISTRY_HYDRATE] stabilization stamp skipped", exc_info=True)
        engine.open_positions.append(pos)
        if risk is not None:
            risk.state.open_positions += 1
        log.warning(
            "[REGISTRY_HYDRATE] pair=%s id=%s opened_at=%.0f hold_preserved=1",
            pair,
            getattr(pos, "id", ""),
            opened_at,
        )
        return True
    except Exception:
        log.warning("[REGISTRY_HYDRATE] failed pair=%s", pair, exc_info=True)
        return False


def _entry_from_backup_rows(
    pair: str, qty: float, backup_rows: list[dict] | None
) -> tuple[float | None, float, str]:
    """Best entry from prior live_positions rows (ghost-safe: may include flushed ghosts)."""
    from core.persistence.live_positions_persistence import (
        CONFIDENCE_HISTORICAL,
        restoration_confidence_tier,
    )

    want = str(pair or "").strip()
    best_ep: float | None = None
    best_conf = 0.0
    for r in backup_rows or []:
        if not isinstance(r, dict):
            continue
        if str(r.get("pair", "")).strip() != want:
            continue
        rq = float(r.get("qty") or 0)
        ep = float(r.get("entry_price") or r.get("entry") or 0)
        if ep <= 0 or rq <= 0:
            continue
        if not _qty_near_match(qty, rq):
            continue
        tier = restoration_confidence_tier(r)
        if best_ep is None or tier >= best_conf:
            best_ep, best_conf = ep, tier
    if best_ep is not None:
        return float(best_ep), max(float(best_conf), float(CONFIDENCE_HISTORICAL)), "live_positions_backup"
    return None, 0.0, ""


def _entry_from_runtime_snapshot_store(pair: str, qty: float) -> tuple[float | None, float, str]:
    from core.persistence.live_positions_persistence import restoration_confidence_tier
    from core.persistence.position_state_store import load_snapshot

    want = str(pair or "").strip()
    for row in load_snapshot().values():
        if not isinstance(row, dict):
            continue
        if str(row.get("pair", "")).strip() != want:
            continue
        rq = float(row.get("qty") or 0)
        ep = float(row.get("entry_price") or 0)
        if ep <= 0 or rq <= 0:
            continue
        if not _qty_near_match(qty, rq):
            continue
        return ep, restoration_confidence_tier(row), "runtime_snapshot_store"
    return None, 0.0, ""


def _resolve_orphan_entry(
    pair: str,
    qty: float,
    price_now: float,
    backup_rows: list[dict] | None,
) -> tuple[float, float, str]:
    """
    Returns (entry_price, recovery_confidence, entry_inference_tag).
    Priority: Bybit spot cost → live_positions backup → runtime snapshot → trade history → mark.
    """
    from core.persistence.live_positions_persistence import (
        CONFIDENCE_TRADE_HISTORY_HINT,
        CONFIDENCE_WALLET_APPROX,
        CONFIDENCE_HISTORICAL,
    )

    try:
        import config as _cfg

        ex = str(getattr(_cfg, "EXCHANGE", "binance") or "binance").strip().lower()
        if ex == "bybit":
            from core.exchange.bybit_spot_cost import resolve_bybit_spot_entry

            ep_ex, conf_ex, tag_ex = resolve_bybit_spot_entry(pair, qty)
            if ep_ex is not None and ep_ex > 0:
                return float(ep_ex), float(conf_ex), tag_ex
        elif ex == "binance":
            from core.exchange.binance_spot_cost import resolve_binance_spot_entry

            ep_ex, conf_ex, tag_ex = resolve_binance_spot_entry(pair, qty)
            if ep_ex is not None and ep_ex > 0:
                return float(ep_ex), float(conf_ex), tag_ex
    except Exception:
        log.debug("[ORPHAN_ENTRY] exchange spot cost skipped pair=%s", pair, exc_info=True)

    ep, conf, tag = _entry_from_backup_rows(pair, qty, backup_rows)
    if ep is not None and ep > 0:
        return float(ep), float(max(conf, CONFIDENCE_HISTORICAL)), tag
    ep2, conf2, tag2 = _entry_from_runtime_snapshot_store(pair, qty)
    if ep2 is not None and ep2 > 0:
        return float(ep2), float(conf2), tag2
    th, _reason = _infer_entry_from_trade_history(pair, qty)
    if th is not None and th > 0:
        return float(th), float(CONFIDENCE_TRADE_HISTORY_HINT), "trade_history"
    return float(price_now), float(CONFIDENCE_WALLET_APPROX), "mark_fallback"


def wallet_inventory_audit(
    engine: Any,
    exchange_balances: dict,
    current_prices: dict,
    *,
    persisted_rows: list[dict] | None = None,
) -> dict[str, Any]:
    """
    Compare wallet balances vs engine + persisted registry — observability + orphan detection.

    Does **not** mutate positions. Logs ``[UNTRACKED_ASSET]`` for material gaps.
    """
    import config as _cfg

    floor = max(
        float(getattr(_cfg, "MIN_ORPHAN_NOTIONAL_QUOTE", 0) or 0),
        float(getattr(_cfg, "MIN_POSITION_VALUE_QUOTE", 25000) or 0),
    )
    tradeable = _tradeable_pair_set()
    excluded = _orphan_excluded_assets()
    engine_pairs: set[str] = _engine_live_pairs(engine)

    file_pairs: set[str] = set()
    if persisted_rows:
        for r in persisted_rows:
            if not isinstance(r, dict):
                continue
            pr = str(r.get("pair", "") or "").strip()
            if pr and float(r.get("qty") or 0) > 0:
                file_pairs.add(pr)

    divergences: list[dict[str, Any]] = []
    untracked: list[dict[str, Any]] = []
    log_lines: list[str] = []

    for asset, qty_raw in list((exchange_balances or {}).items()):
        au = str(asset).upper()
        if au in excluded or _is_ignored_wallet_asset(au):
            continue
        qty = float(qty_raw or 0)
        if qty <= 0:
            continue
        pair = _pair_for_asset(au, tradeable)
        adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
        if pair is None and adopt:
            pair = f"{au}/{_quote_asset()}"
        if pair is None:
            continue
        px = float(current_prices.get(pair, 0) or 0)
        if px <= 0:
            try:
                from core.data import market_cache

                t = (market_cache.get_bulk_tickers_stale() or market_cache.get_bulk_tickers() or {}).get(pair)
                if isinstance(t, dict):
                    px = float(t.get("last") or t.get("bid") or 0)
            except Exception:
                px = 0.0
        if px <= 0:
            try:
                import data as d

                t = d.fetch_ticker(pair)
                px = float(t.get("last") or t.get("bid") or 0)
            except Exception:
                px = 0.0
        if px <= 0:
            continue
        notional = qty * px
        if notional < floor:
            continue

        if pair in engine_pairs:
            continue

        try:
            from core.ops.wallet_monitoring import is_debris_pair

            if is_debris_pair(engine, pair):
                continue
        except Exception:
            pass

        if pair in file_pairs:
            div = {
                "pair": pair,
                "asset": au,
                "exchange_qty": qty,
                "notional_quote": round(notional, 0),
                "kind": "persisted_json_without_engine",
            }
            divergences.append(div)
            msg = (
                "[REGISTRY_DIVERGENCE] pair=%s exchange_qty=%.8f "
                "live_positions.json had row but engine registry missing notional≈%.0f IDR"
                % (pair, qty, notional)
            )
            log_lines.append(msg)
            log.warning(msg)
            continue

        sev = "HIGH" if notional >= 10 * floor else ("MED" if notional >= 3 * floor else "LOW")
        row = {
            "pair": pair,
            "asset": au,
            "exchange_qty": qty,
            "notional_quote": round(notional, 0),
            "tracked_engine": False,
            "in_live_file": False,
            "severity": sev,
        }
        untracked.append(row)
        msg = (
            "[UNTRACKED_ASSET] pair=%s exchange_qty=%.8f tracked_position=missing "
            "notional=%.2f %s severity=%s"
            % (pair, qty, notional, _quote_asset(), sev)
        )
        log_lines.append(msg)
        now_ts = time.time()
        last = float(_UNTRACKED_LOG_LAST.get(pair) or 0.0)
        if (now_ts - last) >= _UNTRACKED_LOG_DEDUPE_S:
            _UNTRACKED_LOG_LAST[pair] = now_ts
            log.warning(msg)

    return {
        "untracked_assets": untracked,
        "registry_divergences": divergences,
        "engine_pairs": sorted(engine_pairs),
        "file_pairs": sorted(file_pairs),
        "tracked_pairs": sorted(engine_pairs),
        "floor_quote": floor,
        "log_lines": log_lines,
    }


def orphan_position_detector(
    engine: Any,
    exchange_balances: dict,
    current_prices: dict,
    *,
    persisted_rows: list[dict] | None = None,
) -> list[dict[str, Any]]:
    """Return material wallet rows not represented on the engine (orphan live exposure)."""
    audit = wallet_inventory_audit(
        engine,
        exchange_balances,
        current_prices,
        persisted_rows=persisted_rows,
    )
    return list(audit.get("untracked_assets") or [])


def _open_orders_block_wallet_adoption(orders: list[dict] | None) -> bool:
    """
    Block orphan adoption only for non-exit orders (e.g. pending buy).

    Material spot + sell limits (TP/SL / exchange protection) are active positions.
    """
    if not orders:
        return False
    for raw in orders:
        if not isinstance(raw, dict):
            return True
        side = str(raw.get("side") or raw.get("S") or "").lower()
        if side != "sell":
            return True
    return False


def reconstruct_positions_from_exchange_wallet(
    engine,
    risk,
    exchange_balances: dict,
    current_prices: dict,
    *,
    backup_rows: list[dict] | None = None,
    recovery_source: str = "wallet_inventory_audit",
    bypass_recent_close_grace: bool = False,
) -> list[dict]:
    """
    Create Position + JSON rows for exchange assets not already represented
    in engine.open_positions (wallet-to-position reconstruction).
    """
    import config as _cfg
    from execution import Position
    from core.execution.position_manager import is_dust, dust_threshold_quote
    from core.persistence.live_positions_persistence import (
        SNAPSHOT_VERSION,
        STRATEGY_VERSION,
    )

    out: list[dict] = []
    tradeable = _tradeable_pair_set()
    adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
    orphan_floor = max(
        float(getattr(_cfg, "MIN_ORPHAN_NOTIONAL_QUOTE", 0) or 0),
        float(getattr(_cfg, "MIN_POSITION_VALUE_QUOTE", 25000) or 0),
    )

    covered = _engine_live_pairs(engine)

    ex = getattr(engine, "_exchange", None)
    ready = bool(getattr(engine, "_exchange_ready", False))

    for asset, qty_raw in list(exchange_balances.items()):
        asset_u = str(asset).upper()
        if asset_u in _orphan_excluded_assets() or _is_ignored_wallet_asset(asset_u):
            continue
        if asset_u == "IDR":
            continue
        qty = float(qty_raw or 0)
        if qty <= 0:
            continue

        pair = _pair_for_asset(asset_u, tradeable)
        if pair is None:
            if not adopt:
                continue
            pair = f"{asset_u}/{_quote_asset()}"

        if pair in covered:
            continue

        try:
            from core.ops.wallet_monitoring import is_debris_pair

            if is_debris_pair(engine, pair):
                log.info("[WALLET_RECOVERY] skip %s — post-close debris tier", pair)
                continue
        except Exception:
            pass

        try:
            from core.execution.live_min_notional_gate import live_pair_quarantined

            q_blocked, q_reason = live_pair_quarantined(engine, pair)
            if q_blocked:
                log.warning(
                    "[WALLET_RECOVERY] skip %s — post-loss quarantine (%s)",
                    pair,
                    q_reason,
                )
                continue
        except Exception:
            pass

        try:
            from core.ml.exit_finalization import pair_recently_closed

            mo_grace = float(getattr(_cfg, "MANUAL_OVERRIDE_GRACE_AFTER_SELL_SEC", 75) or 75)
            if not bypass_recent_close_grace and pair_recently_closed(
                engine, pair, grace_sec=mo_grace
            ):
                log.warning(
                    "[WALLET_RECOVERY] skip %s — recently closed by bot (grace=%.0fs)",
                    pair,
                    mo_grace,
                )
                continue
        except Exception:
            pass

        # Price for notional / SL-TP
        price_now = float(current_prices.get(pair, 0) or 0)
        if price_now <= 0:
            try:
                import data as d

                t = d.fetch_ticker(pair)
                price_now = float(t.get("last") or t.get("bid") or 0)
            except Exception:
                price_now = 0.0
        if price_now <= 0:
            log.warning("[WALLET_RECOVERY] skip %s — no price", pair)
            continue
        current_prices[pair] = price_now

        notional = qty * price_now
        if notional < orphan_floor:
            log.info(
                "[WALLET_RECOVERY] below orphan notional floor %s qty=%.8f notional=%.0f < %.0f IDR — skip",
                pair,
                qty,
                notional,
                orphan_floor,
            )
            continue

        adopt_ok, adopt_reason = wallet_adopt_allowed(
            engine,
            pair,
            qty,
            price_now,
            covered=covered,
            backup_rows=backup_rows,
            exchange_balances=exchange_balances,
            prices=current_prices,
        )
        if not adopt_ok:
            log.warning(
                "[WALLET_RECON] adopt rejected pair=%s qty=%.8f reason=%s",
                pair,
                qty,
                adopt_reason,
            )
            continue

        if is_dust(qty, price_now):
            log.info(
                "[WALLET_RECOVERY] dust_asset %s qty=%.8f notional=%.0f IDR — skip",
                pair,
                qty,
                notional,
            )
            continue

        if ready and ex is not None:
            try:
                from exchange_executor import canonical_execution_pair

                unified = canonical_execution_pair(pair)
                oo_all = ex.fetch_open_orders(unified) if hasattr(ex, "fetch_open_orders") else []
                orders_for_check = list(oo_all or [])
                if _open_orders_block_wallet_adoption(orders_for_check):
                    log.info(
                        "[WALLET_RECOVERY] skip %s — %d blocking open order(s) on book",
                        pair,
                        len(orders_for_check),
                    )
                    continue
                if orders_for_check:
                    log.info(
                        "[WALLET_RECOVERY] adopt %s with %d sell order(s) (exchange exit protection)",
                        pair,
                        len(orders_for_check),
                    )
            except Exception as oe:
                log.debug("[WALLET_RECOVERY] open order check failed %s: %s", pair, oe)

        if risk is not None:
            from core.risk.exposure_governance import (
                collect_exposure_alerts,
                hard_safety_open_positions,
                soft_limit_open_positions,
            )

            hard = hard_safety_open_positions()
            soft = soft_limit_open_positions()
            before = int(risk.state.open_positions)
            if before >= hard:
                log.critical(
                    "[EXPOSURE_CRITICAL] [WALLET_RECOVERY] skip %s — book at hard ceiling "
                    "open=%s hard=%s (manual intervention required)",
                    pair,
                    before,
                    hard,
                )
                for a in collect_exposure_alerts(before):
                    log.critical(a)
                continue
            if before >= soft:
                log.warning(
                    "[ORPHAN_BYPASS] [WALLET_RECOVERY] recovering %s while open=%s >= soft=%s "
                    "(exchange reality > local slot accounting)",
                    pair,
                    before,
                    soft,
                )
                for a in collect_exposure_alerts(before, orphan_recovery_bypass=True):
                    log.warning(a)

        est_entry, conf, entry_tag = _resolve_orphan_entry(pair, qty, price_now, backup_rows)
        now_ts = time.time()
        backup_row = _best_persisted_row_for_pair(pair, qty, backup_rows)
        opened_at, opened_src = _resolve_opened_at_from_persistence(pair, qty, backup_rows)
        pos_id = str((backup_row or {}).get("id") or "") or f"recv_{asset_u}_{int(now_ts)}"
        try:
            from core.recovery.wallet_recovery_sltp import compute_wallet_recovery_sltp

            sl, tp, atr, sltp_plan = compute_wallet_recovery_sltp(
                pair, est_entry, price_now
            )
        except Exception:
            sl, tp, atr, sltp_plan = est_entry * 0.985, est_entry * 1.025, est_entry * 0.01, "fallback"
        pos_src = str(recovery_source or "wallet_inventory_audit")

        managed_exit = bool(getattr(_cfg, "WALLET_RECOVERY_MANAGED_EXIT", True))
        pos = Position(
            id=pos_id,
            pair=pair,
            direction="long",
            entry_price=est_entry,
            qty=qty,
            real_qty=qty,
            stop_loss=sl,
            take_profit=tp,
            initial_take_profit=float(tp),
            atr=atr,
            opened_at=opened_at,
            registered=True,
            strategy_name="EXCHANGE_RECOVERY",
            regime="UNKNOWN",
            order_id="",
            position_type="live",
            position_source=pos_src,
            holding_classification="recovered_position",
            recovery_confidence=float(conf),
            recovered_at=now_ts,
            safe_mode=not managed_exit,
            metadata_reconstructed=True,
            recovered=True,
            recovery_source=pos_src,
            entry_inference=entry_tag,
            orphan_detected_ts=now_ts,
        )
        setattr(pos, "recovery_sltp_plan", sltp_plan)
        if price_now > est_entry and est_entry > 0:
            init_peak = (price_now - est_entry) / est_entry
            pos.peak_profit_pct = float(init_peak)
            pos.highest_price_seen = float(price_now)
        try:
            from core.recovery.recovery_stabilization import stamp_recovered_position

            stamp_recovered_position(pos, recovery_source=pos_src, recovery_cycle=0)
        except Exception:
            pass
        engine.open_positions.append(pos)
        if risk is not None:
            risk.state.open_positions += 1

        rec = {
            "id": pos_id,
            "pair": pair,
            "entry_price": est_entry,
            "original_entry": est_entry,
            "avg_entry": est_entry,
            "qty": qty,
            "real_qty": qty,
            "stop_loss": sl,
            "take_profit": tp,
            "initial_take_profit": float(tp),
            "atr": atr,
            "opened_at": opened_at,
            "strategy_name": "EXCHANGE_RECOVERY" if opened_src == "now_fallback" else str(
                (backup_row or {}).get("strategy_name") or "EXCHANGE_RECOVERY"
            ),
            "regime": "UNKNOWN",
            "order_id": "",
            "mode": "live",
            "saved_at": now_ts,
            "updated_at": now_ts,
            "snapshot_version": SNAPSHOT_VERSION,
            "strategy_version": STRATEGY_VERSION,
            "position_source": pos_src,
            "holding_classification": "recovered_position",
            "recovery_confidence": float(conf),
            "recovered_at": now_ts,
            "estimated_entry_quote": est_entry,
            "safe_mode": not managed_exit,
            "metadata_reconstructed": True,
            "recovered": True,
            "recovery_source": pos_src,
            "entry_inference": entry_tag,
            "orphan_detected_ts": now_ts,
            "recovery_sltp_plan": sltp_plan,
        }
        out.append(rec)
        covered.add(pair)
        log.warning(
            "[WALLET_RECOVERY] reconstructed %s qty=%.6f entry≈%.4f mark=%.4f "
            "sl=%.4f tp=%.4f plan=%s opened_at=%.0f opened_src=%s (confidence=%.2f inference=%s)",
            pair,
            qty,
            est_entry,
            price_now,
            sl,
            tp,
            sltp_plan,
            opened_at,
            opened_src,
            conf,
            entry_tag,
        )
        log.warning(
            "[POSITION_RECON] pair=%s source=%s entry_estimated=%.4f qty=%.8f "
            "sl=%.4f tp=%.4f managed_exit=%s",
            pair,
            pos_src,
            est_entry,
            qty,
            sl,
            tp,
            managed_exit,
        )

    if out:
        try:
            from core.ml import learning_store as _mls

            for row in out:
                _mls.append_shadow_event(
                    {
                        "event": "ORPHAN_WALLET_RECOVERY",
                        "observation_only": True,
                        "no_live_orders": True,
                        "pair": row.get("pair"),
                        "recovery_source": row.get("recovery_source"),
                        "entry_inference": row.get("entry_inference"),
                        "recovery_confidence": row.get("recovery_confidence"),
                        "qty": row.get("qty"),
                    }
                )
        except Exception:
            log.debug("[WALLET_RECOVERY] ml shadow event skipped", exc_info=True)

    return out


def align_wallet_qty_for_tracked_positions(
    engine: Any,
    exchange_balances: dict,
    prices: dict[str, float],
    *,
    persist: bool = True,
) -> int:
    """
    Pull tracked qty up to exchange wallet when wallet holds more (partial-exit residue).
    """
    import config as _cfg
    from execution import _unwrap_position

    if not bool(getattr(_cfg, "WALLET_QTY_PULLUP_FOR_RECOVERED", True)):
        return 0
    exb = _flatten_exchange_balances(exchange_balances or {})
    pulled = 0
    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        if not pair:
            continue
        base = pair.split("/")[0].upper()
        wallet_qty = float(exb.get(base) or 0)
        if wallet_qty <= 0:
            continue
        internal = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        if internal <= 0:
            continue
        rel = abs(wallet_qty - internal) / max(wallet_qty, internal, 1e-12)
        if rel < 0.02:
            continue
        if wallet_qty < internal * 0.98:
            continue
        px = float(prices.get(pair) or 0)
        if px <= 0:
            try:
                import data as d

                t = d.fetch_ticker(pair)
                px = float(t.get("last") or t.get("bid") or 0)
            except Exception:
                px = 0.0
        setattr(pos, "qty", wallet_qty)
        setattr(pos, "real_qty", wallet_qty)
        pulled += 1
        log.warning(
            "[WALLET_QTY_PULLUP] pair=%s tracked=%.8f wallet=%.8f notional≈%.2f %s",
            pair,
            internal,
            wallet_qty,
            wallet_qty * px if px > 0 else 0.0,
            _quote_asset(),
        )
    if pulled and persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[WALLET_QTY_PULLUP]",
            )
        except Exception:
            log.debug("[WALLET_QTY_PULLUP] persist failed", exc_info=True)
    return pulled


def sync_exchange_entry_prices_for_tracked_positions(
    engine: Any,
    exchange_balances: dict | None = None,
    *,
    persist: bool = True,
) -> int:
    """
    Align tracked entry_price with exchange spot cost (execution history).

    Prevents bot PnL diverging from exchange wallet cost basis.
    """
    import config as _cfg
    from execution import _unwrap_position

    ex = str(getattr(_cfg, "EXCHANGE", "binance") or "binance").strip().lower()
    if ex == "binance":
        if not bool(getattr(_cfg, "BINANCE_ENTRY_AS_SOURCE_OF_TRUTH", True)):
            return 0
        try:
            from core.exchange.binance_spot_cost import resolve_binance_spot_entry
        except Exception:
            return 0
        resolve_fn = resolve_binance_spot_entry
        log_tag = "[BINANCE_ENTRY_SYNC]"
        inference_tag = "binance_spot_cost"
    elif ex == "bybit":
        if not bool(getattr(_cfg, "BYBIT_ENTRY_AS_SOURCE_OF_TRUTH", True)):
            return 0
        try:
            from core.exchange.bybit_spot_cost import resolve_bybit_spot_entry
        except Exception:
            return 0
        resolve_fn = resolve_bybit_spot_entry
        log_tag = "[BYBIT_ENTRY_SYNC]"
        inference_tag = "bybit_spot_cost"
    else:
        return 0
    if not getattr(engine, "_exchange_ready", False):
        return 0

    exb = _flatten_exchange_balances(exchange_balances or {})
    synced = 0

    for raw in getattr(engine, "open_positions", []) or []:
        pos = _unwrap_position(raw) or raw
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        if not pair or "/" not in pair:
            continue
        base = pair.split("/")[0].upper()
        wallet_qty = float(exb.get(base) or 0)
        internal_qty = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        qty_ref = wallet_qty if wallet_qty > 0 else internal_qty
        if qty_ref <= 0:
            continue

        ep_ex, conf_ex, tag_ex = resolve_fn(pair, qty_ref)
        if ep_ex is None or ep_ex <= 0:
            continue

        old_ep = float(getattr(pos, "entry_price", 0) or getattr(pos, "avg_entry", 0) or 0)
        if old_ep > 0 and abs(ep_ex - old_ep) / max(old_ep, ep_ex, 1e-12) < 1e-6:
            continue

        setattr(pos, "entry_price", ep_ex)
        setattr(pos, "avg_entry", ep_ex)
        if float(getattr(pos, "original_entry", 0) or 0) <= 0:
            setattr(pos, "original_entry", ep_ex)
        setattr(pos, "entry_inference", tag_ex or inference_tag)
        setattr(pos, "recovery_confidence", float(conf_ex))
        synced += 1
        log.info(
            "%s pair=%s from=%.8f to=%.8f qty=%.8f source=%s",
            log_tag,
            pair,
            old_ep,
            ep_ex,
            qty_ref,
            tag_ex or inference_tag,
        )

    if synced and persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag=log_tag,
            )
        except Exception:
            log.debug("[BYBIT_ENTRY_SYNC] persist failed", exc_info=True)
    return synced


def run_periodic_wallet_position_sync(
    engine: Any,
    risk: Any | None,
    cycle: int,
    *,
    exchange_balances: dict | None = None,
    prices: dict[str, float] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """
    Periodic wallet scan: adopt untracked holdings, align qty, refresh recovery SL/TP.
    """
    import config as _cfg

    out: dict[str, Any] = {
        "cycle": int(cycle),
        "adopted": 0,
        "qty_pullup": 0,
        "sltp_refreshed": 0,
        "untracked_remaining": 0,
    }
    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return out
    if not bool(getattr(_cfg, "WALLET_PERIODIC_SYNC_ENABLED", True)):
        return out
    if not getattr(engine, "_exchange_ready", False):
        return out

    exb = exchange_balances
    if exb is None:
        try:
            from core.execution.live_exchange_reconciliation import (
                get_cycle_exchange_balances,
            )

            exb = get_cycle_exchange_balances(engine, flat=False)
        except Exception:
            try:
                exb = engine.fetch_all_balances() if hasattr(engine, "fetch_all_balances") else {}
            except Exception:
                return out
    exb = _flatten_exchange_balances(exb or {})
    if not exb:
        return out

    px = dict(prices or {})
    if not px:
        px = build_wallet_price_map(exb, engine=engine)

    max_new = int(getattr(_cfg, "LIGHT_RECONCILE_MAX_NEW_POSITIONS_PER_CYCLE", 8) or 8)
    summary = sync_wallet_exposure_to_engine(
        engine,
        risk,
        exchange_balances=exb,
        persist=persist,
        max_new_positions=max_new,
        recovery_source="wallet_periodic_sync",
        reconcile_risk=True,
    )
    out["adopted"] = int(summary.get("synthetic_restored") or 0) + int(
        summary.get("registry_hydrated") or 0
    )
    out["engine_open_after"] = int(summary.get("engine_open_after") or 0)

    out["qty_pullup"] = align_wallet_qty_for_tracked_positions(
        engine, exb, px, persist=persist
    )
    try:
        from core.execution.live_exchange_reconciliation import (
            sync_tracked_qty_from_flat_balances,
        )

        out["qty_synced"] = sync_tracked_qty_from_flat_balances(
            engine, exb, persist=persist
        )
    except Exception:
        out["qty_synced"] = 0
        log.debug("[WALLET_PERIODIC_SYNC] flat qty sync skipped", exc_info=True)

    try:
        out["entry_synced"] = sync_exchange_entry_prices_for_tracked_positions(
            engine, exb, persist=persist
        )
    except Exception:
        out["entry_synced"] = 0
        log.debug("[WALLET_PERIODIC_SYNC] bybit entry sync skipped", exc_info=True)

    sltp_n = int(getattr(_cfg, "WALLET_RECOVERY_SLTP_REFRESH_EVERY_N_CYCLES", 1) or 1)
    if sltp_n <= 0 or int(cycle) % sltp_n == 0:
        try:
            from core.recovery.wallet_recovery_sltp import refresh_wallet_recovered_sltp

            out["sltp_refreshed"] = refresh_wallet_recovered_sltp(
                engine, px, persist=persist
            )
        except Exception:
            log.debug("[WALLET_PERIODIC_SYNC] sltp refresh skipped", exc_info=True)

    audit = wallet_inventory_audit(engine, exb, px)
    out["untracked_remaining"] = len(audit.get("untracked_assets") or [])
    setattr(engine, "_last_wallet_inventory", audit)
    setattr(engine, "_last_wallet_inventory_ts", time.time())
    if out["untracked_remaining"]:
        unt_pairs = [u.get("pair") for u in (audit.get("untracked_assets") or [])[:8]]
        log.warning(
            "[WALLET_PERIODIC_SYNC] cycle=%s untracked_remaining=%s pairs=%s",
            cycle,
            out["untracked_remaining"],
            unt_pairs,
        )
        try:
            from core.ops.runtime_incidents import record_incident

            last_alert = float(getattr(engine, "_last_untracked_incident_ts", 0) or 0)
            if time.time() - last_alert >= 300:
                record_incident(
                    "wallet_untracked_exposure",
                    detail=f"untracked={out['untracked_remaining']} pairs={unt_pairs}",
                    cycle=int(cycle),
                    untracked_count=int(out["untracked_remaining"]),
                )
                setattr(engine, "_last_untracked_incident_ts", time.time())
        except Exception:
            log.debug("[WALLET_PERIODIC_SYNC] incident record skipped", exc_info=True)
    elif out["adopted"] or out["qty_pullup"] or out["sltp_refreshed"]:
        log.info(
            "[WALLET_PERIODIC_SYNC] cycle=%s adopted=%s qty_pullup=%s sltp=%s open=%s",
            cycle,
            out["adopted"],
            out["qty_pullup"],
            out["sltp_refreshed"],
            out.get("engine_open_after"),
        )
    try:
        out["ghosts_purged"] = purge_wallet_ghost_positions(
            engine,
            risk,
            exb,
            px,
            persist=persist,
        )
        if out["ghosts_purged"]:
            out["engine_open_after"] = count_live_open_positions(engine)
            log.warning(
                "[WALLET_PERIODIC_SYNC] cycle=%s ghosts_purged=%s open=%s",
                cycle,
                out["ghosts_purged"],
                out.get("engine_open_after"),
            )
    except Exception:
        out["ghosts_purged"] = 0
        log.debug("[WALLET_PERIODIC_SYNC] ghost purge skipped", exc_info=True)
    return out


def purge_wallet_ghost_positions(
    engine: Any,
    risk: Any | None,
    exb: dict,
    prices: dict[str, float],
    *,
    persist: bool = True,
) -> int:
    """
    Remove tracked live positions when the exchange wallet has no material balance.

    Covers recovered/orphan rows (recv_*, EXCHANGE_RECOVERY) that
    detect_manual_wallet_mismatch intentionally skips.
    """
    try:
        from execution import _unwrap_position
        from core.execution.position_manager import dust_threshold_quote, is_dust
        from core.ml.exit_finalization import pair_recently_closed
    except Exception:
        return 0

    exb_flat = _flatten_exchange_balances(exb or {})
    open_n = len(list(getattr(engine, "open_positions", []) or []))
    if not (exb or {}) and open_n > 0:
        log.warning(
            "[WALLET_GHOST_PURGE] skipped — empty exchange balance snapshot with %s tracked rows",
            open_n,
        )
        return 0
    if not exb_flat and open_n == 0:
        return 0

    try:
        import config as _cfg

        grace = float(getattr(_cfg, "MANUAL_OVERRIDE_GRACE_AFTER_SELL_SEC", 75) or 75)
    except Exception:
        grace = 75.0

    removals: list[Any] = []
    for raw in list(getattr(engine, "open_positions", []) or []):
        pos = _unwrap_position(raw) or raw
        if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
            continue
        if getattr(pos, "pending", False):
            continue
        pair = str(getattr(pos, "pair", "") or "").strip()
        if "/" not in pair:
            continue
        internal = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        if internal <= 0:
            continue
        try:                                                           # 21 Okt 2026: posisi baru dibuka -> saldo dompet bisa belum terbarui
            if time.time() - float(getattr(pos, "opened_at", 0) or 0) < float(os.environ.get("MANUAL_OVERRIDE_GRACE_AFTER_OPEN_SEC", "180") or 180):
                continue
        except (TypeError, ValueError):
            pass
        base = pair.split("/")[0].strip().upper()
        ex_qty = float(exb_flat.get(base) or 0)
        px = float(prices.get(pair) or getattr(pos, "entry_price", 0) or 0)
        if ex_qty > 0 and px > 0 and not is_dust(ex_qty, px):
            _GHOST_ZERO_STREAK.pop(pair, None)
            continue
        if ex_qty > internal * 0.02 and px > 0 and (ex_qty * px) >= dust_threshold_quote() * 0.5:
            _GHOST_ZERO_STREAK.pop(pair, None)
            continue
        try:
            import config as _cfg

            confirm_reads = int(
                getattr(_cfg, "WALLET_GHOST_PURGE_ZERO_CONFIRM_READS", 2) or 2
            )
        except Exception:
            confirm_reads = 2
        streak = int(_GHOST_ZERO_STREAK.get(pair, 0) or 0) + 1
        _GHOST_ZERO_STREAK[pair] = streak
        if streak < max(1, confirm_reads):
            log.warning(
                "[WALLET_GHOST_PURGE] pair=%s zero_confirm=%s/%s internal=%.8f "
                "exchange_qty=%.8f — defer purge",
                pair,
                streak,
                confirm_reads,
                internal,
                ex_qty,
            )
            continue
        _GHOST_ZERO_STREAK.pop(pair, None)
        if pair_recently_closed(engine, pair, grace_sec=grace):
            continue
        ls = getattr(engine, "_last_started_sell", None)
        if isinstance(ls, dict):
            tmono = ls.get(pair)
            if tmono is not None and (time.monotonic() - float(tmono)) < grace:
                continue
        removals.append(pos)

    if not removals:
        return 0

    for pos in removals:
        pid = str(getattr(pos, "id", "") or "")
        pair = str(getattr(pos, "pair", "") or "")
        internal = float(getattr(pos, "real_qty", 0) or getattr(pos, "qty", 0) or 0)
        base = pair.split("/")[0].strip().upper()
        ex_qty = float(exb_flat.get(base) or 0)
        log.warning(
            "[WALLET_GHOST_PURGE] pair=%s id=%s internal_qty=%.8f exchange_qty=%.8f — "
            "removing phantom (no material wallet balance)",
            pair,
            pid,
            internal,
            ex_qty,
        )
        engine.open_positions = [
            x
            for x in getattr(engine, "open_positions", []) or []
            if str(getattr(_unwrap_position(x) or x, "id", "") or "") != pid
        ]
        if risk is not None:
            try:
                risk.on_position_close(
                    0.0,
                    pair=pair,
                    reason="WALLET_GHOST_PURGE",
                    position_type="live",
                )
            except Exception:
                log.debug("[WALLET_GHOST_PURGE] risk close failed pair=%s", pair, exc_info=True)
        try:
            remove_position_on_close(pair, position_id=pid, mode="live")
        except Exception:
            log.debug("[WALLET_GHOST_PURGE] registry remove failed pair=%s", pair, exc_info=True)

    if persist:
        try:
            from core.persistence.live_positions_persistence import (
                persist_open_positions_from_engine,
            )

            persist_open_positions_from_engine(
                getattr(engine, "open_positions", []),
                log_tag="[WALLET_GHOST_PURGE]",
            )
        except Exception:
            log.debug("[WALLET_GHOST_PURGE] persist failed", exc_info=True)
    return len(removals)


def detect_manual_wallet_mismatch(
    engine,
    risk,
    exb: dict,
    prices: dict,
    *,
    quote_cash_before: float | None = None,
) -> None:
    """
    If the exchange no longer holds meaningful base qty for a tracked live position,
    assume an external (manual) sell and close bot state + persist PnL estimate.

    Best-effort only — must never raise.
    """
    try:
        from execution import _unwrap_position
        from core.recovery.trade_memory import record_trade
    except Exception:
        return
    try:
        import config as _cfg

        grace = float(getattr(_cfg, "MANUAL_OVERRIDE_GRACE_AFTER_SELL_SEC", 75) or 75)
        # FIX 2026-05-29: extend grace on first cycles after bot startup to prevent
        # re-recording positions that were closed just before the previous session ended.
        startup_grace = float(getattr(_cfg, "MANUAL_OVERRIDE_STARTUP_GRACE_SEC", 300) or 300)
    except Exception:
        grace = 75.0
        startup_grace = 300.0

    def _push_alert(msg: str) -> None:
        al = getattr(engine, "_ops_alerts", None)
        if isinstance(al, list) and len(al) < 32:
            al.append(msg[:220])

    try:
        # FIX 2026-05-29: skip MANUAL_OVERRIDE detection during startup grace window.
        # Positions loaded from live_positions.json on restart may already be closed —
        # give the engine time to reconcile before triggering phantom MANUAL_OVERRIDEs.
        engine_boot_ts = float(getattr(engine, "_boot_ts", 0) or 0)
        if engine_boot_ts <= 0:
            import time as _time
            engine_boot_ts = _time.time()
            try:
                engine._boot_ts = engine_boot_ts
            except Exception:
                pass
        import time as _time_mod
        since_boot = _time_mod.time() - engine_boot_ts
        if since_boot < startup_grace:
            return

        removals: list = []
        from core.ml.exit_finalization import (
            is_close_finalized,
            pair_recently_closed,
            try_begin_close_finalization,
        )

        for raw in list(getattr(engine, "open_positions", []) or []):
            pos = _unwrap_position(raw) or raw
            if pos is None or getattr(pos, "position_type", "live") != "live" or di_perpetual(pos):   # short = perpetual linear, bukan dompet spot
                continue
            if getattr(pos, "pending", False):
                continue
            pair = str(getattr(pos, "pair", "") or "")
            if "/" not in pair:
                continue
            pid = str(getattr(pos, "id", "") or "")
            if pid.startswith("recv_"):
                continue
            if getattr(pos, "recovered", False):
                continue
            if str(getattr(pos, "strategy_name", "") or "").upper() == "EXCHANGE_RECOVERY":
                continue
            if str(getattr(pos, "holding_classification", "") or "") == "recovered_position":
                continue
            if is_close_finalized(pos):
                continue
            if pair_recently_closed(engine, pair, grace_sec=grace):
                continue
            # 21 Okt 2026: posisi BARU dibuka (< MANUAL_OVERRIDE_GRACE_AFTER_OPEN_SEC) -> potret saldo dompet bisa masih dari SEBELUM pembelian
            # (BCH dibeli 09:47:54, 6 dtk kemudian dianggap "dijual manual" dengan saldo 0 -> rugi palsu & data Ketua hilang).
            try:
                _umur_buka = time.time() - float(getattr(pos, "opened_at", 0) or 0)
            except (TypeError, ValueError):
                _umur_buka = 1e9
            if _umur_buka < float(os.environ.get("MANUAL_OVERRIDE_GRACE_AFTER_OPEN_SEC", "180") or 180):
                continue
            ls = getattr(engine, "_last_started_sell", None)
            if isinstance(ls, dict):
                tmono = ls.get(pair)
                if tmono is not None and (time.monotonic() - float(tmono)) < grace:
                    continue
            base = pair.split("/")[0].strip().upper()
            ex_qty = 0.0
            for k, v in (exb or {}).items():
                if str(k).upper() == base:
                    if isinstance(v, dict):
                        ex_qty = float(v.get("total", v.get("free", 0)) or 0)
                    else:
                        ex_qty = float(v or 0)
                    break
            internal = float(getattr(pos, "real_qty", 0) or pos.qty or 0)
            if internal <= 0:
                continue
            if ex_qty > internal * 0.02:
                continue
            px = float(prices.get(pair) or 0.0)
            notional = ex_qty * px if px > 0 else 0.0
            if notional > 50_000 and ex_qty > internal * 0.25:
                continue
            # FIX 2026-05-29: when ex_qty=0 (coin fully gone), use current market
            # price × internal qty as estimated receipt — NOT 0. Using 0 caused
            # phantom losses equal to full position cost on every restart where
            # live_positions.json still had a position that was already sold.
            if ex_qty > 0:
                recv = ex_qty * px if px > 0 else float(pos.entry_price) * ex_qty
            else:
                # Coin fully gone — estimate exit at current market price
                recv = (px * internal) if px > 0 else (float(pos.entry_price) * internal * 0.99)
            cost = float(pos.entry_price) * internal
            from core.exchange.bybit_fee import closed_trade_fee_breakdown

            exit_px = px or float(pos.entry_price)
            fee_bd = closed_trade_fee_breakdown(
                entry_price=float(pos.entry_price),
                exit_price=exit_px,
                qty=internal,
                fee_entry=float(getattr(pos, "fee_entry_quote", 0) or 0),
                fee_exit=0.0,
            )
            pnl = float(fee_bd["pnl_quote"])
            inferred = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
            idr_b0 = float(quote_cash_before) if quote_cash_before is not None else None
            idr_b1: float | None = None
            try:
                idr_b1 = float(engine.get_balance())
            except Exception:
                idr_b1 = None
            est_delta = None
            if idr_b0 is not None and idr_b1 is not None:
                est_delta = idr_b1 - idr_b0
            last_val = float(pos.entry_price) * internal if px <= 0 else px * internal
            log.warning(
                "[MANUAL_OVERRIDE_DETECTED] pair=%s last_qty=%.8f last_value_quote≈%.0f "
                "exchange_qty=%.8f px=%.0f cash_before=%s cash_after=%s est_delta_quote=%s "
                "inferred_result=%s pnl_est_quote=%.2f",
                pair,
                internal,
                last_val,
                ex_qty,
                px,
                f"{idr_b0:.0f}" if idr_b0 is not None else "n/a",
                f"{idr_b1:.0f}" if idr_b1 is not None else "n/a",
                f"{est_delta:+.0f}" if est_delta is not None else "n/a",
                inferred,
                pnl,
            )
            pos.exit_price = exit_px
            pos.qty = internal
            pos.pnl = float(pnl)
            pos.pnl_gross_quote = float(fee_bd["pnl_gross_quote"])
            pos.fee_entry_quote = float(fee_bd["fee_entry_quote"])
            pos.fee_exit_quote = float(fee_bd["fee_exit_quote"])
            pos.exit_reason = "MANUAL_OVERRIDE (external sell)"
            pos.closed_at = time.time()
            allowed, _cu, norm_src = try_begin_close_finalization(
                pos,
                source="MANUAL_OVERRIDE",
                close_ts=float(pos.closed_at),
            )
            if not allowed:
                continue
            pos.exit_reason = norm_src
            removals.append(pos)
        if not removals:
            return
        for pos in removals:
            pid = getattr(pos, "id", "")
            pair = str(getattr(pos, "pair", "") or "")
            pnl = float(getattr(pos, "pnl", 0) or 0)
            inferred = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
            engine.open_positions = [
                x
                for x in getattr(engine, "open_positions", []) or []
                if getattr(_unwrap_position(x) or x, "id", None) != pid
            ]
            try:
                risk.on_position_close(
                    pnl,
                    pair=pair,
                    reason=pos.exit_reason,
                    position_type="live",
                )
            except Exception:
                log.warning("[MANUAL_OVERRIDE] risk close failed", exc_info=True)
            try:
                record_trade(
                    pos,
                    strategy_name=getattr(pos, "strategy_name", "") or "UNKNOWN",
                    signal_score=int(getattr(pos, "signal_score", 0) or 0),
                    regime=getattr(pos, "regime", "") or "UNKNOWN",
                )
            except Exception:
                log.warning("[MANUAL_OVERRIDE] record_trade failed", exc_info=True)
            try:
                remove_position_on_close(pair, position_id=pid, mode="live")
            except Exception:
                log.warning("[MANUAL_OVERRIDE] remove_position failed", exc_info=True)
            try:
                from core.persistence.live_positions_persistence import (
                    persist_open_positions_from_engine,
                )

                persist_open_positions_from_engine(
                    getattr(engine, "open_positions", []),
                    log_tag="[MANUAL_OVERRIDE]",
                )
            except Exception:
                log.debug("[MANUAL_OVERRIDE] snapshot skipped", exc_info=True)
            _push_alert(f"MANUAL_EXIT_DETECTED {pair} ({inferred}) pnl≈{pnl:.0f} IDR")
            try:
                from core.ml import learning_store as _mls

                _mls.append_shadow_event(
                    {
                        "manual_override": True,
                        "pair": pair,
                        "pnl_quote": pnl,
                        "event": "MANUAL_OVERRIDE",
                        "LIVE_DECISION": "HOLD",
                        "HUMAN_ACTION": "MANUAL_EXIT",
                        "RESULT": inferred,
                    }
                )
            except Exception:
                pass
    except Exception:
        log.debug("[MANUAL_OVERRIDE] detection skipped", exc_info=True)


def run_light_live_reconciliation(engine, risk, cycle: int) -> list[str]:
    """
    Fast path: balances + manual external sell detection every N cycles.

    Does **not** replace full registry ghost cleanup (see ``periodic_live_reconciliation``).
    """
    notes: list[str] = []
    import config as _cfg

    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return notes
    if not getattr(engine, "_exchange_ready", False):
        return notes
    ln = int(getattr(_cfg, "LIGHT_RECONCILE_EVERY_N_CYCLES", 1) or 1)
    urgent = bool(getattr(engine, "_urgent_wallet_sync", False))
    if urgent:
        setattr(engine, "_urgent_wallet_sync", False)
        log.warning("[FAST_RECONCILE] urgent wallet sync triggered (cycle=%s)", cycle)
    if ln > 0 and int(cycle) % ln != 0 and not urgent:
        return notes
    try:
        from core.execution.live_exchange_reconciliation import (
            get_cycle_exchange_balances,
            get_cycle_wallet_prices,
        )

        exb = get_cycle_exchange_balances(engine, flat=False)
    except Exception as e:
        log.debug("[FAST_RECONCILE] balance fetch skipped: %s", e)
        return notes
    open_pairs: list[str] = []
    for raw in list(getattr(engine, "open_positions", []) or []):
        p = getattr(raw, "pair", None) or (
            raw[0].pair if isinstance(raw, tuple) and raw else None
        )
        if p:
            open_pairs.append(str(p))
    try:
        prices = get_cycle_wallet_prices(engine, extra_pairs=open_pairs)
    except Exception:
        prices = {}
        for ps in open_pairs:
            if ps not in prices:
                try:
                    import data as d

                    t = d.fetch_ticker(ps)
                    prices[ps] = float(t.get("last") or t.get("bid") or 0)
                except Exception:
                    prices[ps] = 0.0
    idr_b: float | None = None
    try:
        idr_b = float(engine.get_balance())
    except Exception:
        idr_b = None
    n0 = count_live_open_positions(engine)
    try:
        purge_wallet_ghost_positions(
            engine,
            risk,
            _flatten_exchange_balances(exb),
            prices,
            persist=True,
        )
    except Exception:
        log.debug("[FAST_RECONCILE] ghost purge skipped", exc_info=True)
    detect_manual_wallet_mismatch(engine, risk, exb, prices, quote_cash_before=idr_b)
    if bool(getattr(_cfg, "LIGHT_RECONCILE_WALLET_ADOPT", False)) or bool(
        getattr(_cfg, "WALLET_PERIODIC_SYNC_ENABLED", True)
    ):
        try:
            run_periodic_wallet_position_sync(
                engine,
                risk,
                cycle,
                exchange_balances=exb,
                prices=prices,
                persist=True,
            )
        except Exception as e:
            log.warning("[FAST_RECONCILE] wallet periodic sync failed: %s", e)
    sync_risk_exposure_counter(engine, risk)
    n1 = count_live_open_positions(engine)
    log.info("[FAST_RECONCILE] cycle=%s open_before=%s open_after=%s", cycle, n0, n1)
    if n1 < n0:
        msg = f"FAST_RECONCILE: released {n0 - n1} slot(s) (manual/stale)"
        notes.append(msg)
        al = getattr(engine, "_ops_alerts", None)
        if isinstance(al, list) and len(al) < 32:
            al.append(msg[:220])
    return notes


def periodic_live_reconciliation(engine, risk, cycle: int) -> None:
    """Every N cycles: flush ghost rows in live_positions.json vs wallet (live only)."""
    import config as _cfg

    if str(getattr(_cfg, "TRADING_MODE", "paper") or "paper").strip().lower() != "live":
        return
    n = int(getattr(_cfg, "RECONCILE_LIVE_EVERY_N_CYCLES", 0) or 0)
    if n <= 0 or cycle % n != 0:
        return
    if not getattr(engine, "_exchange_ready", False):
        return
    try:
        from core.execution.position_manager import get_live_registry
        from core.persistence.live_positions_persistence import persist_open_positions_from_engine

        reg = get_live_registry()
        try:
            from core.execution.live_exchange_reconciliation import (
                get_cycle_exchange_balances,
                get_cycle_wallet_prices,
            )

            exb = get_cycle_exchange_balances(engine, flat=False)
        except Exception:
            exb = {}
            if hasattr(engine, "fetch_all_balances"):
                exb = engine.fetch_all_balances() or {}
        pre_rows = _load_file(_LIVE_POSITIONS_FILE)
        open_pairs: list[str] = []
        for raw in getattr(engine, "open_positions", []) or []:
            p = getattr(raw, "pair", None) or (raw[0].pair if isinstance(raw, tuple) and raw else None)
            if p:
                open_pairs.append(str(p))
        try:
            prices = get_cycle_wallet_prices(engine, extra_pairs=open_pairs)
        except Exception:
            prices = {}
            for p in open_pairs:
                if p not in prices:
                    try:
                        import data as d

                        t = d.fetch_ticker(p)
                        prices[p] = float(t.get("last") or t.get("bid") or 0)
                    except Exception:
                        prices[p] = 0.0
        nrm = reg.flush_ghost(exb, prices)
        try:
            flat_exb = _flatten_exchange_balances(exb)
            purged = purge_wallet_ghost_positions(
                engine, risk, flat_exb, prices, persist=True
            )
            if purged:
                nrm += int(purged)
        except Exception:
            log.debug("[RECONCILE_FULL] engine ghost purge skipped", exc_info=True)
        tradeable = _tradeable_pair_set()
        adopt = bool(getattr(_cfg, "ADOPT_MANUAL_WALLET_HOLDINGS", False))
        for asset_u in list(exb.keys()):
            au = str(asset_u).upper()
            if au in (_quote_asset(), ""):
                continue
            pq = _pair_for_asset(au, tradeable)
            if pq is None and adopt:
                pq = f"{au}/{_quote_asset()}"
            if not pq or pq in prices:
                continue
            try:
                import data as d

                t = d.fetch_ticker(pq)
                prices[pq] = float(t.get("last") or t.get("bid") or 0)
            except Exception:
                prices[pq] = 0.0

        audit = wallet_inventory_audit(
            engine, exb, prices, persisted_rows=pre_rows
        )
        untracked_pre = len(audit.get("untracked_assets") or [])
        wallet_new: list = []
        if (
            exchange_recovery_live_enabled()
            and bool(getattr(_cfg, "ENABLE_ORPHAN_RECOVERY", True))
            and bool(getattr(_cfg, "WALLET_RECOVERY_ENABLED", True))
        ):
            wallet_new = reconstruct_positions_from_exchange_wallet(
                engine,
                risk,
                exb,
                prices,
                backup_rows=pre_rows,
                recovery_source="wallet_inventory_audit",
            )
            if wallet_new:
                persist_open_positions_from_engine(
                    getattr(engine, "open_positions", []),
                    log_tag="[RECONCILE_ORPHAN]",
                )
        try:
            align_wallet_qty_for_tracked_positions(engine, exb, prices, persist=True)
            from core.recovery.wallet_recovery_sltp import refresh_wallet_recovered_sltp

            refresh_wallet_recovered_sltp(engine, prices, persist=True)
        except Exception:
            log.debug("[RECONCILE_FULL] wallet qty/sltp refresh skipped", exc_info=True)
        audit["untracked_pre_recovery"] = int(untracked_pre)
        audit["orphans_recovered"] = int(len(wallet_new))
        div_n = len(audit.get("registry_divergences") or [])
        setattr(engine, "_last_wallet_inventory", audit)
        log.info(
            "[RECONCILE_FULL] cycle=%s ghosts_removed=%s price_pairs=%s "
            "untracked_pre_recovery=%s orphans_recovered=%s registry_divergence=%s",
            cycle,
            nrm,
            len(prices),
            untracked_pre,
            len(wallet_new),
            div_n,
        )
    except Exception as e:
        log.warning("[RECONCILE] periodic failed: %s", e)


# ─────────────────────────────────────────────────────────────────────────
# LEGACY MIGRATION  (one-time: positions.json → live_positions.json)
# ─────────────────────────────────────────────────────────────────────────

def _migrate_legacy_positions() -> None:
    """
    One-time migration: if data/positions.json exists and is non-empty,
    copy LIVE-valid records to data/live_positions.json and rename the old file.

    Runs at most once — after migration, positions.json is renamed to .migrated.
    """
    if not os.path.exists(_LEGACY_POSITIONS_FILE):
        return

    migrated_marker = _LEGACY_POSITIONS_FILE + ".migrated"
    if os.path.exists(migrated_marker):
        return   # already done

    try:
        legacy = _load_file(_LEGACY_POSITIONS_FILE)
        if not legacy:
            os.rename(_LEGACY_POSITIONS_FILE, migrated_marker)
            return

        from core.execution.position_manager import is_valid_position_record
        live_records = [r for r in legacy if is_valid_position_record(r)]
        paper_skipped = len(legacy) - len(live_records)

        existing_live = _load_file(_LIVE_POSITIONS_FILE)
        existing_ids  = {r.get("id") for r in existing_live}

        new_records = [r for r in live_records if r.get("id") not in existing_ids]
        merged      = existing_live + new_records

        if new_records:
            _write_file(_LIVE_POSITIONS_FILE, merged)
            log.warning(
                f"[MIGRATION] Migrated {len(new_records)} record(s) from "
                f"{_LEGACY_POSITIONS_FILE} → {_LIVE_POSITIONS_FILE} | "
                f"skipped {paper_skipped} paper/invalid records"
            )

        os.rename(_LEGACY_POSITIONS_FILE, migrated_marker)
        log.info(f"[MIGRATION] Legacy file renamed to {migrated_marker}")
    except Exception as e:
        log.error(f"[MIGRATION] Failed: {e}")


# ─────────────────────────────────────────────────────────────────────────
# FILE HELPERS
# ─────────────────────────────────────────────────────────────────────────

def _load_file(path: str) -> list[dict]:
    if not os.path.exists(path):
        return []
    try:
        from core.persistence.live_positions_persistence import normalize_position_record

        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        return [normalize_position_record(r) for r in data if isinstance(r, dict)]
    except Exception as e:
        log.error(f"[POSITION FILE] load failed {path}: {e}")
        return []


def _write_file(path: str, records: list) -> None:
    from core.persistence.live_positions_persistence import (
        atomic_write_live_positions,
        atomic_write_position_file,
    )

    is_live = path.endswith("live_positions.json")
    if is_live:
        ok = atomic_write_live_positions(records, path=path, log_tag="[PERSISTENCE]")
    else:
        ok = atomic_write_position_file(
            path,
            records,
            expect_live_file=False,
            log_tag="[PERSISTENCE]",
        )
    if not ok:
        log.error("[POSITION FILE] atomic write refused for %s", path)


def _float_merge_field(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def _merge_upsert_record(prev: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """
    Preserve rich persisted fields when ``new`` is a thin row (e.g. zeros for SL/TP).

    ``new`` wins for scalar updates when it carries a meaningful value.
    """
    merged = dict(prev)
    merged.update(new)
    for k in (
        "stop_loss",
        "take_profit",
        "initial_take_profit",
        "trailing_stop",
        "atr",
        "original_entry",
        "avg_entry",
    ):
        if _float_merge_field(new.get(k)) <= 0 and _float_merge_field(prev.get(k)) > 0:
            merged[k] = prev[k]
    for k in ("strategy_name", "regime", "order_id", "position_source", "holding_classification"):
        nv = new.get(k)
        pv = prev.get(k)
        if (nv is None or str(nv).strip() == "") and pv not in (None, ""):
            merged[k] = pv

    # ── BUG H14 (23 Sep 2026): tulisan tipis menghapus state ASYM_GUARD ──
    #
    # H13 kemarin menambal snapshot shutdown, dan saya kira selesai.
    # Tidak. exit_stack dan asym_initial_sl masih bisa menjadi KOSONG
    # padahal posisinya tidak pernah ditutup.
    #
    # Sebabnya di sini: daftar-lindung `_merge_upsert_record` tidak memuat
    # satu pun field asym. `save_position_on_open()` dipanggil SEBELUM
    # `tag_position()` sempat menandai posisi, jadi ia menulis record yang
    # asym-nya kosong, dan merge ini membiarkannya menimpa yang sudah ada.
    #
    # Akibat berantai: posisi kehilangan kepemilikan ASYM_GUARD di tengah
    # jalan -> R dihitung dari stop berjalan (H12) -> BE arm hampir di nol
    # -> stop 6% tidak pernah tersentuh -> laju stop-out, satu-satunya
    # angka yang menentukan kelayakan live, mustahil terukur.
    #
    # Aturannya: TULISAN TIPIS TIDAK BOLEH MENGHANCURKAN STATE YANG LEBIH
    # KAYA. Kosong/None/0 pada `new` berarti "tidak tahu", bukan "hapus".
    for k in ("asym_initial_sl", "asym_trail_floor", "asym_catastrophe_sl"):
        if _float_merge_field(new.get(k)) <= 0 and _float_merge_field(prev.get(k)) > 0:
            merged[k] = prev[k]
    for k in ("exit_stack", "asym_source_strategy"):
        nv = new.get(k)
        pv = prev.get(k)
        if (nv is None or str(nv).strip() == "") and pv not in (None, ""):
            merged[k] = pv
    # Flag armed hanya boleh naik (False->True), tidak pernah turun karena
    # record baru lupa membawanya. Lupa bahwa BE sudah armed = proteksi
    # profit yang sudah dikunci terlepas diam-diam.
    for k in ("asym_be_armed", "asym_trail_armed"):
        if bool(prev.get(k)) and not bool(new.get(k)):
            merged[k] = True
    if "trailing_active" not in new and "trailing_active" in prev:
        merged["trailing_active"] = bool(prev.get("trailing_active"))
    for k in ("partial_tp_done", "safe_mode", "metadata_reconstructed"):
        if k not in new and k in prev:
            merged[k] = bool(prev.get(k))
    for k in ("highest_price_seen", "lowest_price_seen"):
        if k in new and new.get(k) not in (None, "", 0, 0.0):
            continue
        if prev.get(k) not in (None, "", 0, 0.0):
            merged[k] = prev[k]
    return merged


def _upsert_record(path: str, record: dict) -> None:
    records = _load_file(path)
    rid = record.get("id")
    if rid and any(r.get("id") == rid for r in records):
        records = [
            _merge_upsert_record(r, record) if r.get("id") == rid else r
            for r in records
        ]
    else:
        records.append(record)
    _write_file(path, records)


# ─────────────────────────────────────────────────────────────────────────
# FLUSH  (after sell execution)
# ─────────────────────────────────────────────────────────────────────────

def flush_positions(mode: str = "live") -> None:
    """
    Flush entire position store for a given mode.
    Called after a verified sell completion to ensure file stays clean.
    Only callable for the LIVE file — paper is managed separately.
    """
    if mode == "live":
        _write_file(_LIVE_POSITIONS_FILE, [])
        log.info("[LIVE POSITION] flush_positions: live_positions.json cleared")
    else:
        paper_file = os.path.join(_DATA_DIR, "paper_positions.json")
        _write_file(paper_file, [])
        log.info("[PAPER POSITION] flush_positions: paper_positions.json cleared")
