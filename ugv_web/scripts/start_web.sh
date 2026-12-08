#!/usr/bin/env bash
# ==============================================================================
# start_web.sh — Start the new UGV Beast Unified Web & PWA Interface on port 5000
# Automatically frees /dev/ttyAMA0, Picamera2, and port 5000 if legacy app.py is running.
# ==============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEB_ROOT="$(dirname "${SCRIPT_DIR}")"
REPO_ROOT="$(dirname "${WEB_ROOT}")"
BACKEND_DIR="${WEB_ROOT}/backend"

export UGV_WEB_HOST="${UGV_WEB_HOST:-0.0.0.0}"
export UGV_WEB_PORT="${UGV_WEB_PORT:-5000}"
export PYTHONUNBUFFERED=1  # so print() reaches journalctl immediately
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"

# 1. Stop legacy ugv_rpi/app.py if running so /dev/ttyAMA0, camera, and port 5000 are free
if pgrep -f "ugv_rpi/app.py" > /dev/null 2>&1; then
    echo "[UGV Web] Stopping legacy ugv_rpi/app.py to release serial & camera..."
    pkill -f "ugv_rpi/app.py" || true
    sleep 1
fi

# Also stop previous ugv_web instance if restarting
if pgrep -f "ugv_web/backend/main.py" > /dev/null 2>&1; then
    echo "[UGV Web] Restarting existing ugv_web/backend/main.py..."
    pkill -f "ugv_web/backend/main.py" || true
    sleep 1
fi

# 2. Locate the Python interpreter (prefer existing Raspberry Pi ugv-env virtualenv)
PYTHON_BIN=""
for candidate in \
    "${REPO_ROOT}/ugv_rpi/ugv-env/bin/python" \
    "/home/ws/ugv_rpi/ugv-env/bin/python" \
    "/home/ws/ugv_beast/ugv_rpi/ugv-env/bin/python" \
    "${BACKEND_DIR}/.venv/bin/python" \
    "$(command -v python3 || true)"; do
    if [ -n "${candidate}" ] && [ -x "${candidate}" ]; then
        PYTHON_BIN="${candidate}"
        break
    fi
done

if [ -z "${PYTHON_BIN}" ]; then
    echo "[UGV Web] ERROR: Could not find Python 3 interpreter."
    exit 1
fi

IP_ADDR="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo "=========================================================="
echo " UGV Beast Unified Web Interface"
echo " Python : ${PYTHON_BIN}"
echo " URL    : http://${IP_ADDR:-localhost}:${UGV_WEB_PORT}"
echo "=========================================================="

cd "${BACKEND_DIR}"
exec "${PYTHON_BIN}" "${BACKEND_DIR}/main.py"
