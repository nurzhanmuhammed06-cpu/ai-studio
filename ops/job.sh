# hosts: a1
# 2026-12-05T15:47:15Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
from app.db import Database
db = Database("/srv/var/studio.db")
db.execute("UPDATE memories SET section='system' WHERE section='facts'")
print([ (r["id"], r["section"]) for r in db.all("SELECT id, section FROM memories WHERE source='разработчик'")])
print("bad sections:", db.all("SELECT DISTINCT section FROM memories"))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -4
