# hosts: a1
# 2026-12-05T19:33:39Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sleep 20
echo "_kara files: $(sudo find var/projects/_kara -type f | wc -l); secrets: $(sudo find var/projects/_kara -name '.env*' | wc -l)"
sudo docker compose exec -T sandbox sh -c 'head -5 /work/_kara/INDEX.md; ls /work/_kara | head -20'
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
