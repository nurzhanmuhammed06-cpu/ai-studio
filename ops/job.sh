# hosts: a1
# 2026-12-05T16:06:58Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
from app.db import Database
from app import owner_requests as o
db = Database("/srv/var/studio.db")
for r in o.recent(db, 5) + o.open_requests(db):
    print(r["id"], r["kind"], r["status"], r["title"][:60], "| answer:", (r["answer"] or "")[:200])
for k in ("camber_tier_blocked", "camber_job", "camber_launches", "gpu_rest:camber"):
    print(k, db.get_setting(k))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
sudo docker compose logs --since 3h studio 2>&1 | grep -i camber | tail -15 | cut -c1-300
