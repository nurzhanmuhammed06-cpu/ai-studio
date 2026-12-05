# hosts: a1
# 2026-12-05T23:17:26Z
cd ~/ai-studio; git checkout -- ops/job.sh 2>/dev/null
for i in $(seq 1 60); do s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" != running ] && break; sleep 10; done
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
sudo docker compose ps --format '{{.Service}} {{.Status}}' studio sandbox
