#!/usr/bin/env bash
# Creates or updates the least-privilege role krok_app in the running production database
# (deploy/postgres/app-role.sql), as the owner role, inside the postgres container.
# Idempotent: deploy/deploy.sh runs it after every `up`; run it by hand on the server
# when upgrading an existing deployment (docs/deploy.md, "Database roles"):
#   /opt/krok-labs/deploy/upgrade-db-role.sh
set -euo pipefail

cd /opt/krok-labs
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"

# The variables expand inside the postgres container, from its own environment, so the
# password never appears on the host's command line.
# shellcheck disable=SC2016
${COMPOSE} exec -T postgres sh -c '
  psql -v ON_ERROR_STOP=1 --quiet \
    -v app_password="${POSTGRES_APP_PASSWORD:?POSTGRES_APP_PASSWORD is not set in .env.prod}" \
    -v owner_role="$POSTGRES_USER" \
    -v database_name="$POSTGRES_DB" \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    -f /krok/app-role.sql
'
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) role krok_app ensured"
