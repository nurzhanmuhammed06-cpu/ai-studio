# hosts: a1
# 2026-12-05T00:47:55Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -3
sleep 60
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://127.0.0.1:8787/
curl -s -o /dev/null -w "client-error unauth %{http_code}\n" -X POST -H 'X-Bruce: 1' http://127.0.0.1:8787/api/client-error
cat > /tmp/w.py <<'P'
import time
from app.config import get_settings
from app.db import Database
s = get_settings(); db = Database(s.data_dir / "studio.db")
for r in db.all("SELECT name, last_seen, info FROM workers"):
    import json
    info = json.loads(r.get("info") or "{}")
    print(r["name"], "seen", int(time.time() - r["last_seen"]), "s ago, agent", info.get("agent_version") or info.get("version"))
P
sudo docker cp /tmp/w.py ai-studio-studio-1:/tmp/w.py
sudo docker compose exec -T -e PYTHONPATH=/srv studio python /tmp/w.py </dev/null 2>&1 | tail -6
sudo docker compose logs --since 3m studio </dev/null 2>&1 | grep -E "ERROR|Traceback|polling" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -5
