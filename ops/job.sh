# hosts: a1
# 2026-12-05T15:43:47Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import time, httpx
from app.config import Settings
from app.router import load_registry
s = Settings()
print("colibri url set:", bool(s.colibri_base_url), "ollama url set:", bool(s.ollama_base_url))
ms = [m for m in load_registry("/srv/data/models.yaml", s) if m.local]
print("local models:", [(m.id, m.model) for m in ms])
m = next(m for m in ms if m.provider == "colibri"); t = time.time()
r = httpx.post(m.base_url + "/chat/completions", headers={"Authorization": "Bearer " + m.api_key}, json={"model": m.model, "max_tokens": 60, "reasoning_effort": "none", "messages": [{"role": "user", "content": "Скажи одним предложением, кто ты."}]}, timeout=600)
print(r.status_code, round(time.time()-t,1), "s:", r.json()["choices"][0]["message"]["content"][:200])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -6
