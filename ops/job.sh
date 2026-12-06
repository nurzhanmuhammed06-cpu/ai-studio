# hosts: a1
# 2026-12-06T00:07:25Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo tail -60 var/update/last.log | cut -c1-220
echo ====; sudo cat var/update/result.json; echo
cat > /tmp/q.py <<'PY'
from app.config import get_settings
from app.db import Database
import time
s = get_settings(); db = Database(s.db_path)
for r in db.all("SELECT id, status, substr(coalesce(result,error,''),1,400) r, updated_at FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 8"):
    d = dict(r); d["ago_h"] = round((time.time() - d.pop("updated_at")) / 3600, 1); print(d)
print(db.get_setting("upgrade_blocked"), db.get_setting("upgrade_last_sync"))
for r in db.all("SELECT task_id, kind, substr(text,1,200) t, at FROM task_notes WHERE text LIKE '%GitHub%' OR text LIKE '%свеж%' ORDER BY at DESC LIMIT 8"):
    print(dict(r))
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -20
