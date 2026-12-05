# hosts: a1
# 2026-12-05T04:29:38Z
cd ~/ai-studio
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
sleep 60
echo "## limits"; sudo docker compose exec -T studio python -c "
import json,time
from app.services import build_services
from app.config import get_settings
from app import web
s=build_services(get_settings())
d=web.limits_view(s)
for a in d['agents']+d['brains']: print(a['id'], 'avail',a.get('available'),'on',a.get('on'),'rest',time.strftime('%d.%m %H:%M',time.gmtime(a['rest_until'])) if a['rest_until'] else '-', 'calls',a['calls_24h'], (a.get('last_limit') or '')[:120])
print('upgrade',d['upgrade'],'month',d['month'])
for m in d['models']: print(m['id'], m['minute'],'/',m['rpm'], m['day'],'/',m['rpd'], m['state'], m['resume_in_s'])
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_)[A-Za-z0-9_-]+/\1***/g' | tail -50
echo "## tasks"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
db=Database(get_settings().db_path)
for r in db.all('SELECT id,parent_id,kind,status,error FROM tasks WHERE id>=86 ORDER BY id'): print(r['id'],r['parent_id'],r['kind'],r['status'],(r['error'] or '')[:200])
" </dev/null 2>&1 | tail
