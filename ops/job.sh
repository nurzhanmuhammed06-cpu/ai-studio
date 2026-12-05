# hosts: a1
# 2026-12-05T04:02:06Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import sqlite3,json;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id,parent_id,kind,status,substr(goal,1,100),substr(request,1,200),substr(coalesce(error,''),1,300),checkpoint FROM tasks WHERE id IN (82,83,84,85,86) ORDER BY id\"):
    r=list(r); cp=r[7] or ''; r[7]=cp[:600]; print(r)
print('--')
for r in c.execute(\"SELECT task_id,event,substr(replace(coalesce(detail,''),char(10),' '),1,300),datetime(at,'unixepoch') FROM task_events WHERE task_id IN (82,83,84,85,86) ORDER BY id DESC LIMIT 20\"): print(r)
" </dev/null
