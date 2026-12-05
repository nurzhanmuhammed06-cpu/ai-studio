# hosts: a1
# 2026-12-05T19:58:07Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
from app.config import Settings
from app.services import build_services
sv = build_services(Settings())
ps = sorted({m.provider for m in sv.router.models})
print("providers:", ps, "models:", len(sv.router.models))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -3
