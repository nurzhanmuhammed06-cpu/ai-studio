# hosts: a1
# 2026-12-05T04:16:10Z
cd ~/ai-studio
echo "## before"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
db=Database(get_settings().db_path)
for r in db.all(\"SELECT id,status,kind FROM tasks WHERE id>=84 ORDER BY id\"): print(tuple(r))
print('every_h setting:', db.get_setting('upgrade_every_h'))"
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}'
sudo docker compose logs --since 3m studio 2>&1 | grep -E "ERROR|Traceback" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
echo "## after"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database; from app import upgrade as up, codemap
db=Database(get_settings().db_path)
print('every_h:', up.every_h(db)); m=codemap.build_map('/srv'); print('map chars', len(m))
for r in db.all(\"SELECT id,status,kind FROM tasks WHERE id>=84 ORDER BY id\"): print(tuple(r))"
