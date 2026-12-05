# hosts: a1
# 2026-12-05T19:12:31Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
import asyncio
from app.config import Settings
from app.services import build_services
async def main():
    s = Settings()
    sv = await build_services(s) if asyncio.iscoroutinefunction(build_services) else build_services(s)
    from app.web import rating_view, rating_facts
    print("facts", rating_facts(sv))
    for r in rating_view(sv)[:8]: print(r["place"], r["id"], "q", r["quality"], "eff", r["effective"], "score", r["score"])
    print("mode", sv.router.mode.value, "strong order:", [m.id for m in sv.router.candidates(min_quality=8)][:5])
asyncio.run(main())
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
