# hosts: a1
# 2026-12-05T07:22:57Z
cd ~/ai-studio
sudo docker compose stop ollama </dev/null 2>&1 | tail -1
sudo docker compose rm -f ollama </dev/null 2>&1 | tail -1
sudo docker rmi ollama/ollama:0.40.21 </dev/null 2>&1 | tail -1
sudo docker image prune -f </dev/null | tail -1; sudo docker builder prune -af </dev/null | tail -1
df -h / | tail -1
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 170); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline
sudo docker image prune -f </dev/null | tail -1; sudo docker builder prune -af </dev/null | tail -1
df -h / | tail -1
FREE=$(df -Pk / | awk 'NR==2{print int($4/1048576)}'); echo "free GB: $FREE"
if [ "$FREE" -ge 9 ]; then sudo docker compose --profile local up -d ollama </dev/null 2>&1 | tail -2; else echo "ollama stays off (disk)"; fi
df -h / | tail -1
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
