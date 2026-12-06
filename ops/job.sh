# hosts: a1
# 2026-12-06T00:14:18Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import json, time
from app.config import get_settings
from app.db import Database
s = get_settings(); db = Database(s.db_path); now = time.time()
for r in db.all("SELECT id, kind, status, parent_id, substr(request,1,150) rq, checkpoint, created_at, updated_at, attempts, substr(coalesce(error,''),1,300) err FROM tasks WHERE status IN ('pending','running','waiting') OR updated_at > ? ORDER BY id DESC LIMIT 12", (now - 4*3600,)):
    cp = json.loads(r.pop("checkpoint") or "{}")
    r["age_min"] = round((now - r.pop("created_at")) / 60); r["upd_min"] = round((now - r.pop("updated_at")) / 60)
    r["cp"] = {k: (str(v)[:120]) for k, v in cp.items() if k in ("stage", "item", "child", "waiting_on", "fix_rounds", "deferred_reason", "deferrals", "agent", "prefer_agent", "requested_at", "sync_at", "proposal")}
    print(r)
print("canary", db.get_setting("upgrade_canary"))
for r in db.all("SELECT task_id, event, substr(detail,1,400) d, at FROM task_events WHERE task_id IN (SELECT id FROM tasks WHERE kind IN ('upgrade','code') ORDER BY id DESC LIMIT 3) ORDER BY id DESC LIMIT 25"):
    r["min"] = round((now - r.pop("at")) / 60); print(r)
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -45
