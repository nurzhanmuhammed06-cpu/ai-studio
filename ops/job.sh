# hosts: a1
# 2026-12-05T14:51:50Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
from app.config import get_settings
from app.services import build_services
from app import upgrade as up
s=build_services(get_settings()); db=s.db
print('pairs (removed, kept):', up.dedupe_plan(db))
for i in up.ideas(db): print(i['n'], i.get('source'), i['text'][:110])
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -20 | cut -c1-200
