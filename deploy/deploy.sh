#!/usr/bin/env bash
# Ship the working tree to the VPS and (re)start the stack. Run from the repo root on your workstation:
#   deploy/deploy.sh <server-ip-or-host>      (or VPS_HOST=<host> deploy/deploy.sh)
# Re-running is the update procedure. Migrations run on every `up` via the migrate service.
# A working tree with uncommitted changes is refused unless confirmed (or ALLOW_DIRTY=1).
set -euo pipefail

VPS_HOST="${1:-${VPS_HOST:-}}"
REMOTE_DIR=/opt/krok-labs
COMPOSE="docker compose -f deploy/docker-compose.prod.yml --env-file .env.prod"
# Research reports shipped next to the code (small markdown files): the final exams and the
# validation reports. The server copies them into the krok_artifacts volume (/artifacts).
SHIPPED_ARTIFACT_DIRS=(artifacts/final-test artifacts/validation)

if [[ -z "${VPS_HOST}" ]]; then
  echo "usage: deploy/deploy.sh <vps-host>   (or set VPS_HOST)" >&2
  exit 1
fi
if [[ ! -f deploy/docker-compose.prod.yml ]]; then
  echo "run deploy/deploy.sh from the repo root" >&2
  exit 1
fi

COMMIT="$(git rev-parse HEAD)"
DIRTY=false
if [[ -n "$(git status --porcelain)" ]]; then
  DIRTY=true
  if [[ "${ALLOW_DIRTY:-0}" != "1" ]]; then
    git status --short >&2
    echo "The working tree has uncommitted changes; the release would not match ${COMMIT:0:7}." >&2
    read -r -p "Deploy it anyway (recorded as dirty)? [y/N] " answer || answer=""
    if [[ "${answer}" != "y" && "${answer}" != "Y" ]]; then
      echo "Aborted. Commit first, or rerun with ALLOW_DIRTY=1." >&2
      exit 1
    fi
  fi
fi

echo "Deploying ${COMMIT:0:7} (dirty=${DIRTY}) to root@${VPS_HOST}:${REMOTE_DIR}"
echo "  1. write RELEASE, rsync the repo (no .git, data, secrets, build outputs; VPS-only files are kept)"
echo "  2. rsync ${SHIPPED_ARTIFACT_DIRS[*]} to ${REMOTE_DIR}/shipped-artifacts"
echo "  3. check ${REMOTE_DIR}/.env.prod exists"
echo "  4. ${COMPOSE} build"
echo "  5. ${COMPOSE} up -d --remove-orphans   (migrate runs first, then api, scanner, web, caddy)"
echo "  6. deploy/upgrade-db-role.sh   (the krok_app role and its grants, idempotent)"
echo "  7. copy the shipped artifacts into the krok_artifacts volume"
echo "  8. install deploy/crontab as /etc/cron.d/krok-labs"
echo

# Release provenance: shipped with the tree, baked into the engine image, served by
# /v1/health. Gitignored; rewritten on every deploy.
cat > RELEASE <<EOF
commit=${COMMIT}
dirty=${DIRTY}
deployed_at=$(date -u +%Y-%m-%dT%H:%M:%SZ)
EOF

# --delete keeps the server a mirror of the working tree; excluded paths are never deleted
# on the receiver, which is what protects .env.prod, backups/, logs/ and shipped-artifacts/.
rsync -az --delete \
  --exclude .git \
  --exclude data \
  --exclude artifacts \
  --exclude shipped-artifacts \
  --exclude backups \
  --exclude logs \
  --exclude node_modules \
  --exclude .next \
  --exclude .venv \
  --exclude __pycache__ \
  --exclude '*.pyc' \
  --exclude .mypy_cache \
  --exclude .ruff_cache \
  --exclude .pytest_cache \
  --exclude '*.tsbuildinfo' \
  --exclude .DS_Store \
  --exclude .env \
  --exclude .env.local \
  --exclude .env.prod \
  --exclude .claude \
  ./ "root@${VPS_HOST}:${REMOTE_DIR}/"

shipped=()
for directory in "${SHIPPED_ARTIFACT_DIRS[@]}"; do
  if [[ -d "${directory}" ]]; then
    shipped+=("${directory}")
  else
    echo "note: ${directory} does not exist here, not shipped" >&2
  fi
done
if [[ ${#shipped[@]} -gt 0 ]]; then
  # No --delete: reports written on the server stay; same-named files are refreshed.
  rsync -az "${shipped[@]}" "root@${VPS_HOST}:${REMOTE_DIR}/shipped-artifacts/"
fi

# shellcheck disable=SC2087  # COMPOSE and REMOTE_DIR are meant to expand locally.
ssh "root@${VPS_HOST}" bash -s <<EOF
set -euo pipefail
cd "${REMOTE_DIR}"
if [[ ! -f .env.prod ]]; then
  echo "${REMOTE_DIR}/.env.prod is missing. On the server:" >&2
  echo "  cp ${REMOTE_DIR}/deploy/.env.prod.example ${REMOTE_DIR}/.env.prod" >&2
  echo "  chmod 600 ${REMOTE_DIR}/.env.prod && nano ${REMOTE_DIR}/.env.prod" >&2
  echo "then re-run deploy/deploy.sh." >&2
  exit 1
fi
chmod 600 .env.prod
mkdir -p backups logs shipped-artifacts
echo "==> build"
${COMPOSE} build
echo "==> up"
${COMPOSE} up -d --remove-orphans
echo "==> database role"
deploy/upgrade-db-role.sh
echo "==> research artifacts into the krok_artifacts volume (/artifacts)"
${COMPOSE} run --rm --no-deps -T -v "${REMOTE_DIR}/shipped-artifacts:/shipped:ro" \
  engine-cli sh -c 'cp -R /shipped/. /artifacts/ && ls /artifacts'
echo "==> cron"
install -m 644 -o root -g root deploy/crontab /etc/cron.d/krok-labs
echo "==> status"
${COMPOSE} ps
EOF

echo
echo "Deployed ${COMMIT:0:7}. First time only: ssh root@${VPS_HOST} ${REMOTE_DIR}/deploy/bootstrap-data.sh"
