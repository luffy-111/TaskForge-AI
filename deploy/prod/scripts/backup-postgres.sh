#!/usr/bin/env bash
# TaskForge AI — PostgreSQL Production Backup Script (Manual / Controlled Execution)
#
# Guarantees:
# - Uses pg_dump inside the dedicated taskforge-prod postgres container.
# - Never passes database passwords on the command line.
# - Sets umask 077 so backups are owner-readable only (600).
# - Writes to a temporary file, validates gzip integrity, and atomically renames on success.
# - Cleans up temporary files automatically on failure.
# - Prunes old backups beyond RETENTION_DAYS.
# - Does NOT install any cron job or systemd timer.

set -Eeuo pipefail
umask 077

COMPOSE_FILE="${COMPOSE_FILE:-/opt/taskforge/deploy/prod/docker-compose.yml}"
ENV_FILE="${ENV_FILE:-/opt/taskforge/deploy/prod/.env}"
BACKUP_DIR="${BACKUP_DIR:-/srv/backups/taskforge}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"

if ! [[ "${RETENTION_DAYS}" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: RETENTION_DAYS must be a positive integer (got: ${RETENTION_DAYS})" >&2
  exit 2
fi

if [[ ! -f "${COMPOSE_FILE}" ]]; then
  echo "ERROR: Compose file not found: ${COMPOSE_FILE}" >&2
  exit 1
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: Environment file not found: ${ENV_FILE}" >&2
  exit 1
fi

mkdir -p "${BACKUP_DIR}"
chmod 750 "${BACKUP_DIR}" || true

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET_FILE="${BACKUP_DIR}/taskforge-${TIMESTAMP}.sql.gz"
TMP_FILE="${TARGET_FILE}.tmp.$$"

cleanup() {
  if [[ -f "${TMP_FILE}" ]]; then
    rm -f "${TMP_FILE}"
  fi
}
trap cleanup EXIT

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Starting PostgreSQL backup -> ${TARGET_FILE}"

# Execute pg_dump inside the postgres container using its own environment variables;
# no credentials appear in host process arguments.
docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" exec -T postgres \
  sh -lc 'PGPASSWORD="$POSTGRES_PASSWORD" pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges --clean --if-exists' \
  | gzip -9 > "${TMP_FILE}"

if [[ ! -s "${TMP_FILE}" ]]; then
  echo "ERROR: Backup output is empty." >&2
  exit 1
fi

gzip -t "${TMP_FILE}"

mv -f "${TMP_FILE}" "${TARGET_FILE}"
sha256sum "${TARGET_FILE}" > "${TARGET_FILE}.sha256"

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Backup completed: ${TARGET_FILE}"

find "${BACKUP_DIR}" -maxdepth 1 -type f \
  \( -name 'taskforge-*.sql.gz' -o -name 'taskforge-*.sql.gz.sha256' \) \
  -mtime +"${RETENTION_DAYS}" \
  -delete

echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] Retention pruning completed (keep ${RETENTION_DAYS} days)."
