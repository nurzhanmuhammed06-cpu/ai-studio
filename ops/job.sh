# hosts: a1
# 2026-12-05T01:10:39Z
cd ~/ai-studio
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 180); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sudo tail -5 var/update/last.log 2>/dev/null
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
echo "## exam in the sandbox image (arm64)"
echo "## exam in the sandbox image (arm64)"
T=$(mktemp -d); git archive HEAD | tar -x -C "$T"
sudo timeout 1500 docker compose run --rm --no-deps -T -u 0 --entrypoint bash -v "$T:/work" -w /work sandbox -c \
  'python -m venv /tmp/v >/dev/null && /tmp/v/bin/pip install -q --disable-pip-version-check -r requirements-dev.txt >/tmp/pip.log 2>&1 || tail -20 /tmp/pip.log; /opt/pw-browsers/chromium --version; /tmp/v/bin/python -m pytest -q -p no:cacheprovider -rfEs 2>&1 | grep -E "passed|failed|FAILED|SKIPPED|Error" | tail -20' </dev/null
sudo rm -rf "$T"
echo "## smoke_live"; sleep 30
sudo docker compose exec -T -e PYTHONPATH=/srv studio python scripts/smoke_live.py </dev/null 2>&1 | grep -v -iE 'token|password' | tail -25
