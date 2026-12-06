# hosts: a1
# 2026-12-06T00:03:35Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo python3 - <<'PY'
import os
p = ".env"; st = os.stat(p)
lines = open(p).read().splitlines(True)
keep = [l for l in lines if not l.startswith(("MISTRAL_API_KEY=", "ZAI_API_KEY="))]
print("removed lines:", len(lines) - len(keep))
open(p, "w").writelines(keep); os.chown(p, st.st_uid, st.st_gid); os.chmod(p, st.st_mode)
PY
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -2 | cat
bash scripts/qwen4_service.sh
for i in $(seq 1 60); do curl -s http://172.18.0.1:8010/health | grep -q ok && break; sleep 5; done
systemctl is-active kara-llm colibri | cat
cat > /tmp/q.py <<'PY'
import asyncio
from app.services import build_services
from app.config import get_settings
async def main():
    s = build_services(get_settings())
    ids = [m.id for m in s.router.models]
    print("mistral/zai left:", [i for i in ids if i.startswith(("mistral", "zai"))], "| qwen4:", "qwen4-local" in ids)
    m = next(m for m in s.router.models if m.id == "qwen4-local")
    print(m.base_url, m.model, s.router.off_reason(m))
asyncio.run(main())
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -4
sudo docker compose exec -T studio python -c "
import httpx,os,time;t=time.time()
r=httpx.post(os.environ['COLIBRI_BASE_URL']+'/chat/completions',json={'model':'qwen4-35b','messages':[{'role':'user','content':'Назови столицу Казахстана одним словом.'}],'max_tokens':20},timeout=300)
print(r.status_code, round(time.time()-t,1), r.json()['choices'][0]['message']['content'])" 2>&1 | tail -2
free -m | head -2
