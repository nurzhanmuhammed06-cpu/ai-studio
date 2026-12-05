# hosts: a1
# 2026-12-05T09:18:06Z
cd ~/ai-studio
git checkout -- ops/job.sh app/deepnote.py tests/test_deepnote.py; git status --short | head -5
sudo docker compose --profile local stop ollama </dev/null 2>&1 | tail -1
sudo docker compose --profile local rm -f ollama </dev/null 2>&1 | tail -1
sudo docker image prune -af </dev/null | tail -1
sudo docker builder prune -af </dev/null | tail -1
df -h / | tail -1
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 180); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline
sudo docker builder prune -af </dev/null | tail -1; sudo docker image prune -f </dev/null | tail -1
df -h / | tail -1
echo "## ollama back"; sudo docker compose --profile local up -d ollama </dev/null 2>&1 | tail -1
sleep 10; sudo docker compose exec -T ollama ollama list </dev/null
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
df -h / | tail -1
sudo docker compose exec -T studio python -c "import app.deepnote as d, inspect; print(\"fixed:\", \"fullOutputs\" in inspect.getsource(d))" </dev/null
