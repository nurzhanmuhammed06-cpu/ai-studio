# hosts: a1
# 2026-12-05T15:45:40Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import sqlite3, json
db = sqlite3.connect("/srv/var/studio.db") if __import__("os").path.exists("/srv/var/studio.db") else None
import glob; print(glob.glob("/srv/var/*.db"))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -3
cat > /tmp/q2.py <<'PY'
import glob, sqlite3, json
p = [x for x in glob.glob("/srv/var/*.db") if "studio" in x or "kara" in x or "bruce" in x] or glob.glob("/srv/var/*.db")
c = sqlite3.connect(p[0]); c.row_factory = sqlite3.Row
print("db", p[0])
for r in c.execute("SELECT id, kind, status, substr(request,1,120) req FROM tasks WHERE (lower(request) LIKE '%camber%' OR request LIKE '%Кэмбер%' OR request LIKE '%камбер%') ORDER BY id DESC LIMIT 30"):
    print("task", dict(r))
for r in c.execute("SELECT id, title, substr(text,1,100) t FROM schedules WHERE lower(text) LIKE '%camber%' OR lower(title) LIKE '%camber%'"):
    print("sched", dict(r))
for r in c.execute("SELECT id, status, substr(title,1,100) t FROM bugs WHERE lower(title) LIKE '%camber%'") if c.execute("SELECT name FROM sqlite_master WHERE name='bugs'").fetchone() else []:
    print("bug", dict(r))
row = c.execute("SELECT value FROM settings WHERE key='upgrade_plan'").fetchone()
for i in json.loads(row[0]) if row else []:
    if "camber" in json.dumps(i, ensure_ascii=False).lower():
        print("plan", i.get("n"), i.get("status"), i.get("text", "")[:100])
PY
sudo docker compose exec -T studio python - < /tmp/q2.py 2>&1 | tail -40
