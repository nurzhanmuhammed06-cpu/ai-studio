# hosts: a1
# 2026-12-05T17:13:51Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
import asyncio
from app.config import Settings
from app.db import Database
from app.router import ModelRouter, load_registry
s = Settings(); db = Database("/srv/var/studio.db")
models = load_registry("/srv/data/models.yaml", s)
ids = {m.id for m in models}
for r in db.all("SELECT model_id FROM provider_health"):
    if r["model_id"] not in ids:
        db.execute("DELETE FROM provider_health WHERE model_id=?", (r["model_id"],))
r = ModelRouter(db, models)
print("models:", len(models), sorted(ids))
print("missing:", asyncio.run(r.verify_catalog()))
async def ask():
    for mid in ("gemini-3.5-flash-lite", "gemma-4-31b", "openrouter-nemotron-ultra", "openrouter-free", "gemini-3.8-flash"):
        m = next((x for x in models if x.id == mid), None)
        if not m: print(mid, "not loaded"); continue
        try:
            res = await r._call(m, [{"role": "user", "content": "Ответь одним словом: столица Франции?"}], 300, None, timeout_s=60)
            print(mid, "OK:", res.text[:60].replace("\n", " "))
        except Exception as e:
            print(mid, "FAIL:", type(e).__name__, str(e)[:120])
asyncio.run(ask())
for h in r.health(): print(h["id"], h["state"], h["last_error"] or "")
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -40
