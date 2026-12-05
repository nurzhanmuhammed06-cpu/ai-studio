# hosts: a1
# 2026-12-05T09:17:14Z
cd ~/ai-studio
git checkout -- app/deepnote.py tests/test_deepnote.py
git status --short | head
sudo docker image prune -af </dev/null | tail -1
df -h / | tail -1
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sudo docker image prune -f </dev/null | tail -1
sudo docker compose exec -T studio python -c "import app.deepnote as d, inspect; print('fixed:', 'fullOutputs' in inspect.getsource(d))" </dev/null
sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
df -h / | tail -1
