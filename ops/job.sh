# hosts: a1
# 2026-12-05T16:45:43Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import subprocess, re
from app.config import Settings
s = Settings(); k = s.camber_api_key
def run(*a):
    env = {"PATH": "/usr/bin:/bin", "HOME": "/srv/var/camber/home", "CAMBER_API_KEY": k}
    p = subprocess.run(["/srv/var/camber/bin/camber", *a], env=env, capture_output=True, text=True, timeout=120)
    out = (p.stdout + p.stderr).replace(k, "***")
    return p.returncode, " | ".join(l.strip() for l in out.splitlines() if l.strip() and not l.startswith(("  -", "      --", "Usage", "Flags", "Global")))[:400]
print("version", run("version"))
print("update", run("update"))
print("version", run("version"))
f = "stash://nurzhanmukhammed09769565/kara-test/"
run("stash", "mkdir", f)
print("cpu job", run("job", "create", "--engine", "base", "--size", "xxsmall", "--path", f, "--cmd", "echo hi"))
print("gpu job", run("job", "create", "--engine", "base", "--gpu", "--size", "xsmall", "--path", f, "--cmd", "nvidia-smi"))
print("list", run("job", "list", "--output", "json", "--size", "3"))
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -10
