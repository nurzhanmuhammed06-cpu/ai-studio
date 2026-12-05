# hosts: a1
# 2026-12-05T14:40:54Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
cat > /tmp/q.py <<'PY'
import time
from app.config import get_settings
from app.services import build_services
from app import upgrade as up
s=build_services(get_settings()); db=s.db
for i in up.plan(db):
    t=i['text'].lower()
    if i.get('status') in ('queued','working') and ('camber' in t or 'lightning' in t):
        up.update_item(db, i['n'], status='dismissed', now=False, result='снято владельцем 05.12.2026: Lightning нет и не будет; у Camber нет публичного API заданий и ключа')
        print('dismissed', i['n'], i['text'][:100])
    elif i.get('status') in ('queued','working'):
        print('open', i['n'], i.get('status'), i['text'][:100])
for m in db.all("SELECT id, content FROM memories WHERE content LIKE '%ightning%' OR content LIKE '%amber%'"):
    print('mem', m['id'], m['content'][:150])
nid = s.memory.remember("Lightning AI у владельца нет и не будет (сказал 05.12.2026): не предлагать, не подключать, не планировать задачи под него. Видеокарта — только Kaggle. Camber отложен: у Camber нет публичного API заданий, ключа CAMBER_API_KEY нет — не писать подключение, пока владелец сам не попросит и не даст ключ.", section="prefs", source="владелец через Claude Code")
print('memory', nid)
print('lightning in gpu:', [getattr(x,'name','kaggle') for x in s.gpu.launchers])
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -30 | cut -c1-300
