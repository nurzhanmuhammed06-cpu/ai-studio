# hosts: a1
# 2026-12-05T15:46:31Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import json, time
from app.db import Database
db = Database("/srv/var/studio.db")
items = db.get_setting("upgrade_plan") or []
keep = [i for i in items if "camber" not in json.dumps(i, ensure_ascii=False).lower()]
db.set_setting("upgrade_plan", keep)
print("plan items:", len(items), "->", len(keep))
for r in db.all("SELECT id, content FROM memories WHERE lower(content) LIKE '%camber%'"):
    print("mem", r["id"], r["content"][:160])
now = time.time()
txt = ("Camber (вторая видеокарта, L4) и локальную модель colibri подключил разработчик сам (05.12.2026): "
       "задачи про Camber больше не нужны, из плана самоулучшения они убраны. Camber запускается кодом app/gpu.py "
       "(CamberGPU) после Kaggle; сейчас аккаунт на бесплатном тарифе — ждём, когда владелец включит студенческий "
       "план (просьба «Включить студенческий план Camber»). Локальная модель на сервере теперь colibri-local "
       "(Qwen 3.6 35B-A3B, ~7 ток/с), Ollama qwen3.5:9b удалена.")
db.execute("INSERT INTO memories(section, content, sensitive, source, created_at, updated_at) VALUES('facts', ?, 0, 'разработчик', ?, ?)", (txt, now, now))
print("memory added")
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
