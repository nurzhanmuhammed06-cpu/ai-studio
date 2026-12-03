#!/usr/bin/env bash
# Prepare a fresh Ubuntu server for Wayne (AWS, Oracle, anything): swap, Docker, the code.
# Run as the normal user (ubuntu):
#   curl -fsSL https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/fervent-cerf-3az1e7/scripts/bootstrap_server.sh | bash
set -euo pipefail
BRANCH="${BRANCH:-claude/fervent-cerf-3az1e7}"
REPO="https://github.com/nurzhanmuhammed06-cpu/ai-studio.git"
SWAP_GB="${SWAP_GB:-4}"

echo "== swap ${SWAP_GB} GB"
if ! sudo swapon --show | grep -q /swapfile; then
  sudo fallocate -l "${SWAP_GB}G" /swapfile && sudo chmod 600 /swapfile
  sudo mkswap /swapfile >/dev/null && sudo swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
fi

echo "== docker"
if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sudo sh
fi
sudo systemctl enable --now docker >/dev/null

echo "== code (${BRANCH})"
if [ -d "$HOME/ai-studio/.git" ]; then
  git -C "$HOME/ai-studio" pull --ff-only
else
  git clone -b "$BRANCH" "$REPO" "$HOME/ai-studio"
fi
mkdir -p "$HOME/ai-studio/var"
echo
echo "Готово. Дальше: перенести .env и var со старого сервера (deploy/AWS.md, шаг 4)."
