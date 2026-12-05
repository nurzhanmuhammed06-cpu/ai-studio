# hosts: a1
# 2026-12-05T04:40:14Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import httpx, json
from app.config import get_settings
s=get_settings()
def get(url,key):
    try:
        r=httpx.get(url,headers={'Authorization':'Bearer '+key},timeout=30); return r.status_code, r.text
    except Exception as e: return -1, repr(e)[:200]
for name,url,k in (('groq','https://api.groq.com/openai/v1/models',s.groq_api_key),('cerebras','https://api.cerebras.ai/v1/models',s.cerebras_api_key)):
    c,t=get(url,k or '')
    try: print(name,c,sorted(m['id'] for m in json.loads(t)['data']))
    except Exception: print(name,c,t[:300])
k=s.github_models_token or ''
print('github token set:', bool(k))
c,t=get('https://models.github.ai/catalog/models',k); 
try: print('catalog',c,[m['id'] for m in json.loads(t)][:80])
except Exception: print('catalog',c,t[:300])
for model in ('openai/gpt-4.1','openai/gpt-4.1-mini'):
    try:
        r=httpx.post('https://models.github.ai/inference/chat/completions',headers={'Authorization':'Bearer '+k,'Content-Type':'application/json'},
            json={'model':model,'messages':[{'role':'user','content':'say ok'}],'max_tokens':5},timeout=60)
        print(model, r.status_code, r.headers.get('content-type'), repr(r.text[:300]))
    except Exception as e: print(model,'EXC',repr(e)[:200])
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g'
