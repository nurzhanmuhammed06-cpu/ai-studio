# hosts: a1
# 2026-12-05T14:27:18Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
db=s.db
print([r['name'] for r in db.all(\"SELECT name FROM sqlite_master WHERE type='table'\")])
for r in db.all(\"SELECT id,kind,status,created_at,substr(request,1,200) r, substr(coalesce(result,''),1,600) res, substr(coalesce(error,''),1,400) err FROM tasks WHERE request LIKE '%amber%' OR result LIKE '%amber%' ORDER BY id DESC LIMIT 8\"): print(dict(r)); print('---')
" </dev/null 2>&1 | tail -80 | cut -c1-1500
