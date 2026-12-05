# hosts: a1
# 2026-12-05T05:00:32Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
db=Database(get_settings().db_path)
for r in db.all('SELECT id,parent_id,kind,status,goal,request,error,result,checkpoint FROM tasks WHERE id>=86 ORDER BY id'):
    print('=====',r['id'],r['parent_id'],r['kind'],r['status'],(r['goal'] or '')[:100])
    print('REQ:',(r['request'] or '')[:300].replace(chr(10),' '))
    print('ERR:',(r['error'] or '')[:1500])
    print('RES:',(r['result'] or '')[:600])
    print('CP:',(r['checkpoint'] or '')[:700])
for r in db.all('SELECT task_id,event,detail,at FROM task_events WHERE task_id>=89 ORDER BY id DESC LIMIT 40'):
    print(r['task_id'],r['event'],str(r['detail'] or '')[:400].replace(chr(10),' | '))
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g'
