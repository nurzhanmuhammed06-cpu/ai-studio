# hosts: a1
# 2026-12-05T16:11:43Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import re, json, time
from app.db import Database
db = Database("/srv/var/studio.db")
r = db.one("SELECT answer FROM owner_requests WHERE id=1")
db.execute("UPDATE owner_requests SET answer=? WHERE id=1", (re.sub(r"\b[0-9A-Za-z_\-]{32,}\b", "[ключ скрыт]", r["answer"]),))
print("scrubbed:", db.one("SELECT answer FROM owner_requests WHERE id=1")["answer"])
print("== plan")
for i in db.get_setting("upgrade_plan") or []:
    print(i.get("n"), i.get("status"), i.get("source","")[:10], "|", i.get("text","")[:150].replace("\n"," "), "|", (i.get("detail") or "")[:100])
print("== bugs")
try:
    for b in db.all("SELECT id, kind, status, count, substr(title,1,140) t FROM bugs ORDER BY id DESC LIMIT 15"): print(dict(b))
except Exception as e: print(e)
print("== failed tasks 3d")
for t in db.all("SELECT id, kind, substr(request,1,90) r, substr(error,1,160) e FROM tasks WHERE status='failed' AND created_at>? ORDER BY id DESC LIMIT 15", (time.time()-3*86400,)): print(dict(t))
print("== counts", db.all("SELECT status, count(*) n FROM tasks GROUP BY status"))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -70
