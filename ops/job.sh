# hosts: a1
# 2026-12-05T16:17:44Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import time
from app.db import Database
from app import monitor
db = Database("/srv/var/studio.db")
t=time.time(); monitor.stats(db, 24); print("stats %.2fs" % (time.time()-t))
print(db.all("SELECT count(*) n FROM model_calls")[0], db.all("SELECT count(*) n FROM usage")[0])
print(db.all("SELECT sql FROM sqlite_master WHERE tbl_name IN ('model_calls','usage') AND type='index'"))
t=time.time(); db.all("SELECT * FROM usage WHERE ts > ?", (time.time()-86400,)) if 0 else None
import os; print("db size MB", os.path.getsize("/srv/var/studio.db")//2**20)
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
for i in 1 2 3; do sudo docker compose exec -T studio python -c "
import time,urllib.request
t=time.time()
try: urllib.request.urlopen('http://127.0.0.1:8080/api/models', timeout=30)
except Exception as e: print(type(e).__name__, str(e)[:80])
print('api %.2fs'%(time.time()-t))"; done
sudo docker compose exec -T studio python -c "
import time,urllib.request
for u in ('/api/feed','/api/live','/api/limits'):
  t=time.time()
  try: urllib.request.urlopen('http://127.0.0.1:8080'+u, timeout=30)
  except Exception as e: pass
  print(u,'%.2fs'%(time.time()-t))"
