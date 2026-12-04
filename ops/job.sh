# hosts: a1
# 2026-12-04T22:29:22Z
set -e
export DEBIAN_FRONTEND=noninteractive
sudo apt-get update -q >/dev/null
sudo apt-get install -y -q fail2ban unattended-upgrades git >/dev/null
curl -fsSL https://raw.githubusercontent.com/nurzhanmuhammed06-cpu/ai-studio/claude/quirky-thompson-kfy9b6/scripts/bootstrap_server.sh | SWAP_GB=8 BRANCH=claude/quirky-thompson-kfy9b6 bash
sudo usermod -aG docker ubuntu
sudo systemctl enable --now fail2ban >/dev/null
grep -E '^(PasswordAuthentication|PermitRootLogin)' /etc/ssh/sshd_config /etc/ssh/sshd_config.d/* 2>/dev/null || true
free -g | sed -n 2,3p; docker --version; git -C ~/ai-studio log -1 --oneline; git -C ~/ai-studio rev-parse --abbrev-ref HEAD
