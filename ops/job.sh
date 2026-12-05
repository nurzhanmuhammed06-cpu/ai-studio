# hosts: a1
# 2026-12-05T05:41:42Z
cd ~/ai-studio
nproc; free -g | head -2; df -h / | tail -1; uname -m
sudo docker stats --no-stream --format '{{.Name}} {{.MemUsage}} {{.CPUPerc}}' </dev/null
grep -c '^OLLAMA_BASE_URL=' .env; grep -c '^COMPOSE_PROFILES=' .env; grep '^COMPOSE_PROFILES=' .env
sudo docker pull -q ollama/ollama:latest </dev/null 2>&1 | tail -1
sudo docker run --rm --entrypoint ollama ollama/ollama:latest --version </dev/null 2>&1 | tail -1
grep -n "compose" scripts/wayne_updater.sh | head -12
