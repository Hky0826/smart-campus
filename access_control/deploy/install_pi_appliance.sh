#!/usr/bin/env bash
# ==============================================================================
# Raspberry Pi 5 / CM5 Kiosk Appliance Provisioning Script
# ==============================================================================
# Installs systemd services, hardware watchdog, volatile journald (eMMC wear
# protection), PipeWire WebRTC AEC, and daily local storage pruning.
#
# Usage:
#   sudo ./access_control/deploy/install_pi_appliance.sh [--mode kiosk|surveillance]
# ==============================================================================
set -euo pipefail

MODE="kiosk"
KIOSK_USER="${SUDO_USER:-pi}"
INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --mode)
            MODE="$2"
            shift 2
            ;;
        --user)
            KIOSK_USER="$2"
            shift 2
            ;;
        *)
            echo "Unknown option: $1" >&2
            exit 1
            ;;
    esac
done

if [[ "${EUID}" -ne 0 ]]; then
    echo "[ERROR] Run this script with sudo." >&2
    exit 1
fi

echo "============================================================"
echo "Provisioning Smart Campus Edge Appliance (${MODE})"
echo "Install Dir: ${INSTALL_DIR} | User: ${KIOSK_USER}"
echo "============================================================"

# 1. Protect eMMC/SD flash with volatile RAM-capped journald logs
mkdir -p /etc/systemd/journald.conf.d
cat > /etc/systemd/journald.conf.d/99-kiosk-emmc.conf <<'EOF'
[Journal]
Storage=volatile
RuntimeMaxUse=64M
MaxRetentionSec=3day
EOF
systemctl restart systemd-journald

# 2. Enable Linux hardware watchdog so frozen kiosks self-recover
mkdir -p /etc/systemd/system.conf.d
cat > /etc/systemd/system.conf.d/99-kiosk-watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15s
RebootWatchdogSec=2min
EOF

# 3. Install systemd unit(s)
install_unit() {
    local src="$1"
    local dst="$2"
    sed \
        -e "s|__INSTALL_DIR__|${INSTALL_DIR}|g" \
        -e "s|__KIOSK_USER__|${KIOSK_USER}|g" \
        "${src}" > "${dst}"
}

if [[ "${MODE}" == "kiosk" ]]; then
    install_unit "${INSTALL_DIR}/access_control/deploy/systemd/kiosk-face-api.service" \
        /etc/systemd/system/kiosk-face-api.service
    systemctl daemon-reload
    systemctl enable kiosk-face-api.service

    USER_HOME="$(getent passwd "${KIOSK_USER}" | cut -d: -f6)"
    USER_SYSTEMD_DIR="${USER_HOME}/.config/systemd/user"
    mkdir -p "${USER_SYSTEMD_DIR}"
    install_unit "${INSTALL_DIR}/access_control/deploy/systemd/kiosk-gui.service" \
        "${USER_SYSTEMD_DIR}/kiosk-gui.service"
    chown -R "${KIOSK_USER}:${KIOSK_USER}" "${USER_HOME}/.config/systemd"
    loginctl enable-linger "${KIOSK_USER}" || true

    # Configure PipeWire WebRTC AEC for the kiosk user
    if [[ -f "${INSTALL_DIR}/access_control/audio_io/setup_pi_aec.sh" ]]; then
        sudo -u "${KIOSK_USER}" bash "${INSTALL_DIR}/access_control/audio_io/setup_pi_aec.sh" || true
    fi
elif [[ "${MODE}" == "surveillance" ]]; then
    install_unit "${INSTALL_DIR}/access_control/deploy/systemd/surveillance.service" \
        /etc/systemd/system/surveillance.service
    systemctl daemon-reload
    systemctl enable surveillance.service
else
    echo "[ERROR] Unsupported --mode '${MODE}' (expected kiosk or surveillance)." >&2
    exit 1
fi

# 4. Schedule daily local SQLite/snapshot pruning (03:15 local time)
cat > /etc/cron.d/smart-campus-edge-prune <<EOF
15 3 * * * ${KIOSK_USER} ${INSTALL_DIR}/.venv/bin/python ${INSTALL_DIR}/access_control/deploy/prune_edge_storage.py >/dev/null 2>&1
EOF
chmod 0644 /etc/cron.d/smart-campus-edge-prune

echo "Provisioning complete. Reboot the Pi to activate watchdog and kiosk services."
