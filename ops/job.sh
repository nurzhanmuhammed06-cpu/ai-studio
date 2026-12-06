# hosts: a1
# 2026-12-06T00:06:37Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
git status -sb | head -3; git remote -v | head -2; git branch -a | head
sudo tail -40 var/update/updater.log 2>/dev/null | cut -c1-220
ls var/update/
sudo docker compose logs --since 3h studio 2>&1 | grep -i -E "git|fetch|github|pull|fresh|свеж" | tail -25 | cut -c1-250
cat > /tmp/q.py <<'PY'
from app.config import get_settings
from app.db import Database
s = get_settings(); db = Database(s.db_path)
for r in db.all("SELECT id, kind, status, substr(goal,1,120) g, substr(coalesce(result,error,''),1,300) r, updated_at FROM tasks WHERE (goal LIKE '%git%' OR goal LIKE '%GitHub%' OR goal LIKE '%свеж%' OR result LIKE '%git%' OR error LIKE '%git%') ORDER BY id DESC LIMIT 8"):
    print(dict(r))
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -12
