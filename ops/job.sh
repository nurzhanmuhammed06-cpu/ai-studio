# hosts: a1
# 2026-12-05T19:03:05Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, time
from app.config import Settings
s = Settings()
from app.services import build_services
async def main():
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    async def one(m):
        t = time.time()
        try:
            r = await sv.router._call(m, [{"role":"user","content":"Ответь одним словом: столица Франции?"}], 200, None, 90)
            return f"{m.id}: OK {time.time()-t:.1f}s -> {r.text.strip()[:40]!r}"
        except Exception as e:
            return f"{m.id}: ERR {str(e)[:150]}"
    ms = [m for m in sv.router.models if m.provider in ("openrouter","mistral","huggingface","zai","cohere")]
    for x in await asyncio.gather(*(one(m) for m in ms)): print(x)
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -20
