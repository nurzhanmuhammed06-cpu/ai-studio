# hosts: a1
# 2026-12-05T02:32:43Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id, task_id, model, source, ok, substr(coalesce(error,''),1,250), substr(replace(output,char(10),' '),1,500) FROM model_calls WHERE task_id>=74 ORDER BY id DESC LIMIT 14\"): print(r)
print('--- events 76/77')
for r in c.execute(\"SELECT task_id, event, substr(replace(coalesce(detail,''),char(10),' '),1,300) FROM task_events WHERE task_id IN (75,76,77) ORDER BY id\"): print(r)
" </dev/null
