#!/usr/bin/env bash
# One-time setup of a fresh Ubuntu 24.04 server for the website + research APIs.
#
#   ssh root@SERVER_IP 'bash -s' < ops/bootstrap.sh
#
# Safe to run again. What it does:
#   - updates packages, turns on automatic security updates, sets the clock to UTC
#   - adds a 2 GB swap file (the stack's memory limits add up to most of a 4 GB server)
#   - creates the user `deploy` with root's SSH keys, passwordless sudo, and Docker access
#   - SSH: keys only, no root login (only after checking `deploy` has a key, so you cannot lock yourself out)
#   - firewall: only SSH, 80 and 443 open
#   - installs Docker Engine + Compose from Docker's own apt repository (skipped if Docker is there)
#   - clones research-api and the website into /srv (the stack keeps no data of its own: nothing to back up
#     except .env), and a cron job that redeploys when either repository has new commits
#
# Settings (environment): DEPLOY_USER (deploy), SWAP_GB (2), RA_REPO, WEBSITE_REPO, SRV (/srv)
set -euo pipefail
trap 'echo "$(basename "$0"): failed at line $LINENO: $BASH_COMMAND" >&2' ERR

DEPLOY_USER=${DEPLOY_USER:-deploy}
SWAP_GB=${SWAP_GB:-2}
SRV=${SRV:-/srv}
RA_REPO=${RA_REPO:-https://github.com/shibaji7/research-api.git}
WEBSITE_REPO=${WEBSITE_REPO:-https://github.com/shibaji7/shibaji7.github.io.git}
export DEBIAN_FRONTEND=noninteractive

say() { printf '\n== %s\n' "$*"; }
[ "$(id -u)" = 0 ] || { echo "Run as root."; exit 1; }
# shellcheck source=/dev/null
. /etc/os-release
[ "${ID:-}" = ubuntu ] || { echo "Ubuntu only (found ${ID:-unknown})."; exit 1; }
[ "${VERSION_ID:-}" = 24.04 ] || echo "Warning: written for Ubuntu 24.04, found ${VERSION_ID:-?}."

say "Packages and automatic security updates"
apt-get update -q
apt-get -y -q -o Dpkg::Options::=--force-confold upgrade
apt-get -y -q install ca-certificates curl git ufw unattended-upgrades cron gzip
cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
EOF
cat > /etc/systemd/system/weekly-restart.service <<'EOF'
[Unit]
Description=Weekly restart (applies security updates that need one)
[Service]
Type=oneshot
ExecStart=/usr/bin/systemctl --no-block reboot
EOF
cat > /etc/systemd/system/weekly-restart.timer <<'EOF'
[Unit]
Description=Restart every Sunday at 00:00 US Eastern time
[Timer]
OnCalendar=Sun *-*-* 00:00:00 America/New_York
AccuracySec=1min
Persistent=false
[Install]
WantedBy=timers.target
EOF
systemctl daemon-reload && systemctl enable --now weekly-restart.timer
timedatectl set-timezone UTC 2>/dev/null || ln -sf /usr/share/zoneinfo/UTC /etc/localtime

say "Swap (${SWAP_GB} GB)"
if swapon --show=NAME --noheadings | grep -q .; then
  echo "swap already on: $(swapon --show=NAME,SIZE --noheadings | tr '\n' ' ')"
else
  fallocate -l "${SWAP_GB}G" /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
  sysctl -q vm.swappiness=10 && echo 'vm.swappiness=10' > /etc/sysctl.d/90-swappiness.conf
fi

say "User ${DEPLOY_USER}"
id "$DEPLOY_USER" >/dev/null 2>&1 || adduser --disabled-password --gecos "" "$DEPLOY_USER" >/dev/null
home=$(getent passwd "$DEPLOY_USER" | cut -d: -f6)
install -d -m 700 -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$home/.ssh"
if [ -s /root/.ssh/authorized_keys ]; then
  touch "$home/.ssh/authorized_keys"
  # add root's keys that deploy does not have yet (skips blank lines and comments; last line may lack a newline)
  while IFS= read -r k || [ -n "$k" ]; do
    case "$k" in '' | '#'*) continue ;; esac
    grep -qxF -- "$k" "$home/.ssh/authorized_keys" || printf '%s\n' "$k" >> "$home/.ssh/authorized_keys"
  done < /root/.ssh/authorized_keys
  chown "$DEPLOY_USER:$DEPLOY_USER" "$home/.ssh/authorized_keys" && chmod 600 "$home/.ssh/authorized_keys"
fi
# checked before it goes into place: a broken sudoers file would lock sudo for everyone
tmp=$(mktemp)
echo "$DEPLOY_USER ALL=(ALL) NOPASSWD:ALL" > "$tmp"
visudo -cqf "$tmp"
install -m 440 -o root -g root "$tmp" "/etc/sudoers.d/90-$DEPLOY_USER" && rm -f "$tmp"

say "SSH: keys only, no root login"
if [ -s "$home/.ssh/authorized_keys" ]; then
  cat > /etc/ssh/sshd_config.d/10-hardening.conf <<EOF
PermitRootLogin no
PasswordAuthentication no
KbdInteractiveAuthentication no
AllowUsers $DEPLOY_USER
EOF
  mkdir -p /run/sshd   # sshd -t needs it; missing when sshd has not run since boot
  if ! sshd -t; then
    rm -f /etc/ssh/sshd_config.d/10-hardening.conf
    echo "sshd rejected the hardening settings; removed them, SSH left as it was" >&2
    exit 1
  fi
  # Ubuntu 24.04 starts sshd per connection (ssh.socket), so it may not be running to reload
  systemctl try-reload-or-restart ssh 2>/dev/null || systemctl try-reload-or-restart sshd
  echo "From now on: ssh $DEPLOY_USER@<server>"
else
  echo "SKIPPED: $DEPLOY_USER has no SSH key (root had none to copy). Add one, then run this script again."
fi

say "Firewall"
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 443/udp >/dev/null
ufw --force enable >/dev/null
ufw status | sed -n '1,12p'

say "Docker"
if command -v docker >/dev/null && docker compose version >/dev/null 2>&1; then
  echo "already installed: $(docker --version)"
else
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get -y -q install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi
if [ ! -s /etc/docker/daemon.json ]; then
  mkdir -p /etc/docker
  echo '{ "log-driver": "json-file", "log-opts": { "max-size": "10m", "max-file": "3" } }' > /etc/docker/daemon.json
  systemctl restart docker
fi
systemctl enable --now docker >/dev/null 2>&1 || true
usermod -aG docker "$DEPLOY_USER"

say "Code in ${SRV}"
install -d -o "$DEPLOY_USER" -g "$DEPLOY_USER" "$SRV/research-api" "$SRV/website"
clone() { # repo dir branch
  if [ -d "$2/.git" ]; then echo "$2: already cloned"
  # from $SRV: the caller's folder (e.g. /root) is not readable by $DEPLOY_USER
  else (cd "$SRV" && sudo -u "$DEPLOY_USER" git clone -q --branch "$3" "$1" "$2") && echo "$2: cloned"; fi
}
clone "$RA_REPO" "$SRV/research-api" main
clone "$WEBSITE_REPO" "$SRV/website" master

say "Automatic deploys (every 5 minutes, only when GitHub has new commits)"
cat > /etc/cron.d/research-autodeploy <<EOF
*/5 * * * * $DEPLOY_USER $SRV/research-api/ops/autodeploy.sh 2>&1 | logger -t autodeploy
EOF
chmod 644 /etc/cron.d/research-autodeploy

say "Done"
cat <<EOF
Next (as $DEPLOY_USER, see ops/README.md):
  1. ssh $DEPLOY_USER@<server>
  2. cd $SRV/research-api && cp .env.example .env && nano .env     (phase 1: api. only)
  3. ops/deploy.sh
EOF
