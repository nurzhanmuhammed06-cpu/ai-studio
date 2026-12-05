# hosts: a1
# 2026-12-05T04:31:21Z
cd ~/ai-studio
sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database
import time
db=Database(get_settings().db_path)
for r in db.all('SELECT model_id,kind,failures,until,last_error,updated_at FROM provider_health ORDER BY model_id'):
    print(r['model_id'], r['kind'], r['failures'], int(max(0,r['until']-time.time())), time.strftime('%H:%M',time.gmtime(r['updated_at'])), (r['last_error'] or '')[:160])
" </dev/null 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|csk-)[A-Za-z0-9_-]+/\1***/g'
