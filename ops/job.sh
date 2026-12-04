# hosts: a1
# 2026-12-04T23:13:37Z
cd ~/ai-studio
echo "## errors since start"; sudo docker compose logs --since 30m studio 2>&1 | grep -E "ERROR|Traceback|WARNING" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -20
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json; sudo ls -la var/update/
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r[k] for k in ('ok','message','changes','rolled_back')})"
git log -1 --oneline; sudo docker compose ps --format '{{.Name}} {{.Status}}'
sudo docker compose logs --since 3m studio 2>&1 | grep -E "ERROR|Traceback|polling" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
