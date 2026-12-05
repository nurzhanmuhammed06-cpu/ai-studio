# hosts: a1
# 2026-12-05T05:53:16Z
cd ~/ai-studio
sudo docker exec ollama-bench sh -c 'rm -f /root/.ollama/models/blobs/*-partial*' </dev/null 2>&1 | tail -2
sudo docker exec ollama-bench ollama rm qwen3:4b gemma3:4b </dev/null 2>&1 | tail -2
sudo find var/ollama -name '*-partial*' -delete 2>/dev/null
sudo docker rmi ollama/ollama:latest </dev/null 2>&1 | tail -1
sudo docker image prune -f </dev/null 2>&1 | tail -1
sudo docker builder prune -f --filter until=24h </dev/null 2>&1 | tail -1
df -h / | tail -1; du -sh var/ollama
sudo docker exec ollama-bench ollama list </dev/null
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
sudo docker compose logs --since 20m studio 2>&1 | grep -iE "no space|disk|OperationalError" | tail -5
