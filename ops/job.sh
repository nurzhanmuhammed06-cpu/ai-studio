# hosts: a1
# 2026-12-05T00:53:11Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -3
sleep 60
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
curl -s -o /dev/null -w "web %{http_code}\n" http://100.118.221.5:8787/
curl -s -o /dev/null -w "client-error unauth %{http_code}\n" -X POST -H 'X-Bruce: 1' http://100.118.221.5:8787/api/client-error
sudo docker compose logs --since 3m studio </dev/null 2>&1 | grep -E "ERROR|Traceback|polling" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -5
curl -s -o /dev/null -w "api tasks unauth %{http_code}\n" http://100.118.221.5:8787/api/tasks
