# hosts: a1
# 2026-12-05T13:08:06Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo "## update"
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; if [ -f var/update/result.json ] && grep -q '"state": *"done"' var/update/result.json; then break; fi; done
sudo python3 -c "import json;d=json.load(open('var/update/result.json'));print({k:d.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sleep 20
echo "## kaggle cli + start llm"
sudo docker compose exec -T studio python -c "
import asyncio
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
k=s.gpu.k
async def m():
    code,out=await k._run('kernels','list','--mine','--page-size','3', timeout=90)
    print('cli code', code, out[-300:])
    print(s.kaggle_llm.status())
    print('START:', await s.kaggle_llm.start())
asyncio.run(m())
" </dev/null 2>&1 | sed -E 's/(KGAT_)[A-Za-z0-9_-]+/\1***/g' | tail -20
