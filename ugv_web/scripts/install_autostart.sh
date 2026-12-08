#!/usr/bin/env bash
# ==============================================================================
# install_autostart.sh — Switch robot boot autostart from legacy ugv_rpi/app.py
# to the new UGV Beast Unified Web Interface (systemd service).
# ==============================================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$(whoami)}"
USER_UID="$(id -u "${RUN_USER}")"

echo "[1/3] Disabling legacy ugv_rpi/app.py @reboot cron job (if present)..."
if crontab -u "${RUN_USER}" -l 2>/dev/null | grep -q "ugv_rpi/app.py"; then
    crontab -u "${RUN_USER}" -l 2>/dev/null | sed '/ugv_rpi\/app\.py/s/^/# [disabled-by-ugv-web] /' | crontab -u "${RUN_USER}" -
    echo "  -> Legacy cron entry commented out (preserved safely)."
else
    echo "  -> No legacy cron entry found."
fi

chmod +x "${SCRIPT_DIR}/start_web.sh"

SERVICE_PATH="/etc/systemd/system/ugv-web.service"
echo "[2/3] Installing systemd service to ${SERVICE_PATH}..."
sudo tee "${SERVICE_PATH}" > /dev/null <<EOF
[Unit]
Description=UGV Beast Unified Web & PWA Interface
After=network.target sound.target

[Service]
Type=simple
User=${RUN_USER}
Environment=XDG_RUNTIME_DIR=/run/user/${USER_UID}
Environment=UGV_WEB_PORT=5000
ExecStart=${SCRIPT_DIR}/start_web.sh
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

echo "[3/3] Enabling and starting ugv-web.service..."
sudo systemctl daemon-reload
sudo systemctl enable ugv-web.service
sudo systemctl restart ugv-web.service

echo "Done! Check status anytime with: sudo systemctl status ugv-web.service"
