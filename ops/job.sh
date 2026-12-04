# hosts: a1 aws old
# 2026-12-04T22:27:16Z
hostname; uname -m; uptime; df -h / | tail -1; free -g | sed -n 2p; command -v docker && docker ps --format '{{.Names}} {{.Status}}' 2>/dev/null || sudo docker ps --format '{{.Names}} {{.Status}}' 2>/dev/null; command -v tailscale && tailscale ip -4 2>/dev/null; ls ~/ai-studio 2>/dev/null | head -3; git -C ~/ai-studio rev-parse --abbrev-ref HEAD 2>/dev/null; git -C ~/ai-studio log -1 --oneline 2>/dev/null
