#!/usr/bin/env bash
# Run ONCE on the VPS after the first deploy: download the full candle archive into the
# krok_data volume (about an hour), then seed the scanner's hot candles from it.
#   ssh root@<server-ip> /opt/krok-labs/deploy/bootstrap-data.sh
# Safe to re-run: data-update only extends what is already stored, bootstrap upserts.
set -euo pipefail

cd /opt/krok-labs
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"

echo "==> engine data-update (full archive download, writes market_data_status)"
${COMPOSE} run --rm -T engine-cli engine data-update

echo "==> engine scanner bootstrap (hot_candles from the archive)"
${COMPOSE} run --rm -T engine-cli engine scanner bootstrap

echo "==> restarting the scanner so its next pass starts from the seeded tail"
${COMPOSE} restart scanner

echo "Done. Check: ${COMPOSE} run --rm -T engine-cli engine data-integrity"
