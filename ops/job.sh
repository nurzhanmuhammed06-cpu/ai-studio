# hosts: aws
# 2026-12-04T22:28:38Z
cd ~/ai-studio
echo "## env (non-secret)"; grep -E '^(INSTALL_|[A-Z_]*_ENABLED|MAX_PARALLEL|STUDIO_MEM|WORKER_API_BIND|TIMEZONE|GPU_CORE_URL|SANDBOX_URL|LOG_LEVEL|WAYNE_)' .env 2>/dev/null || sudo grep -E '^(INSTALL_|[A-Z_]*_ENABLED|MAX_PARALLEL|STUDIO_MEM|WORKER_API_BIND)' .env
echo "## env names"; sudo sed -n 's/^\([A-Z_0-9]*\)=.*/\1/p' .env | tr '\n' ' '; echo
echo "## var sizes"; sudo du -sh var 2>/dev/null; sudo du -sh var/* 2>/dev/null | sort -h | tail -15
echo "## git"; git remote -v; git config --get credential.helper; git status --short | head
echo "## ssh files"; ls -la ~/.ssh; cat ~/.ssh/config 2>/dev/null
echo "## systemd"; systemctl list-units --all 'wayne*' --no-pager | head; ls /usr/local/lib/wayne 2>/dev/null
echo "## compose"; sudo docker compose ps; sudo docker images | head
echo "## service env"; systemctl cat wayne-update.service 2>/dev/null | head -20
