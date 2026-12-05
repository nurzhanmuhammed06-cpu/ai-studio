# hosts: a1
# 2026-12-05T19:32:29Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "== server git (last 8):"; git log --format='%h %ad %an | %s' --date=format:'%d.%m %H:%M' -8
echo "== upgrade commits ever on server:"; git log --all --author='upgrade control' --author='bug control' --format='%h %ad %an | %s' --date=format:'%d.%m %H:%M' | head -10
cat > /tmp/q.py <<'PY'
import json, time
from app.db import Database
db = Database("/srv/var/studio.db")
for k in ("upgrade_enabled","upgrade_every_h","upgrade_blocked","upgrade_agent_daily","bugfix_enabled","bug_autofix","upgrade_last"):
    print(k, "=", db.get_setting(k))
print("== journal (last 8):")
for j in (db.get_setting("upgrade_journal", []) or [])[-8:]:
    print(" ", json.dumps(j, ensure_ascii=False)[:300])
print("== upgrade/fix/improve tasks last 7 days:")
for r in db.all("SELECT id, kind, status, substr(request,1,70) AS req, substr(COALESCE(error,result,''),1,200) AS out, "
                "datetime(created_at,'unixepoch') AS at FROM tasks WHERE kind IN ('upgrade','fix','improve') "
                "AND created_at > ? ORDER BY id DESC LIMIT 15", (time.time() - 7*86400,)):
    print(" ", r["id"], r["kind"], r["status"], r["at"], "|", r["req"], "|", (r["out"] or "").replace(chr(10), " ")[:200])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -40
