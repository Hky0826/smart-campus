#!/usr/bin/env bash
# ==============================================================================
# Self-Hosted Smart Campus Automated Backup Script (MySQL + runtime-data)
# ==============================================================================
# Example daily cron (02:30 AM):
#   30 2 * * * /opt/smart-campus/deploy/scripts/backup_selfhosted.sh >> /var/log/smart-campus-backup.log 2>&1
# ==============================================================================
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-${REPO_ROOT}/.env.production}"
COMPOSE_FILE="${COMPOSE_FILE:-${REPO_ROOT}/docker-compose.prod.yml}"
BACKUP_ROOT="${BACKUP_ROOT:-${REPO_ROOT}/backups}"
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

DB_NAME="${DB_NAME:-biometric_rag_db}"
DB_USER="${DB_USER:-smart_campus_app}"

mkdir -p "${TARGET_DIR}"
echo "[$(date -u +%FT%TZ)] Starting backup to ${TARGET_DIR}"

# 1. Consistent MySQL dump (single-transaction, routines, triggers)
docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" exec -T mysql \
    mysqldump \
    --single-transaction \
    --routines \
    --triggers \
    --quick \
    -u"${DB_USER}" \
    -p"${DB_PASSWORD}" \
    "${DB_NAME}" | gzip -9 > "${TARGET_DIR}/mysql_${DB_NAME}.sql.gz"

# 2. Archive persistent runtime-data (floorplans, uploaded RAG docs, snapshots)
if [[ -d "${REPO_ROOT}/runtime-data" ]]; then
    tar -czf "${TARGET_DIR}/runtime-data.tar.gz" -C "${REPO_ROOT}" runtime-data
fi

# 3. Record SHA-256 checksums for restore integrity verification
(cd "${TARGET_DIR}" && sha256sum ./* > SHA256SUMS)

# 4. Prune backups older than RETENTION_DAYS
find "${BACKUP_ROOT}" -mindepth 1 -maxdepth 1 -type d -mtime +"${RETENTION_DAYS}" -exec rm -rf {} +

echo "[$(date -u +%FT%TZ)] Backup completed successfully: ${TARGET_DIR}"
