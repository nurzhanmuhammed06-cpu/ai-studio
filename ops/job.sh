# hosts: a1
# 2026-12-05T19:17:00Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
from app.db import Database
db = Database("/srv/var/studio.db")
for t in ("model_calls",):
    rows = db.all(f"SELECT model, substr(error,1,400) AS e FROM {t} WHERE error LIKE '%free_tier%' OR error LIKE '%FreeTier%' ORDER BY id DESC LIMIT 3")
    for r in rows: print(r["model"], r["e"].replace(chr(10)," ")[:400])
print("usage gemini errors:")
for r in db.all("SELECT model, substr(error,1,300) AS e FROM usage WHERE provider='gemini' AND error LIKE '%429%' ORDER BY id DESC LIMIT 3"): print(r)
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
