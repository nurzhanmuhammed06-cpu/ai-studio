# hosts: a1
# 2026-12-05T19:15:56Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, httpx, json
from app.config import Settings
s = Settings()
async def main():
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post("https://api.mistral.ai/v1/chat/completions", headers={"Authorization": "Bearer " + s.mistral_api_key},
                         json={"model": "mistral-small-latest", "messages": [{"role": "user", "content": "Столица Франции одним словом"}], "max_tokens": 10})
        print("mistral", r.status_code, r.text[:160])
        r = await c.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": s.gemini_api_key, "pageSize": 1000})
        for m in r.json().get("models", []):
            n = m["name"]; meth = m.get("supportedGenerationMethods", [])
            if any(w in n for w in ("image", "imagen", "tts", "lyria", "veo", "audio", "live", "music")):
                print("gem", n, meth)
        r = await c.get("https://openrouter.ai/api/v1/models")
        for m in r.json().get("data", []):
            out = (m.get("architecture") or {}).get("output_modalities") or []
            if any(x in out for x in ("image", "audio", "video")):
                p = m.get("pricing") or {}
                free = all(float(p.get(k) or 0) == 0 for k in ("prompt", "completion", "image", "request"))
                print("or", m["id"], out, "FREE" if free else "paid")
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -60
