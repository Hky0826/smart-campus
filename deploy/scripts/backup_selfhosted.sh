#!/usr/bin/env bash
# ==============================================================================
# Native Self-Hosted Smart Campus Backup Script (MySQL + runtime-data, No Docker)
# ==============================================================================
# Example daily cron (02:30 AM):
#   30 2 * * * /opt/smart-campus/deploy/scripts/backup_selfhosted.sh >> /var/log/smart-campus-backup.log 2>&1
# ==============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-/etc/smart-campus/production.env}"
BACKUP_ROOT="${BACKUP_ROOT:-/var/backups/smart-campus}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_DIR="${BACKUP_ROOT}/${TIMESTAMP}"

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

mkdir -p "${TARGET_DIR}"
echo "[$(date -u +%FT%TZ)] Starting native backup to ${TARGET_DIR}"

# 1. Consistent native MySQL dump (single-transaction, routines, triggers)
MYSQL_PWD="${DB_PASSWORD}" mysqldump \
    --host="${DB_HOST}" \
    --port="${DB_PORT}" \
    --user="${DB_USER}" \
    --single-transaction \
    --routines \
    --triggers \
    --quick \
    "${DB_NAME}" | gzip -9 > "${TARGET_DIR}/mysql_${DB_NAME}.sql.gz"

# 2. Archive persistent runtime-data (floorplans, uploaded RAG docs, snapshots)
if [[ -d "${RUNTIME_DIR}" ]]; then
    tar -czf "${TARGET_DIR}/runtime-data.tar.gz" -C "$(dirname "${RUNTIME_DIR}")" "$(basename "${RUNTIME_DIR}")"
fi

# 3. Record SHA-256 checksums for restore integrity verification
(cd "${TARGET_DIR}" && sha256sum ./* > SHA256SUMS)

# 4. Prune backups older than RETENTION_DAYS
find "${BACKUP_ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime +"${RETENTION_DAYS}" -exec rm -rf {} +

echo "[$(date -u +%FT%TZ)] Backup completed successfully: ${TARGET_DIR}"
