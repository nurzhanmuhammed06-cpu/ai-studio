# hosts: a1
# 2026-12-05T21:51:13Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
git log --oneline -3
cat > /tmp/q.py <<'PY'
from app.db import Database
from app import upgrade as up, bugs
db = Database("/srv/var/studio.db")
for r in db.all("SELECT id, kind, status, substr(request,1,90) AS req, substr(COALESCE(error,result,''),1,600) AS out, datetime(created_at,'unixepoch') c FROM tasks WHERE kind IN ('upgrade','bugfix') OR parent_id IN (SELECT id FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 3) ORDER BY id DESC LIMIT 12"):
    print(dict(r))
print("PLAN", [(i["n"], i["status"], i.get("task"), (i.get("result") or "")[:150]) for i in up.plan(db) if i["n"]>=20 or i.get("bug")])
print("BUGS", [(b["id"], b["status"], b["title"][:70]) for b in bugs.all_bugs(db)][:20] if hasattr(bugs,"all_bugs") else "")
for r in db.all("SELECT id,kind,status,substr(request,1,60) req FROM tasks WHERE status IN ('running','queued','waiting') ORDER BY id DESC LIMIT 10"):
    print("ACTIVE", dict(r))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -40
sudo tail -c 4000 var/upgrade/journal.md 2>/dev/null
