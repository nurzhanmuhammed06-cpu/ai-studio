# hosts: a1
# 2026-12-05T05:11:00Z
cd ~/ai-studio
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
sleep 40
echo "## live codex terminal check"; sudo docker compose exec -T studio python -c "
import asyncio, shutil
from app.config import get_settings
from app.services import build_services
async def main():
    s=build_services(get_settings())
    root=s.settings.data_dir/'projects'/'codex-livecheck'; shutil.rmtree(root, ignore_errors=True); root.mkdir(parents=True)
    tid=s.tasks.create('проверка терминала Codex', kind='noop_check', goal='проверка терминала Codex')
    res=await s.codex.run('Используй инструмент run (MCP-сервер sandbox), чтобы выполнить команду: echo kara-ok > check.txt && cat check.txt . Больше ничего не делай и ответь, что вывела команда.', root, tid, 300)
    print('ok:',res.ok,'| text:',res.text[-400:].replace(chr(10),' '))
    f=root/'check.txt'; print('file:', f.read_text().strip() if f.exists() else 'НЕТ ФАЙЛА')
    s.tasks.cancel(tid)
    shutil.rmtree(root, ignore_errors=True)
asyncio.run(main())
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -8
echo "## tasks"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
db=Database(get_settings().db_path)
for r in db.all('SELECT id,parent_id,kind,status FROM tasks WHERE id>=90 ORDER BY id'): print(tuple(r[k] for k in ('id','parent_id','kind','status')))
" </dev/null 2>&1 | tail
