# hosts: a1
# 2026-12-05T23:05:06Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sleep 60
sudo docker compose ps --format '{{.Service}} {{.Status}}' studio sandbox
cat > /tmp/q.py <<'PY'
from app.db import Database
from app.config import get_settings
from app.router import ModelRouter, load_registry
from app import parallel
from app.tasks import TaskEngine
st = get_settings(); db = Database("/srv/var/studio.db")
r = ModelRouter(db, load_registry("/srv/data/models.yaml", st)); r.local_default = False
p = parallel.Parallel(db, r, TaskEngine(db))
print(p.decide(), "cpus", p.cpus, "models", parallel.free_models(r), "local_on", r.local_on())
print(sorted({m.provider for m in r.models}))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -4
sudo docker compose logs --tail 200 studio 2>&1 | grep -i "error\|traceback" | tail -5
