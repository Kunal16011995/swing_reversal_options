#!/usr/bin/env bash
#
# Deploy Swing Reversal Dhan Bot to VPS (binary-only version)
# Run this script ON the VPS as root.
#
# This script accepts EITHER:
#   - a pre-extracted build directory at /tmp/Swing_Reversal_Harry_build, OR
#   - a deployment zip at /tmp/vps_deploy_package.zip (created by package_for_vps.py)
#
# It builds the PyInstaller binary, then installs ONLY the binary + dashboard
# + .env into the production directory. No Python source remains
# in /home/Harry_bot_testing/Swing_Reversal_Harry.
#
# Usage:
#   scp vps_deploy_package.zip root@157.20.183.78:/tmp/
#   scp deploy_to_vps.sh root@157.20.183.78:/tmp/
#   ssh root@157.20.183.78 "bash /tmp/deploy_to_vps.sh"

set -euo pipefail

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------
BOT_USER="Harry_bot_testing"
PROJECT_NAME="Swing_Reversal_Harry"
BUILD_SRC="/tmp/${PROJECT_NAME}_build"
PROJECT_DST="/home/${BOT_USER}/${PROJECT_NAME}"
VENV_DIR="${BUILD_SRC}/venv"
PACKAGE_ZIP="/tmp/vps_deploy_package.zip"

# ---------------------------------------------------------------------------
# 1. Create bot user
# ---------------------------------------------------------------------------
echo "==> Creating user ${BOT_USER}..."
if id "${BOT_USER}" &>/dev/null; then
    echo "User ${BOT_USER} already exists."
else
    useradd -m -s /bin/bash "${BOT_USER}"
    echo "User ${BOT_USER} created."
fi

# ---------------------------------------------------------------------------
# 2. Install system dependencies
# ---------------------------------------------------------------------------
echo "==> Installing system packages..."
apt-get update
apt-get install -y python3 python3-pip python3-venv curl sqlite3

# ---------------------------------------------------------------------------
# 3. Extract deployment package if present
# ---------------------------------------------------------------------------
if [ ! -d "${BUILD_SRC}" ] && [ -f "${PACKAGE_ZIP}" ]; then
    echo "==> Extracting deployment package ${PACKAGE_ZIP}..."
    rm -rf "${BUILD_SRC}"
    if ! command -v unzip &>/dev/null; then
        echo "Installing unzip..."
        apt-get install -y unzip
    fi
    unzip -q -o "${PACKAGE_ZIP}" -d "${BUILD_SRC}"
    chown -R "${BOT_USER}:${BOT_USER}" "${BUILD_SRC}"
fi

# ---------------------------------------------------------------------------
# 4. Validate build source
# ---------------------------------------------------------------------------
echo "==> Validating build source at ${BUILD_SRC}..."
if [ ! -d "${BUILD_SRC}" ]; then
    echo "ERROR: Project source not found at ${BUILD_SRC}"
    echo "Upload the deployment package first:"
    echo "  scp vps_deploy_package.zip root@157.20.183.78:/tmp/"
    exit 1
fi
chown -R "${BOT_USER}:${BOT_USER}" "${BUILD_SRC}"

# ---------------------------------------------------------------------------
# 5. Create Python venv and install deps (in build dir)
# ---------------------------------------------------------------------------
echo "==> Setting up Python virtual environment for build..."
sudo -u "${BOT_USER}" bash <<EOF
set -e
cd "${BUILD_SRC}"
rm -rf venv
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install -r "swing_reversal_system 2/swing_reversal_system/requirements.txt"
pip install dhanhq uvicorn fastapi pandas pytz websockets pyinstaller
EOF

# ---------------------------------------------------------------------------
# 6. Build binary
# ---------------------------------------------------------------------------
echo "==> Building binary with PyInstaller..."
sudo -u "${BOT_USER}" bash <<EOF
set -e
cd "${BUILD_SRC}"
source venv/bin/activate
python build_binary.py
EOF

if [ ! -f "${BUILD_SRC}/dist/run_dhan_paper_stream" ]; then
    echo "ERROR: Binary build failed. ${BUILD_SRC}/dist/run_dhan_paper_stream not found."
    exit 1
fi

# ---------------------------------------------------------------------------
# 7. Prepare production directory (binary + dashboard only)
# ---------------------------------------------------------------------------
echo "==> Preparing production directory ${PROJECT_DST}..."
if [ -d "${PROJECT_DST}" ]; then
    rm -rf "${PROJECT_DST}"
fi
mkdir -p "${PROJECT_DST}"

# Copy binary
cp -a "${BUILD_SRC}/dist" "${PROJECT_DST}/dist"

# Copy dashboard files
cp -a "${BUILD_SRC}/dashboard.py" "${PROJECT_DST}/dashboard.py"
cp -a "${BUILD_SRC}/dashboard.html" "${PROJECT_DST}/dashboard.html" 2>/dev/null || true

# Copy data directory if present (backtest CSVs, etc.)
if [ -d "${BUILD_SRC}/swing_reversal_system 2/swing_reversal_system/data" ]; then
    cp -a "${BUILD_SRC}/swing_reversal_system 2/swing_reversal_system/data" "${PROJECT_DST}/data"
fi

# Ensure data subdirs exist for runtime
mkdir -p "${PROJECT_DST}/data/stream" "${PROJECT_DST}/data/events"

chown -R "${BOT_USER}:${BOT_USER}" "${PROJECT_DST}"

# ---------------------------------------------------------------------------
# 8. Create .env placeholder (credentials populated by external bot)
# ---------------------------------------------------------------------------
ENV_FILE="${PROJECT_DST}/.env"
echo "==> Creating .env placeholder..."
cat > "${ENV_FILE}" <<'EOF'
# Dhan credentials - populated automatically by the credential bot.
# Restart the swing-bot-* services after updating.
DHAN_CLIENT_ID=UPDATE_FROM_CREDENTIAL_BOT
DHAN_ACCESS_TOKEN=UPDATE_FROM_CREDENTIAL_BOT
SWING_SETUP=setup1
SWING_MODE=paper

# Telegram alerts
TELEGRAM_BOT_TOKEN=UPDATE_FROM_CREDENTIAL_BOT
TELEGRAM_CHAT_ID=UPDATE_FROM_CREDENTIAL_BOT
EOF
chown "${BOT_USER}:${BOT_USER}" "${ENV_FILE}"
chmod 600 "${ENV_FILE}"

# ---------------------------------------------------------------------------
# 9. Systemd services for bot — one per setup
# ---------------------------------------------------------------------------
echo "==> Installing systemd services..."

BOT_BINARY="${PROJECT_DST}/dist/run_dhan_paper_stream"

for setup in setup1 setup2 setup3; do
    cat > "/etc/systemd/system/swing-bot-${setup}.service" <<EOF
[Unit]
Description=Swing Reversal Dhan Paper Bot (${setup})
After=network.target

[Service]
Type=simple
User=${BOT_USER}
WorkingDirectory=${PROJECT_DST}
EnvironmentFile=${ENV_FILE}
Environment="SWING_SETUP=${setup}"
Environment="TRADE_SETUPS_DB=${PROJECT_DST}/trade_setups_${setup}.db"
Environment="SWING_WORK_DIR=${PROJECT_DST}"
Environment="TMPDIR=/var/tmp"
Environment="TEMP=/var/tmp"
ExecStart=${BOT_BINARY}
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF
done

# Dashboard needs its own venv with FastAPI/pandas. We reuse the build venv
# or create a minimal runtime venv in the production directory.
DASH_VENV="${PROJECT_DST}/venv"
if [ ! -d "${DASH_VENV}" ]; then
    echo "==> Creating minimal dashboard runtime venv..."
    sudo -u "${BOT_USER}" bash <<EOF
set -e
python3 -m venv "${DASH_VENV}"
source "${DASH_VENV}/bin/activate"
pip install --upgrade pip
pip install uvicorn fastapi pandas pytz
EOF
fi

cat > /etc/systemd/system/swing-dashboard.service <<EOF
[Unit]
Description=Swing Reversal Dashboard Backend
After=network.target

[Service]
Type=simple
User=${BOT_USER}
WorkingDirectory=${PROJECT_DST}
Environment="DASHBOARD_PORT=8050"
Environment="PATH=${DASH_VENV}/bin:/usr/local/bin:/usr/bin:/bin"
ExecStart=${DASH_VENV}/bin/python dashboard.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable swing-bot-setup1 swing-bot-setup2 swing-bot-setup3 swing-dashboard

# ---------------------------------------------------------------------------
# 10. Firewall
# ---------------------------------------------------------------------------
echo "==> Configuring firewall..."
if command -v ufw &>/dev/null; then
    ufw allow OpenSSH >/dev/null || true
    # Dashboard is accessed via SSH tunnel; do NOT expose 8050 publicly.
    ufw --force enable
fi

# ---------------------------------------------------------------------------
# 11. Optional cleanup of build source
# ---------------------------------------------------------------------------
echo "==> Build source kept at ${BUILD_SRC} (remove manually with: rm -rf ${BUILD_SRC})"

# ---------------------------------------------------------------------------
# 12. Done
# ---------------------------------------------------------------------------
echo ""
echo "=========================================================="
echo " Binary-only deployment complete."
echo "=========================================================="
echo ""
echo "Production directory: ${PROJECT_DST}"
echo "Contents:"
ls -la "${PROJECT_DST}"
echo ""
echo "Next steps:"
echo "  1. Have the credential bot write Dhan credentials to:"
echo "     ${ENV_FILE}"
echo "  2. Then start all setups: systemctl start swing-bot-setup1 swing-bot-setup2 swing-bot-setup3"
echo "  3. Start dashboard:         systemctl start swing-dashboard"
echo "  4. View logs:"
echo "     journalctl -u swing-bot-setup1 -f"
echo "     journalctl -u swing-bot-setup2 -f"
echo "     journalctl -u swing-bot-setup3 -f"
echo "     journalctl -u swing-dashboard -f"
echo ""
echo "Access dashboard via SSH tunnel:"
echo "  ssh -L 8050:localhost:8050 root@157.20.183.78"
echo "Then open http://localhost:8050 on your laptop."
echo ""
