# hosts: a1
# 2026-12-05T16:10:51Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import subprocess, re
from app.config import Settings
s = Settings(); k = s.camber_api_key
def run(*a):
    env = {"PATH": "/usr/bin:/bin", "HOME": "/srv/var/camber/home", "CAMBER_API_KEY": k}
    p = subprocess.run(["/srv/var/camber/bin/camber", *a], env=env, capture_output=True, text=True, timeout=120)
    out = (p.stdout + p.stderr).replace(k, "***")
    return re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<email>", out)
print("== team -h", run("team", "--help")[:900])
print("== team list", run("team", "list")[:900])
print("== me json", run("me", "--output", "json")[:900])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -60
