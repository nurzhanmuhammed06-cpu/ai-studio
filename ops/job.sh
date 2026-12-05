# hosts: a1
# 2026-12-05T08:01:55Z
cd ~/ai-studio
sudo docker images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}' </dev/null
sudo docker ps --format '{{.Image}}' </dev/null | sort -u
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline; df -h / | tail -1
