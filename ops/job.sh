# hosts: a1
# 2026-12-05T17:16:07Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
from app.db import Database
db = Database("/srv/var/studio.db")
n = db.execute("DELETE FROM model_calls WHERE error LIKE '%Event loop is closed%'").rowcount
print("removed", n)
from app.config import Settings
s = Settings()
print("keys set:", {k: bool(getattr(s, k)) for k in ("openrouter_api_key", "mistral_api_key", "zai_api_key", "cloudflare_api_token", "huggingface_api_key", "cohere_api_key")})
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -3
