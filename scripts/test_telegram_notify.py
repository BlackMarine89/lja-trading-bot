#!/usr/bin/env python3
"""Send a test message via configured Telegram bot."""

from __future__ import annotations

import os
import sys

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from core.ops.telegram_notifier import send_test_message, telegram_enabled


def main() -> int:
    if not telegram_enabled():
        print(
            "Telegram not configured.\n"
            "Set in .env:\n"
            "  TELEGRAM_ENABLED=1\n"
            "  TELEGRAM_BOT_TOKEN=<from @BotFather>\n"
            "  TELEGRAM_CHAT_ID=<your chat id>",
            file=sys.stderr,
        )
        return 1
    ok = send_test_message()
    print("OK — check Telegram" if ok else "FAILED — see logs")
    return 0 if ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
