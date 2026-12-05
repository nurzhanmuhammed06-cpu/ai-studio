# hosts: a1
# 2026-12-05T20:14:01Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sleep 300
cat > /tmp/q.py <<'PY'
import time
from app.db import Database
from app import upgrade as up
db = Database("/srv/var/studio.db")
for r in db.all("SELECT id, kind, status, substr(request,1,60) AS req, datetime(created_at,'unixepoch','+5 hours') AS at FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 2"):
    print(r)
for e in db.all("SELECT kind, substr(text,1,150) AS t FROM task_notes WHERE task_id=(SELECT MAX(id) FROM tasks WHERE kind='upgrade') ORDER BY id DESC LIMIT 6") if db.one("SELECT name FROM sqlite_master WHERE name='task_notes'") else []:
    print("  ", e)
print([(i["n"], i["status"]) for i in up.plan(db) if i.get("series")])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -10
