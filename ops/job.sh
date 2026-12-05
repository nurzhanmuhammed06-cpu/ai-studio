# hosts: a1
# 2026-12-05T03:29:52Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id,status,substr(replace(coalesce(result,error,''),char(10),' '),1,400) FROM tasks WHERE kind='upgrade' AND id>=79 ORDER BY id\"): print(r)
print('--')
for r in c.execute(\"SELECT task_id,event,substr(replace(coalesce(detail,''),char(10),' '),1,260),datetime(at,'unixepoch') FROM task_events WHERE task_id>=79 AND task_id IN (SELECT id FROM tasks WHERE kind='upgrade') AND event NOT IN ('checkpoint') ORDER BY id\"): print(r)
" </dev/null
sudo docker compose logs --since 90m sandbox </dev/null 2>&1 | grep -iE "exam|timeout|kill|error" | tail -8 | cut -c1-220
