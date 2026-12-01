#!/usr/bin/env bash
# Daily research batch on the VPS (cron, see deploy/crontab): propose -> run -> review.
# Stages run in sequence and a failed stage does not stop the next one: run also picks up
# hypotheses left 'specced' by earlier days, review picks up any 'validated' ones.
# Survivors end 'reviewed' and wait for a human `engine research approve`.
# AI spend is capped by KROK_AI_MONTHLY_BUDGET_USD; propose/review stop at the cap.
set -uo pipefail

cd /opt/krok-labs || exit 1
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"
PROPOSE_COUNT="${PROPOSE_COUNT:-10}"

stage() {
  local name="$1"
  echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) research ${name} start"
  if ${COMPOSE} run --rm -T engine-cli engine research "$@"; then
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) research ${name} ok"
  else
    echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) research ${name} FAILED (exit $?), continuing"
  fi
}

stage propose --count "${PROPOSE_COUNT}"
stage run
stage review
${COMPOSE} run --rm -T engine-cli engine research status --limit 10 || true
