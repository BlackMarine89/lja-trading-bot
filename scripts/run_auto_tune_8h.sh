#!/usr/bin/env bash
set -Eeuo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOG_DIR="${PROJECT_DIR}/logs"
PID_FILE="${PROJECT_DIR}/data/auto_tune/autotune.pid"
HOURS="${AUTO_TUNE_HOURS:-8}"

mkdir -p "${PROJECT_DIR}/data/auto_tune" "${LOG_DIR}"
cd "${PROJECT_DIR}"

if [[ -f "${PID_FILE}" ]]; then
  old_pid="$(<"${PID_FILE}")"
  if [[ -n "${old_pid}" ]] && kill -0 "${old_pid}" 2>/dev/null; then
    echo "auto_tune already running pid=${old_pid}"
    exit 0
  fi
fi

export PATH="${PROJECT_DIR}/.venv/bin:/opt/anaconda3/bin:${PATH}"
export PYTHONUNBUFFERED=1

nohup python "${PROJECT_DIR}/scripts/auto_tune_8h.py" --hours "${HOURS}" >> "${LOG_DIR}/auto_tune_stdout.log" 2>> "${LOG_DIR}/auto_tune_stderr.log" &
echo $! > "${PID_FILE}"
echo "auto_tune started pid=$(<"${PID_FILE}") hours=${HOURS}"
