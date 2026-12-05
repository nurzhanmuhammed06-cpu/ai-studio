# hosts: a1
# 2026-12-05T19:19:02Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, httpx, json
from app.config import Settings
s = Settings()
U = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
def short(r):
    if r.status_code != 200: return f"{r.status_code} {r.text.replace(chr(10),' ')[:260]}"
    d = r.json(); out = []
    for p in d.get("candidates", [{}])[0].get("content", {}).get("parts", []):
        if "inlineData" in p: out.append(f"{p['inlineData']['mimeType']} {len(p['inlineData']['data'])}b64")
        elif "text" in p: out.append("text:" + p["text"][:60])
    return f"200 {out} {d.get('usageMetadata', {}).get('totalTokenCount')}"
async def main():
    async with httpx.AsyncClient(timeout=180) as c:
        for m in ("gemini-3.1-flash-lite-image", "gemini-3.1-flash-image", "gemini-2.5-flash-image"):
            r = await c.post(U.format(m), params={"key": s.gemini_api_key}, json={"contents": [{"parts": [{"text": "A small red fox in snow, photo"}]}],
                             "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]}})
            print(m, short(r))
        for m in ("lyria-3-clip-preview", "lyria-3.5"):
            r = await c.post(U.format(m), params={"key": s.gemini_api_key}, json={"contents": [{"parts": [{"text": "calm ambient piano, 10 seconds"}]}]})
            print(m, short(r))
        r = await c.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": "Bearer " + s.openrouter_api_key},
                         json={"model": "google/lyria-3-clip-preview", "messages": [{"role": "user", "content": "calm ambient piano"}], "modalities": ["audio", "text"]})
        print("or-lyria", r.status_code, r.text.replace(chr(10), " ")[:400] if r.status_code != 200 else str(list(r.json()["choices"][0]["message"].keys())) + r.text[:300])
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
