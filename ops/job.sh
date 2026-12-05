# hosts: a1
# 2026-12-05T13:56:29Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python - <<'PY' 2>&1 | tail -30
import time, json
from app.config import get_settings
from app.services import build_services
s = build_services(get_settings())
now = time.time()
for w in s.db.all("SELECT name, capabilities, info, last_seen FROM workers"):
    print(w["name"], w["capabilities"], "ago_min=%.0f" % ((now - w["last_seen"]) / 60), str(w["info"])[:200])
print("launched_at ago min", (now - float(s.db.get_setting("gpu_launched_at", 0) or 0)) / 60)
for j in s.db.all("SELECT id, capability, status, worker, substr(payload,1,80) p, progress, error, created_at FROM remote_jobs ORDER BY id DESC LIMIT 6"):
    print(dict(j))
for k in ("gpu_secs", "gpu_llm_secs"):
    print(k, [ (r["key"], r["value"]) for r in s.db.all("SELECT key, value FROM settings WHERE key LIKE ?", (k + "%",))])
PY
sudo docker compose logs --since 3h studio 2>&1 | grep -iE "kaggle|worker/(lease|heartbeat)" | tail -15
