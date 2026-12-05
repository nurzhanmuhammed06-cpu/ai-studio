# hosts: a1
# 2026-12-05T04:45:43Z
cd ~/ai-studio
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
sleep 30
echo "## live"; sudo docker compose exec -T studio python -c "
import asyncio
from app.config import get_settings
from app.services import build_services
async def main():
    s=build_services(get_settings())
    r=s.router
    print('models:', [m.id for m in r.models])
    for mid in ('groq-qwen-27b','cerebras-qwen-27b'):
        m=next(x for x in r.models if x.id==mid)
        try:
            res=await r._call(m,[{'role':'user','content':'Ответь одним словом: столица Франции?'}],50,None,60)
            print(mid,'OK:',res.text[:80].replace(chr(10),' '))
        except Exception as e: print(mid,'FAIL',type(e).__name__,str(e)[:200])
asyncio.run(main())
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -8
