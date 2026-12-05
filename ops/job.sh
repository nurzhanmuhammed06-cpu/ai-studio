# hosts: a1
# 2026-12-05T14:28:47Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
db=s.db
for t in (99,101):
  for r in db.all('SELECT event kind, substr(coalesce(detail,''),1,700) m FROM task_events WHERE task_id=? ORDER BY id', (t,)): print(t, r['kind'], r['m'].replace(chr(10),' | '))
print(db.get_setting('lightning_note'), [ (r['key'], str(r['value'])[:80]) for r in db.all(\"SELECT key,value FROM settings WHERE key LIKE '%upgrade%' OR key LIKE '%plan%' OR key LIKE '%lightning%' OR key LIKE '%camber%'\")])
" </dev/null 2>&1 | tail -70 | cut -c1-900
ls /srv 2>/dev/null; sudo ls var/projects 2>/dev/null | tail; sudo ls var/projects/upgrade-99/app 2>/dev/null | head -3
sudo grep -n "class CamberGPU" -A5 var/projects/upgrade-99/app/gpu.py 2>/dev/null | head
