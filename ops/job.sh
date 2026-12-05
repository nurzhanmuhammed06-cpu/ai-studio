# hosts: a1
# 2026-12-05T01:04:35Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sleep 40
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
echo "## exam in the sandbox image (arm64)"
time sudo docker compose run --rm -T --entrypoint "" -v "$PWD:/w:ro" sandbox bash -c 'cp -r /w /tmp/r && cd /tmp/r && pip install -q -r requirements.txt pytest pytest-asyncio >/dev/null 2>&1; python -m pytest -q -p no:cacheprovider -rs 2>&1 | tail -6' </dev/null
sudo docker compose logs --since 10m studio </dev/null 2>&1 | grep -E "ERROR|Traceback" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -5
