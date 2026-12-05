# hosts: a1
# 2026-12-05T19:03:53Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, httpx
from app.config import Settings
s = Settings()
async def main():
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.post("https://api.mistral.ai/v1/chat/completions", headers={"Authorization": "Bearer " + s.mistral_api_key},
                         json={"model": "mistral-small-latest", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5})
        print("mistral", r.status_code, r.text[:300])
        r = await c.post("https://router.huggingface.co/v1/chat/completions", headers={"Authorization": "Bearer " + s.huggingface_api_key},
                         json={"model": "openai/gpt-oss-120b", "messages": [{"role": "user", "content": "hi"}], "max_tokens": 5})
        print("hf", r.status_code, r.text[:300])
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -4
