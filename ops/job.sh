# hosts: a1
# 2026-12-05T02:41:42Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
import sqlite3,time;c=sqlite3.connect('/srv/var/studio.db');t=time.time()-48*3600
print('== failed tasks with no model')
for r in c.execute(\"SELECT t.id,t.kind,t.status,substr(t.goal,1,60),substr(replace(e.detail,char(10),' '),1,200),e.at FROM task_events e JOIN tasks t ON t.id=e.task_id WHERE e.at>? AND e.detail LIKE '%Нет доступной модели%' ORDER BY e.id DESC LIMIT 8\",(t,)): print(r)
print('== settings with cooldown/limits')
for r in c.execute(\"SELECT key, substr(value,1,300) FROM settings WHERE key LIKE '%cool%' OR key LIKE '%bench%' OR key LIKE '%limit%' OR key LIKE '%disabled%'\"): print(r)
" </dev/null
sudo docker compose exec -T -e PYTHONPATH=/srv studio python -c "
from app.config import Settings
from app.router.router import load_registry
s=Settings()
try:
    ms=load_registry('data/models.yaml', s)
except Exception as e:
    print('load_models', e); ms=[]
for m in ms: print(m.id, m.provider, 'q', m.quality, 'comps', m.competencies, 'rpm', m.rpm, 'rpd', m.rpd, 'cost', m.cost_per_mtok_usd)
" </dev/null 2>&1 | tail -20
grep -oE '^(GEMINI|GOOGLE|GROQ|CEREBRAS|OPENROUTER|GITHUB|MISTRAL|NVIDIA|SAMBANOVA|TOGETHER|HF|COHERE)[A-Z_]*=.' .env | sed 's/=.$/=<set>/' | sort -u
