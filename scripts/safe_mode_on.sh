#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FLAG="${ROOT}/health/manual_safe_mode.flag"
mkdir -p "${ROOT}/health"
date "+%Y-%m-%d %H:%M:%S %z" > "${FLAG}"
echo "manual safe mode ON — flag=${FLAG}"
echo "Trading blocked on next health tick (or restart bot to apply immediately)."
