"""
Win Lesson Engine — structured learning from every winning trade (live + shadow).

Persists lessons to ``data/ml/win_lessons.jsonl`` and aggregates transferable
patterns in ``data/ml/win_playbook.json`` for cross-pair / cross-opportunity reuse.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
import uuid
from typing import Any

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_ML_DIR = os.path.join(_REPO, "data", "ml")
_LESSONS_PATH = os.path.join(_ML_DIR, "win_lessons.jsonl")
_PLAYBOOK_PATH = os.path.join(_ML_DIR, "win_playbook.json")

_PLAYBOOK_CACHE: dict[str, Any] | None = None
_PLAYBOOK_MTIME: float = 0.0
_DEDUP_KEYS: set[str] = set()
_DEDUP_LOADED = False
_MAX_LESSONS_FILE = int(getattr(config, "WIN_LESSON_MAX_JSONL_LINES", 5000) or 5000)
_MAX_PATTERN_PAIRS = 24
_TRADES_JSONL = os.path.join(_REPO, "data", "trades.jsonl")
_SHADOW_LEDGER = os.path.join(_REPO, "data", "ml", "shadow_trades.jsonl")


def _f(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _enabled() -> bool:
    return bool(getattr(config, "WIN_LESSON_ENABLED", True))


def _infer_setup_type(ctx: dict[str, Any]) -> str:
    strat = str(ctx.get("strategy") or ctx.get("entry_type") or "").upper()
    cq = _f(ctx.get("continuation_quality") or ctx.get("continuation_score"))
    if "BREAK" in strat:
        return "breakout"
    if "MEAN" in strat:
        return "mean_reversion"
    if cq >= 0.55:
        return "continuation"
    if cq >= 0.35:
        return "pullback"
    if _f(ctx.get("vol_ratio")) >= 1.4:
        return "volatility_expansion"
    return "continuation"


def _bucket_regime(regime: str) -> str:
    r = str(regime or "UNKNOWN").upper()
    if "VOLAT" in r:
        return "volatile"
    if "TREND" in r:
        return "trending"
    if "SIDE" in r or "CHOP" in r:
        return "chop"
    return r.lower() or "unknown"


def _extract_entry_context(raw: dict[str, Any]) -> dict[str, Any]:
    fp = raw.get("feature_payload")
    if not isinstance(fp, dict):
        fp = {}
    dt = raw.get("decision_trace")
    if not isinstance(dt, dict):
        dt = fp.get("decision_trace") if isinstance(fp.get("decision_trace"), dict) else {}
    pre = raw.get("predictive_pre")
    if not isinstance(pre, dict):
        pre = fp.get("predictive_pre") if isinstance(fp.get("predictive_pre"), dict) else {}
    sm = raw.get("shadow_mce")
    if not isinstance(sm, dict):
        sm = fp.get("shadow_mce") if isinstance(fp.get("shadow_mce"), dict) else {}

    cont = _f(
        raw.get("continuation_quality")
        or raw.get("continuation_score")
        or sm.get("shadow_continuation_score")
        or sm.get("continuation_score")
    )
    pred = _f(
        raw.get("predictive_score")
        or raw.get("predictive_confidence")
        or pre.get("predictive_confidence")
        or pre.get("combined_entry_confidence")
    )
    trap = _f(
        raw.get("trap_probability")
        or dt.get("trap_probability")
        or pre.get("trap_probability")
    )
    exec_q = _f(
        raw.get("execution_quality")
        or dt.get("execution_quality")
        or pre.get("execution_quality_prediction")
    )
    mce_state = str(
        raw.get("momentum_state")
        or raw.get("mce_state")
        or sm.get("momentum_state")
        or ""
    )
    return {
        "predictive_confidence": round(pred, 4),
        "continuation_score": round(cont, 4),
        "trap_probability": round(trap, 4),
        "execution_quality": round(exec_q, 4),
        "momentum_state": mce_state,
        "ml_confidence": round(_f(raw.get("ml_confidence")), 4),
        "final_score": round(_f(raw.get("final_score") or raw.get("signal_score")), 4),
        "market_score": round(_f(raw.get("market_score")), 4),
        "greenlight_pass": bool(raw.get("greenlight_pass")),
        "edge": round(_f(raw.get("edge")), 4),
        "grade": str(raw.get("grade") or ""),
        "entry_type": str(raw.get("entry_type") or "STRICT").upper(),
        "policy_entry_reason": str(raw.get("policy_entry_reason") or raw.get("exploration_reason") or ""),
    }


def attribute_win_drivers(ctx: dict[str, Any], *, entry: dict[str, Any]) -> tuple[list[str], list[str], str]:
    """
    Heuristic attribution: why this trade likely won.
    Returns (win_drivers, transferable_tags, one_line_summary).
    """
    drivers: list[str] = []
    tags: list[str] = []

    regime = _bucket_regime(str(ctx.get("regime") or ""))
    setup = _infer_setup_type(ctx)
    btc = str(ctx.get("btc_bias") or "neutral").lower()
    if btc not in ("bullish", "bearish", "neutral"):
        btc = "neutral"

    tags.append(f"regime:{regime}")
    tags.append(f"setup:{setup}")
    tags.append(f"btc:{btc}")

    exit_r = str(ctx.get("exit_reason") or "").lower()
    hold_min = _f(ctx.get("hold_minutes"))
    if hold_min <= 0 and _f(ctx.get("hold_s")) > 0:
        hold_min = _f(ctx.get("hold_s")) / 60.0

    mfe = _f(ctx.get("mfe_pct"))
    mae = _f(ctx.get("mae_pct"))
    ret_pct = _f(ctx.get("pnl_pct")) / 100.0 if abs(_f(ctx.get("pnl_pct"))) > 0.5 else _f(ctx.get("return_pct"))
    r_mult = _f(ctx.get("r_multiple"))

    cont = _f(entry.get("continuation_score"))
    pred = _f(entry.get("predictive_confidence"))
    trap = _f(entry.get("trap_probability"))
    exec_q = _f(entry.get("execution_quality"))

    if "tp" in exit_r or "take" in exit_r:
        drivers.append("target_hit")
        tags.append("exit:target")
    elif "trail" in exit_r:
        drivers.append("trail_captured_trend")
        tags.append("exit:trail")
    elif hold_min > 0 and hold_min < 45:
        drivers.append("quick_momentum")
        tags.append("hold:short")
    elif hold_min >= 120:
        drivers.append("patient_trend_hold")
        tags.append("hold:long")

    if mfe > 0 and (mae <= 0 or mfe >= mae * 1.35):
        drivers.append("favorable_price_path")
        tags.append("path:favorable")
    if mae > 0 and mae < max(0.008, mfe * 0.45):
        drivers.append("low_drawdown_entry")
        tags.append("path:low_mae")

    if cont >= 0.58:
        drivers.append("strong_continuation")
        tags.append("driver:strong_continuation")
    elif cont >= 0.42:
        drivers.append("moderate_continuation")
        tags.append("driver:moderate_continuation")

    if pred >= 0.62:
        drivers.append("high_predictive_edge")
        tags.append("driver:high_predictive")
    elif pred >= 0.50:
        drivers.append("adequate_predictive_edge")
        tags.append("driver:adequate_predictive")

    if trap <= 0.35:
        drivers.append("low_trap_risk")
        tags.append("driver:low_trap")
    elif trap <= 0.50:
        drivers.append("acceptable_trap_level")
        tags.append("driver:acceptable_trap")

    if exec_q >= 0.58:
        drivers.append("good_execution_quality")
        tags.append("driver:good_execution")

    if entry.get("greenlight_pass"):
        drivers.append("greenlight_confirmed")
        tags.append("gate:greenlight")

    if r_mult >= 1.2:
        drivers.append("strong_r_multiple")
        tags.append("outcome:high_r")

    if ret_pct >= 0.025:
        drivers.append("meaningful_return")
        tags.append("outcome:strong_return")

    policy = str(ctx.get("policy_id") or ctx.get("policy") or "")
    if policy:
        tags.append(f"policy:{policy[:32]}")

    if regime == "trending" and setup == "continuation":
        drivers.append("trend_continuation_alignment")
        tags.append("template:trend_continuation")

    if not drivers:
        drivers.append("win_without_clear_single_driver")
        tags.append("driver:uncategorized")

    # Dedupe preserving order
    seen: set[str] = set()
    drivers_u: list[str] = []
    for d in drivers:
        if d not in seen:
            seen.add(d)
            drivers_u.append(d)
    seen_t: set[str] = set()
    tags_u: list[str] = []
    for t in tags:
        if t not in seen_t:
            seen_t.add(t)
            tags_u.append(t)

    pair = str(ctx.get("pair") or "?")
    top = drivers_u[:3]
    summary = (
        f"{pair} win: "
        + ", ".join(top)
        + f" | {regime}/{setup} | ret={ret_pct * 100:.2f}%"
    )
    return drivers_u, tags_u, summary


def _pattern_key(tags: list[str]) -> str:
    core = [t for t in tags if t.startswith(("regime:", "setup:", "btc:", "driver:", "gate:", "template:"))]
    if not core:
        core = tags[:6]
    return "|".join(sorted(set(core)))


def _atomic_write_json(path: str, obj: dict[str, Any]) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".wlp_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(obj, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        raise


def _append_lesson_line(lesson: dict[str, Any]) -> None:
    os.makedirs(_ML_DIR, exist_ok=True)
    line = json.dumps(lesson, ensure_ascii=False, separators=(",", ":")) + "\n"
    with open(_LESSONS_PATH, "a", encoding="utf-8") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())
    if _MAX_LESSONS_FILE > 0 and os.path.isfile(_LESSONS_PATH):
        try:
            with open(_LESSONS_PATH, "rb") as f:
                n = sum(1 for _ in f)
            if n > _MAX_LESSONS_FILE:
                with open(_LESSONS_PATH, encoding="utf-8") as f:
                    rows = f.readlines()
                keep = rows[-_MAX_LESSONS_FILE:]
                fd, tmp = tempfile.mkstemp(prefix=".wl_trim_", suffix=".jsonl", dir=_ML_DIR)
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    fd = -1
                    out.writelines(keep)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, _LESSONS_PATH)
        except OSError:
            log.debug("[WIN_LESSON] trim skipped", exc_info=True)


def _update_playbook(lesson: dict[str, Any]) -> None:
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    from core.ml import trade_lesson_shared as _tls

    if _tls.lesson_in_excluded_window(lesson):
        return
    pb = load_playbook(max_age_s=0.0)
    patterns = pb.setdefault("patterns", {})
    tags = lesson.get("transferable_tags") if isinstance(lesson.get("transferable_tags"), list) else []
    key = _pattern_key([str(t) for t in tags])
    bucket = patterns.setdefault(
        key,
        {
            "n": 0,
            "avg_return_pct": 0.0,
            "pairs_seen": [],
            "top_drivers": {},
            "tags": tags,
            "last_lesson_ts": 0.0,
            "sources": {"live": 0, "shadow": 0},
        },
    )
    n = int(bucket.get("n") or 0) + 1
    ret = _f(lesson.get("return_pct"))
    prev_avg = _f(bucket.get("avg_return_pct"))
    bucket["avg_return_pct"] = round((prev_avg * (n - 1) + ret) / n, 5)
    bucket["n"] = n
    bucket["last_lesson_ts"] = _f(lesson.get("ts"), time.time())
    src = str(lesson.get("source") or "live")
    sources = bucket.setdefault("sources", {"live": 0, "shadow": 0})
    if src in sources:
        sources[src] = int(sources.get(src) or 0) + 1

    pair = str(lesson.get("pair") or "")
    ps = list(bucket.get("pairs_seen") or [])
    if pair and pair not in ps:
        ps.append(pair)
        if len(ps) > _MAX_PATTERN_PAIRS:
            ps = ps[-_MAX_PATTERN_PAIRS:]
    bucket["pairs_seen"] = ps

    td = bucket.setdefault("top_drivers", {})
    for d in lesson.get("win_drivers") or []:
        ds = str(d)
        td[ds] = int(td.get(ds) or 0) + 1

    pb["lesson_count"] = int(pb.get("lesson_count") or 0) + 1
    pb["updated_at"] = time.time()
    _atomic_write_json(_PLAYBOOK_PATH, pb)
    _PLAYBOOK_CACHE = pb
    _PLAYBOOK_MTIME = pb["updated_at"]


def build_lesson_from_close(
    raw: dict[str, Any],
    *,
    source: str,
    feature_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Build lesson dict from closed trade record; None if not a win or disabled."""
    if not _enabled():
        return None
    merged = dict(raw)
    if isinstance(feature_payload, dict):
        merged["feature_payload"] = feature_payload
        for k, v in feature_payload.items():
            if k not in merged or merged[k] in (None, "", 0, 0.0):
                merged[k] = v

    pnl = _f(merged.get("pnl_quote"))
    if pnl <= 0:
        result = str(merged.get("result") or "").lower()
        if result != "win" and _f(merged.get("pnl_pct")) <= 0:
            return None

    entry = _extract_entry_context(merged)
    drivers, tags, summary = attribute_win_drivers(merged, entry=entry)

    hold_min = _f(merged.get("hold_minutes"))
    if hold_min <= 0:
        hold_min = _f(merged.get("hold_s")) / 60.0

    ret_pct = _f(merged.get("return_pct"))
    if ret_pct == 0.0:
        ret_pct = _f(merged.get("pnl_pct")) / 100.0

    conf = _clamp(
        0.35
        + 0.15 * min(1.0, len(drivers) / 4.0)
        + 0.12 * min(1.0, _f(entry.get("predictive_confidence")))
        + 0.10 * min(1.0, _f(entry.get("continuation_score")))
        + 0.08 * max(0.0, 1.0 - _f(entry.get("trap_probability")))
    )

    return {
        "lesson_id": uuid.uuid4().hex[:16],
        "ts": time.time(),
        "source": source if source in ("live", "shadow") else "live",
        "pair": str(merged.get("pair") or ""),
        "policy_id": str(merged.get("policy_id") or merged.get("policy") or ""),
        "strategy": str(merged.get("strategy") or merged.get("entry_type") or ""),
        "regime": str(merged.get("regime") or "UNKNOWN"),
        "btc_bias": str(merged.get("btc_bias") or "neutral"),
        "setup_type": _infer_setup_type(merged),
        "exit_reason": str(merged.get("exit_reason") or ""),
        "return_pct": round(ret_pct, 5),
        "pnl_quote": round(pnl, 2),
        "hold_minutes": round(hold_min, 2),
        "mfe_pct": round(_f(merged.get("mfe_pct") or merged.get("max_profit_pct")), 4),
        "mae_pct": round(_f(merged.get("mae_pct")), 4),
        "r_multiple": round(_f(merged.get("r_multiple")), 3),
        "entry_context": entry,
        "win_drivers": drivers,
        "transferable_tags": tags,
        "pattern_key": _pattern_key(tags),
        "lesson_confidence": round(conf, 4),
        "lesson_summary": summary,
        "canonical_trade_id": str(merged.get("canonical_trade_id") or merged.get("trade_id") or ""),
    }


def lesson_dedup_key(lesson: dict[str, Any]) -> str:
    src = str(lesson.get("source") or "live")
    cid = str(lesson.get("canonical_trade_id") or "").strip()
    if cid:
        return f"{src}|{cid}"
    return (
        f"{src}|{lesson.get('pair')}|{int(_f(lesson.get('ts')))}|"
        f"{round(_f(lesson.get('pnl_quote')))}"
    )


def _ensure_dedup_keys_loaded() -> None:
    global _DEDUP_LOADED
    if _DEDUP_LOADED:
        return
    for row in iter_lessons_from_file():
        _DEDUP_KEYS.add(lesson_dedup_key(row))
    _DEDUP_LOADED = True


def reset_dedup_cache() -> None:
    global _DEDUP_LOADED
    _DEDUP_KEYS.clear()
    _DEDUP_LOADED = False


def iter_lessons_from_file(
    *,
    max_rows: int = 0,
    path: str | None = None,
) -> list[dict[str, Any]]:
    p = path or _LESSONS_PATH
    if not os.path.isfile(p):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(p, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        log.debug("[WIN_LESSON] lessons read failed", exc_info=True)
        return []
    if max_rows > 0:
        return rows[-max_rows:]
    return rows


def read_recent_lessons(n: int = 40) -> list[dict[str, Any]]:
    rows = iter_lessons_from_file(max_rows=max(1, n))
    return list(reversed(rows))


def _persist_lesson(
    lesson: dict[str, Any],
    *,
    update_playbook: bool = True,
    check_duplicate: bool = True,
) -> bool:
    if check_duplicate:
        _ensure_dedup_keys_loaded()
        dk = lesson_dedup_key(lesson)
        if dk in _DEDUP_KEYS:
            return False
        _DEDUP_KEYS.add(dk)
    _append_lesson_line(lesson)
    if update_playbook:
        _update_playbook(lesson)
    return True


def ingest_win_lesson(
    raw: dict[str, Any],
    *,
    source: str,
    feature_payload: dict[str, Any] | None = None,
    update_playbook: bool = True,
    check_duplicate: bool = True,
) -> dict[str, Any] | None:
    """Persist one win lesson; returns lesson dict or None."""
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
            "[WIN_LESSON] %s %s | drivers=%s | pattern=%s",
            lesson["source"],
            lesson["pair"],
            ",".join((lesson.get("win_drivers") or [])[:4]),
            lesson.get("pattern_key", "")[:80],
        )
        return lesson
    except Exception:
        log.debug("[WIN_LESSON] ingest failed", exc_info=True)
        return None


def _should_skip_learning_row(row: dict[str, Any]) -> bool:
    if row.get("learning_excluded"):
        return True
    try:
        from core.ml.synthetic_signal import is_synthetic_signal

        if is_synthetic_signal(row):
            return True
    except Exception:
        pass
    return False


def _normalize_live_row(row: dict[str, Any]) -> dict[str, Any]:
    pnl = _f(row.get("pnl_quote"))
    return {
        **row,
        "pnl_quote": pnl,
        "result": str(row.get("result") or ("win" if pnl > 0 else "loss")),
        "canonical_trade_id": str(row.get("trade_id") or row.get("canonical_trade_id") or ""),
        "return_pct": _f(row.get("pnl_pct")) / 100.0 if abs(_f(row.get("pnl_pct"))) > 0.5 else _f(row.get("return_pct")),
    }


def _normalize_shadow_row(row: dict[str, Any], *, policy_id: str = "") -> dict[str, Any]:
    pnl = _f(row.get("pnl_quote"))
    ret = _f(row.get("return_pct"))
    if ret == 0.0:
        ret = _f(row.get("pnl_pct")) / 100.0
    return {
        **row,
        "pnl_quote": pnl,
        "return_pct": ret,
        "policy_id": str(row.get("policy_id") or row.get("policy") or policy_id or ""),
        "canonical_trade_id": str(
            row.get("canonical_trade_id")
            or row.get("close_uuid")
            or row.get("trade_id")
            or ""
        ),
        "continuation_quality": _f(
            row.get("continuation_quality") or row.get("continuation_score")
        ),
        "predictive_score": _f(row.get("predictive_score")),
    }


def iter_live_win_candidates(*, max_rows: int = 5000) -> list[dict[str, Any]]:
    if not os.path.isfile(_TRADES_JSONL):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_TRADES_JSONL, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    if max_rows > 0:
        rows = rows[-max_rows:]
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        nr = _normalize_live_row(r)
        if _f(nr.get("pnl_quote")) <= 0 and str(nr.get("result") or "").lower() != "win":
            continue
        if _should_skip_learning_row(nr):
            continue
        out.append(nr)
    return out


def iter_shadow_win_candidates_from_store() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_policy_manager import POLICY_IDS

        store = spe.load_store(force=True)
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for t in spe._accountable_closed_trades(list(port.get("closed_trades") or [])):
                if _f(t.get("pnl_quote")) <= 0:
                    continue
                if _should_skip_learning_row(t):
                    continue
                out.append(_normalize_shadow_row(t, policy_id=pid))
    except Exception:
        log.debug("[WIN_LESSON] shadow store scan failed", exc_info=True)
    return out


def iter_shadow_win_candidates_from_ledger(*, max_rows: int = 20000) -> list[dict[str, Any]]:
    if not os.path.isfile(_SHADOW_LEDGER):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_SHADOW_LEDGER, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        return []
    if max_rows > 0:
        rows = rows[-max_rows:]
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        if _f(r.get("pnl_quote")) <= 0:
            continue
        if _should_skip_learning_row(r):
            continue
        out.append(_normalize_shadow_row(r))
    return out


def rebuild_playbook_from_lessons() -> dict[str, Any]:
    """Rebuild win_playbook.json from all lines in win_lessons.jsonl."""
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    lessons = iter_lessons_from_file()
    pb: dict[str, Any] = {
        "version": 1,
        "updated_at": time.time(),
        "lesson_count": 0,
        "patterns": {},
    }
    _atomic_write_json(_PLAYBOOK_PATH, pb)
    _PLAYBOOK_CACHE = pb
    _PLAYBOOK_MTIME = pb["updated_at"]
    for lesson in lessons:
        if isinstance(lesson, dict) and _f(lesson.get("pnl_quote")) > 0:
            _update_playbook(lesson)
    pb = load_playbook(max_age_s=0.0)
    log.info(
        "[WIN_LESSON] playbook rebuilt lessons=%s patterns=%s",
        len(lessons),
        len(pb.get("patterns") or {}),
    )
    return {
        "lessons_read": len(lessons),
        "pattern_count": len(pb.get("patterns") or {}),
        "lesson_count": int(pb.get("lesson_count") or 0),
    }


def backfill_win_lessons(
    *,
    max_live: int = 5000,
    max_shadow_ledger: int = 20000,
    include_live: bool = True,
    include_shadow_store: bool = True,
    include_shadow_ledger: bool = True,
    rebuild_playbook: bool = False,
) -> dict[str, Any]:
    """
    Import historical wins from trades.jsonl, shadow portfolios, and shadow ledger.
    Skips duplicates already present in win_lessons.jsonl.
    """
    if not _enabled():
        return {"ok": False, "reason": "WIN_LESSON_ENABLED=0"}

    reset_dedup_cache()
    _ensure_dedup_keys_loaded()

    stats: dict[str, Any] = {
        "ok": True,
        "live_scanned": 0,
        "shadow_store_scanned": 0,
        "shadow_ledger_scanned": 0,
        "ingested": 0,
        "skipped_duplicate": 0,
        "skipped_not_win": 0,
        "skipped_synthetic": 0,
        "rebuild_playbook": rebuild_playbook,
    }

    def _ingest_batch(rows: list[dict[str, Any]], *, source: str) -> None:
        for raw in rows:
            if _f(raw.get("pnl_quote")) <= 0:
                stats["skipped_not_win"] += 1
                continue
            lesson = build_lesson_from_close(raw, source=source)
            if not lesson:
                stats["skipped_not_win"] += 1
                continue
            if _persist_lesson(
                lesson,
                update_playbook=not rebuild_playbook,
                check_duplicate=True,
            ):
                stats["ingested"] += 1
            else:
                stats["skipped_duplicate"] += 1

    if include_live:
        live_rows = iter_live_win_candidates(max_rows=max_live)
        stats["live_scanned"] = len(live_rows)
        _ingest_batch(live_rows, source="live")

    if include_shadow_store:
        sh_rows = iter_shadow_win_candidates_from_store()
        stats["shadow_store_scanned"] = len(sh_rows)
        _ingest_batch(sh_rows, source="shadow")

    if include_shadow_ledger:
        led_rows = iter_shadow_win_candidates_from_ledger(max_rows=max_shadow_ledger)
        stats["shadow_ledger_scanned"] = len(led_rows)
        _ingest_batch(led_rows, source="shadow")

    if rebuild_playbook:
        stats["playbook_rebuild"] = rebuild_playbook_from_lessons()

    stats["lessons_on_disk"] = len(iter_lessons_from_file())
    stats["finished_at"] = time.time()
    log.info("[WIN_LESSON] backfill done %s", stats)
    return stats


def load_playbook(*, max_age_s: float = 120.0) -> dict[str, Any]:
    global _PLAYBOOK_CACHE, _PLAYBOOK_MTIME
    now = time.time()
    if _PLAYBOOK_CACHE is not None and (now - _PLAYBOOK_MTIME) < max_age_s:
        return _PLAYBOOK_CACHE
    if os.path.isfile(_PLAYBOOK_PATH):
        try:
            with open(_PLAYBOOK_PATH, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                _PLAYBOOK_CACHE = raw
                _PLAYBOOK_MTIME = now
                return raw
        except (json.JSONDecodeError, OSError):
            log.warning("[WIN_LESSON] playbook read failed", exc_info=True)
    empty = {
        "version": 1,
        "updated_at": 0.0,
        "lesson_count": 0,
        "patterns": {},
    }
    _PLAYBOOK_CACHE = empty
    _PLAYBOOK_MTIME = now
    return empty


def evaluate_win_playbook_match(
    *,
    pair: str = "",
    regime: str = "",
    setup_type: str = "continuation",
    btc_bias: str = "neutral",
    entry_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Cross-pair boost when current context matches proven win patterns.
    Small positive adjustment only — does not bypass risk gates.
    """
    if not _enabled():
        return {"match_score": 0.0, "adjustment": 0.0, "reasons": [], "pattern_hits": 0}

    ctx = dict(entry_context or {})
    probe = {
        "regime": regime,
        "btc_bias": btc_bias,
        "continuation_quality": _f(ctx.get("continuation_score")),
        "predictive_score": _f(ctx.get("predictive_confidence")),
        "trap_probability": _f(ctx.get("trap_probability")),
        "greenlight_pass": bool(ctx.get("greenlight_pass")),
    }
    _, tags, _ = attribute_win_drivers(probe, entry=_extract_entry_context(probe))
    key = _pattern_key(tags)

    pb = load_playbook()
    patterns = pb.get("patterns") if isinstance(pb.get("patterns"), dict) else {}
    bucket = patterns.get(key) if isinstance(patterns.get(key), dict) else None

    min_n = int(getattr(config, "WIN_LESSON_MIN_PATTERN_SAMPLES", 3) or 3)
    cap = float(getattr(config, "WIN_LESSON_MAX_SCORE_ADJ", 0.05) or 0.05)

    if not bucket or int(bucket.get("n") or 0) < min_n:
        return {"match_score": 0.0, "adjustment": 0.0, "reasons": [], "pattern_hits": 0}

    n = int(bucket.get("n") or 0)
    avg_ret = _f(bucket.get("avg_return_pct"))
    pairs_seen = bucket.get("pairs_seen") if isinstance(bucket.get("pairs_seen"), list) else []
    cross_pair = pair and pair not in pairs_seen

    match_score = _clamp(0.45 + 0.08 * min(n, 12) + 0.12 * min(1.0, avg_ret * 25.0))
    if cross_pair:
        match_score = min(1.0, match_score + 0.06)

    adj = min(cap, 0.012 * min(n, 10) + 0.02 * min(1.0, avg_ret * 20.0))
    if cross_pair:
        adj = min(cap, adj + 0.01)

    reasons = [
        f"win_playbook:{key[:60]}",
        f"samples={n}",
        f"avg_ret={avg_ret:.3f}",
    ]
    if cross_pair:
        reasons.append("cross_pair_template")

    return {
        "match_score": round(match_score, 4),
        "adjustment": round(adj, 4),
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
