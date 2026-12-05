# hosts: a1
# 2026-12-05T16:07:55Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
cat > /tmp/q.py <<'PY'
import re, subprocess, time, os
from app.db import Database
from app.config import Settings
from app import owner_requests as o
db = Database("/srv/var/studio.db"); s = Settings()
r = o.get(db, 1)
m = re.search(r"\b[0-9a-f]{32,64}\b", r["answer"] or "")
new = m.group(0) if m else ""
old = s.camber_api_key
print("key in answer:", bool(new), "| same as .env key:", new == old, "| len", len(new), len(old))
cli = "/srv/var/camber/bin/camber"
def run(key, *a, t=120):
    env = {"PATH": "/usr/bin:/bin", "HOME": "/srv/var/camber/home", "CAMBER_API_KEY": key}
    p = subprocess.run([cli, *a], env=env, capture_output=True, text=True, timeout=t)
    out = (p.stdout + p.stderr)
    for k in (new, old):
        if k: out = out.replace(k, "***")
    return p.returncode, " | ".join(l.strip() for l in out.splitlines() if l.strip())[:600]
keys = [("NEW", new)] + ([("OLD", old)] if old and old != new else [])
for name, k in keys:
    print(name, "me:", run(k, "me"))
    root = re.search(r"stash://\S+", run(k, "me")[1]); root = root.group(0).rstrip("/") + "/" if root else ""
    folder = root + "kara-test/"
    run(k, "stash", "mkdir", folder)
    print(name, "gpu job:", run(k, "job", "create", "--engine", "base", "--gpu", "--size", "xsmall", "--path", folder,
                                "--cmd", "nvidia-smi; python3 -c 'import torch;print(torch.cuda.is_available())'"))
    print(name, "cpu job:", run(k, "job", "create", "--engine", "base", "--size", "xxsmall", "--path", folder, "--cmd", "echo hi"))
time.sleep(90)
for name, k in keys:
    print(name, "list:", run(k, "job", "list", "--output", "json", "--size", "3")[1][:900])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -20
