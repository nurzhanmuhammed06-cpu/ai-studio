# hosts: a1
# 2026-12-05T15:27:52Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
import asyncio
from app.config import get_settings
from app.services import build_services
from app import owner_requests as orq
s=build_services(get_settings()); db=s.db
cam=s.gpu.launchers[1]
print('camber configured:', cam.configured(), 'missing:', cam.missing())
async def go():
    await cam.ensure_cli(); print('cli:', cam.cli.exists())
    print('me:', (await cam._run('me', timeout=60))[1][-200:].replace('\n',' | '))
    ok, out = await cam.launch()
    print('launch:', ok, out[-300:])
asyncio.run(go())
print('open requests:', [(r['id'], r['title']) for r in orq.open_requests(db)])
db.execute("UPDATE memories SET content=? WHERE content LIKE '%Camber отложен%'", ("Lightning AI у владельца нет и не будет (сказал 05.12.2026): не предлагать и не подключать. Видеокарты: Kaggle, вторая — Camber (подключил Claude Code 05.12.2026 через camber CLI; задачи про Camber KARA сама не делает). Нужен студенческий план Camber — его включает владелец (просьба во вкладке «Просьбы»).",))
print('memory updated')
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | tail -12 | cut -c1-300
echo ==== COLIBRI
M=~/colibri-models/qwen36-35b; cd ~/colibri; pkill -f "coli serve" 2>/dev/null; sleep 1
nohup ./c/coli serve --model "$M" --port 8010 > ~/coli-serve.log 2>&1 < /dev/null &
for i in $(seq 1 90); do sleep 10; curl -s -m 5 localhost:8010/v1/models >/dev/null && break; done
tail -6 ~/coli-serve.log | cut -c1-200
for q in "Объясни простыми словами, почему небо голубое. 3-4 предложения." "Напиши функцию на Python, которая проверяет, является ли строка палиндромом."; do
  t0=$(date +%s.%N)
  curl -s -m 1500 localhost:8010/v1/chat/completions -H 'Content-Type: application/json' -d "{\"model\":\"x\",\"max_tokens\":200,\"messages\":[{\"role\":\"user\",\"content\":\"$q\"}]}" > /tmp/r.json
  t1=$(date +%s.%N)
  python3 -c "
import json;r=json.load(open('/tmp/r.json'));u=r.get('usage',{});dt=$t1-$t0
print('TIME %.1fs out %s tok -> %.2f tok/s'%(dt,u.get('completion_tokens'),(u.get('completion_tokens') or 0)/dt))
print(r['choices'][0]['message']['content'][:500])" 2>&1 | tail -8 || head -c 400 /tmp/r.json
done
grep -iE "tok/s|decode|prefill" ~/coli-serve.log | tail -6 | cut -c1-200; free -g | head -2
