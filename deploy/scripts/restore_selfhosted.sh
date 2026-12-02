#!/usr/bin/env bash
# ==============================================================================
# Self-Hosted Smart Campus Restore Script (MySQL + runtime-data)
# ==============================================================================
# Usage:
#   ./deploy/scripts/restore_selfhosted.sh /path/to/backups/20261202T023000Z
# ==============================================================================
set -euo pipefail

if [[ $# -lt 1 ]]; then
    echo "Usage: $0 <backup-directory>" >&2
    exit 1
fi

BACKUP_DIR="$1"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-${REPO_ROOT}/.env.production}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/docker-compose.prod.yml}"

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

DB_NAME="${DB_NAME:-biometric_rag_db}"
DB_USER="${DB_USER:-smart_campus_app}"
SQL_ARCHIVE="${BACKUP_DIR}/mysql_${DB_NAME}.sql.gz"

if [[ -f "${BACKUP_DIR}/SHA256SUMS" ]]; then
    echo "[1/3] Verifying backup checksums..."
    (cd "${BACKUP_DIR}" && sha256sum -c SHA256SUMS)
fi

if [[ -f "${SQL_ARCHIVE}" ]]; then
    echo "[2/3] Restoring MySQL database '${DB_NAME}'..."
    gunzip -c "${SQL_ARCHIVE}" | docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" exec -T mysql \
        mysql -u"${DB_USER}" -p"${DB_PASSWORD}" "${DB_NAME}"
else
    echo "[WARN] MySQL archive not found at ${SQL_ARCHIVE}" >&2
fi

if [[ -f "${BACKUP_DIR}/runtime-data.tar.gz" ]]; then
    echo "[3/3] Restoring runtime-data..."
    tar -xzf "${BACKUP_DIR}/runtime-data.tar.gz" -C "${REPO_ROOT}"
fi

echo "Restore complete. Restart the server container to reload in-memory caches:"
echo "  docker compose -f ${COMPOSE_FILE} --env-file ${ENV_FILE} restart server"
