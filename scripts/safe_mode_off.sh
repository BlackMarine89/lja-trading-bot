#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
FLAG="${ROOT}/health/manual_safe_mode.flag"
rm -f "${FLAG}"
echo "manual safe mode OFF — flag removed"
