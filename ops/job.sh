# hosts: a1
# 2026-12-05T13:11:59Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
import asyncio, time
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
kl=s.kaggle_llm
async def m():
    print(await s.gpu.k.status())
    for i in range(50):
        st=kl.worker_state()
        if st.startswith('ready') or st.startswith('error'): break
        await asyncio.sleep(30)
    print('state:', st, [ (w['name'], w['online']) for w in s.workers.list() if 'gpu' in w['capabilities']])
    print(kl.status())
    if st.startswith('ready'):
        t=time.time()
        r=await kl.chat(kl.model,[{'role':'user','content':'Кратко: чем MoE-модель отличается от плотной? 3 предложения.'}],300)
        print('ANSWER', round(time.time()-t,1),'s', r.get('tok_s'),'tok/s:', r.get('text','')[:600])
asyncio.run(m())
" </dev/null 2>&1 | sed -E 's/(KGAT_)[A-Za-z0-9_-]+/\1***/g' | tail -25
