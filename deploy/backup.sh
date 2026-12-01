#!/usr/bin/env bash
# Daily Postgres dump on the VPS (cron, see deploy/crontab); keeps 14 days.
# Postgres is the only irreplaceable data; the parquet archive is re-downloadable.
# These dumps live on the same disk as the database: pull them off the server too
# (see docs/deploy.md, "Backups").
set -euo pipefail

cd /opt/krok-labs
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"
BACKUP_DIR=/opt/krok-labs/backups
RETENTION_DAYS=14
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET="${BACKUP_DIR}/krok-${TIMESTAMP}.sql.gz"

mkdir -p "${BACKUP_DIR}"
# Written under a temporary name first so a failed dump never looks like a good backup.
# --clean --if-exists makes the dump restorable over an existing database. The variables
# expand inside the postgres container, from its own environment.
# shellcheck disable=SC2016
${COMPOSE} exec -T postgres sh -c \
  'pg_dump --clean --if-exists --no-owner -U "$POSTGRES_USER" "$POSTGRES_DB"' \
  | gzip > "${TARGET}.partial"
mv "${TARGET}.partial" "${TARGET}"

find "${BACKUP_DIR}" -name 'krok-*.sql.gz' -mtime +$((RETENTION_DAYS - 1)) -delete
find "${BACKUP_DIR}" -name 'krok-*.sql.gz.partial' -mtime +1 -delete

echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup ok ${TARGET} $(du -h "${TARGET}" | cut -f1)"
