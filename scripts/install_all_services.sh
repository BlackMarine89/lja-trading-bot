#!/usr/bin/env bash
# Install bot + supervisor + HTML dashboard LaunchAgents (Terminal.app only).
# Streamlit forensics (8503) is opt-in — see scripts/install_dashboard_service.sh
set -Eeuo pipefail
IFS=$'\n\t'

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

bash "${PROJECT_DIR}/scripts/install_trading_bot_service.sh"
bash "${PROJECT_DIR}/scripts/install_html_dashboard_service.sh"
