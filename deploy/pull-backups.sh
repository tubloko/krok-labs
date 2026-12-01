#!/bin/bash
# Pull the VPS's daily Postgres dumps to your workstation (off-box copy, fix wave 2); keeps the
# newest KEEP_COUNT locally. Run by hand or daily by launchd
# (deploy/com.kroklabs.backup-pull.plist, docs/deploy.md "Backups"):
#   deploy/pull-backups.sh <server-ip-or-host>      (or VPS_HOST=<host>)
# Written for the macOS system bash 3.2. Needs key-based ssh to root@<host> without a
# passphrase prompt (launchd has no terminal to ask in).
set -euo pipefail

VPS_HOST="${1:-${VPS_HOST:-}}"
BACKUP_DIR="${KROK_BACKUP_DIR:-${HOME}/krok-backups}"
KEEP_COUNT="${KEEP_COUNT:-30}"
REMOTE_BACKUPS=/opt/krok-labs/backups/

if [[ -z "${VPS_HOST}" ]]; then
  echo "usage: deploy/pull-backups.sh <vps-host>   (or set VPS_HOST)" >&2
  exit 1
fi
mkdir -p "${BACKUP_DIR}"

# Finished dumps only: backup.sh writes *.sql.gz.partial first and renames when done.
rsync -av --include 'krok-*.sql.gz' --exclude '*' \
  -e "ssh -o BatchMode=yes -o ConnectTimeout=20" \
  "root@${VPS_HOST}:${REMOTE_BACKUPS}" "${BACKUP_DIR}/"

# Names carry a UTC timestamp (krok-20261110T021000Z.sql.gz), so name order is age order.
newest=""
count=0
while IFS= read -r dump; do
  count=$((count + 1))
  if [[ -z "${newest}" ]]; then
    newest="${dump}"
  fi
  if [[ ${count} -gt ${KEEP_COUNT} ]]; then
    rm -f "${dump}"
  fi
done < <(find "${BACKUP_DIR}" -maxdepth 1 -name 'krok-*.sql.gz' -type f | sort -r)

if [[ -z "${newest}" ]]; then
  echo "no dumps found on ${VPS_HOST}:${REMOTE_BACKUPS}" >&2
  exit 1
fi
gzip -t "${newest}"
echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) pulled; newest $(basename "${newest}") verified," \
  "$(find "${BACKUP_DIR}" -maxdepth 1 -name 'krok-*.sql.gz' -type f | wc -l | tr -d ' ') kept"
