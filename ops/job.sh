# hosts: a1
# 2026-12-05T14:20:51Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python - <<'PY' 2>&1 | sed -E 's/(KGAT_|tskey-)[A-Za-z0-9_-]+/\1***/g' | tail -70
import asyncio, glob, os
from app.config import get_settings
from app.services import build_services
s = build_services(get_settings())
k = s.gpu.k
async def m():
    print(await k.status())
    d = "/tmp/kout"; os.makedirs(d, exist_ok=True)
    code, out = await k._run("kernels", "output", f"{s.settings.kaggle_username}/wayne-gpu", "-p", d, timeout=120)
    print("output code", code, out[-300:])
    for f in glob.glob(d + "/*"):
        print("==", f, os.path.getsize(f))
        txt = open(f, errors="replace").read()
        print(txt[-3500:])
asyncio.run(m())
PY
sudo docker compose ps --format '{{.Name}} {{.Status}}' | head
sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.services import build_services
s=build_services(get_settings())
for t in s.db.all(\"SELECT id,kind,status,substr(coalesce(result,error,''),1,300) r FROM tasks WHERE id>=99 ORDER BY id\"): print(dict(t))
" </dev/null 2>&1 | tail -8
