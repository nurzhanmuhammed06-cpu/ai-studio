# hosts: a1
# 2026-12-05T12:02:27Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
from app.upgrade import improve_from_text
s=build_services(get_settings())
owner=s.settings.owner_telegram_ids[0]
print(improve_from_text(s, owner, 'Продолжай улучшение, связанное с Camber: доделай CamberGPU как резервную видеокарту после Lightning (запуск, ожидание результата и гарантированная остановка задания Camber), с тестами.'))
" </dev/null 2>&1 | tail -6
sleep 90
sudo docker compose exec -T studio python -c "
from app.config import get_settings
from app.services import build_services
s=build_services(get_settings())
for r in s.db.all(\"SELECT id,kind,status,substr(request,1,90) r FROM tasks ORDER BY id DESC LIMIT 4\"): print(dict(r))
" </dev/null 2>&1 | tail -4
