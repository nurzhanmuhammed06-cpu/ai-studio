# hosts: a1
# 2026-12-05T20:20:34Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import time
from app.db import Database
from app import bugs, upgrade as up
db = Database("/srv/var/studio.db")
bugs.set_status(db, 2, "fixed", note="уже исправлено: при сбое Edge TTS запасной голос Google, с 05.12 первым идёт голос Gemini (Claude Code, 06.12)", fixed_at=time.time())
for i in up.plan(db):
    if i.get("status") == "queued" and str(i.get("bug")) == "2":
        up.drop_idea(db, i["n"]); print("dropped", i["n"])
print("ok")
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -3
sleep 420
cat > /tmp/q2.py <<'PY'
from app.db import Database
from app import upgrade as up
db = Database("/srv/var/studio.db")
for r in db.all("SELECT id, status, substr(request,1,70) AS req, substr(COALESCE(result,error,''),1,200) AS out FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 3"):
    print(r)
for r in db.all("SELECT id, kind, status, substr(request,1,60) AS req FROM tasks WHERE parent_id=(SELECT MAX(id) FROM tasks WHERE kind='upgrade')"):
    print("  child", r)
print([(i["n"], i["status"], i.get("task")) for i in up.plan(db) if i.get("series")])
PY
sudo docker compose exec -T studio python - < /tmp/q2.py 2>&1 | tail -8
