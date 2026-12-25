"""
Lose Lesson Engine — learn from every loss (live + shadow) to avoid repeated pitfalls.

Persists to ``data/ml/lose_lessons.jsonl`` and ``data/ml/lose_playbook.json``.
Cross-pair penalties apply via memory refinement and shadow confidence (no gate bypass).
"""

from __future__ import annotations

import logging
import os
import time
import uuid
from typing import Any

import config
from core.ml import trade_lesson_shared as tls

log = logging.getLogger(__name__)

_ML_DIR = os.path.join(tls._REPO, "data", "ml")
_LESSONS_PATH = os.path.join(_ML_DIR, "lose_lessons.jsonl")
_PLAYBOOK_PATH = os.path.join(_ML_DIR, "lose_playbook.json")

_PLAYBOOK_CACHE: dict[str, Any] | None = None
_PLAYBOOK_MTIME: float = 0.0
_DEDUP_KEYS: set[str] = set()
_DEDUP_LOADED = False
_MAX_LINES = int(getattr(config, "LOSE_LESSON_MAX_JSONL_LINES", 5000) or 5000)


def _enabled() -> bool:
    return bool(getattr(config, "LOSE_LESSON_ENABLED", True))


def attribute_loss_drivers(
    ctx: dict[str, Any], *, entry: dict[str, Any]
) -> tuple[list[str], list[str], str]:
    """Why this trade likely lost — pitfalls reusable on other pairs."""
    drivers: list[str] = []
    tags: list[str] = []

    regime = tls.bucket_regime(str(ctx.get("regime") or ""))
    setup = tls.infer_setup_type(ctx)
    btc = str(ctx.get("btc_bias") or "neutral").lower()
    if btc not in ("bullish", "bearish", "neutral"):
        btc = "neutral"

    tags.extend([f"regime:{regime}", f"setup:{setup}", f"btc:{btc}"])

    exit_r = str(ctx.get("exit_reason") or "").lower()
    hold_min = tls.f_num(ctx.get("hold_minutes"))
    if hold_min <= 0 and tls.f_num(ctx.get("hold_s")) > 0:
        hold_min = tls.f_num(ctx.get("hold_s")) / 60.0

    mfe = tls.f_num(ctx.get("mfe_pct"))
    mae = tls.f_num(ctx.get("mae_pct"))
    ret_pct = (
        tls.f_num(ctx.get("pnl_pct")) / 100.0
        if abs(tls.f_num(ctx.get("pnl_pct"))) > 0.5
        else tls.f_num(ctx.get("return_pct"))
    )

    cont = tls.f_num(entry.get("continuation_score"))
    pred = tls.f_num(entry.get("predictive_confidence"))
    trap = tls.f_num(entry.get("trap_probability"))
    exec_q = tls.f_num(entry.get("execution_quality"))

    if "sl" in exit_r or "stop" in exit_r:
        drivers.append("stopped_out")
        tags.append("exit:stop")
    if hold_min > 0 and hold_min < 30:
        drivers.append("premature_stop")
        tags.append("hold:very_short")
    elif hold_min >= 180 and ret_pct < -0.01:
        drivers.append("slow_bleed_hold")
        tags.append("hold:slow_bleed")

    if mae > 0 and (mfe <= 0 or mae >= mfe * 1.35):
        drivers.append("adverse_price_path")
        tags.append("path:adverse")
    if trap >= 0.55:
        drivers.append("high_trap_entry")
        tags.append("trap:high")
    elif trap >= 0.42:
        drivers.append("elevated_trap_entry")
        tags.append("trap:elevated")

    if cont < 0.38:
        drivers.append("weak_continuation")
        tags.append("driver:weak_continuation")
    elif cont < 0.50 and setup == "continuation":
        drivers.append("false_continuation")
        tags.append("pitfall:false_continuation")

    if pred < 0.42:
        drivers.append("low_predictive_edge")
        tags.append("driver:low_predictive")
    elif pred >= 0.62 and ret_pct < 0:
        drivers.append("overconfident_entry")
        tags.append("pitfall:overconfidence")

    if exec_q < 0.42:
        drivers.append("poor_execution_quality")
        tags.append("driver:poor_execution")

    if entry.get("greenlight_pass") and ret_pct < 0:
        drivers.append("greenlight_false_positive")
        tags.append("pitfall:greenlight_fp")

    if regime == "chop" and setup == "continuation":
        drivers.append("chop_continuation_trap")
        tags.append("pitfall:chop_continuation")

    if regime == "volatile" and trap >= 0.4:
        drivers.append("volatile_trap_combo")
        tags.append("pitfall:volatile_trap")

    if cont >= 0.72 and ret_pct < -0.015:
        drivers.append("overextended_entry")
        tags.append("pitfall:overextension")

    peak_pct = tls.f_num(ctx.get("max_profit_pct") or ctx.get("mfe_pct") or ctx.get("peak_profit_pct"))
    if peak_pct > 1.0:
        peak_pct = peak_pct / 100.0
    sf = str(ctx.get("system_failure_reason") or "")
    if sf in ("peak_giveback", "peak_giveback_unrecorded") or (
        peak_pct >= 0.005 and ret_pct < -0.003
    ):
        drivers.insert(0, "peak_giveback")
        tags.insert(0, "pitfall:peak_giveback")
        tags.append(f"pair:{str(ctx.get('pair') or '?')}")

    if btc == "bearish" and setup == "continuation" and ret_pct < 0:
        drivers.append("bearish_continuation_fail")
        tags.append("pitfall:bear_continuation")

    policy = str(ctx.get("policy_id") or ctx.get("policy") or "")
    if policy:
        tags.append(f"policy:{policy[:32]}")

    if not drivers:
        drivers.append("loss_without_clear_single_driver")
        tags.append("pitfall:uncategorized")

    seen: set[str] = set()
    drivers_u = [d for d in drivers if not (d in seen or seen.add(d))]  # type: ignore
    seen_t: set[str] = set()
    tags_u = [t for t in tags if not (t in seen_t or seen_t.add(t))]  # type: ignore

    pair = str(ctx.get("pair") or "?")
    summary = (
        f"{pair} loss: "
        + ", ".join(drivers_u[:3])
        + f" | {regime}/{setup} | ret={ret_pct * 100:.2f}%"
    )
    return drivers_u, tags_u, summary


def build_lesson_from_close(
    raw: dict[str, Any],
    *,
    source: str,
    feature_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if not _enabled():
        return None
    merged = dict(raw)
    if isinstance(feature_payload, dict):
        merged["feature_payload"] = feature_payload
        for k, v in feature_payload.items():
            if k not in merged or merged[k] in (None, "", 0, 0.0):
                merged[k] = v

    pnl = tls.f_num(merged.get("pnl_quote"))
    if not tls.row_matches_outcome(merged, "loss"):
        if pnl >= 0:
            return None

    entry = tls.extract_entry_context(merged)
    drivers, tags, summary = attribute_loss_drivers(merged, entry=entry)

    hold_min = tls.f_num(merged.get("hold_minutes"))
    if hold_min <= 0:
        hold_min = tls.f_num(merged.get("hold_s")) / 60.0

    ret_pct = tls.f_num(merged.get("return_pct"))
    if ret_pct == 0.0:
        ret_pct = tls.f_num(merged.get("pnl_pct")) / 100.0

    conf = tls.clamp(
        0.38
        + 0.14 * min(1.0, len(drivers) / 4.0)
        + 0.12 * min(1.0, tls.f_num(entry.get("trap_probability")))
        + 0.10 * max(0.0, 0.55 - tls.f_num(entry.get("continuation_score")))
        + 0.08 * max(0.0, 0.50 - tls.f_num(entry.get("predictive_confidence")))
    )

    return {
        "lesson_id": uuid.uuid4().hex[:16],
        "ts": time.time(),
        "source": source if source in ("live", "shadow", "exit_giveback") else "live",
        "pair": str(merged.get("pair") or ""),
        "policy_id": str(merged.get("policy_id") or merged.get("policy") or ""),
        "strategy": str(merged.get("strategy") or merged.get("entry_type") or ""),
        "regime": str(merged.get("regime") or "UNKNOWN"),
        "btc_bias": str(merged.get("btc_bias") or "neutral"),
        "setup_type": tls.infer_setup_type(merged),
        "exit_reason": str(merged.get("exit_reason") or ""),
        "return_pct": round(ret_pct, 5),
        "pnl_quote": round(pnl, 2),
        "hold_minutes": round(hold_min, 2),
        "mfe_pct": round(tls.f_num(merged.get("mfe_pct") or merged.get("max_profit_pct")), 4),
        "mae_pct": round(tls.f_num(merged.get("mae_pct")), 4),
        "r_multiple": round(tls.f_num(merged.get("r_multiple")), 3),
        "entry_context": entry,
        "loss_drivers": drivers,
        "transferable_tags": tags,
        "pattern_key": tls.pattern_key(tags),
        "lesson_confidence": round(conf, 4),
        "lesson_summary": summary,
        "canonical_trade_id": str(merged.get("canonical_trade_id") or merged.get("trade_id") or ""),
    }


def reset_dedup_cache() -> None:
    global _DEDUP_LOADED
    _DEDUP_KEYS.clear()
    _DEDUP_LOADED = False


def _ensure_dedup_loaded() -> None:
    global _DEDUP_LOADED
    if _DEDUP_LOADED:
        return
    for row in tls.iter_lessons_file(path=_LESSONS_PATH):
        _DEDUP_KEYS.add(tls.lesson_dedup_key(row, prefix="lose"))
    _DEDUP_LOADED = True


def load_playbook(*, max_age_s: float = 120.0) -> dict[str, Any]:
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    now = time.time()
    if _PLAYBOOK_CACHE is not None and (now - _PLAYBOOK_MTIME) < max_age_s:
        return _PLAYBOOK_CACHE
    if os.path.isfile(_PLAYBOOK_PATH):
        try:
            import json

            with open(_PLAYBOOK_PATH, encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                _PLAYBOOK_CACHE = raw
                _PLAYBOOK_MTIME = now
                return raw
        except Exception:
            log.warning("[LOSE_LESSON] playbook read failed", exc_info=True)
    empty = {"version": 1, "updated_at": 0.0, "lesson_count": 0, "patterns": {}}
    _PLAYBOOK_CACHE = empty
    _PLAYBOOK_MTIME = now
    return empty


def _update_playbook(lesson: dict[str, Any]) -> None:
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    pb = load_playbook(max_age_s=0.0)
    tls.update_playbook_bucket(pb, lesson, driver_field="loss_drivers")
    tls.atomic_write_json(_PLAYBOOK_PATH, pb)
    _PLAYBOOK_CACHE = pb
    _PLAYBOOK_MTIME = pb["updated_at"]


def _persist_lesson(
    lesson: dict[str, Any],
    *,
    update_playbook: bool = True,
    check_duplicate: bool = True,
) -> bool:
    if check_duplicate:
        _ensure_dedup_loaded()
        dk = tls.lesson_dedup_key(lesson, prefix="lose")
        if dk in _DEDUP_KEYS:
            return False
        _DEDUP_KEYS.add(dk)
    tls.append_lesson_line(lesson, path=_LESSONS_PATH, max_lines=_MAX_LINES)
    if update_playbook:
        _update_playbook(lesson)
    return True


def ingest_exit_giveback_lesson(
    raw: dict[str, Any],
    *,
    feature_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """
    Exit-only lesson for peak→SL givebacks (excluded from strategy learning).
    Feeds lose playbook with pitfall:peak_giveback without poisoning entry lessons.
    """
    merged = dict(raw)
    ep = tls.f_num(merged.get("entry_price"))
    xp = tls.f_num(merged.get("exit_price"))
    q = tls.f_num(merged.get("qty") or merged.get("quantity"))
    pnl = tls.f_num(
        merged.get("realized_pnl_quote")
        or merged.get("pnl_quote")
        or merged.get("pnl_idr")
    )
    if abs(pnl) < 1e-9 and ep > 0 and xp > 0 and q > 0:
        pnl = (xp - ep) * q
        merged["pnl_quote"] = round(pnl, 4)
    if ep > 0 and q > 0 and abs(pnl) > 1e-9:
        merged["pnl_pct"] = round((pnl / (ep * q)) * 100.0, 4)
    merged.setdefault("system_failure_reason", "peak_giveback")
    merged["result"] = "loss"
    return ingest_lose_lesson(
        merged,
        source="exit_giveback",
        feature_payload=feature_payload,
        update_playbook=True,
        check_duplicate=True,
    )


def ingest_lose_lesson(
    raw: dict[str, Any],
    *,
    source: str,
    feature_payload: dict[str, Any] | None = None,
    update_playbook: bool = True,
    check_duplicate: bool = True,
) -> dict[str, Any] | None:
    try:
        lesson = build_lesson_from_close(raw, source=source, feature_payload=feature_payload)
        if not lesson:
            return None
        if not _persist_lesson(
            lesson,
            update_playbook=update_playbook,
            check_duplicate=check_duplicate,
        ):
            return None
        log.info(
            "[LOSE_LESSON] %s %s | drivers=%s | pattern=%s",
            lesson["source"],
            lesson["pair"],
            ",".join((lesson.get("loss_drivers") or [])[:4]),
            str(lesson.get("pattern_key", ""))[:80],
        )
        return lesson
    except Exception:
        log.debug("[LOSE_LESSON] ingest failed", exc_info=True)
        return None


def read_recent_lessons(n: int = 40) -> list[dict[str, Any]]:
    rows = tls.iter_lessons_file(path=_LESSONS_PATH, max_rows=max(1, n))
    return list(reversed(rows))


def rebuild_playbook_from_lessons() -> dict[str, Any]:
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    lessons = tls.iter_lessons_file(path=_LESSONS_PATH)
    pb: dict[str, Any] = {"version": 1, "updated_at": time.time(), "lesson_count": 0, "patterns": {}}
    tls.atomic_write_json(_PLAYBOOK_PATH, pb)
    _PLAYBOOK_CACHE = pb
    for lesson in lessons:
        if isinstance(lesson, dict) and tls.f_num(lesson.get("pnl_quote")) < 0:
            tls.update_playbook_bucket(pb, lesson, driver_field="loss_drivers")
    tls.atomic_write_json(_PLAYBOOK_PATH, pb)
    _PLAYBOOK_CACHE = pb
    _PLAYBOOK_MTIME = pb["updated_at"]
    return {
        "lessons_read": len(lessons),
        "pattern_count": len(pb.get("patterns") or {}),
        "lesson_count": int(pb.get("lesson_count") or 0),
    }


def backfill_lose_lessons(
    *,
    max_live: int = 5000,
    max_shadow_ledger: int = 20000,
    include_live: bool = True,
    include_shadow_store: bool = True,
    include_shadow_ledger: bool = True,
    rebuild_playbook: bool = False,
) -> dict[str, Any]:
    if not _enabled():
        return {"ok": False, "reason": "LOSE_LESSON_ENABLED=0"}

    reset_dedup_cache()
    _ensure_dedup_loaded()

    stats: dict[str, Any] = {
        "ok": True,
        "live_scanned": 0,
        "shadow_store_scanned": 0,
        "shadow_ledger_scanned": 0,
        "ingested": 0,
        "skipped_duplicate": 0,
        "skipped_not_loss": 0,
        "rebuild_playbook": rebuild_playbook,
    }

    def _batch(rows: list[dict[str, Any]], *, source: str) -> None:
        for raw in rows:
            if not tls.row_matches_outcome(raw, "loss"):
                stats["skipped_not_loss"] += 1
                continue
            lesson = build_lesson_from_close(raw, source=source)
            if not lesson:
                stats["skipped_not_loss"] += 1
                continue
            if _persist_lesson(lesson, update_playbook=not rebuild_playbook):
                stats["ingested"] += 1
            else:
                stats["skipped_duplicate"] += 1

    if include_live:
        live_rows = tls.iter_live_candidates(max_rows=max_live, outcome="loss")
        stats["live_scanned"] = len(live_rows)
        _batch(live_rows, source="live")

    if include_shadow_store:
        sh = tls.iter_shadow_store_candidates(outcome="loss")
        stats["shadow_store_scanned"] = len(sh)
        _batch(sh, source="shadow")

    if include_shadow_ledger:
        led = tls.iter_shadow_ledger_candidates(max_rows=max_shadow_ledger, outcome="loss")
        stats["shadow_ledger_scanned"] = len(led)
        _batch(led, source="shadow")

    if rebuild_playbook:
        stats["playbook_rebuild"] = rebuild_playbook_from_lessons()

    stats["lessons_on_disk"] = len(tls.iter_lessons_file(path=_LESSONS_PATH))
    stats["finished_at"] = time.time()
    log.info("[LOSE_LESSON] backfill done %s", stats)
    return stats


def evaluate_lose_playbook_match(
    *,
    pair: str = "",
    regime: str = "",
    setup_type: str = "continuation",
    btc_bias: str = "neutral",
    entry_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Cross-pair penalty when context matches known loss pitfalls."""
    if not _enabled():
        return {
            "match_score": 0.0,
            "penalty": 0.0,
            "adjustment": 0.0,
            "reasons": [],
            "pattern_hits": 0,
        }

    ctx = dict(entry_context or {})
    probe = {
        "regime": regime,
        "btc_bias": btc_bias,
        "continuation_quality": tls.f_num(ctx.get("continuation_score")),
        "predictive_score": tls.f_num(ctx.get("predictive_confidence")),
        "trap_probability": tls.f_num(ctx.get("trap_probability")),
        "greenlight_pass": bool(ctx.get("greenlight_pass")),
        "return_pct": -0.02,
    }
    _, tags, _ = attribute_loss_drivers(probe, entry=tls.extract_entry_context(probe))
    key = tls.pattern_key(tags)

    pb = load_playbook()
    patterns = pb.get("patterns") if isinstance(pb.get("patterns"), dict) else {}
    bucket = patterns.get(key) if isinstance(patterns.get(key), dict) else None

    min_n = int(getattr(config, "LOSE_LESSON_MIN_PATTERN_SAMPLES", 3) or 3)
    cap = float(getattr(config, "LOSE_LESSON_MAX_PENALTY_ADJ", 0.07) or 0.07)

    if not bucket or int(bucket.get("n") or 0) < min_n:
        return {
            "match_score": 0.0,
            "penalty": 0.0,
            "adjustment": 0.0,
            "reasons": [],
            "pattern_hits": 0,
        }

    n = int(bucket.get("n") or 0)
    avg_ret = tls.f_num(bucket.get("avg_return_pct"))
    pairs_seen = bucket.get("pairs_seen") if isinstance(bucket.get("pairs_seen"), list) else []
    cross_pair = pair and pair not in pairs_seen

    match_score = tls.clamp(0.42 + 0.09 * min(n, 12) + 0.14 * min(1.0, abs(avg_ret) * 30.0))
    if cross_pair:
        match_score = min(1.0, match_score + 0.07)

    penalty = min(cap, 0.014 * min(n, 10) + 0.025 * min(1.0, abs(avg_ret) * 25.0))
    if cross_pair:
        penalty = min(cap, penalty + 0.012)

    reasons = [
        f"lose_playbook:{key[:60]}",
        f"samples={n}",
        f"avg_ret={avg_ret:.3f}",
    ]
    if cross_pair:
        reasons.append("cross_pair_pitfall")

    return {
        "match_score": round(match_score, 4),
        "penalty": round(penalty, 4),
        "adjustment": round(-penalty, 4),
        "reasons": reasons,
        "pattern_hits": n,
        "pattern_key": key,
    }


def dashboard_snapshot() -> dict[str, Any]:
    pb = load_playbook()
    patterns = pb.get("patterns") if isinstance(pb.get("patterns"), dict) else {}
    top = sorted(
        patterns.items(),
        key=lambda kv: int((kv[1] or {}).get("n") or 0),
        reverse=True,
    )[:8]
    return {
        "enabled": _enabled(),
        "lesson_count": int(pb.get("lesson_count") or 0),
        "pattern_count": len(patterns),
        "updated_at": pb.get("updated_at"),
        "top_patterns": [
            {
                "key": k[:72],
                "n": int((v or {}).get("n") or 0),
                "avg_return_pct": (v or {}).get("avg_return_pct"),
                "pairs": len((v or {}).get("pairs_seen") or []),
            }
            for k, v in top
        ],
        "lessons_path": _LESSONS_PATH,
        "playbook_path": _PLAYBOOK_PATH,
    }
