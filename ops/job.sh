# hosts: a1
# 2026-12-05T20:06:15Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "== server git (last 6, non-ops):"; git log --format='%h %ad %an | %s' --date=format:'%d.%m %H:%M' -20 | grep -v "ops: job" | head -6
cat > /tmp/q.py <<'PY'
import json, time
from app.db import Database
db = Database("/srv/var/studio.db")
for k in ("upgrade_enabled","upgrade_every_h","bugs_autofix","bugfix","bug_autofix_enabled","upgrade_blocked"):
    print(k, "=", db.get_setting(k))
print("== tasks last 6h:")
for r in db.all("SELECT id, kind, status, parent_id, substr(request,1,90) AS req, substr(COALESCE(error,result,''),1,260) AS out, "
                "datetime(created_at,'unixepoch','+5 hours') AS at FROM tasks WHERE created_at > ? AND kind NOT IN ('chat') ORDER BY id DESC LIMIT 20", (time.time()-6*3600,)):
    print(" ", r["id"], r["kind"], r["status"], "p", r["parent_id"], r["at"], "|", r["req"], "|", (r["out"] or "").replace(chr(10)," ")[:260])
print("== journal last 5:")
for j in (db.get_setting("upgrade_journal", []) or [])[-5:]:
    print(" ", json.dumps(j, ensure_ascii=False)[:350])
try:
    rows = db.all("SELECT * FROM bugs ORDER BY id DESC LIMIT 12")
    print("== bugs:", list(rows[0].keys()) if rows else "none")
    for b in rows:
        print(" ", {k: (str(v)[:120] if v is not None else None) for k, v in b.items() if k in ("id","status","title","kind","source","count","first_at","last_at","fix_task","note")})
except Exception as e: print("bugs err", e)
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -60
