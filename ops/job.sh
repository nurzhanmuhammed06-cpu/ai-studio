# hosts: a1
# 2026-12-05T05:54:55Z
cd ~/ai-studio
sudo docker builder prune -af </dev/null 2>&1 | tail -1
df -h / | tail -1
sudo docker ps -a --format '{{.Names}} {{.Status}} {{.Size}}' </dev/null
