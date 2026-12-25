"""
Exchange API key expiry reminders — dashboard alerts + Telegram.

Supports Bybit (~90d without IP), AscendEX (~365d without IP), Binance
(~90d estimated when unrestricted IP — no expiry shown in Binance UI).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import config

log = logging.getLogger(__name__)

_STATE_PATH = Path(__file__).resolve().parents[2] / "data" / "ops" / "api_key_reminder_state.json"


@dataclass(frozen=True)
class ExchangeReminderSpec:
    exchange_id: str
    display_name: str
    enabled_attr: str
    label_attr: str
    created_attr: str
    expires_attr: str
    expiry_days_attr: str
    thresholds_attr: str
    default_expiry_days: int
    default_label: str
    env_key_prefix: str
    renew_action: str
    estimated_default: bool = False
    estimated_attr: str = ""


SPECS: tuple[ExchangeReminderSpec, ...] = (
    ExchangeReminderSpec(
        exchange_id="bybit",
        display_name="Bybit",
        enabled_attr="BYBIT_API_KEY_REMINDER_ENABLED",
        label_attr="BYBIT_API_KEY_LABEL",
        created_attr="BYBIT_API_KEY_CREATED_AT",
        expires_attr="BYBIT_API_KEY_EXPIRES_AT",
        expiry_days_attr="BYBIT_API_KEY_EXPIRY_DAYS",
        thresholds_attr="BYBIT_API_KEY_REMINDER_DAYS",
        default_expiry_days=90,
        default_label="JarvisTradingbybit",
        env_key_prefix="BYBIT",
        renew_action="create new key on Bybit → update BYBIT_API_KEY / BYBIT_SECRET_KEY in .env",
        estimated_default=False,
        estimated_attr="BYBIT_API_KEY_EXPIRY_ESTIMATED",
    ),
    ExchangeReminderSpec(
        exchange_id="ascendex",
        display_name="AscendEX",
        enabled_attr="ASCENDEX_API_KEY_REMINDER_ENABLED",
        label_attr="ASCENDEX_API_KEY_LABEL",
        created_attr="ASCENDEX_API_KEY_CREATED_AT",
        expires_attr="ASCENDEX_API_KEY_EXPIRES_AT",
        expiry_days_attr="ASCENDEX_API_KEY_EXPIRY_DAYS",
        thresholds_attr="ASCENDEX_API_KEY_REMINDER_DAYS",
        default_expiry_days=365,
        default_label="Jarvis Bot",
        env_key_prefix="ASCENDEX",
        renew_action="create new key on AscendEX → update ASCENDEX_API_KEY / ASCENDEX_SECRET_KEY in .env",
        estimated_default=False,
        estimated_attr="ASCENDEX_API_KEY_EXPIRY_ESTIMATED",
    ),
    ExchangeReminderSpec(
        exchange_id="binance",
        display_name="Binance",
        enabled_attr="BINANCE_API_KEY_REMINDER_ENABLED",
        label_attr="BINANCE_API_KEY_LABEL",
        created_attr="BINANCE_API_KEY_CREATED_AT",
        expires_attr="BINANCE_API_KEY_EXPIRES_AT",
        expiry_days_attr="BINANCE_API_KEY_EXPIRY_DAYS",
        thresholds_attr="BINANCE_API_KEY_REMINDER_DAYS",
        default_expiry_days=90,
        default_label="Jarvis Bot Trading",
        env_key_prefix="BINANCE",
        renew_action="create new key on Binance → update BINANCE_API_KEY / BINANCE_SECRET_KEY in .env",
        estimated_default=True,
        estimated_attr="BINANCE_API_KEY_EXPIRY_ESTIMATED",
    ),
)


def _parse_ts(raw: str) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    if s.isdigit():
        ts = float(s)
        return ts / 1000.0 if ts > 1e12 else ts
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return None


def _cfg_bool(name: str, default: bool = True) -> bool:
    raw = getattr(config, name, default)
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in ("1", "true", "yes", "on")


def _cfg_int(name: str, default: int) -> int:
    try:
        return int(getattr(config, name, default) or default)
    except (TypeError, ValueError):
        return default


def _cfg_str(name: str, default: str = "") -> str:
    return str(getattr(config, name, default) or default).strip()


def _thresholds(spec: ExchangeReminderSpec) -> list[int]:
    raw = _cfg_str(spec.thresholds_attr, "30,14,7,3,1")
    out: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.append(max(0, int(part)))
        except ValueError:
            continue
    return sorted(set(out))


def _expires_at_ts(spec: ExchangeReminderSpec) -> float | None:
    explicit = _parse_ts(_cfg_str(spec.expires_attr))
    if explicit is not None:
        return explicit
    created = _parse_ts(_cfg_str(spec.created_attr))
    if created is None:
        return None
    days = max(1, _cfg_int(spec.expiry_days_attr, spec.default_expiry_days))
    return created + float(days) * 86400.0


def _severity(days_remaining: int) -> str:
    if days_remaining <= 0:
        return "expired"
    if days_remaining <= 3:
        return "critical"
    if days_remaining <= 7:
        return "urgent"
    if days_remaining <= 14:
        return "warn"
    if days_remaining <= 30:
        return "notice"
    return "ok"


def snapshot_for(spec: ExchangeReminderSpec, *, now: float | None = None) -> dict[str, Any]:
    now = float(now if now is not None else time.time())
    base = {
        "exchange": spec.exchange_id,
        "display_name": spec.display_name,
        "enabled": _cfg_bool(spec.enabled_attr, True),
    }
    if not base["enabled"]:
        return {**base, "active": False}

    label = _cfg_str(spec.label_attr, spec.default_label) or spec.default_label
    estimated = _cfg_bool(spec.estimated_attr, spec.estimated_default) if spec.estimated_attr else spec.estimated_default
    expires_ts = _expires_at_ts(spec)
    if expires_ts is None:
        return {
            **base,
            "active": False,
            "configured": False,
            "label": label,
            "estimated_expiry": estimated,
            "message": f"Set {spec.created_attr} or {spec.expires_attr} in .env",
        }

    days_remaining = int((expires_ts - now) // 86400)
    if expires_ts <= now:
        days_remaining = min(days_remaining, 0)

    created_ts = _parse_ts(_cfg_str(spec.created_attr))
    expiry_days = max(1, _cfg_int(spec.expiry_days_attr, spec.default_expiry_days))

    return {
        **base,
        "active": True,
        "configured": True,
        "label": label,
        "created_at": created_ts,
        "expires_at": expires_ts,
        "expires_at_iso": datetime.fromtimestamp(expires_ts, tz=timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        ),
        "days_remaining": days_remaining,
        "expiry_days": expiry_days,
        "estimated_expiry": estimated,
        "severity": _severity(days_remaining),
        "expired": days_remaining <= 0,
    }


def all_snapshots(*, now: float | None = None) -> dict[str, Any]:
    items = {spec.exchange_id: snapshot_for(spec, now=now) for spec in SPECS}
    active = [s for s in items.values() if s.get("active")]
    worst = None
    if active:
        worst = min(active, key=lambda s: int(s.get("days_remaining") or 99999))
    return {
        "items": items,
        "worst": worst,
        "bybit": items.get("bybit") or {},
        "ascendex": items.get("ascendex") or {},
        "binance": items.get("binance") or {},
    }


def dashboard_alerts(*, now: float | None = None) -> list[str]:
    out: list[str] = []
    for spec in SPECS:
        snap = snapshot_for(spec, now=now)
        if not snap.get("enabled"):
            continue
        if not snap.get("active"):
            if snap.get("message"):
                out.append(f"{spec.display_name}: {snap['message']}")
            continue

        days = int(snap.get("days_remaining") or 0)
        label = str(snap.get("label") or spec.default_label)
        exp_iso = str(snap.get("expires_at_iso") or "")
        est = " (est.)" if snap.get("estimated_expiry") else ""

        if snap.get("expired"):
            out.append(
                f"{spec.display_name} API key EXPIRED — renew {label} immediately (was {exp_iso})"
            )
        elif days <= 30:
            out.append(
                f"{spec.display_name} API expires in {days} day(s){est} — renew {label} before {exp_iso}"
            )
    return out[:12]


def _load_state() -> dict[str, Any]:
    try:
        if _STATE_PATH.is_file():
            raw = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {}


def _save_state(state: dict[str, Any]) -> None:
    try:
        _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        tmp.replace(_STATE_PATH)
    except Exception as exc:
        log.debug("[API_KEY_REMINDER] state save failed: %s", exc)


def _notify_one(spec: ExchangeReminderSpec, snap: dict[str, Any], state: dict[str, Any], *, cycle: int) -> None:
    from core.ops.telegram_notifier import notify_critical, send_telegram_message

    ex = spec.exchange_id
    sent: dict[str, str] = dict(state.get(ex) or {})
    days = int(snap.get("days_remaining") or 0)
    label = str(snap.get("label") or spec.default_label)
    exp_iso = str(snap.get("expires_at_iso") or "")
    est = " (estimated)" if snap.get("estimated_expiry") else ""
    thresholds = _thresholds(spec)

    def _persist() -> None:
        state[ex] = sent
        _save_state(state)

    if snap.get("expired"):
        key = "expired"
        if sent.get(key):
            return
        notify_critical(
            f"{spec.display_name} API key EXPIRED — bot may lose access.\n"
            f"Key: {label}\n{spec.renew_action}"
        )
        sent[key] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        _persist()
        return

    threshold_sent = False
    for thr in sorted(thresholds):
        if days > thr or sent.get(f"threshold_{thr}"):
            continue
        icon = "🚨" if thr <= 3 else "⚠️"
        msg = (
            f"{icon} <b>{spec.display_name} API key expiry</b>\n"
            f"Key: {label}\n"
            f"Expires in <b>{days} day(s)</b>{est} ({exp_iso})\n"
            f"Action: {spec.renew_action}, restart bot.\n"
            f"Tip: bind server IP on exchange to extend validity."
        )
        send_telegram_message(msg, dedup=True)
        for t in thresholds:
            if days <= t:
                sent[f"threshold_{t}"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        threshold_sent = True
        _persist()
        log.warning(
            "[API_KEY_REMINDER] %s telegram threshold=%s days=%s cycle=%s",
            ex,
            thr,
            days,
            cycle,
        )
        break

    if not threshold_sent and days <= 7 and days > 0:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        daily_key = f"daily_{today}"
        if not sent.get(daily_key):
            send_telegram_message(
                f"⏰ {spec.display_name} API: <b>{days} day(s)</b> left{est} — renew {label} before {exp_iso}",
                dedup=False,
            )
            sent[daily_key] = today
            _persist()


def maybe_notify_telegram(*, cycle: int = 0, now: float | None = None) -> None:
    if not any(_cfg_bool(spec.enabled_attr, True) for spec in SPECS):
        return
    try:
        from core.ops.telegram_notifier import send_telegram_message  # noqa: F401
    except Exception:
        return

    state = _load_state()
    for spec in SPECS:
        if not _cfg_bool(spec.enabled_attr, True):
            continue
        snap = snapshot_for(spec, now=now)
        if not snap.get("active"):
            continue
        try:
            _notify_one(spec, snap, state, cycle=cycle)
        except Exception:
            log.debug("[API_KEY_REMINDER] telegram failed exchange=%s", spec.exchange_id, exc_info=True)
