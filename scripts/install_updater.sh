#!/usr/bin/env bash
# One-time setup of /update on the Wayne server: a systemd service that rebuilds and restarts Wayne when the
# bot asks for it (var/update/request.json). Run from the repository:  sudo bash scripts/install_updater.sh
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
OWNER="${SUDO_USER:-$(stat -c %U "$REPO")}"
[ "$(id -u)" = 0 ] || { echo "Запустите через sudo: sudo bash scripts/install_updater.sh"; exit 1; }

mkdir -p "$REPO/var/update/patches"
chown 10001:10001 "$REPO/var/update" "$REPO/var/update/patches"   # the bot (uid 10001) writes requests here
# The watchdog runs from a copy outside the repository: upgrade control may rewrite any file of the bot,
# this script included, but the running safety net changes only when the owner runs this installer again.
install -D -m 0755 "$REPO/scripts/wayne_updater.sh" /usr/local/lib/wayne/wayne_updater.sh
install -D -m 0755 "$REPO/scripts/bruce_host.sh" /usr/local/lib/wayne/bruce_host.sh
mkdir -p "$REPO/var/host/pending"
chown 10001:10001 "$REPO/var/host" "$REPO/var/host/pending"
chmod 0700 "$REPO/var/host/pending"

cat > /etc/systemd/system/wayne-update.service <<EOF
[Unit]
Description=Bruce self-update and upgrade control watchdog
After=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash /usr/local/lib/wayne/wayne_updater.sh $REPO $OWNER
TimeoutStartSec=1800
EOF

cat > /etc/systemd/system/wayne-update.path <<EOF
[Unit]
Description=Watch for Wayne update requests

[Path]
PathExists=$REPO/var/update/request.json

[Install]
WantedBy=multi-user.target
EOF

# Bruce's hands on the server: commands of the coding agents (after the owner's «Да» where needed) and the
# owner's keys into .env (scripts/bruce_host.sh, app/host.py)
cat > /etc/systemd/system/wayne-host.service <<EOF
[Unit]
Description=Bruce host requests (agent commands, owner's keys)
After=docker.service

[Service]
Type=oneshot
ExecStart=/bin/bash /usr/local/lib/wayne/bruce_host.sh $REPO $OWNER
TimeoutStartSec=3600
EOF

cat > /etc/systemd/system/wayne-host.path <<EOF
[Unit]
Description=Watch for Bruce host requests

[Path]
PathExistsGlob=$REPO/var/host/*.req.json

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now wayne-update.path >/dev/null
systemctl enable --now wayne-host.path >/dev/null
date +%s > "$REPO/var/host/installed"
chown 10001:10001 "$REPO/var/host/installed"
runuser -u "$OWNER" -- git -C "$REPO" log -1 --format='{"rev":"%H","subject":"%s","date":"%cI"}' \
  > "$REPO/var/update/version.json"
date +%s > "$REPO/var/update/installed"
chown 10001:10001 "$REPO/var/update/version.json" "$REPO/var/update/installed"
cd "$REPO" && docker compose up -d --build studio >/dev/null 2>&1 || true
echo "Готово: служба обновления включена. Теперь в Telegram: /update"
