# hosts: a1
# 2026-12-05T12:27:35Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sleep 15
sudo docker compose exec -T studio python -c "
from app.intent import quick_intent
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
print('mega handler:', 'mega' in s.executor.handlers, quick_intent('сделай свою AI-студию'))
for r in s.db.all(\"SELECT id,kind,status,substr(goal,1,70) g FROM tasks WHERE id>=98 ORDER BY id\"): print(dict(r))
" </dev/null 2>&1 | tail -12
df -h / | tail -1
