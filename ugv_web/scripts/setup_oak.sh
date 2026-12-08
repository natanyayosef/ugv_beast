#!/usr/bin/env bash
# ==============================================================================
# setup_oak.sh — One-time setup so the web UI can use the Luxonis OAK-D Lite
# as the bottom camera:
#   1. udev rule: lets a non-root user (the ugv-web service) open USB 03e7.
#   2. installs depthai into the same Python that start_web.sh runs,
#      pinning the existing numpy so picamera2/OpenCV keep working.
#   3. checks that depthai can see the camera.
# ==============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WEB_ROOT="$(dirname "${SCRIPT_DIR}")"
REPO_ROOT="$(dirname "${WEB_ROOT}")"

PYTHON_BIN=""
for candidate in \
    "${REPO_ROOT}/ugv_rpi/ugv-env/bin/python" \
    "/home/ws/ugv_rpi/ugv-env/bin/python" \
    "/home/ws/ugv_beast/ugv_rpi/ugv-env/bin/python" \
    "${WEB_ROOT}/backend/.venv/bin/python" \
    "$(command -v python3 || true)"; do
    if [ -n "${candidate}" ] && [ -x "${candidate}" ]; then
        PYTHON_BIN="${candidate}"
        break
    fi
done
if [ -z "${PYTHON_BIN}" ]; then
    echo "ERROR: Python 3 interpreter not found."
    exit 1
fi
echo "Python: ${PYTHON_BIN}"

echo "[1/3] Installing udev rule for OAK (USB vendor 03e7)..."
echo 'SUBSYSTEM=="usb", ATTRS{idVendor}=="03e7", MODE="0666"' | sudo tee /etc/udev/rules.d/80-movidius.rules > /dev/null
sudo udevadm control --reload-rules
sudo udevadm trigger

echo "[2/3] Installing depthai (keeping the current numpy version)..."
NUMPY_VER="$("${PYTHON_BIN}" -c 'import numpy; print(numpy.__version__)' 2>/dev/null || true)"
PIN=()
if [ -n "${NUMPY_VER}" ]; then
    echo "  -> numpy ${NUMPY_VER} stays pinned"
    PIN=("numpy==${NUMPY_VER}")
fi
"${PYTHON_BIN}" -m pip install "depthai>=2.24,<3" "${PIN[@]}"

echo "[3/3] Checking that depthai sees the OAK..."
"${PYTHON_BIN}" - <<'EOF'
import depthai as dai
print("depthai", dai.__version__)
free = dai.Device.getAllAvailableDevices()
allc = dai.Device.getAllConnectedDevices() if hasattr(dai.Device, "getAllConnectedDevices") else free
print(f"OAK devices: {len(allc)} connected, {len(free)} free")
if allc and not free:
    print("NOTE: the OAK is held by another process (ROS2?). The web UI can use it once that stops.")
if not allc:
    print("WARNING: no OAK found. Unplug and replug the camera, then run this script again.")
EOF

echo "Done. Restart the web UI: sudo systemctl restart ugv-web  (or ./start_web.sh)"
