#!/usr/bin/env bash
# One-time provisioning of a fresh Ubuntu 24.04 VPS. Idempotent: safe to re-run.
# Run as root on the server:  ssh root@<server-ip> 'bash -s' < deploy/setup-vps.sh
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
APP_DIR=/opt/krok-labs

step() { echo "==> $*"; }

if [[ "$(id -u)" -ne 0 ]]; then
  echo "setup-vps.sh must run as root" >&2
  exit 1
fi

step "Timezone UTC"
timedatectl set-timezone UTC

step "Upgrading system packages"
apt-get update -q
apt-get upgrade -y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold
apt-get install -y -q ca-certificates curl gnupg rsync ufw fail2ban python3-systemd \
  unattended-upgrades

step "Enabling unattended security upgrades"
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
systemctl enable --now unattended-upgrades

step "Installing Docker Engine + compose plugin (official apt repository)"
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
# shellcheck disable=SC1091
UBUNTU_CODENAME="$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")"
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc]" \
  "https://download.docker.com/linux/ubuntu ${UBUNTU_CODENAME} stable" \
  > /etc/apt/sources.list.d/docker.list
apt-get update -q
apt-get install -y -q docker-ce docker-ce-cli containerd.io docker-buildx-plugin \
  docker-compose-plugin
systemctl enable --now docker

step "Firewall: allow 22, 80, 443 only"
ufw default deny incoming
ufw default allow outgoing
ufw allow 22/tcp
ufw allow 80/tcp
ufw allow 443
ufw --force enable

step "fail2ban for sshd"
# Ubuntu 24.04 sshd logs to the journal, hence the systemd backend.
cat > /etc/fail2ban/jail.d/sshd.local <<'EOF'
[sshd]
enabled = true
backend = systemd
EOF
systemctl enable fail2ban
systemctl restart fail2ban

step "Application directories under ${APP_DIR}"
mkdir -p "${APP_DIR}" "${APP_DIR}/backups" "${APP_DIR}/logs"
chmod 700 "${APP_DIR}/backups"

step "Done. Docker $(docker --version | cut -d' ' -f3 | tr -d ,), $(docker compose version --short)"
echo "Next: create ${APP_DIR}/.env.prod from deploy/.env.prod.example, then run deploy/deploy.sh from your workstation."
