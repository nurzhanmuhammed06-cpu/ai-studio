# hosts: a1
# 2026-12-06T00:32:43Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -3 | cat
cat > /tmp/q.py <<'PY'
from app.config import get_settings
from app.services import build_services
from app import upgrade as up, bugs
s = build_services(get_settings())
print("enabled", up.enabled(s.db), "continuous", up.continuous(s.db), "hotfix", bugs.hotfix_on(s.db))
print({k: v for k, v in up.continuous_status(s).items() if k != "paces"})
print("active", up.active_cycles(s.db), "canary", bool(s.db.get_setting("upgrade_canary")))
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -4
