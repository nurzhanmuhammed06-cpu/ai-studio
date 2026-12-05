# hosts: a1
# 2026-12-05T23:04:03Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
echo 'nx0N3pNUYi+UBgoeqiKA9/S8Rz0fH9++wriv6DHaUpH+oJFEwLBLVfGjtT7NC/ZyQeck0adoQBCHdvsKhq1vFML2FhEUeCpFJSo6Ladj7lgdvSbkcSaj10pIVLOsGCAcWaasIKvH3FnKWCFsqHQ2N4Ij0aoRHqEH0pO3/csNO27zbLwS7xp/l6m3j68j1zjr5+IzjJWbFYnTjH/plhvJxzoYrc2G0izbE8wXTtvFu4WfKb8PezO86eVDySVHz/oxiCAjHpLSXw6RoAVqPQMROao+MGNRWC6F92r9JkABAG38x++f8eFjcKPf+9Eu9cK3qar0BlAPpQIDVXnH/SL7ZgznZPbjGAyYS0jDJ/3C282GLnknqNv0w6E3sj0+YEgpvnewcKtGW3it4g+5jhNH9BhcT50OuhGVOCPHSPLuL6YjtTv/b3R2HSMD8njSSad5rZv7eIxGB59/dLiENZpumf1pMr9SKIBsJGA8WOSW9+xeZRFxHsj/BiPybRjbatUw' | base64 -d | openssl pkeyutl -decrypt -inkey ~/.kara-inbox/key.pem -pkeyopt rsa_padding_mode:oaep -pkeyopt rsa_oaep_md:sha256 > ~/.kara-inbox/new.env || echo DECRYPT_FAIL
chmod 600 ~/.kara-inbox/new.env
sudo python3 - <<'PY'
import os
new = dict(l.split("=", 1) for l in open(os.path.expanduser("~ubuntu/.kara-inbox/new.env")).read().splitlines() if "=" in l)
p = "/home/ubuntu/ai-studio/.env"
lines = open(p).read().splitlines()
done = set()
for i, l in enumerate(lines):
    k = l.split("=", 1)[0]
    if k in new:
        lines[i] = f"{k}={new[k]}"; done.add(k)
lines += [f"{k}={v}" for k, v in new.items() if k not in done]
st = os.stat(p)
open(p, "w").write("\n".join(lines) + "\n")
os.chown(p, st.st_uid, st.st_gid); os.chmod(p, st.st_mode)
print("set:", sorted(new))
PY
shred -u ~/.kara-inbox/new.env 2>/dev/null || rm -f ~/.kara-inbox/new.env
grep -c "^MISTRAL_API_KEY=mstrl_\|^DEEPSEEK_API_KEY=sk-" .env
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sudo docker compose ps --format '{{.Service}} {{.Status}}' studio sandbox
cat > /tmp/q.py <<'PY'
from app.db import Database
from app import upgrade as up, parallel
from app.config import get_settings
st = get_settings()
db = Database("/srv/var/studio.db")
print("mem", parallel.memory_mb(), "mode", parallel.mode(db), "keys", bool(st.mistral_api_key), bool(st.deepseek_api_key))
for r in db.all("SELECT id, status, substr(COALESCE(error,result,''),1,160) AS out FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 3"):
    print(dict(r))
print([(i["n"], i["status"]) for i in up.plan(db) if i["n"] >= 25 and i["status"] in ("queued","working","deployed","kept")])
PY
sudo docker compose exec -T studio python - < /tmp/q.py 2>&1 | tail -8
