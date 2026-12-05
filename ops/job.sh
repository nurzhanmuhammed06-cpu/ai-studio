# hosts: a1
# 2026-12-05T19:18:01Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, httpx, json
from app.config import Settings
s = Settings()
U = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
async def main():
    async with httpx.AsyncClient(timeout=90) as c:
        for m in ("gemini-2.5-pro-preview-tts", "gemini-3.8-flash-tts"):
            r = await c.post(U.format(m), params={"key": s.gemini_api_key}, json={
                "contents": [{"parts": [{"text": "Да"}]}],
                "generationConfig": {"responseModalities": ["AUDIO"], "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": "Kore"}}}}})
            t = r.text
            if r.status_code == 200:
                d = r.json(); p = d["candidates"][0]["content"]["parts"][0].get("inlineData", {})
                print(m, 200, p.get("mimeType"), len(p.get("data", "")), d.get("usageMetadata"))
            else:
                print(m, r.status_code, t.replace("\n", " ")[:700])
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -6
