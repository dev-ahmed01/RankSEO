#!/bin/sh
# Restores a pg_dump custom-format backup produced by backup.sh.
#
# DESTRUCTIVE: this drops and recreates the target database before
# restoring. Never run against a database you have not deliberately
# decided to overwrite. Intended use: standing up a fresh replacement
# server, or deliberately rolling back after a verified-bad deploy - not
# a routine operation.
#
# Usage (from the VPS, with the stack already up so `db` is reachable):
#   docker compose -f infra/docker-compose.prod.yml run --rm \
#       -v "$(pwd)/infra/backup.sh:/backup.sh:ro" \
#       --entrypoint /bin/sh backup /restore.sh /backups/rankseo-20260101T030000Z.dump
#
# Or, simpler, copy this script and the .dump file onto the VPS and run
# it directly with `psql`/`pg_restore` installed, pointed at the same
# RANKSEO_DATABASE_URL the api/worker containers use.
set -eu

DUMP_FILE="${1:?usage: restore.sh <path-to-dump-file>}"

if [ ! -f "${DUMP_FILE}" ]; then
    echo "No such file: ${DUMP_FILE}" >&2
    exit 1
fi

echo "About to DROP and recreate database '${POSTGRES_DB:-rankseo}' on host '${PGHOST:-db}'."
echo "This is destructive and cannot be undone. Type 'yes' to continue:"
read -r CONFIRM
if [ "${CONFIRM}" != "yes" ]; then
    echo "Aborted."
    exit 1
fi

echo "[$(date -u +%FT%TZ)] terminating existing connections"
psql -h "${PGHOST:-db}" -U "${POSTGRES_USER:-rankseo}" -d postgres -c \
    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${POSTGRES_DB:-rankseo}' AND pid <> pg_backend_pid();"

echo "[$(date -u +%FT%TZ)] dropping and recreating database"
psql -h "${PGHOST:-db}" -U "${POSTGRES_USER:-rankseo}" -d postgres -c "DROP DATABASE IF EXISTS ${POSTGRES_DB:-rankseo};"
psql -h "${PGHOST:-db}" -U "${POSTGRES_USER:-rankseo}" -d postgres -c "CREATE DATABASE ${POSTGRES_DB:-rankseo} OWNER ${POSTGRES_USER:-rankseo};"

echo "[$(date -u +%FT%TZ)] restoring from ${DUMP_FILE}"
pg_restore -h "${PGHOST:-db}" -U "${POSTGRES_USER:-rankseo}" -d "${POSTGRES_DB:-rankseo}" --no-owner --jobs=2 "${DUMP_FILE}"

echo "[$(date -u +%FT%TZ)] restore complete. Run 'docker compose -f infra/docker-compose.prod.yml run --rm migrate' next to apply any migrations newer than this backup."
