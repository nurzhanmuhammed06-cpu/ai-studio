# hosts: a1
# 2026-12-05T00:20:56Z
cd ~/ai-studio
cat > /tmp/vm.py <<'P'
import asyncio, time, json
from app.config import get_settings
from app.azure_vm import AzureVM
from app.db import Database
s = get_settings(); vm = AzureVM.from_settings(s); db = Database(s.db_path)
async def m():
    if vm is None:
        print("no azure vm configured"); return
    st = await vm.status(); print("vm:", st)
    if "running" not in str(st).lower():
        await vm.start(); print("start requested")
asyncio.run(m())
for i in range(40):
    time.sleep(15)
    rows = db.all("SELECT name, info, last_seen FROM workers")
    jobs = db.all("SELECT id, worker, status, substr(error,1,200) AS e, substr(result,1,300) AS r FROM remote_jobs WHERE key LIKE 'agent-update:%'")
    on = [(r["name"], json.loads(r["info"]).get("version"), int(time.time() - r["last_seen"])) for r in rows]
    if i % 4 == 0 or any(j["status"] in ("done", "failed") for j in jobs):
        print(i, on, [dict(j) for j in jobs])
    if any(n == "azure-win" and v == "5" and age < 30 for n, v, age in on):
        print("azure-win on agent 5"); break
P
sudo docker cp /tmp/vm.py ai-studio-studio-1:/tmp/vm.py
sudo docker compose exec -T -e PYTHONPATH=/srv -w /srv studio python /tmp/vm.py </dev/null 2>&1 | grep -v -i token | tail -25
