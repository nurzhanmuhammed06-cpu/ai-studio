# hosts: a1
# 2026-12-05T19:35:36Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import asyncio, time, shutil
from pathlib import Path
from app.config import Settings
from app.services import build_services
from app import upgrade
async def main():
    s = Settings()
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    work = s.data_dir / "projects" / "upgrade-check"
    shutil.rmtree(work, ignore_errors=True)
    upgrade.snapshot(Path("/srv"), work)
    (work / ".upgrade").mkdir(parents=True, exist_ok=True)
    (work / ".upgrade" / "exam.sh").write_text(upgrade.EXAM_SH)
    sb = sv.manager.sandbox
    t = time.time()
    r = await sb.run("upgrade-check", "bash .upgrade/exam.sh install", 600)
    print("install", r["code"], f"{time.time()-t:.0f}s", (r["stdout"] + r["stderr"])[-200:].replace(chr(10), " "))
    t = time.time()
    try:
        r = await sb.run("upgrade-check", "bash .upgrade/exam.sh", 1500)
        out = r["stdout"] + r["stderr"]
        print("exam code", r["code"], f"{time.time()-t:.0f}s")
        print(out[-1500:])
    except Exception as e:
        print("exam ERR", type(e).__name__, e, f"{time.time()-t:.0f}s")
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -40
