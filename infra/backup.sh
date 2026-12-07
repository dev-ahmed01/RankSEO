#!/bin/sh
# Runs inside the one-shot `backup` service (infra/docker-compose.prod.yml,
# profile "backup"). Takes a single pg_dump custom-format backup, prunes
# anything older than RANKSEO_BACKUP_RETENTION_DAYS (default 14), and exits.
# Never run as the long-lived db container's entrypoint - this is a
# separate, short-lived container that connects to `db` over the
# internal network, same as any other client would.
set -eu

RETENTION_DAYS="${RANKSEO_BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT_DIR="/backups"
OUT_FILE="${OUT_DIR}/rankseo-${TIMESTAMP}.dump"

mkdir -p "${OUT_DIR}"

echo "[$(date -u +%FT%TZ)] starting backup -> ${OUT_FILE}"
pg_dump -h "${PGHOST:-db}" -U "${POSTGRES_USER:-rankseo}" -d "${POSTGRES_DB:-rankseo}" \
    --format=custom --compress=6 --file="${OUT_FILE}"
echo "[$(date -u +%FT%TZ)] backup complete: $(du -h "${OUT_FILE}" | cut -f1)"

echo "[$(date -u +%FT%TZ)] pruning backups older than ${RETENTION_DAYS} days"
find "${OUT_DIR}" -name 'rankseo-*.dump' -mtime "+${RETENTION_DAYS}" -print -delete

echo "[$(date -u +%FT%TZ)] backup job finished"
