# hosts: a1
# 2026-12-05T16:10:11Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import subprocess
from app.config import Settings
s = Settings(); k = s.camber_api_key
def run(*a):
    env = {"PATH": "/usr/bin:/bin", "HOME": "/srv/var/camber/home", "CAMBER_API_KEY": k}
    p = subprocess.run(["/srv/var/camber/bin/camber", *a], env=env, capture_output=True, text=True, timeout=120)
    return (p.stdout + p.stderr).replace(k, "***")
print(run("--help")[:1500]); print("== me -h", run("me", "--help")[:600])
print("== pod spawn -h", run("pod", "spawn", "--help")[:1200])
print("== app list", run("app", "list")[:800])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -80
