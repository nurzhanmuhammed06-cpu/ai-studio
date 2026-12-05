# hosts: a1
# 2026-12-05T20:13:04Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
cat > /tmp/q.py <<'PY'
import time
from app.db import Database
from app import bugs, upgrade as up
db = Database("/srv/var/studio.db")
for b in (38, 39, 40, 41, 42):
    row = bugs.get(db, b)
    if row and row["status"] in ("open", "fixing", "stuck"):
        bugs.set_status(db, b, "fixed", note="ложная: записана 06.12 ночью, когда экзамен ломался (песочница без процессов); "
                        "на текущем коде тест проходит (Claude Code, 06.12)", fixed_at=time.time())
        print("closed bug", b)
for i in up.plan(db):
    if i.get("status") == "queued" and i.get("bug") in (38, 39, 40, 41, 42, "38", "39", "40", "41", "42"):
        up.drop_idea(db, i["n"]); print("dropped plan item", i["n"])
ns = up.add_series(db, [
    "Во вкладке «Лимиты» веб-приложения добавь блок «Встроенные генераторы»: для голоса Gemini, музыки Lyria и картинок "
    "Gemini покажи, работает генератор или отдыхает, до какого времени и почему. Данные бери из NativeMedia.status() "
    "(app/native_media.py) через /api/limits. Добавь тест в tests/test_web.py.",
    "В утреннем отчёте (app/digest.py) покажи, кто из моделей поднялся или опустился в рейтинге (rating_view в app/web.py) "
    "за сутки: сохраняй места раз в сутки в настройках и сравнивай. Добавь тест.",
    "Во вкладке «Рейтинг» веб-приложения добавь простой график за 7 дней: доля ответов без ошибок по дням у пяти лучших "
    "моделей (данные из model_calls, новый ответ API). Без внешних библиотек — SVG или CSS. Добавь тест API.",
    "Сделай так, чтобы тесты видео (tests/test_video.py) не падали в песочнице на слабом процессоре: в тестах используй "
    "короче и меньше тестовое видео (например 320×180 и 1–2 секунды), не ослабляя проверки. Добавь тест или проверку длительности.",
])
print("series:", ns)
print("queue:", [(i["n"], i.get("status"), bool(i.get("now")), i["text"][:50]) for i in up.ideas(db)][:8])
print("enabled:", up.enabled(db))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -12
