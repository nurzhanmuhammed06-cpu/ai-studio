# hosts: a1
# 2026-12-05T19:43:38Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, json
from app.config import Settings
from app.services import build_services
async def main():
    s = Settings()
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    r = await sv.manager.sandbox.run("scratch/check", "curl -s -o /dev/null -w '%{http_code} %{time_total}s' https://en.wikipedia.org/wiki/Astana; echo; curl -s -o /dev/null -w '%{http_code}' https://pypi.org/simple/requests/", 60)
    print("sandbox internet:", r.get("stdout", "").replace(chr(10), " | "), r.get("stderr", "")[:200])
    for w in sv.workers.list():
        print("worker", w.get("name"), {k: w.get(k) for k in ("caps", "info", "last_seen", "os", "cpu", "ram") if k in w})
    try:
        st = await sv.remote.vm.status() if sv.remote.vm else None
        print("azure vm:", st)
    except Exception as e:
        print("azure vm err", e)
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
echo "colibri cpu now: $(ps -C coli -o %cpu=,rss= | head -3 | tr '\n' ' ')"; nproc; free -g | head -2
