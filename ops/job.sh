# hosts: a1
# 2026-12-05T19:19:52Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, aiohttp, json, base64
from app.config import Settings
s = Settings()
URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateMusic?key=" + s.gemini_api_key
async def main():
    total = 0
    try:
        async with aiohttp.ClientSession() as ses:
            async with ses.ws_connect(URL, timeout=30) as ws:
                await ws.send_json({"setup": {"model": "models/lyria-realtime-exp"}})
                msg = await ws.receive(timeout=20); print("setup ->", str(msg.data)[:200])
                await ws.send_json({"clientContent": {"weightedPrompts": [{"text": "calm ambient piano", "weight": 1.0}]}})
                await ws.send_json({"musicGenerationConfig": {"bpm": 80}})
                await ws.send_json({"playbackControl": "PLAY"})
                for _ in range(60):
                    msg = await ws.receive(timeout=20)
                    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        print("closed", msg.data, msg.extra); break
                    d = json.loads(msg.data)
                    for ch in (d.get("serverContent") or {}).get("audioChunks") or []:
                        total += len(base64.b64decode(ch["data"]))
                    if "serverContent" not in d: print("msg", str(d)[:200])
                    if total > 48000 * 4 * 8: break
    except Exception as e:
        print("err", type(e).__name__, str(e)[:300])
    print("audio bytes", total, "≈ s", total / (48000 * 4))
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
