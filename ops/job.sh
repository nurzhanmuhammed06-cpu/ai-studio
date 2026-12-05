# hosts: a1
# 2026-12-05T08:01:00Z
cd ~/ai-studio
sudo docker system df </dev/null
sudo docker builder prune -af </dev/null | tail -1
sudo docker image prune -f </dev/null | tail -1
sudo journalctl --vacuum-size=200M 2>&1 | tail -1
sudo du -sh var/* 2>/dev/null | sort -h | tail -6
df -h / | tail -1
