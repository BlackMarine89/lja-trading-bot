"""
Crash-safe atomic persistence for data/live_positions.json.

Canonical schema matches position_recovery / position_manager (entry_price, …).
Legacy rows with ``entry`` (from older trade_memory writes) are normalized on load.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from typing import Any, Optional

import config

log = logging.getLogger("live_positions_persistence")

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA_DIR = os.path.join(_ROOT, "data")
LIVE_POSITIONS_FILE = os.path.join(_DATA_DIR, "live_positions.json")
PAPER_POSITIONS_FILE = os.path.join(_DATA_DIR, "paper_positions.json")

# Session snapshot metadata
SNAPSHOT_VERSION = 3
STRATEGY_VERSION = str(getattr(config, "STRATEGY_VERSION", "1"))
# Keadaan exit Python yang harus selamat dari restart (lihat position_to_snapshot_record).
POSISI_KEADAAN_EXIT = ("venue", "tangga", "gaya", "trail_peak", "eksplorasi", "trading_style",
                       "fee_entry_quote", "paper_mid_entry")

# Recovery confidence tiers (see position_recovery / execution sizing)
CONFIDENCE_SESSION_EXACT = 1.0
CONFIDENCE_HISTORICAL = 0.80  # legacy JSON or persisted row without rich snapshot_version
CONFIDENCE_WALLET_APPROX = 0.55
CONFIDENCE_TRADE_HISTORY_HINT = 0.82  # orphan entry inferred from trade_history.json
CONFIDENCE_BYBIT_SPOT_COST = 0.95  # Bybit execution-history spot cost (exchange truth)
CONFIDENCE_PARTIAL = 0.20


def _ensure_data_dir() -> None:
    os.makedirs(_DATA_DIR, exist_ok=True)


def normalize_position_record(rec: dict) -> dict:
    """Merge legacy keys into canonical snapshot fields."""
    if not isinstance(rec, dict):
        return {}
    out = dict(rec)
    ep = float(out.get("entry_price") or 0)
    if ep <= 0 and out.get("entry") is not None:
        try:
            ep = float(out["entry"])
        except (TypeError, ValueError):
            ep = 0.0
        if ep > 0:
            out["entry_price"] = ep
    if "original_entry" not in out and out.get("entry_price"):
        out["original_entry"] = float(out["entry_price"])
    if "avg_entry" not in out and out.get("entry_price"):
        out["avg_entry"] = float(out["entry_price"])
    # Layered exit migration (v3): split legacy combined stop_loss
    try:
        from core.execution.exit_layers import migrate_legacy_stop_fields
        from execution import Position

        ep = float(out.get("entry_price") or 0)
        sl = float(out.get("stop_loss") or 0)
        if ep > 0 and sl > 0 and float(out.get("hard_stop_loss") or 0) <= 0:
            stub = Position(
                id=str(out.get("id") or "m"),
                pair=str(out.get("pair") or ""),
                direction=str(out.get("direction") or "long"),
                entry_price=ep,
                qty=float(out.get("qty") or 1),
                real_qty=float(out.get("real_qty") or out.get("qty") or 1),
                stop_loss=sl,
                take_profit=float(out.get("take_profit") or 0),
                atr=float(out.get("atr") or 0),
                hard_stop_loss=float(out.get("hard_stop_loss") or 0),
                profit_floor=float(out.get("profit_floor") or 0),
            )
            migrate_legacy_stop_fields(stub)
            out["hard_stop_loss"] = float(stub.hard_stop_loss or 0)
            out["profit_floor"] = float(stub.profit_floor or 0)
            out["stop_loss"] = float(stub.stop_loss or sl)
    except Exception:
        pass
    return out


def restoration_confidence_tier(rec: dict) -> float:
    """
    Assign recovery tier from a persisted row (before building Position).

    1.00 — rich atomic snapshot (snapshot_version >= 2), not wallet recovery
    0.80 — older persisted session (valid entry/qty, pre-v2 or missing version)
    0.55 — exchange / wallet reconstruction
    0.20 — unusable / placeholder (caller should skip before restore)
    """
    rec = normalize_position_record(rec)
    ei = str(rec.get("entry_inference", "") or "").strip().lower()
    if ei == "trade_history":
        return CONFIDENCE_TRADE_HISTORY_HINT
    if ei == "bybit_spot_cost":
        return CONFIDENCE_BYBIT_SPOT_COST
    if ei in ("live_positions_backup", "runtime_snapshot_store"):
        return CONFIDENCE_HISTORICAL
    if ei == "mark_fallback":
        return CONFIDENCE_WALLET_APPROX
    src = str(rec.get("position_source", "") or "").lower()
    if "wallet_inventory_audit" in src or "exchange_recovery" in src or "wallet" in src:
        return CONFIDENCE_WALLET_APPROX
    ver = int(rec.get("snapshot_version") or 0)
    if ver >= 2 and float(rec.get("entry_price") or 0) > 0:
        return CONFIDENCE_SESSION_EXACT
    if float(rec.get("entry_price") or 0) > 0 and str(rec.get("pair") or "").strip():
        return CONFIDENCE_HISTORICAL
    return CONFIDENCE_PARTIAL


def allocation_multiplier_from_recovery_confidence(min_confidence: float) -> float:
    """
    Scale new live entries when the book still contains uncertain recovered positions.
    """
    c = float(min_confidence or 1.0)
    if c >= 0.99:
        return 1.0
    if c >= 0.75:
        return 0.88
    if c >= 0.45:
        return 0.72
    return 0.55


def validate_records_for_live_file(records: list) -> tuple[bool, str]:
    """
    Full-snapshot validation before atomic replace to live_positions.json.
    Rejects mode=paper rows.
    """
    if not isinstance(records, list):
        return False, "snapshot is not a JSON list"
    for i, raw in enumerate(records):
        if not isinstance(raw, dict):
            return False, f"row {i} is not an object"
        rec = normalize_position_record(raw)
        pair = str(rec.get("pair") or "").strip()
        pid = str(rec.get("id") or "").strip()
        entry = float(rec.get("entry_price") or 0)
        qty = float(rec.get("qty") or 0)
        if not pair:
            return False, f"row {i} missing pair"
        if not pid:
            return False, f"row {i} missing id"
        if entry <= 0:
            return False, f"row {i} invalid entry_price={entry}"
        if qty <= 0:
            return False, f"row {i} invalid qty={qty}"
        mode = rec.get("mode", "live")
        if mode == "paper":
            return False, f"row {i} paper mode in live file"
    return True, ""


def validate_records_for_paper_file(records: list) -> tuple[bool, str]:
    """Validate paper_positions.json rows (mode must be paper)."""
    if not isinstance(records, list):
        return False, "snapshot is not a JSON list"
    for i, raw in enumerate(records):
        if not isinstance(raw, dict):
            return False, f"row {i} is not an object"
        rec = normalize_position_record(raw)
        pair = str(rec.get("pair") or "").strip()
        pid = str(rec.get("id") or "").strip()
        entry = float(rec.get("entry_price") or 0)
        qty = float(rec.get("qty") or 0)
        if not pair or not pid or entry <= 0 or qty <= 0:
            return False, f"row {i} invalid core fields"
        if rec.get("mode", "paper") != "paper":
            return False, f"row {i} expected mode=paper"
    return True, ""


def merge_duplicate_position_records(records: list[dict]) -> tuple[list[dict], list[str]]:
    """
    Collapse multiple rows for the same pair into one weighted-average position.

    Paper/live books must have at most one tracked row per pair; duplicates trigger
    reconciliation safe mode.
    """
    from collections import defaultdict

    buckets: dict[str, list[dict]] = defaultdict(list)
    for raw in records or []:
        if not isinstance(raw, dict):
            continue
        rec = normalize_position_record(raw)
        pair = str(rec.get("pair") or "").strip()
        qty = float(rec.get("real_qty") or rec.get("qty") or 0)
        if not pair or qty <= 0:
            continue
        buckets[pair].append(rec)

    merged_notes: list[str] = []
    out: list[dict] = []
    for pair in sorted(buckets.keys()):
        group = buckets[pair]
        if len(group) == 1:
            out.append(group[0])
            continue
        total_qty = sum(float(g.get("real_qty") or g.get("qty") or 0) for g in group)
        if total_qty <= 0:
            continue
        w_entry = (
            sum(
                float(g.get("entry_price") or 0)
                * float(g.get("real_qty") or g.get("qty") or 0)
                for g in group
            )
            / total_qty
        )
        base = min(group, key=lambda g: float(g.get("opened_at") or 0))
        merged = dict(base)
        merged["qty"] = total_qty
        merged["real_qty"] = total_qty
        merged["entry_price"] = w_entry
        merged["original_entry"] = w_entry
        merged["avg_entry"] = w_entry
        merged["merged_from"] = len(group)
        merged_notes.append(f"{pair} x{len(group)}")
        out.append(merged)
    return out, merged_notes


def position_to_snapshot_record(pos: Any, *, file_mode: str = "live") -> dict:
    """Serialize a Position (or position-like) to a canonical JSON row."""
    now = time.time()
    fm = "live" if str(file_mode or "live").lower() != "paper" else "paper"
    ep = float(getattr(pos, "entry_price", 0) or 0)
    qty = float(getattr(pos, "qty", 0) or 0)
    opened_at = float(getattr(pos, "opened_at", 0) or 0)
    if opened_at <= 0:
        opened_at = now
    rec: dict[str, Any] = {
        "snapshot_version": SNAPSHOT_VERSION,
        "updated_at": now,
        "strategy_version": STRATEGY_VERSION,
        "id": str(getattr(pos, "id", "") or ""),
        "pair": str(getattr(pos, "pair", "") or ""),
        "direction": str(getattr(pos, "direction", "long") or "long"),
        "entry_price": ep,
        "original_entry": float(getattr(pos, "entry_price", 0) or 0),
        "avg_entry": float(getattr(pos, "entry_price", 0) or 0),
        "qty": qty,
        "real_qty": float(getattr(pos, "real_qty", 0) or qty),
        "stop_loss": float(getattr(pos, "stop_loss", 0) or 0),
        "hard_stop_loss": float(getattr(pos, "hard_stop_loss", 0) or getattr(pos, "stop_loss", 0) or 0),
        "profit_floor": float(getattr(pos, "profit_floor", 0) or 0),
        "breakeven_floor": float(getattr(pos, "breakeven_floor", 0) or 0),
        "consensus_floor": float(getattr(pos, "consensus_floor", 0) or 0),
        "take_profit": float(getattr(pos, "take_profit", 0) or 0),
        "initial_take_profit": float(
            getattr(pos, "initial_take_profit", 0) or getattr(pos, "take_profit", 0) or 0
        ),
        "atr": float(getattr(pos, "atr", 0) or 0),
        "opened_at": opened_at,
        "strategy_name": str(getattr(pos, "strategy_name", "") or ""),
        "regime": str(getattr(pos, "regime", "") or ""),
        "regime_at_entry": str(getattr(pos, "regime", "") or ""),
        "signal_score": int(getattr(pos, "signal_score", 0) or 0),
        "final_score": float(getattr(pos, "final_score", 0.0) or 0.0),
        "btc_bias": str(getattr(pos, "btc_bias", "neutral") or "neutral"),
        "vol_ratio": float(getattr(pos, "vol_ratio", 1.0) or 1.0),
        "continuation_quality": float(getattr(pos, "continuation_quality", 0.0) or 0.0),
        "regime_strength": int(getattr(pos, "regime_strength", 0) or 0),
        "entry_reason": str(getattr(pos, "entry_reason", "") or ""),
        "confidence": float(getattr(pos, "confidence", 0.0) or 0.0),
        "why_holding": str(getattr(pos, "why_holding", "") or ""),
        "peak_profit_pct": float(getattr(pos, "peak_profit_pct", 0.0) or 0.0),
        "trap_at_entry": float(getattr(pos, "trap_at_entry", 0.0) or 0.0) or None,
        "exec_quality_at_entry": float(getattr(pos, "exec_quality_at_entry", 0.0) or 0.0) or None,
        "spread_at_entry": float(getattr(pos, "spread_at_entry", 0.0) or 0.0) or None,
        "direction_bias": str(getattr(pos, "direction_bias", "") or "") or None,
        "trade_grade": str(getattr(pos, "trade_grade", "") or "") or None,
        "profit_watch_active": bool(getattr(pos, "profit_watch_active", False)),
        "trailing_active": bool(getattr(pos, "trailing_active", False)),
        "trailing_stop": float(getattr(pos, "trailing_stop", 0.0) or 0.0),
        "trailing_anchor": float(getattr(pos, "trailing_stop", 0.0) or 0.0),
        "last_pqs_score": float(getattr(pos, "last_pqs_score", -1.0) or -1.0),
        "last_pqs_state": str(getattr(pos, "last_pqs_state", "") or ""),
        "last_rebound_check": float(getattr(pos, "last_rebound_check", 0.0) or 0.0),
        "rebound_score": int(getattr(pos, "rebound_score", 0) or 0),
        "order_id": str(getattr(pos, "order_id", "") or ""),
        "pending": bool(getattr(pos, "pending", False)),
        "position_type": str(getattr(pos, "position_type", fm) or fm),
        "position_source": str(getattr(pos, "position_source", "managed_bot") or "managed_bot"),
        "holding_classification": str(
            getattr(pos, "holding_classification", "managed_position") or "managed_position"
        ),
        "recovery_confidence": float(getattr(pos, "recovery_confidence", 1.0) or 1.0),
        "recovered_at": float(getattr(pos, "recovered_at", 0.0) or 0.0),
        "mode": fm,
        "saved_at": now,
        "safe_mode": bool(getattr(pos, "safe_mode", False)),
        "metadata_reconstructed": bool(getattr(pos, "metadata_reconstructed", False)),
        "partial_tp_done": bool(getattr(pos, "partial_tp_done", False)),
        "recovered": bool(getattr(pos, "recovered", False)),
        "recovery_source": str(getattr(pos, "recovery_source", "") or ""),
        "entry_inference": str(getattr(pos, "entry_inference", "") or ""),
        "orphan_detected_ts": float(getattr(pos, "orphan_detected_ts", 0.0) or 0.0),
        "recovery_cycle": int(getattr(pos, "recovery_cycle", 0) or 0),
        "recovery_grace_until": float(getattr(pos, "recovery_grace_until", 0.0) or 0.0),
        "market_revalidated": bool(getattr(pos, "market_revalidated", False)),
        "recovery_market_updates": int(getattr(pos, "recovery_market_updates", 0) or 0),
        "recovery_trail_deferred": bool(getattr(pos, "recovery_trail_deferred", False)),
        "recovery_protected": bool(getattr(pos, "recovery_protected", False)),
        "recovery_state": str(getattr(pos, "recovery_state", "") or ""),
        "recovery_failsafe_active": bool(getattr(pos, "recovery_failsafe_active", False)),
        "recovery_suppressed_exit_count": int(
            getattr(pos, "recovery_suppressed_exit_count", 0) or 0
        ),
        "restored_from_exchange": bool(getattr(pos, "restored_from_exchange", False)),
        "reconciliation_ts": float(getattr(pos, "reconciliation_ts", 0) or 0),
        "reconciliation_source": str(getattr(pos, "reconciliation_source", "") or ""),
    }
    hp = float(getattr(pos, "highest_price_seen", 0.0) or 0.0)
    lp = float(getattr(pos, "lowest_price_seen", 0.0) or 0.0)
    rec["highest_price_seen"] = hp if hp > 0 else None
    rec["lowest_price_seen"] = lp if lp > 0 else None

    # ── BUG H13 (22 Sep 2026): state ASYM_GUARD hilang tiap restart ──────
    #
    # Snapshot ini menyimpan 73 field dan TIDAK SATU PUN berawalan `asym_`
    # — termasuk `exit_stack`. Padahal `is_asym_guard_position()` menilai
    # kepemilikan HANYA dari `exit_stack`:
    #
    #     return str(getattr(pos, "exit_stack", "")).upper() == "ASYM_GUARD"
    #
    # Akibatnya, setiap restart membuat SELURUH posisi terbuka jatuh dari
    # pengelolaan ASYM_GUARD tanpa satu baris log pun. BE/trailing yang
    # sudah armed lupa bahwa mereka armed, dan mesin exit lama di
    # execution.py yang mengambil alih — itulah asal label bergaya
    # "TRAILING STOP (peak=0,36%)" yang exit di peak 0,35–0,40%, sementara
    # ambang ASYM_GUARD sendiri 4%.
    #
    # Terverifikasi pada 8 posisi hidup: asym_initial_sl=None di semuanya,
    # padahal tag_position() menulisnya saat entry.
    #
    # Ini bentuk kegagalan senyap yang sama seperti sebelum-sebelumnya:
    # SISTEM MENCATAT STATUS, BUKAN KENYATAAN. Config bilang
    # ASYM_GUARD_ENABLED=1, kenyataannya ia tidak memegang apa pun setelah
    # restart pertama.
    #
    # None (bukan 0.0/"") dipakai untuk field yang memang belum pernah
    # diisi, supaya "tidak direkam" tetap bisa dibedakan dari "bernilai 0".
    _asym_sl = float(getattr(pos, "asym_initial_sl", 0) or 0)
    _asym_floor = float(getattr(pos, "asym_trail_floor", 0) or 0)
    _asym_cat = float(getattr(pos, "asym_catastrophe_sl", 0) or 0)
    rec["exit_stack"] = str(getattr(pos, "exit_stack", "") or "")
    rec["asym_initial_sl"] = _asym_sl if _asym_sl > 0 else None
    rec["asym_be_armed"] = bool(getattr(pos, "asym_be_armed", False))
    rec["asym_trail_armed"] = bool(getattr(pos, "asym_trail_armed", False))
    rec["asym_trail_floor"] = _asym_floor if _asym_floor > 0 else None
    rec["asym_catastrophe_sl"] = _asym_cat if _asym_cat > 0 else None
    rec["asym_source_strategy"] = str(getattr(pos, "asym_source_strategy", "") or "")
    rec["mfe_pct"] = float(getattr(pos, "mfe_pct", 0.0) or 0.0)
    # Keadaan exit Python (tangga keluar, gaya, puncak trailing, biaya masuk porsi sisa) dulu tidak disimpan:
    # tiap restart tangga kembali ke 0 sehingga posisi menjual tahap 1 (30%) lagi (ONDO 18 Okt 21:31 & 21:33),
    # gaya diganti gaya pair saat ini, dan biaya masuk sisa posisi hilang dari pnl. None = tidak pernah diisi.
    for _k in POSISI_KEADAAN_EXIT:
        _v = getattr(pos, _k, None)
        rec[_k] = _v if isinstance(_v, (int, float, str, bool)) and _v != "" else None
    return rec


def atomic_write_position_file(
    path: str,
    records: list,
    *,
    expect_live_file: bool = True,
    log_tag: str = "[PERSISTENCE]",
) -> bool:
    """
    Atomically write a positions JSON array: temp → flush → fsync →
    re-read validate → os.replace.
    """
    _ensure_data_dir()
    validator = (
        validate_records_for_live_file if expect_live_file else validate_records_for_paper_file
    )
    ok, err = validator(records)
    if not ok:
        log.error(
            "%s snapshot validation failed before write — %s — preserving previous state",
            log_tag,
            err,
        )
        return False

    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".positions_", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1  # ownership transferred to file object
            json.dump(records, f, indent=2, default=str)
            f.flush()
            os.fsync(f.fileno())

        with open(tmp_path, encoding="utf-8") as rf:
            replay = json.load(rf)
        ok2, err2 = validator(replay)
        if not ok2:
            log.error(
                "%s post-write replay validation failed — %s — preserving previous state",
                log_tag,
                err2,
            )
            try:
                os.remove(tmp_path)
            except OSError:
                if fd >= 0:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                pass
            return False

        os.replace(tmp_path, path)
        log.info(
            "%s atomic snapshot committed | path=%s positions=%d",
            log_tag,
            path,
            len(replay),
        )
        log.info("%s snapshot validated successfully | positions=%d", log_tag, len(replay))
        return True
    except Exception as e:
        log.error("%s atomic snapshot failed: %s", log_tag, e, exc_info=True)
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        return False


def atomic_write_live_positions(
    records: list,
    *,
    path: Optional[str] = None,
    log_tag: str = "[PERSISTENCE]",
) -> bool:
    """Write ``live_positions.json`` (live rows only)."""
    target = path or LIVE_POSITIONS_FILE
    ok = atomic_write_position_file(
        target, records, expect_live_file=True, log_tag=log_tag
    )
    if ok:
        _write_live_positions_checksum_and_shadow(target)
    return ok


def load_paper_positions_json(path: str | None = None) -> list[dict]:
    target = os.path.abspath(path or PAPER_POSITIONS_FILE)
    if not os.path.isfile(target):
        return []
    try:
        with open(target, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, list):
            return []
        rows = [normalize_position_record(r) for r in raw if isinstance(r, dict)]
        merged, notes = merge_duplicate_position_records(rows)
        if notes:
            log.warning(
                "[PAPER POSITIONS] merged duplicate rows on load: %s",
                ", ".join(notes),
            )
        return merged
    except (OSError, json.JSONDecodeError) as e:
        log.warning("[PAPER POSITIONS] load failed: %s", e)
        return []


def atomic_write_paper_positions(records: list, *, log_tag: str = "[PAPER PERSISTENCE]") -> bool:
    return atomic_write_position_file(
        PAPER_POSITIONS_FILE,
        records,
        expect_live_file=False,
        log_tag=log_tag,
    )


def persist_paper_positions_from_engine(
    open_positions: list,
    *,
    log_tag: str = "[PAPER PERSISTENCE]",
) -> bool:
    """Full session snapshot of paper positions for crash/restart recovery."""
    rows: list[dict] = []
    for raw in open_positions or []:
        try:
            from execution import _unwrap_position

            pos = _unwrap_position(raw) or raw
            pt = str(getattr(pos, "position_type", "paper") or "paper").lower()
            if pt != "paper" and not getattr(pos, "is_paper", False):
                continue
            rec = position_to_snapshot_record(pos, file_mode="paper")
            if float(rec.get("entry_price") or 0) <= 0 or float(rec.get("qty") or 0) <= 0:
                continue
            rows.append(rec)
        except Exception as e:
            log.debug("%s skip paper row: %s", log_tag, e)
    return atomic_write_paper_positions(rows, log_tag=log_tag)


def persist_open_positions_from_engine(open_positions: list, *, log_tag: str = "[PERSISTENCE]") -> bool:
    """Full session snapshot from engine.open_positions (Position objects)."""
    rows: list[dict] = []
    for raw in open_positions or []:
        try:
            from execution import _unwrap_position

            pos = _unwrap_position(raw) or raw
            if getattr(pos, "position_type", "live") != "live":
                continue
            if getattr(pos, "is_paper", False):
                continue
            rec = position_to_snapshot_record(pos)
            if float(rec.get("entry_price") or 0) <= 0 or float(rec.get("qty") or 0) <= 0:
                log.error(
                    "%s skip serializing invalid in-memory position %s",
                    log_tag,
                    rec.get("pair"),
                )
                continue
            rows.append(rec)
        except Exception as e:
            log.debug("%s skip row: %s", log_tag, e)
    ok = atomic_write_live_positions(rows, log_tag=log_tag)
    if ok:
        try:
            from core.persistence.position_state_store import (
                enrich_row_for_extended_store,
                write_snapshot_from_rows,
            )

            ext = [enrich_row_for_extended_store(dict(r)) for r in rows]
            write_snapshot_from_rows(ext)
        except Exception as e:
            log.debug("%s position_runtime_state mirror skipped: %s", log_tag, e)
    return ok


def live_positions_checksum_path(path: str) -> str:
    return os.path.abspath(path) + ".sha256"


def live_positions_shadow_path(path: str) -> str:
    return os.path.abspath(path) + ".shadow.json"


def _write_live_positions_checksum_and_shadow(target: str) -> None:
    """Best-effort checksum + shadow copy after a successful live_positions commit."""
    try:
        ap = os.path.abspath(target)
        if os.path.basename(ap) != "live_positions.json":
            return
        if not os.path.isfile(ap):
            return
        with open(ap, "rb") as rf:
            blob = rf.read()
        digest = hashlib.sha256(blob).hexdigest()
        with open(live_positions_checksum_path(ap), "w", encoding="utf-8") as wf:
            wf.write(digest + "\n")
        shutil.copy2(ap, live_positions_shadow_path(ap))
    except OSError as e:
        log.debug("[PERSISTENCE] checksum/shadow mirror skipped: %s", e)


def verify_live_positions_checksum(path: str) -> bool:
    """True if missing checksum file (legacy) or digest matches committed file."""
    ap = os.path.abspath(path)
    hp = live_positions_checksum_path(ap)
    if not os.path.isfile(hp):
        return True
    if not os.path.isfile(ap):
        return False
    try:
        with open(hp, encoding="utf-8") as hf:
            expected = (hf.read() or "").strip().split()[0]
        with open(ap, "rb") as rf:
            got = hashlib.sha256(rf.read()).hexdigest()
        return bool(expected) and expected == got
    except OSError:
        return False


def load_live_positions_json_with_fallback(path: Optional[str] = None) -> tuple[list[dict], str]:
    """
    Load live_positions.json; on checksum failure prefer shadow copy.

    Returns (rows, source_tag).
    """
    p = path or LIVE_POSITIONS_FILE
    rows = load_live_positions_json(p)
    if verify_live_positions_checksum(p):
        return rows, "primary_ok"
    if not os.path.isfile(p):
        return [], "missing"
    log.critical(
        "[PERSISTENCE] live_positions.json checksum mismatch — possible partial write; "
        "attempting shadow fallback"
    )
    sp = live_positions_shadow_path(p)
    if os.path.isfile(sp):
        shadow_rows = load_live_positions_json(sp)
        if shadow_rows:
            log.warning("[PERSISTENCE] loaded %d row(s) from shadow copy", len(shadow_rows))
            return shadow_rows, "shadow_fallback"
    log.error("[PERSISTENCE] shadow missing or empty — using primary JSON despite checksum failure")
    return rows, "primary_checksum_fail"


def load_live_positions_json(path: Optional[str] = None) -> list[dict]:
    """Load and normalize records (does not validate strip-only)."""
    p = path or LIVE_POSITIONS_FILE
    if not os.path.exists(p):
        return []
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            return []
        return [normalize_position_record(r) for r in data if isinstance(r, dict)]
    except Exception as e:
        log.error("[PERSISTENCE] load failed %s: %s", p, e)
        return []
