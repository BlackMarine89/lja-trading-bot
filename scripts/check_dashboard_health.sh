#!/usr/bin/env bash
# Dashboard health — HTML dashboard only (port 8600).
set -Eeuo pipefail
IFS=$'\n\t'

exec bash "$(cd "$(dirname "$0")" && pwd)/check_html_dashboard_health.sh" "$@"
