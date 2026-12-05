# hosts: a1
# 2026-12-05T20:19:39Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
git log --format='%h %ad %an | %s' --date=format:'%d.%m %H:%M' -6 | grep -v "ops: job"
cat > /tmp/q.py <<'PY'
import time, json
from app.db import Database
from app import upgrade as up, bugs
db = Database("/srv/var/studio.db")
for r in db.all("SELECT id, status, substr(COALESCE(result,error,''),1,400) AS out FROM tasks WHERE id IN (110,111,112)"):
    print(r["id"], r["status"], r["out"].replace(chr(10)," "))
print("canary:", json.dumps(db.get_setting("upgrade_canary"), ensure_ascii=False)[:300])
print("blocked:", up.blocked(db), "last_start:", time.time() - float(db.get_setting("upgrade_last_start", 0) or 0))
print("due:", (up.due_owner_item(db) or {}).get("n"), (up.due_owner_item(db) or {}).get("text", "")[:60])
print("busy:", db.one("SELECT COUNT(*) AS n FROM tasks WHERE status='running' AND kind!='upgrade'"),
      db.all("SELECT id, kind, substr(request,1,50) AS r FROM tasks WHERE status IN ('running','pending','waiting') LIMIT 5"))
b2 = bugs.get(db, 2); print("B2:", b2 and {k: str(b2[k])[:150] for k in ("title","status","note")})
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
