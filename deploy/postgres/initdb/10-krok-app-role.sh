#!/usr/bin/env bash
# Runs once, when the postgres container initializes an EMPTY data directory (official
# image, /docker-entrypoint-initdb.d). Existing databases get the role from
# deploy/upgrade-db-role.sh instead. POSTGRES_APP_PASSWORD comes from .env.prod via compose.
set -euo pipefail

psql -v ON_ERROR_STOP=1 \
  -v app_password="${POSTGRES_APP_PASSWORD:?POSTGRES_APP_PASSWORD is not set}" \
  -v owner_role="${POSTGRES_USER}" \
  -v database_name="${POSTGRES_DB}" \
  --username "${POSTGRES_USER}" --dbname "${POSTGRES_DB}" \
  -f /krok/app-role.sql
