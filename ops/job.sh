# hosts: a1
# 2026-12-05T03:36:22Z
cd ~/ai-studio
echo "before: procs in sandbox $(sudo docker compose exec -T sandbox sh -c 'ls -d /proc/[0-9]* | wc -l' </dev/null), zombies $(sudo docker compose exec -T sandbox sh -c 'grep -l "^State:.*Z" /proc/[0-9]*/status 2>/dev/null | wc -l' </dev/null)"
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -2 | tail -1
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
echo "pid1 in sandbox: $(sudo docker compose exec -T sandbox sh -c 'cat /proc/1/comm' </dev/null)"
echo "after: procs $(sudo docker compose exec -T sandbox sh -c 'ls -d /proc/[0-9]* | wc -l' </dev/null)"
