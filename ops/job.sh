# hosts: a1
# 2026-12-05T16:50:59Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import time
from app.db import Database
db = Database("/srv/var/studio.db"); now = time.time()
for r in db.all("SELECT model_id, provider, kind, failures, until, substr(last_error,1,160) e, updated_at FROM provider_health ORDER BY provider"):
    print(r["model_id"], r["kind"], r["failures"], "pause %dm" % max(0,(r["until"]-now)/60), "| %s" % r["e"], "| %dh ago" % ((now-r["updated_at"])/3600))
print("== calls 24h")
for r in db.all("SELECT model, COUNT(*) n, SUM(ok=0) bad, substr(MAX(CASE WHEN ok=0 THEN error END),1,120) err FROM model_calls WHERE at>? AND source='model' GROUP BY model", (now-86400,)):
    print(dict(r))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -40
