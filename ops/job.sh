# hosts: a1
# 2026-12-05T12:04:47Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "## cycle 98"; sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
for r in s.db.all(\"SELECT id,kind,status,substr(coalesce(result,''),1,900) res,substr(coalesce(error,''),1,400) e FROM tasks WHERE id=98 OR parent_id=98 ORDER BY id\"): print(dict(r)); print()
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -20
echo "## memory"; free -m | sed -n 2p; sudo docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' </dev/null
echo "## pull"
for m in qwen3.5:35b-a3b qwen3.5:30b-a3b qwen3:30b-a3b; do
  if sudo docker compose exec -T ollama ollama pull $m </dev/null >/tmp/pull.log 2>&1; then echo "pulled $m"; echo $m > /tmp/moe; break; else echo "no $m: $(tail -c 200 /tmp/pull.log | tr '\r\n' '  ' | tail -c 120)"; fi
done
sudo docker compose exec -T ollama ollama list </dev/null
df -h / | tail -1
