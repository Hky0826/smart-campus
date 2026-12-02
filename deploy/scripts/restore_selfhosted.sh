#!/usr/bin/env bash
# ==============================================================================
# Native Self-Hosted Smart Campus Restore Script (MySQL + runtime-data, No Docker)
# ==============================================================================
# Usage:
#   sudo ./deploy/scripts/restore_selfhosted.sh /var/backups/smart-campus/20261202T023000Z
# ==============================================================================
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: $0 <backup-directory>" >&2
    exit 1
fi

BACKUP_DIR="$1"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-/etc/smart-campus/production.env}"

if [[ ! -d "${BACKUP_DIR}" ]]; then
    echo "[ERROR] Backup directory not found: ${BACKUP_DIR}" >&2
    exit 1
fi

if [[ ! -f "${ENV_FILE}" ]]; then
    echo "[ERROR] Environment file not found: ${ENV_FILE}" >&2
    exit 1
fi

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

DB_HOST="${DB_HOST:-127.0.0.1}"
DB_PORT="${DB_PORT:-3306}"
DB_NAME="${DB_NAME:-biometric_rag_db}"
DB_USER="${DB_USER:-smart_campus_app}"
RUNTIME_DIR="${PRIVATE_STORAGE_ROOT:-${REPO_ROOT}/runtime-data}"
SQL_ARCHIVE="${BACKUP_DIR}/mysql_${DB_NAME}.sql.gz"

if [[ -f "${BACKUP_DIR}/SHA256SUMS" ]]; then
    echo "[1/3] Verifying backup checksums..."
    (cd "${BACKUP_DIR}" && sha256sum -c SHA256SUMS)
fi

if [[ -f "${SQL_ARCHIVE}" ]]; then
    echo "[2/3] Restoring native MySQL database '${DB_NAME}'..."
    gunzip -c "${SQL_ARCHIVE}" | MYSQL_PWD="${DB_PASSWORD}" mysql \
        --host="${DB_HOST}" \
        --port="${DB_PORT}" \
        --user="${DB_USER}" \
        "${DB_NAME}"
else
    echo "[WARN] MySQL archive not found at ${SQL_ARCHIVE}" >&2
fi

if [[ -f "${BACKUP_DIR}/runtime-data.tar.gz" ]]; then
    echo "[3/3] Restoring runtime-data to $(dirname "${RUNTIME_DIR}")..."
    mkdir -p "$(dirname "${RUNTIME_DIR}")"
    tar -xzf "${BACKUP_DIR}/runtime-data.tar.gz" -C "$(dirname "${RUNTIME_DIR}")"
fi

echo "Restore complete. Restart the service to reload in-memory caches:"
echo "  sudo systemctl restart smart-campus-server"
