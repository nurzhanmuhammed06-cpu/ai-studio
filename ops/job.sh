# hosts: a1
# 2026-12-05T04:21:19Z
cd ~/ai-studio
echo "## tasks"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
import json
db=Database(get_settings().db_path)
for r in db.all('SELECT id,parent_id,kind,status,goal,error,model,checkpoint FROM tasks WHERE id>=84 ORDER BY id'):
    r=dict(r); cp=r.pop('checkpoint') or ''
    print(r['id'],r['parent_id'],r['kind'],r['status'],(r['goal'] or '')[:80],'| err:',(r['error'] or '')[:400],'| model:',r['model'])
    print('   cp:',cp[:300])
for r in db.all('SELECT task_id,event,detail,at FROM task_events WHERE task_id>=86 ORDER BY id DESC LIMIT 40'):
    print(tuple(r)[:2], str(r['detail'])[:300])
print('every_h setting:', db.get_setting('upgrade_every_h'))
print('cooldowns:', {k:v for k,v in [(r['key'], r['value']) for r in db.all(\"SELECT key,value FROM settings WHERE key LIKE '%cooldown%' OR key LIKE '%rest_until%' OR key LIKE '%limit%'\")]})
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_)[A-Za-z0-9_-]+/\1***/g' | head -150
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
echo "## after"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database; from app import upgrade as up, codemap
db=Database(get_settings().db_path)
print('every_h:', up.every_h(db)); print('map chars', len(codemap.build_map('/srv')))" </dev/null 2>&1 | tail -5
