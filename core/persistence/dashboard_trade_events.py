"""
Append-only trade exit event log for dashboard Recent Exits (``data/trade_exit_events.json``).

Each close is one immutable row — the same pair may appear many times.
Analytics ``trade_history.json`` is unchanged; historical dedupe remains there only.
"""

from __future__ import annotations

import json
import logging
import math
import os
import tempfile
import time
from typing import Any

import config

log = logging.getLogger(__name__)

_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
_REPO_ROOT = os.path.abspath(os.path.join(_THIS_DIR, "..", ".."))
TRADE_EXIT_EVENTS_PATH = os.path.join(_REPO_ROOT, "data", "trade_exit_events.json")
MAX_EVENTS = 5000


def _coerce_float(x: Any) -> float:
    try:
        v = float(x or 0)
        if math.isnan(v) or math.isinf(v):
            return 0.0
        return v
    except Exception:
        return 0.0


def _parse_ts_epoch(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        t = float(raw)
        return t if t > 0 else 0.0
    if isinstance(raw, str) and raw.strip():
        s = raw.strip()
        try:
            return float(s)
        except ValueError:
            pass
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                return time.mktime(time.strptime(s[:19], fmt))
            except ValueError:
                continue
    return 0.0


def _iso(ts: float) -> str:
    if ts <= 0:
        return ""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


def format_hold_duration(hold_s: float) -> str:
    """Human hold: ``7m 24s`` under 1h, else ``HH:MM:SS``."""
    s = max(0, int(round(float(hold_s or 0))))
    if s < 3600:
        m, sec = divmod(s, 60)
        if m <= 0:
            return f"{sec}s"
        return f"{m}m {sec}s" if sec else f"{m}m"
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{sec:02d}"


def short_close_uuid(close_uuid: str) -> str:
    u = str(close_uuid or "").replace("-", "").strip()
    return u[:8] if len(u) >= 8 else (u or "—")


def format_ts_display(ts: Any) -> str:
    """Compact local time for dashboard cells."""
    ep = _parse_ts_epoch(ts)
    if ep <= 0:
        return "—"
    return time.strftime("%m-%d %H:%M", time.localtime(ep))


def infer_trade_source(
    rec: dict[str, Any] | None = None,
    *,
    pos: Any = None,
    explicit: str = "",
) -> str:
    ex = str(explicit or (rec or {}).get("source") or "").strip().upper()
    if ex in ("PAPER", "LIVE", "SHADOW"):
        return ex
    los = str(
        (rec or {}).get("live_or_shadow")
        or getattr(pos, "position_type", "")
        or getattr(pos, "live_or_shadow", "")
        or ""
    ).lower()
    if "shadow" in los:
        return "SHADOW"
    try:
        from core.ops.trading_mode import paper_presents_as_live

        if paper_presents_as_live():
            return "LIVE"
    except Exception:
        pass
    mode = str(
        (rec or {}).get("trading_mode")
        or getattr(config, "TRADING_MODE", "paper")
        or "paper"
    ).lower()
    if mode == "live":
        return "LIVE"
    return "PAPER"


def _event_id(close_uuid: str, closed_at: float, pair: str) -> str:
    cu = str(close_uuid or "").strip()
    if cu:
        return cu
    return f"{pair}|{int(closed_at)}|{os.urandom(4).hex()}"


def build_event_from_live_close(rec_dict: dict[str, Any], pos: Any = None) -> dict[str, Any]:
    """Normalize a live/paper close into an immutable dashboard event row."""
    from core.persistence.trade_history_json import normalize_exit_reason

    pair = str(rec_dict.get("pair") or "")
    close_uuid = str(
        rec_dict.get("close_uuid")
        or rec_dict.get("trade_id")
        or getattr(pos, "id", "")
        or ""
    )
    opened_ts = _parse_ts_epoch(rec_dict.get("opened_at"))
    closed_ts = _parse_ts_epoch(rec_dict.get("closed_at")) or time.time()
    if opened_ts <= 0:
        opened_ts = max(0.0, closed_ts - _coerce_float(rec_dict.get("hold_minutes")) * 60.0)
    hold_s = max(0.0, closed_ts - opened_ts) if opened_ts > 0 else _coerce_float(
        rec_dict.get("hold_minutes")
    ) * 60.0
    pnl_quote = _coerce_float(rec_dict.get("pnl_quote"))
    pnl_pct = _coerce_float(rec_dict.get("pnl_pct"))
    result = "WIN" if pnl_quote > 0 else ("LOSS" if pnl_quote < 0 else "FLAT")
    exit_reason = normalize_exit_reason(str(rec_dict.get("exit_reason") or ""))
    source = infer_trade_source(rec_dict, pos=pos)
    eid = _event_id(close_uuid, closed_ts, pair)
    return {
        "event_id": eid,
        "close_uuid": close_uuid or eid,
        "pair": pair,
        "source": source,
        "opened_at": _iso(opened_ts) if opened_ts > 0 else "",
        "closed_at": _iso(closed_ts),
        "opened_at_ts": round(opened_ts, 3) if opened_ts > 0 else 0.0,
        "closed_at_ts": round(closed_ts, 3),
        "hold_s": round(hold_s, 2),
        "hold_label": format_hold_duration(hold_s),
        "result": result,
        "pnl_pct": round(pnl_pct, 4),
        "realized_pnl_quote": round(pnl_quote, 2),
        "exit_reason": exit_reason,
        "policy_id": str(
            rec_dict.get("policy_id")
            or getattr(pos, "policy_id", "")
            or rec_dict.get("strategy")
            or ""
        ),
        "regime": str(
            rec_dict.get("regime")
            or getattr(pos, "regime", "")
            or ""
        ),
        "strategy": str(
            rec_dict.get("strategy")
            or rec_dict.get("strategy_name")
            or getattr(pos, "strategy_name", "")
            or getattr(pos, "strategy", "")
            or ""
        ),
    }


def build_event_from_shadow_close(rec: dict[str, Any], *, policy_id: str = "") -> dict[str, Any]:
    from core.persistence.trade_history_json import normalize_exit_reason

    pair = str(rec.get("pair") or "")
    close_uuid = str(rec.get("close_uuid") or rec.get("canonical_trade_id") or "")
    closed_ts = _parse_ts_epoch(rec.get("close_ts") or rec.get("closed_at")) or time.time()
    opened_ts = _parse_ts_epoch(rec.get("opened_at") or rec.get("entry_ts"))
    hold_s = _coerce_float(rec.get("hold_s"))
    if hold_s <= 0 and opened_ts > 0:
        hold_s = max(0.0, closed_ts - opened_ts)
    pnl_quote = _coerce_float(rec.get("pnl_quote"))
    pnl_pct = _coerce_float(rec.get("pnl_pct") or rec.get("return_pct", 0) * 100.0)
    result = "WIN" if pnl_quote > 0 else ("LOSS" if pnl_quote < 0 else "FLAT")
    exit_reason = normalize_exit_reason(
        str(rec.get("exit_reason") or rec.get("close_source") or rec.get("result") or "")
    )
    pid = str(policy_id or rec.get("policy_id") or rec.get("policy") or "")
    eid = _event_id(close_uuid, closed_ts, pair)
    return {
        "event_id": eid,
        "close_uuid": close_uuid or eid,
        "pair": pair,
        "source": "SHADOW",
        "opened_at": _iso(opened_ts) if opened_ts > 0 else "",
        "closed_at": _iso(closed_ts),
        "opened_at_ts": round(opened_ts, 3) if opened_ts > 0 else 0.0,
        "closed_at_ts": round(closed_ts, 3),
        "hold_s": round(hold_s, 2),
        "hold_label": format_hold_duration(hold_s),
        "result": result,
        "pnl_pct": round(pnl_pct, 4),
        "realized_pnl_quote": round(pnl_quote, 2),
        "exit_reason": exit_reason,
        "policy_id": pid,
        "regime": str(rec.get("regime") or rec.get("market_regime") or ""),
        "strategy": str(rec.get("strategy") or rec.get("strategy_name") or pid or ""),
    }


def normalize_event_row(row: dict[str, Any]) -> dict[str, Any]:
    """Upgrade legacy ``recent_trades`` / trade_history rows for display."""
    if row.get("event_id") or row.get("close_uuid") or row.get("closed_at_ts"):
        out = dict(row)
    else:
        out = build_event_from_live_close(
            {
                "pair": row.get("pair"),
                "trade_id": row.get("trade_id") or row.get("close_uuid"),
                "opened_at": row.get("opened_at") or row.get("opened_at_ts"),
                "closed_at": row.get("closed_at") or row.get("closed_at_ts"),
                "hold_minutes": row.get("hold_minutes") or row.get("duration_minutes"),
                "pnl_quote": row.get("realized_pnl_quote") or row.get("pnl_quote"),
                "pnl_pct": row.get("pnl_pct") or row.get("realized_pnl_pct"),
                "exit_reason": row.get("exit_reason"),
                "source": row.get("source"),
                "regime": row.get("regime"),
                "strategy": row.get("strategy") or row.get("strategy_name"),
            }
        )
    opened_ts = _parse_ts_epoch(out.get("opened_at_ts") or out.get("opened_at"))
    closed_ts = _parse_ts_epoch(out.get("closed_at_ts") or out.get("closed_at"))
    hold_s = _coerce_float(out.get("hold_s"))
    if hold_s <= 0 and opened_ts > 0 and closed_ts > 0:
        hold_s = max(0.0, closed_ts - opened_ts)
    if hold_s <= 0:
        hold_s = _coerce_float(out.get("hold_minutes")) * 60.0
    out["hold_s"] = round(hold_s, 2)
    out["hold_label"] = str(out.get("hold_label") or format_hold_duration(hold_s))
    out["close_uuid_short"] = short_close_uuid(str(out.get("close_uuid") or out.get("event_id") or ""))
    out["opened_at_display"] = format_ts_display(out.get("opened_at_ts") or out.get("opened_at"))
    out["closed_at_display"] = format_ts_display(out.get("closed_at_ts") or out.get("closed_at"))
    src = str(out.get("source") or "").upper()
    out["source"] = src if src in ("PAPER", "LIVE", "SHADOW") else infer_trade_source(out)
    if not out.get("result"):
        pnl = _coerce_float(out.get("realized_pnl_quote"))
        out["result"] = "WIN" if pnl > 0 else ("LOSS" if pnl < 0 else "FLAT")
    return out


def log_dashboard_trade_event(event: dict[str, Any]) -> None:
    log.info(
        "[DASHBOARD_TRADE_EVENT] uuid=%s pair=%s opened_at=%s closed_at=%s "
        "hold_s=%.1f result=%s pnl_pct=%.4f source=%s",
        short_close_uuid(str(event.get("close_uuid") or event.get("event_id") or "")),
        event.get("pair"),
        event.get("opened_at") or event.get("opened_at_display") or "-",
        event.get("closed_at") or event.get("closed_at_display") or "-",
        _coerce_float(event.get("hold_s")),
        event.get("result"),
        _coerce_float(event.get("pnl_pct")),
        event.get("source"),
    )


def _sejak_baseline_event(ev: dict[str, Any], batas: float) -> bool:
    if batas <= 0:
        return True
    try:
        c = float(ev.get("closed_at_ts") or 0)
    except (TypeError, ValueError):
        return True
    return c <= 0 or c >= batas


def load_trade_exit_events(path: str | None = None) -> list[dict[str, Any]]:
    p = os.path.abspath(path or TRADE_EXIT_EVENTS_PATH)
    if not os.path.isfile(p):
        return []
    try:
        batas = 0.0
        if path is None:                                           # jalur bawaan (dashboard): riwayat tampil mulai dari baseline reset; berkas tetap utuh
            try:
                from core.ops.paper_baseline import ts as _bl_ts
                batas = float(_bl_ts())
            except Exception:
                batas = 0.0
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict) and _sejak_baseline_event(x, batas)]
        if isinstance(data, dict):
            ev = data.get("events")
            if isinstance(ev, list):
                return [x for x in ev if isinstance(x, dict) and _sejak_baseline_event(x, batas)]
        return []
    except Exception:
        log.exception("[TRADE_EXIT_EVENTS] load failed path=%s", p)
        return []


def _atomic_write_events(events: list[dict[str, Any]], path: str) -> bool:
    payload = {"schema_version": 1, "updated_at": time.time(), "events": events}
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".trade_exit_events_", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            fd = -1
            json.dump(payload, f, indent=2, allow_nan=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        return True
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        log.exception("[TRADE_EXIT_EVENTS] atomic write failed path=%s", path)
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
        return False


def dedupe_exact_events(events: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Remove only exact replays (same event_id / close_uuid), never by pair."""
    if not events:
        return [], 0
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    removed = 0
    for ev in reversed(events):
        if not isinstance(ev, dict):
            continue
        key = str(ev.get("event_id") or ev.get("close_uuid") or "").strip()
        if not key:
            out.append(ev)
            continue
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        out.append(ev)
    out.reverse()
    return out, removed


def append_trade_exit_event(event: dict[str, Any], *, path: str | None = None) -> bool:
    """Append one immutable exit event. Never raises."""
    try:
        row = normalize_event_row(event)
        p = os.path.abspath(path or TRADE_EXIT_EVENTS_PATH)
        existing = load_trade_exit_events(p)
        eid = str(row.get("event_id") or row.get("close_uuid") or "")
        if eid and any(str(x.get("event_id") or x.get("close_uuid") or "") == eid for x in existing):
            return True
        existing.append(row)
        if len(existing) > MAX_EVENTS:
            existing = existing[-MAX_EVENTS:]
        log_dashboard_trade_event(row)
        return _atomic_write_events(existing, p)
    except Exception:
        log.exception("[TRADE_EXIT_EVENTS] append failed")
        return False


def record_live_close_event(rec_dict: dict[str, Any], pos: Any = None) -> None:
    append_trade_exit_event(build_event_from_live_close(rec_dict, pos))


def record_shadow_close_event(rec: dict[str, Any], *, policy_id: str = "") -> None:
    append_trade_exit_event(build_event_from_shadow_close(rec, policy_id=policy_id))


def sync_events_from_trades_jsonl(
    *,
    path: str | None = None,
    max_lines: int = 120,
) -> int:
    """Hydrate exit events from append-only trades.jsonl (recv_ / excluded closes)."""
    import os

    jsonl_path = os.path.abspath(
        path or os.path.join(_REPO_ROOT, "data", "trades.jsonl")
    )
    if not os.path.isfile(jsonl_path):
        return 0
    try:
        with open(jsonl_path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return 0
    tail = [ln.strip() for ln in lines if ln.strip()][-max(1, int(max_lines)) :]
    p = os.path.abspath(TRADE_EXIT_EVENTS_PATH)
    existing = load_trade_exit_events(p)
    seen = {str(x.get("event_id") or x.get("close_uuid") or "") for x in existing}
    added = 0
    for line in tail:
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        try:                                                       # riwayat sebelum baseline (reset) tidak dihidupkan lagi di dashboard; trades.jsonl tetap utuh untuk belajar
            from core.ops.paper_baseline import sejak_baseline as _sb
            if not _sb(rec):
                continue
        except Exception:
            pass
        ev = build_event_from_live_close(
            {
                "pair": rec.get("pair"),
                "trade_id": rec.get("trade_id"),
                "opened_at": rec.get("opened_at_str") or rec.get("opened_at"),
                "closed_at": rec.get("closed_at_str") or rec.get("closed_at"),
                "hold_minutes": rec.get("hold_minutes"),
                "pnl_quote": rec.get("pnl_quote"),
                "pnl_pct": rec.get("pnl_pct"),
                "exit_reason": rec.get("exit_reason"),
                "source": rec.get("source"),
                "live_or_shadow": rec.get("live_or_shadow"),
                "strategy": rec.get("strategy"),
                "regime": rec.get("regime"),
            }
        )
        eid = str(ev.get("event_id") or "")
        if eid and eid in seen:
            continue
        existing.append(ev)
        if eid:
            seen.add(eid)
        added += 1
    if added and _atomic_write_events(existing[-MAX_EVENTS:], p):
        return added
    return 0


def sync_events_from_trade_history(
    trades: list[dict[str, Any]],
    *,
    path: str | None = None,
) -> int:
    """One-time hydrate event log from trade_history rows (no pair collapse)."""
    added = 0
    p = os.path.abspath(path or TRADE_EXIT_EVENTS_PATH)
    existing = load_trade_exit_events(p)
    seen = {str(x.get("event_id") or x.get("close_uuid") or "") for x in existing}
    for t in trades:
        if not isinstance(t, dict):
            continue
        ev = build_event_from_live_close(
            {
                "pair": t.get("pair"),
                "trade_id": t.get("trade_id"),
                "opened_at": t.get("opened_at_ts") or t.get("opened_at"),
                "closed_at": t.get("closed_at_ts") or t.get("closed_at"),
                "hold_minutes": t.get("duration_minutes"),
                "pnl_quote": t.get("realized_pnl_quote"),
                "pnl_pct": t.get("realized_pnl_pct"),
                "exit_reason": t.get("exit_reason"),
                "source": t.get("source"),
                "live_or_shadow": t.get("live_or_shadow"),
                "regime": t.get("regime"),
                "strategy": t.get("strategy") or t.get("strategy_name"),
            }
        )
        eid = str(ev.get("event_id") or "")
        if eid and eid in seen:
            continue
        existing.append(ev)
        if eid:
            seen.add(eid)
        added += 1
    if added and _atomic_write_events(existing[-MAX_EVENTS:], p):
        return added
    return 0


def recent_exit_events_for_dashboard(
    events: list[dict[str, Any]] | None = None,
    *,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Newest-first dashboard rows; same pair may repeat."""
    raw = list(events or load_trade_exit_events())
    clean, _ = dedupe_exact_events(raw)
    sorted_ev = sorted(
        clean,
        key=lambda e: _parse_ts_epoch(e.get("closed_at_ts") or e.get("closed_at")),
        reverse=True,
    )
    out: list[dict[str, Any]] = []
    for ev in sorted_ev[: max(1, int(limit))]:
        n = normalize_event_row(ev)
        out.append(
            {
                "pair": n.get("pair", ""),
                "source": n.get("source", "PAPER"),
                "opened_at": n.get("opened_at", ""),
                "closed_at": n.get("closed_at", ""),
                "opened_at_display": n.get("opened_at_display", ""),
                "closed_at_display": n.get("closed_at_display", ""),
                "close_uuid": n.get("close_uuid", ""),
                "close_uuid_short": n.get("close_uuid_short", ""),
                "hold_s": n.get("hold_s", 0),
                "hold_label": n.get("hold_label", ""),
                "hold_minutes": round(_coerce_float(n.get("hold_s")) / 60.0, 2),
                "result": n.get("result", ""),
                "pnl_pct": round(_coerce_float(n.get("pnl_pct")), 2),
                "exit_reason": n.get("exit_reason", ""),
                "realized_pnl_quote": round(_coerce_float(n.get("realized_pnl_quote")), 2),
                "policy_id": n.get("policy_id", ""),
                "event_id": n.get("event_id", ""),
                "regime": str(n.get("regime") or ""),
                "strategy": str(n.get("strategy") or n.get("policy_id") or ""),
            }
        )
    return out
