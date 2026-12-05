# hosts: a1
# 2026-12-05T16:23:38Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
cat > /tmp/q.py <<'PY'
import asyncio, os
from pathlib import Path
from app import video
async def main():
    await video.speak("Привет! Это проверка нового голоса KARA для роликов.", Path("/tmp/v1.mp3"))
    print("speak ok", os.path.getsize("/tmp/v1.mp3"))
    await video.google_tts("Это запасной голос Google. Он включается, если Microsoft не отвечает.", Path("/tmp/v2.mp3"))
    print("google ok", os.path.getsize("/tmp/v2.mp3"), round(await video.duration_s(Path("/tmp/v2.mp3")), 1), "s")
asyncio.run(main())
from app.db import Database
from app.config import Settings
from app.gpu import CamberGPU
db = Database("/srv/var/studio.db"); s = Settings()
CamberGPU(s, db, s.data_dir / "camber", None)._ask_owner_for_plan()
from app import owner_requests as o
for r in o.open_requests(db): print("open:", r["id"], r["title"])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -6
