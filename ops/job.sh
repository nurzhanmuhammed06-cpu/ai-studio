# hosts: a1
# 2026-12-05T12:51:42Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
import time
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
for r in s.db.all(\"SELECT id,kind,status,attempts,substr(request,1,60) q,substr(coalesce(error,''),1,260) e,substr(coalesce(result,''),1,160) res,created_at,updated_at FROM tasks WHERE kind IN ('gen','music','upscale','subs','gpu_video','agent_gpu') ORDER BY id DESC LIMIT 15\"):
    d=dict(r); d['min']=round((d.pop('updated_at')-d.pop('created_at'))/60); print(d)
print()
for k in ('gpu_launched_at','gpu_launched_on','gpu_rest:kaggle','gpu_rest:lightning'):
    v=s.db.get_setting(k); print(k, v, (round((time.time()-float(v))/3600,1) if v and str(v).replace('.','',1).isdigit() and float(v)>0 else ''))
for r in s.db.all(\"SELECT id,task_id,status,substr(coalesce(error,''),1,200) e,substr(coalesce(progress,''),1,80) p,created_at FROM jobs WHERE capability='gpu' ORDER BY id DESC LIMIT 8\"): print(dict(r))
print(s.workers.online('gpu'))
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-|KGAT_)[A-Za-z0-9_-]+/\1***/g' | tail -40
