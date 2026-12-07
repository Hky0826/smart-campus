#!/usr/bin/env bash
# ==============================================================================
# Native Exabytes Ubuntu/Debian Server Provisioning Script (No Docker)
# ==============================================================================
# Installs native system dependencies, Python venv, React production bundle,
# systemd services (app + daily PDPA retention timer), Nginx site config, and
# daily backup cron.
#
# Usage:
#   sudo ./deploy/server/install_exabytes_server.sh --domain campus.example.edu
# ==============================================================================
set -euo pipefail

DOMAIN="campus.example.edu"
APP_USER="smartcampus"
INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --domain) DOMAIN="$2"; shift 2 ;;
        --user) APP_USER="$2"; shift 2 ;;
        *) echo "Unknown option: $1" >&2; exit 1 ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "[ERROR] Run this script with sudo." >&2
    exit 1
fi

echo "============================================================"
echo "Provisioning Native Smart Campus Server on Exabytes Linux"
echo "Install Dir: ${INSTALL_DIR} | User: ${APP_USER} | Domain: ${DOMAIN}"
echo "============================================================"

# 1. System packages (native MySQL, Redis, Node.js for Haraka, Nginx, Python, OpenCV libs)
apt-get update
apt-get install -y --no-install-recommends \
    python3 python3-venv python3-pip \
    mysql-server redis-server nodejs npm \
    nginx certbot python3-certbot-nginx \
    libgl1 libglib2.0-0 curl ca-certificates

# 2. Dedicated non-root service user
if ! id -u "${APP_USER}" >/dev/null 2>&1; then
    useradd --system --create-home --shell /bin/bash "${APP_USER}"
fi

# 3. Environment secrets directory
mkdir -p /etc/smart-campus /var/backups/smart-campus "${INSTALL_DIR}/runtime-data/private"
if [[ ! -f /etc/smart-campus/production.env ]]; then
    cp "${INSTALL_DIR}/.env.production.example" /etc/smart-campus/production.env
    chmod 600 /etc/smart-campus/production.env
    chown "${APP_USER}:${APP_USER}" /etc/smart-campus/production.env
    echo "[ACTION REQUIRED] Edit /etc/smart-campus/production.env with real secrets before starting!"
fi

chown -R "${APP_USER}:${APP_USER}" "${INSTALL_DIR}/runtime-data"

# 4. Python virtual environment + dependencies
if [[ ! -d "${INSTALL_DIR}/.venv" ]]; then
    sudo -u "${APP_USER}" python3 -m venv "${INSTALL_DIR}/.venv"
fi
sudo -u "${APP_USER}" "${INSTALL_DIR}/.venv/bin/pip" install --upgrade pip
sudo -u "${APP_USER}" "${INSTALL_DIR}/.venv/bin/pip" install torch --index-url https://download.pytorch.org/whl/cpu
sudo -u "${APP_USER}" "${INSTALL_DIR}/.venv/bin/pip" install -r "${INSTALL_DIR}/cloud/requirements.txt"

# 4b. Install self-hosted Haraka SMTP relay dependencies
chown -R "${APP_USER}:${APP_USER}" "${INSTALL_DIR}/cloud/haraka"
chmod +x "${INSTALL_DIR}/cloud/haraka/entrypoint.sh"
sudo -u "${APP_USER}" npm --prefix "${INSTALL_DIR}/cloud/haraka" install --omit=dev --no-audit --no-fund

# 4c. Build React dashboard Vite bundle if not already built & seed default floorplans
if [[ ! -f "${INSTALL_DIR}/cloud/dashboard/backend/app/static/vite/index.html" ]]; then
    sudo -u "${APP_USER}" npm --prefix "${INSTALL_DIR}/cloud/dashboard/frontend" ci --ignore-scripts --no-audit --no-fund
    sudo -u "${APP_USER}" npm --prefix "${INSTALL_DIR}/cloud/dashboard/frontend" run build
fi
mkdir -p "${INSTALL_DIR}/runtime-data/private/floorplans"
if [[ -d "${INSTALL_DIR}/cloud/dashboard/backend/seed_floorplans" ]]; then
    cp -n "${INSTALL_DIR}/cloud/dashboard/backend/seed_floorplans/"*.jpeg "${INSTALL_DIR}/runtime-data/private/floorplans/" 2>/dev/null || true
    chown -R "${APP_USER}:${APP_USER}" "${INSTALL_DIR}/runtime-data/private/floorplans"
fi

# 5. Install systemd services & daily PDPA retention timer
for unit in smart-campus-haraka.service smart-campus-server.service smart-campus-retention.service; do
    sed \
        -e "s|__INSTALL_DIR__|${INSTALL_DIR}|g" \
        -e "s|__APP_USER__|${APP_USER}|g" \
        "${INSTALL_DIR}/deploy/server/${unit}" > "/etc/systemd/system/${unit}"
done
cp "${INSTALL_DIR}/deploy/server/smart-campus-retention.timer" /etc/systemd/system/smart-campus-retention.timer

systemctl daemon-reload
systemctl enable mysql redis-server nginx
systemctl enable smart-campus-haraka.service smart-campus-server.service smart-campus-retention.timer

# 6. Install Nginx reverse proxy config
sed "s|SERVER_DOMAIN|${DOMAIN}|g" \
    "${INSTALL_DIR}/deploy/server/nginx-smart-campus.conf" > /etc/nginx/sites-available/smart-campus
ln -sf /etc/nginx/sites-available/smart-campus /etc/nginx/sites-enabled/smart-campus
nginx -t && systemctl reload nginx

# 7. Schedule daily native MySQL + runtime-data backup (02:30 AM)
chmod +x "${INSTALL_DIR}/deploy/scripts/backup_selfhosted.sh" "${INSTALL_DIR}/deploy/scripts/restore_selfhosted.sh"
cat > /etc/cron.d/smart-campus-backup <<EOF
30 2 * * * root ${INSTALL_DIR}/deploy/scripts/backup_selfhosted.sh >> /var/log/smart-campus-backup.log 2>&1
EOF
chmod 0644 /etc/cron.d/smart-campus-backup

echo "============================================================"
echo "Provisioning complete! Next steps:"
echo "  1. Fill in secrets in /etc/smart-campus/production.env"
echo "  2. Run Alembic baseline or upgrade:"
echo "     sudo -u ${APP_USER} ${INSTALL_DIR}/.venv/bin/alembic -c ${INSTALL_DIR}/cloud/dashboard/backend/alembic.ini upgrade head"
echo "  3. Enable HTTPS: sudo certbot --nginx -d ${DOMAIN}"
echo "  4. Start server: sudo systemctl start smart-campus-server smart-campus-retention.timer"
echo "============================================================"
