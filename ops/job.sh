# hosts: a1
# 2026-12-05T23:39:15Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
git log --oneline -3 | cat
systemctl is-active colibri; systemctl show colibri -p MemoryCurrent -p ActiveEnterTimestamp | cat
free -m | head -2; nproc; ls -la ~/colibri-models/ 2>&1 | head
sudo journalctl -u colibri -n 8 --no-pager 2>&1 | cut -c1-200
cat > /tmp/q.py <<'PY'
import os, time, httpx
b = os.environ.get("COLIBRI_BASE_URL", "")
print("base", b)
try:
    print(httpx.get(b.rstrip("/") + "/models", timeout=10).text[:300])
    t = time.time()
    r = httpx.post(b.rstrip("/") + "/chat/completions", json={"model": "qwen3.6-colibri", "messages": [{"role": "user", "content": "Сколько будет 17*23? Ответь числом."}], "max_tokens": 64}, timeout=300)
    d = r.json(); print(r.status_code, round(time.time() - t, 1), "s", str(d.get("choices", d))[:300], d.get("usage"))
except Exception as e:
    print("ERR", repr(e)[:300])
from app.services import build_services  # noqa
PY
sudo docker compose exec -T studio python - </tmp/q.py 2>&1 | grep -v Traceback | head -8
sudo docker compose exec -T studio python -c "
import sqlite3,glob;p=glob.glob('/data/*.db')+glob.glob('/app/var/*.db');print(p)
" 2>&1 | head -3
