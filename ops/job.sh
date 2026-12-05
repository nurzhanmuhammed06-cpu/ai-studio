# hosts: a1
# 2026-12-05T03:06:35Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id,status,substr(request,1,80),substr(replace(coalesce(result,error,''),char(10),' '),1,700) FROM tasks WHERE kind='upgrade' AND id>78 ORDER BY id\"): print(r)
for r in c.execute(\"SELECT task_id,event,substr(replace(coalesce(detail,''),char(10),' '),1,240) FROM task_events WHERE task_id>78 AND task_id IN (SELECT id FROM tasks WHERE kind='upgrade') ORDER BY id DESC LIMIT 16\"): print(r)
print('rest:', c.execute(\"SELECT key,value FROM settings WHERE key LIKE 'agent_rest_until%'\").fetchall())
" </dev/null
