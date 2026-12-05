# hosts: a1
# 2026-12-05T06:07:14Z
cd ~/ai-studio
sudo docker rm -f ollama-bench >/dev/null 2>&1; echo "bench removed"
if grep -q '^OLLAMA_BASE_URL=' .env; then sudo sed -i 's|^OLLAMA_BASE_URL=.*|OLLAMA_BASE_URL=http://ollama:11434/v1|' .env; else echo 'OLLAMA_BASE_URL=http://ollama:11434/v1' | sudo tee -a .env >/dev/null; fi
grep -c '^OLLAMA_BASE_URL=http://ollama:11434/v1$' .env
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline
echo "## ollama"; sudo docker compose --profile local up -d ollama </dev/null 2>&1 | tail -2
sleep 8; sudo docker compose exec -T ollama ollama list </dev/null
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
sleep 20
echo "## live"; sudo docker compose exec -T studio python -c "
import asyncio, time
from app.config import get_settings
from app.services import build_services
async def main():
    s=build_services(get_settings()); r=s.router
    print('models:', [m.id for m in r.models]); print('mode:', r.mode.value)
    print('order for chat:', [m.id for m in r.candidates('writing')])
    m=next(x for x in r.models if x.id=='ollama-local')
    for q in ('Ответь одним словом: столица Японии?','Сколько будет 17*23? Только число.'):
        t=time.time(); res=await r._call(m,[{'role':'user','content':q}],200,None,None)
        print('ollama-local %.1fs:'%(time.time()-t), res.text[:80].replace(chr(10),' '))
asyncio.run(main())
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -8
df -h / | tail -1; free -g | sed -n 2p
