# hosts: a1
# 2026-12-05T09:29:04Z
cd ~/ai-studio
echo "## deepnote live"; sudo docker compose exec -T studio timeout 900 python -c "
import asyncio
from app.config import get_settings
from app.services import build_services
from app import deepnote
async def main():
    s=build_services(get_settings())
    dn=deepnote.Deepnote(s.settings.deepnote_api_key, s.db)
    code='''import os, platform
print(platform.python_version(), os.cpu_count(), 'cpu')
print('RAM GB', round(os.sysconf('SC_PAGE_SIZE')*os.sysconf('SC_PHYS_PAGES')/2**30,1))
import matplotlib.pyplot as plt
plt.plot([1,4,9,16]); plt.title('KARA'); plt.show()'''
    try:
        r=await dn.run(code, 400)
        print('status', r['status'], r['seconds'], 's; error', r['error'], '; images', len(r['images']))
        print(r['text'][:600])
    except Exception as e:
        print('ERR', type(e).__name__, str(e)[:600])
asyncio.run(main())
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -15
df -h / | tail -1
