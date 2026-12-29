#!/usr/bin/env bash
# Provision the Skyloft dev VM. Run once, as root, inside the VM:
#
#     sudo bash bootstrap.sh          # Debian with sudo
#     su -c 'bash bootstrap.sh'       # Debian with a root password and no sudo
#
# Creates a bare repository the host pushes to (/srv/skyloft.git), a working checkout the
# core runs from (/srv/skyloft), and a systemd unit. Idempotent: running it twice is safe.
#
# Debian specifics: the installer only adds the user to `sudo` when the root password is
# left empty, so this installs sudo and fixes the group membership itself.
#
# It does NOT touch the network configuration: isolation comes from the VM adapters
# (host-only + NAT, never bridged), not from a firewall that could lock you out.

set -euo pipefail

SKYLOFT_USER="${SKYLOFT_USER:-skyloft}"
SKYLOFT_PORT="${SKYLOFT_PORT:-8000}"
BARE=/srv/skyloft.git
WORK=/srv/skyloft
UV=/home/${SKYLOFT_USER}/.local/bin/uv

say() { printf '\n== %s\n' "$*"; }

[ "$(id -u)" -eq 0 ] || { echo "run me with sudo" >&2; exit 1; }

say "packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git curl ca-certificates sudo build-essential sqlite3 >/dev/null

say "user ${SKYLOFT_USER}"
if ! id "${SKYLOFT_USER}" >/dev/null 2>&1; then
    adduser --disabled-password --gecos "" "${SKYLOFT_USER}"
fi
# Debian skips this when a root password was set during install.
if ! id -nG "${SKYLOFT_USER}" | grep -w sudo >/dev/null; then
    usermod -aG sudo "${SKYLOFT_USER}"
fi

say "uv"
if [ ! -x "${UV}" ]; then
    sudo -u "${SKYLOFT_USER}" sh -c 'curl -LsSf https://astral.sh/uv/install.sh | sh'
fi

say "bare repository ${BARE}"
mkdir -p /srv
if [ ! -d "${BARE}" ]; then
    git init --quiet --bare --initial-branch=main "${BARE}"
fi
cat > "${BARE}/hooks/post-receive" <<'HOOK'
#!/bin/sh
# Deploy on push: the checkout at /srv/skyloft always matches what the host pushed.
set -e
umask 022
git --git-dir=/srv/skyloft.git --work-tree=/srv/skyloft checkout -f main
HOOK
chmod 0755 "${BARE}/hooks/post-receive"
chown -R "${SKYLOFT_USER}:${SKYLOFT_USER}" "${BARE}"

say "working checkout ${WORK}"
mkdir -p "${WORK}"
chown "${SKYLOFT_USER}:${SKYLOFT_USER}" "${WORK}"
sudo -u "${SKYLOFT_USER}" git config --global --add safe.directory "${WORK}"
if [ ! -f "${WORK}/.env" ]; then
    cat > "${WORK}/.env" <<ENV
SKYLOFT_HOME=${WORK}
SKYLOFT_HOST=0.0.0.0
SKYLOFT_PORT=${SKYLOFT_PORT}
SKYLOFT_LOG_LEVEL=info
ENV
    chown "${SKYLOFT_USER}:${SKYLOFT_USER}" "${WORK}/.env"
fi

say "systemd unit"
cat > /etc/systemd/system/skyloft.service <<UNIT
[Unit]
Description=Skyloft core (public instance, dev VM)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${SKYLOFT_USER}
WorkingDirectory=${WORK}
EnvironmentFile=${WORK}/.env
ExecStart=${UV} run skyloft serve
Restart=on-failure
RestartSec=2

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --quiet skyloft.service

say "passwordless restart (the only sudo the deploy needs)"
cat > /etc/sudoers.d/skyloft-deploy <<SUDO
${SKYLOFT_USER} ALL=(root) NOPASSWD: /bin/systemctl restart skyloft.service, /bin/systemctl stop skyloft.service, /bin/systemctl start skyloft.service, /bin/systemctl status skyloft.service
SUDO
chmod 0440 /etc/sudoers.d/skyloft-deploy
visudo -cqf /etc/sudoers.d/skyloft-deploy

cat <<DONE

Provisioned. Nothing is running yet: the checkout is empty until the first push.

On the host:

    git remote add vm ${SKYLOFT_USER}@<vmnet1-address>:${BARE}
    git push vm main
    ./scripts/vm/deploy.ps1 -Vm <vmnet1-address>

Then browse to http://<vmnet1-address>:${SKYLOFT_PORT}
DONE
