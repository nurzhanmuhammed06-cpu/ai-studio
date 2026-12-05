# hosts: a1
# 2026-12-05T15:40:29Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
echo ==== ollama off
sudo docker compose --profile local stop ollama 2>&1 | tail -1; sudo docker compose --profile local rm -f ollama 2>&1 | tail -1
sudo sed -i '/^OLLAMA_BASE_URL=/d' .env
sudo du -sh var/ollama 2>/dev/null; sudo rm -rf var/ollama; df -h / | tail -1
echo ==== colibri service
bash scripts/colibri_service.sh 2>&1 | tail -5
for i in $(seq 1 60); do sleep 10; systemctl is-active -q colibri && curl -s -m 5 "$(sudo grep ^COLIBRI_BASE_URL= .env | cut -d= -f2)/models" | grep -q colibri && break; done
systemctl is-active colibri; sudo journalctl -u colibri -n 5 --no-pager | cut -c1-200
sudo docker compose up -d studio 2>&1 | tail -2
for i in $(seq 1 30); do sleep 5; sudo docker compose ps studio | grep -q healthy && break; done
cat > /tmp/q.py <<'PY'
import asyncio, time
from app.config import Settings
from app.router import load_registry
s = Settings()
print("colibri url set:", bool(s.colibri_base_url), "ollama url set:", bool(s.ollama_base_url))
ms = [m for m in load_registry("/srv/data/models.yaml" if __import__("os").path.exists("/srv/data/models.yaml") else "data/models.yaml", s) if m.local]
print("local models:", [(m.id, m.model) for m in ms])
import httpx
m = ms[0]; t = time.time()
r = httpx.post(m.base_url + "/chat/completions", json={"model": m.model, "max_tokens": 60, "messages": [{"role": "user", "content": "Скажи одним предложением, кто ты."}]}, timeout=600)
print(r.status_code, round(time.time()-t,1), "s:", r.json()["choices"][0]["message"]["content"][:200])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -6
free -m | head -2
