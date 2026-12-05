# hosts: a1
# 2026-12-05T16:52:25Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import httpx
from app.config import Settings
k = Settings().gemini_api_key
r = httpx.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": k, "pageSize": 200}, timeout=30)
print(r.status_code)
for m in r.json().get("models", []):
    if "generateContent" in m.get("supportedGenerationMethods", []):
        print(m["name"].removeprefix("models/"), m.get("inputTokenLimit"), "|", m.get("displayName"))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -60
