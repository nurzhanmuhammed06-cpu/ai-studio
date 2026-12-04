# hosts: a1
# 2026-12-04T23:21:15Z
cd ~/ai-studio
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r[k] for k in ('ok','message','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}'
sudo docker compose logs --since 3m studio 2>&1 | grep -E "ERROR|Traceback|polling" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
echo "## exam in the sandbox image (arm64)"
T=$(mktemp -d); git archive HEAD | tar -x -C "$T"
time sudo timeout 1500 docker compose run --rm --no-deps -T -u 0 --entrypoint bash -v "$T:/work" -w /work sandbox -c \
  'python -m venv /tmp/v >/dev/null && /tmp/v/bin/pip install -q --disable-pip-version-check -r requirements-dev.txt >/tmp/pip.log 2>&1 || tail -20 /tmp/pip.log; /tmp/v/bin/python -m pytest -q -p no:cacheprovider -rfEs 2>&1 | tail -25'
sudo rm -rf "$T"
echo "## SELF"; sudo docker compose exec -T studio python -c "
from app.config import get_settings; from app.db import Database; from app import reflect
s=get_settings(); db=Database(s.db_path); print(reflect.portrait(db)[:2500])" 2>&1 | tail -40
