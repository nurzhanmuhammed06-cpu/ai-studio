# hosts: a1
# 2026-12-05T19:34:54Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, time
from pathlib import Path
from app.config import Settings
from app.services import build_services
from app.native_media import NativeMedia
async def main():
    s = Settings()
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    n = NativeMedia(sv.db, s.gemini_api_key)
    t = time.time()
    try: print("tts:", await n.speech("Привет! Это голос KARA через Gemini.", Path("/tmp/v.wav")), f"{time.time()-t:.1f}s", Path("/tmp/v.wav").stat().st_size)
    except Exception as e: print("tts ERR", e)
    t = time.time()
    try: print("music:", await n.music("calm ambient piano", 8, Path("/tmp/m.wav")), f"{time.time()-t:.1f}s", Path("/tmp/m.wav").stat().st_size)
    except Exception as e: print("music ERR", e)
    r = await sv.manager.sandbox.run("scratch/check", "wc -l /work/_kara/docs/HANDOFF.md; grep -c . /work/_kara/app/kara_docs.py", 60)
    print("model terminal sees:", r.get("stdout", "").strip().replace(chr(10), " | "), r.get("stderr", "")[:200])
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -6
