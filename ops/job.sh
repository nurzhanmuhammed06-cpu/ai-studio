# hosts: a1
# 2026-12-05T13:39:55Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
import json
from app.config import get_settings
from app.db import Database
from app import upgrade as up
s=get_settings(); db=Database(str(s.data_dir/'bruce.db')) if (s.data_dir/'bruce.db').exists() else None
" </dev/null 2>&1 | tail -3
sudo docker compose exec -T studio python - <<'PY' 2>&1 | tail -80
import json, glob
from app.config import get_settings
from app.services import build_services
s = build_services(get_settings())
from app import upgrade as up
items = up.plan(s.db)
print("PLAN items:", len(items))
for it in items[:40]:
    print(json.dumps(it, ensure_ascii=False)[:400])
print("## recent upgrade tasks")
for t in s.db.all("SELECT id,kind,status,substr(request,1,160) r,substr(coalesce(result,error,''),1,300) res FROM tasks WHERE kind IN ('upgrade','bugfix') OR request LIKE '%amber%' ORDER BY id DESC LIMIT 12"):
    print(dict(t))
PY
