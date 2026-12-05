# hosts: a1
# 2026-12-05T08:31:23Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import asyncio, json, aiohttp
from app.config import get_settings
from app.services import build_services
from app import deepnote
async def main():
    s=build_services(get_settings())
    dn=deepnote.Deepnote(s.settings.deepnote_api_key, s.db)
    async with aiohttp.ClientSession() as h:
        for path in ('/runs/001e0f8e-c652-4a3c-a03d-2da00f0c232e?snapshotDelivery=blocks','/runs/001e0f8e-c652-4a3c-a03d-2da00f0c232e'):
            try:
                r=await dn._req(h,'GET',path)
                print(path[:50], json.dumps(r)[:1500])
            except Exception as e: print('ERR', str(e)[:500])
        nb=s.db.get_setting('deepnote_notebook'); print('nb', nb, 'blk', s.db.get_setting('deepnote_block'))
        try:
            r=await dn._req(h,'GET','/notebooks/'+nb); print('notebook', json.dumps(r)[:800])
        except Exception as e: print('ERR nb', str(e)[:300])
asyncio.run(main())
" </dev/null 2>&1 | tail -12
