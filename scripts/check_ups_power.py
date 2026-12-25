#!/usr/bin/env python3
"""UPS power transition check — run from supervisor or cron."""
from __future__ import annotations

import os
import sys

_REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from core.ops.ups_power_guard import tick_ups_power_guard  # noqa: E402


def main() -> int:
    result = tick_ups_power_guard()
    if result.get("transition"):
        print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
