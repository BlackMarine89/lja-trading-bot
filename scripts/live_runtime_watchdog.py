#!/usr/bin/env python3
"""Supervisor entrypoint — 60s health checks with auto-restart."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core.ops.runtime_watchdog import run_forever

if __name__ == "__main__":
    run_forever()
