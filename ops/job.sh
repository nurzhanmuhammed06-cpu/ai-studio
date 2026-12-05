# hosts: a1
# 2026-12-05T22:56:29Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
grep -E "^(STUDIO_MEM_LIMIT|SANDBOX_MEM_LIMIT|MAX_PARALLEL_TASKS|MONTHLY_BUDGET_USD)=" .env
grep -c "^MISTRAL_API_KEY=." .env
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sudo docker compose ps --format '{{.Service}} {{.Status}}' studio sandbox
cat > /tmp/q.py <<'PY'
from app.db import Database
from app import upgrade as up, parallel
db = Database("/srv/var/studio.db")
print("mem", parallel.memory_mb(), "mode", parallel.mode(db))
for r in db.all("SELECT id, status, substr(COALESCE(error,result,''),1,200) AS out FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 3"):
    print(dict(r))
print([(i["n"], i["status"]) for i in up.plan(db) if i["n"] >= 25 and i["status"] in ("queued","working")])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
