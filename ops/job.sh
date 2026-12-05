# hosts: a1
# 2026-12-05T14:30:09Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings()); db=s.db
for t in (98,99,101):
    for r in db.all("SELECT event, substr(coalesce(detail,''),1,600) m FROM task_events WHERE task_id=? ORDER BY id", (t,)):
        print(t, r['event'], (r['m'] or '').replace('\n',' | '))
for r in db.all("SELECT key, substr(value,1,300) v FROM settings WHERE key LIKE '%upgrade%' OR key LIKE '%lightning%' OR key LIKE '%camber%' OR key LIKE '%plan%'"):
    print('S', r['key'], r['v'])
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -90 | cut -c1-800
ls var/update/
