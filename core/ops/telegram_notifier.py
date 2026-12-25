"""
Telegram notifications & reports for live trading ops.

Best-effort only — never raises into the trading loop.
Configure via TELEGRAM_* env vars (see .env.example).
"""

from __future__ import annotations

import html
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import config

log = logging.getLogger(__name__)

_lock = threading.Lock()
_last_send_ts = 0.0
_last_daily_report_date = ""
_recent_hashes: dict[str, float] = {}


def telegram_enabled() -> bool:
    if not bool(getattr(config, "TELEGRAM_ENABLED", False)):
        return False
    token = str(getattr(config, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    chat = str(getattr(config, "TELEGRAM_CHAT_ID", "") or "").strip()
    return bool(token and chat)


def _escape(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def _min_interval_s() -> float:
    return max(0.5, float(getattr(config, "TELEGRAM_MIN_INTERVAL_S", 2.0) or 2.0))


def _dedup_window_s() -> float:
    return max(30.0, float(getattr(config, "TELEGRAM_DEDUP_WINDOW_S", 300.0) or 300.0))


def _should_dedup(text: str) -> bool:
    key = str(hash(text.strip()))
    now = time.time()
    with _lock:
        expired = [k for k, ts in _recent_hashes.items() if now - ts > _dedup_window_s()]
        for k in expired:
            _recent_hashes.pop(k, None)
        if key in _recent_hashes:
            return True
        _recent_hashes[key] = now
    return False


def send_telegram_message(
    text: str,
    *,
    parse_mode: str = "HTML",
    disable_notification: bool = False,
    dedup: bool = False,
) -> bool:
    """Send one message. Returns True on HTTP 200."""
    if not telegram_enabled():
        return False
    body = str(text or "").strip()
    if not body:
        return False
    if dedup and _should_dedup(body):
        return False

    token = str(getattr(config, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    chat_id = str(getattr(config, "TELEGRAM_CHAT_ID", "") or "").strip()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": body[:4096],
        "parse_mode": parse_mode,
        "disable_web_page_preview": True,
        "disable_notification": bool(disable_notification),
    }
    data = urllib.parse.urlencode(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    global _last_send_ts
    with _lock:
        wait = _min_interval_s() - (time.time() - _last_send_ts)
        if wait > 0:
            time.sleep(min(wait, 5.0))

    try:
        timeout = float(getattr(config, "TELEGRAM_HTTP_TIMEOUT_S", 12.0) or 12.0)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        ok = bool(raw.get("ok"))
        with _lock:
            _last_send_ts = time.time()
        if not ok:
            log.warning("[TELEGRAM] API error: %s", raw.get("description", raw))
        return ok
    except urllib.error.HTTPError as exc:
        try:
            err_body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            err_body = str(exc)
        log.warning("[TELEGRAM] HTTP %s: %s", exc.code, err_body[:300])
    except Exception as exc:
        log.warning("[TELEGRAM] send failed: %s", exc)
    return False


def notify_trade_entry(
    *,
    pair: str,
    strategy: str = "",
    regime: str = "",
    alloc_usdt: float = 0.0,
    entry_price: float = 0.0,
    score: float = 0.0,
    entry_reason: str = "",
    confidence: float = 0.0,
    trading_style: str = "",
    sl_pct: float = 0.0,
    tp_pct: float = 0.0,
    direction: str = "long",
) -> None:
    if not telegram_enabled() or not bool(getattr(config, "TELEGRAM_NOTIFY_TRADE_ENTRY", True)):
        return
    _short = str(direction or "long").strip().lower() == "short"
    lines = [
        (f"🔴📉 <b>ENTRY SHORT</b> {_escape(pair)} <i>(jual dulu; untung bila harga turun)</i>" if _short else f"🟢📈 <b>ENTRY LONG</b> {_escape(pair)}"),
        f"Style: {_escape(trading_style or '-')}",
        f"Strategy: {_escape(strategy or '-')}",
        f"Regime: {_escape(regime or '-')}",
        f"Size: <b>${alloc_usdt:,.2f}</b>",
        f"Price: {entry_price:.6g}",
        f"SL: {sl_pct:.2f}% | TP: {tp_pct:.2f}%",
    ]
    if confidence > 0:
        lines.append(f"Confidence: {confidence:.1%}")
    if entry_reason:
        lines.append(f"\n📝 <i>{_escape(entry_reason[:200])}</i>")
    send_telegram_message("\n".join(lines))


def notify_trade_exit(
    *,
    pair: str,
    pnl_quote: float,
    pnl_pct: float = 0.0,
    result: str = "",
    exit_reason: str = "",
    strategy: str = "",
    hold_minutes: float = 0.0,
    entry_reason: str = "",
    peak_pct: float = 0.0,
    trading_style: str = "",
    gross_quote: float | None = None,
    gross_pct: float | None = None,
    direction: str = "long",
) -> None:
    if not telegram_enabled() or not bool(getattr(config, "TELEGRAM_NOTIFY_TRADE_EXIT", True)):
        return
    _arah = "SHORT 📉" if str(direction or "long").strip().lower() == "short" else "LONG 📈"
    icon = "✅" if pnl_quote > 0 else ("⚪" if abs(pnl_quote) < 1e-6 else "🔴")
    hold_str = f"{hold_minutes:.0f}m" if hold_minutes < 60 else f"{hold_minutes/60:.1f}h"
    lines = [
        f"{icon} <b>EXIT {_arah}</b> {_escape(pair)}",
        f"PnL bersih: <b>{pnl_quote:+.2f} USDT</b> ({pnl_pct:+.2f}%)",
        *([f"Kotor: {gross_quote:+.2f} USDT ({gross_pct:+.2f}%) | Biaya: -{max(0.0, gross_quote - pnl_quote):.2f} USDT"]
          if gross_quote is not None and gross_pct is not None else []),
        f"Peak: {peak_pct:+.2f}%",
        f"Result: {_escape(result or '-')}",
        f"Exit: {_escape(exit_reason or '-')}",
        f"Style: {_escape(trading_style or '-')} | Hold: {hold_str}",
    ]
    if entry_reason:
        lines.append(f"\n📝 Entry: <i>{_escape(entry_reason[:150])}</i>")
    send_telegram_message("\n".join(lines))


def notify_critical(message: str) -> None:
    if not telegram_enabled() or not bool(getattr(config, "TELEGRAM_NOTIFY_CRITICAL", True)):
        return
    text = f"🚨 <b>ALERT</b>\n{_escape(message)}"
    send_telegram_message(text, dedup=True)


def format_daily_report(summary: dict[str, Any]) -> str:
    date = _escape(summary.get("date", ""))
    trades = int(summary.get("total_trades") or 0)
    wins = int(summary.get("wins") or 0)
    wr = float(summary.get("win_rate") or 0)
    pnl = float(summary.get("total_pnl_quote") or 0)
    pnl_pct = float(summary.get("total_pnl_pct") or 0)
    equity = float(summary.get("equity") or 0)
    dd = float(summary.get("drawdown_pct") or 0)
    lines = [
        f"📊 <b>Daily Report</b> {date}",
        f"",
        f"💰 Equity: <b>${equity:,.2f}</b> | DD: {dd:+.2f}%",
        f"📈 Trades: {trades} | WR: {wr:.1f}% ({wins}W/{trades-wins}L)",
        f"💵 PnL: <b>{pnl:+.2f} USDT</b> ({pnl_pct:+.2f}%)",
    ]
    # Open positions
    positions = summary.get("positions") or []
    if positions:
        lines.append(f"")
        lines.append(f"📂 <b>Open Positions ({len(positions)})</b>")
        for p in positions[:8]:
            pair = _escape(str(p.get("pair", "")))
            ppnl = float(p.get("pnl_pct", 0) or 0)
            hold = float(p.get("hold_min", 0) or 0)
            hold_str = f"{hold:.0f}m" if hold < 60 else f"{hold/60:.1f}h"
            style = _escape(str(p.get("style", "")))
            reason = _escape(str(p.get("entry_reason", ""))[:50])
            icon = "🟢" if ppnl > 0 else "🔴"
            line = f"{icon} {pair} {ppnl:+.1f}% ({hold_str})"
            if style:
                line += f" [{style}]"
            if reason:
                line += f" — {reason}"
            lines.append(line)
    # Strategies
    strategies = summary.get("strategies") or {}
    if isinstance(strategies, dict):
        active = [
            (name, row)
            for name, row in strategies.items()
            if isinstance(row, dict) and int(row.get("trades") or 0) > 0
        ]
        active.sort(key=lambda x: float(x[1].get("pnl_quote") or 0), reverse=True)
        if active:
            lines.append(f"")
            lines.append(f"🎯 <b>Strategies</b>")
            for name, row in active[:5]:
                n = int(row.get("trades") or 0)
                q = float(row.get("pnl_quote") or 0)
                swr = float(row.get("win_rate") or 0)
                lines.append(f"• {_escape(name)}: {n}t WR{swr:.0f}% {q:+.2f}")
    return "\n".join(lines)


def notify_daily_report(summary: dict[str, Any]) -> None:
    if not telegram_enabled() or not bool(getattr(config, "TELEGRAM_DAILY_REPORT_ENABLED", True)):
        return
    day = str(summary.get("date") or "").strip()
    if not day:
        return
    global _last_daily_report_date
    with _lock:
        if _last_daily_report_date == day:
            return
        _last_daily_report_date = day
    send_telegram_message(format_daily_report(summary))


def format_status_report(
    *,
    cycle: int,
    equity: float,
    cash: float,
    open_positions: int,
    capital_util_pct: float,
    trading_active: bool,
    pnl_quote: float = 0.0,
    pnl_pct: float = 0.0,
) -> str:
    mode = "🟢 LIVE" if trading_active else "⏸ PAUSED"
    util_target = float(getattr(config, "MAX_PORTFOLIO_USAGE_PCT", 0.80) or 0.80) * 100
    return (
        f"📡 <b>Status</b> cycle {cycle}\n"
        f"{mode}\n"
        f"Equity: <b>${equity:,.2f}</b> | Cash: ${cash:,.2f}\n"
        f"Open: {open_positions} | Util: {capital_util_pct:.1f}% "
        f"(target {util_target:.0f}%)\n"
        f"Session PnL: {pnl_quote:+.2f} USDT ({pnl_pct:+.2f}%)"
    )


def maybe_send_status_report(
    *,
    cycle: int,
    equity: float,
    cash: float,
    open_positions: int,
    capital_util_pct: float,
    trading_active: bool,
    pnl_quote: float = 0.0,
    pnl_pct: float = 0.0,
) -> None:
    every = int(getattr(config, "TELEGRAM_STATUS_EVERY_N_CYCLES", 0) or 0)
    if every <= 0 or int(cycle) % every != 0:
        return
    if not telegram_enabled() or not bool(getattr(config, "TELEGRAM_STATUS_REPORT_ENABLED", True)):
        return
    text = format_status_report(
        cycle=cycle,
        equity=equity,
        cash=cash,
        open_positions=open_positions,
        capital_util_pct=capital_util_pct,
        trading_active=trading_active,
        pnl_quote=pnl_quote,
        pnl_pct=pnl_pct,
    )
    send_telegram_message(text, disable_notification=True)


def send_test_message() -> bool:
    """Operator test — call from scripts/test_telegram_notify.py."""
    if not telegram_enabled():
        log.error("[TELEGRAM] disabled — set TELEGRAM_ENABLED=1, BOT_TOKEN, CHAT_ID")
        return False
    ex = str(getattr(config, "EXCHANGE", "bybit") or "bybit")
    text = (
        f"✅ <b>Jarvis Telegram OK</b>\n"
        f"Exchange: {_escape(ex)}\n"
        f"Time: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}\n\n"
        f"Ketik /help untuk perintah laporan."
    )
    return send_telegram_message(text)
