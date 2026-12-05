# hosts: a1
# 2026-12-05T12:52:26Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
grep -oE '^(KAGGLE_USERNAME|KAGGLE_KEY|TAILSCALE_AUTHKEY|WORKER_TOKEN|WORKER_API_BIND|GPU_CORE_URL|LIGHTNING_API_KEY|LIGHTNING_USER_ID|GPU_IDLE_EXIT_S)=' .env | sort
sudo docker compose exec -T studio python -c "
import asyncio
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
k=s.gpu.k
print('missing:', k.missing(), 'configured:', k.configured(), 'core:', k.core_url())
import shutil; print('cli:', shutil.which(k.cli))
async def m():
    print(await k._run('kernels','list','--mine','--page-size','5', timeout=90))
    print(await k.status())
asyncio.run(m())
" </dev/null 2>&1 | sed -E 's/(KGAT_)[A-Za-z0-9_-]+/\1***/g' | tail -15
