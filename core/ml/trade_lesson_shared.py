"""Shared helpers for win/lose lesson engines."""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any, Literal

import config

log = logging.getLogger(__name__)

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_ML_DIR = os.path.join(_REPO, "data", "ml")
_TRADES_JSONL = os.path.join(_REPO, "data", "trades.jsonl")
_SHADOW_LEDGER = os.path.join(_REPO, "data", "ml", "shadow_trades.jsonl")
_MAX_PATTERN_PAIRS = 24

OutcomeFilter = Literal["win", "loss"]


def f_num(x: Any, d: float = 0.0) -> float:
    try:
        v = float(x)
        if math.isnan(v) or math.isinf(v):
            return d
        return v
    except (TypeError, ValueError):
        return d


def clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def infer_setup_type(ctx: dict[str, Any]) -> str:
    strat = str(ctx.get("strategy") or ctx.get("entry_type") or "").upper()
    cq = f_num(ctx.get("continuation_quality") or ctx.get("continuation_score"))
    if "BREAK" in strat:
        return "breakout"
    if "MEAN" in strat:
        return "mean_reversion"
    if cq >= 0.55:
        return "continuation"
    if cq >= 0.35:
        return "pullback"
    if f_num(ctx.get("vol_ratio")) >= 1.4:
        return "volatility_expansion"
    return "continuation"


def bucket_regime(regime: str) -> str:
    r = str(regime or "UNKNOWN").upper()
    if "VOLAT" in r:
        return "volatile"
    if "TREND" in r:
        return "trending"
    if "SIDE" in r or "CHOP" in r:
        return "chop"
    return r.lower() or "unknown"


def extract_entry_context(raw: dict[str, Any]) -> dict[str, Any]:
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

    cont = f_num(
        raw.get("continuation_quality")
        or raw.get("continuation_score")
        or sm.get("shadow_continuation_score")
        or sm.get("continuation_score")
    )
    pred = f_num(
        raw.get("predictive_score")
        or raw.get("predictive_confidence")
        or pre.get("predictive_confidence")
        or pre.get("combined_entry_confidence")
    )
    trap = f_num(
        raw.get("trap_probability")
        or dt.get("trap_probability")
        or pre.get("trap_probability")
    )
    exec_q = f_num(
        raw.get("execution_quality")
        or dt.get("execution_quality")
        or pre.get("execution_quality_prediction")
    )
    return {
        "predictive_confidence": round(pred, 4),
        "continuation_score": round(cont, 4),
        "trap_probability": round(trap, 4),
        "execution_quality": round(exec_q, 4),
        "momentum_state": str(
            raw.get("momentum_state") or raw.get("mce_state") or sm.get("momentum_state") or ""
        ),
        "ml_confidence": round(f_num(raw.get("ml_confidence")), 4),
        "final_score": round(f_num(raw.get("final_score") or raw.get("signal_score")), 4),
        "market_score": round(f_num(raw.get("market_score")), 4),
        "greenlight_pass": bool(raw.get("greenlight_pass")),
        "edge": round(f_num(raw.get("edge")), 4),
        "grade": str(raw.get("grade") or ""),
        "entry_type": str(raw.get("entry_type") or "STRICT").upper(),
        "policy_entry_reason": str(
            raw.get("policy_entry_reason") or raw.get("exploration_reason") or ""
        ),
    }


def pattern_key(tags: list[str]) -> str:
    core = [
        t
        for t in tags
        if t.startswith(
            ("regime:", "setup:", "btc:", "driver:", "gate:", "template:", "pitfall:", "trap:")
        )
    ]
    if not core:
        core = tags[:6]
    return "|".join(sorted(set(core)))


def atomic_write_json(path: str, obj: dict[str, Any]) -> None:
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tlp_", suffix=".json", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            json.dump(obj, fh, indent=2, allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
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


def lesson_dedup_key(lesson: dict[str, Any], *, prefix: str = "") -> str:
    src = str(lesson.get("source") or "live")
    cid = str(lesson.get("canonical_trade_id") or "").strip()
    pfx = f"{prefix}|" if prefix else ""
    if cid:
        return f"{pfx}{src}|{cid}"
    return (
        f"{pfx}{src}|{lesson.get('pair')}|{int(f_num(lesson.get('ts')))}|"
        f"{round(f_num(lesson.get('pnl_quote')))}"
    )


def append_lesson_line(lesson: dict[str, Any], *, path: str, max_lines: int) -> None:
    os.makedirs(os.path.dirname(path) or _ML_DIR, exist_ok=True)
    line = json.dumps(lesson, ensure_ascii=False, separators=(",", ":")) + "\n"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()
        os.fsync(fh.fileno())
    if max_lines > 0 and os.path.isfile(path):
        try:
            with open(path, "rb") as fh:
                n = sum(1 for _ in fh)
            if n > max_lines:
                with open(path, encoding="utf-8") as fh:
                    rows = fh.readlines()
                keep = rows[-max_lines:]
                fd, tmp = tempfile.mkstemp(prefix=".tl_trim_", suffix=".jsonl", dir=_ML_DIR)
                with os.fdopen(fd, "w", encoding="utf-8") as out:
                    fd = -1
                    out.writelines(keep)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(tmp, path)
        except OSError:
            log.debug("[TRADE_LESSON] trim skipped", exc_info=True)


def iter_lessons_file(*, path: str, max_rows: int = 0) -> list[dict[str, Any]]:
    if not os.path.isfile(path):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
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
        return rows[-max_rows:]
    return rows


def row_matches_outcome(row: dict[str, Any], outcome: OutcomeFilter) -> bool:
    pnl = f_num(row.get("pnl_quote"))
    res = str(row.get("result") or "").lower()
    if outcome == "win":
        if pnl > 0:
            return True
        return res == "win" and pnl >= 0
    if pnl < 0:
        return True
    return res == "loss"


def should_skip_learning_row(row: dict[str, Any]) -> bool:
    if row.get("learning_excluded"):
        return True
    try:
        from core.ml.synthetic_signal import is_synthetic_signal

        if is_synthetic_signal(row):
            return True
    except Exception:
        pass
    return False


def normalize_live_row(row: dict[str, Any]) -> dict[str, Any]:
    pnl = f_num(row.get("pnl_quote"))
    return {
        **row,
        "pnl_quote": pnl,
        "result": str(row.get("result") or ("win" if pnl > 0 else ("loss" if pnl < 0 else "breakeven"))),
        "canonical_trade_id": str(row.get("trade_id") or row.get("canonical_trade_id") or ""),
        "return_pct": f_num(row.get("pnl_pct")) / 100.0
        if abs(f_num(row.get("pnl_pct"))) > 0.5
        else f_num(row.get("return_pct")),
    }


def normalize_shadow_row(row: dict[str, Any], *, policy_id: str = "") -> dict[str, Any]:
    pnl = f_num(row.get("pnl_quote"))
    ret = f_num(row.get("return_pct"))
    if ret == 0.0:
        ret = f_num(row.get("pnl_pct")) / 100.0
    return {
        **row,
        "pnl_quote": pnl,
        "return_pct": ret,
        "policy_id": str(row.get("policy_id") or row.get("policy") or policy_id or ""),
        "canonical_trade_id": str(
            row.get("canonical_trade_id") or row.get("close_uuid") or row.get("trade_id") or ""
        ),
        "continuation_quality": f_num(row.get("continuation_quality") or row.get("continuation_score")),
        "predictive_score": f_num(row.get("predictive_score")),
    }


def iter_live_candidates(*, max_rows: int, outcome: OutcomeFilter) -> list[dict[str, Any]]:
    if not os.path.isfile(_TRADES_JSONL):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_TRADES_JSONL, encoding="utf-8") as fh:
            for line in fh:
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
        nr = normalize_live_row(r)
        if not row_matches_outcome(nr, outcome):
            continue
        if should_skip_learning_row(nr):
            continue
        out.append(nr)
    return out


def iter_shadow_store_candidates(*, outcome: OutcomeFilter) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        from core.ml import shadow_portfolio_engine as spe
        from core.ml.shadow_policy_manager import POLICY_IDS

        store = spe.load_store(force=True)
        for pid in POLICY_IDS:
            port = spe.get_portfolio(store, pid)
            for t in spe._accountable_closed_trades(list(port.get("closed_trades") or [])):
                nr = normalize_shadow_row(t, policy_id=pid)
                if not row_matches_outcome(nr, outcome):
                    continue
                if should_skip_learning_row(nr):
                    continue
                out.append(nr)
    except Exception:
        log.debug("[TRADE_LESSON] shadow store scan failed", exc_info=True)
    return out


def iter_shadow_ledger_candidates(*, max_rows: int, outcome: OutcomeFilter) -> list[dict[str, Any]]:
    if not os.path.isfile(_SHADOW_LEDGER):
        return []
    rows: list[dict[str, Any]] = []
    try:
        with open(_SHADOW_LEDGER, encoding="utf-8") as fh:
            for line in fh:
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
        nr = normalize_shadow_row(r)
        if not row_matches_outcome(nr, outcome):
            continue
        if should_skip_learning_row(nr):
            continue
        out.append(nr)
    return out


def lesson_in_excluded_window(lesson: dict[str, Any]) -> bool:
    """True if the lesson's ts falls in a config-quarantined window (e.g. a known
    config-bug period whose outcomes shouldn't train the playbook)."""
    try:
        import config

        ws = float(getattr(config, "LESSON_EXCLUDE_TS_START", 0) or 0)
        we = float(getattr(config, "LESSON_EXCLUDE_TS_END", 0) or 0)
        if ws > 0 and we > ws:
            ts = float(lesson.get("ts") or 0)
            return ws <= ts <= we
    except Exception:
        pass
    return False


def update_playbook_bucket(
    pb: dict[str, Any],
    lesson: dict[str, Any],
    *,
    driver_field: str,
) -> None:
    if lesson_in_excluded_window(lesson):
        return
    patterns = pb.setdefault("patterns", {})
    tags = lesson.get("transferable_tags") if isinstance(lesson.get("transferable_tags"), list) else []
    key = pattern_key([str(t) for t in tags])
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
    ret = f_num(lesson.get("return_pct"))
    prev_avg = f_num(bucket.get("avg_return_pct"))
    bucket["avg_return_pct"] = round((prev_avg * (n - 1) + ret) / n, 5)
    bucket["n"] = n
    bucket["last_lesson_ts"] = f_num(lesson.get("ts"), time.time())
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
    for d in lesson.get(driver_field) or []:
        ds = str(d)
        td[ds] = int(td.get(ds) or 0) + 1
    pb["lesson_count"] = int(pb.get("lesson_count") or 0) + 1
    pb["updated_at"] = time.time()
