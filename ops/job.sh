# hosts: a1
# 2026-12-05T11:57:16Z
cd ~/ai-studio
git status --short | grep -v ops/job.sh | head -3; git checkout -- ops/job.sh 2>/dev/null
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sleep 20
echo "## camber cycle"; sudo docker compose exec -T studio python -c "
import urllib.request, json
from app.config import get_settings
st=get_settings()
print('intent ok')
" </dev/null 2>&1 | tail -2
sudo docker compose exec -T studio python -c "
from app.intent import quick_intent
print(quick_intent('Продолжай улучшение связанное с camber'))
" </dev/null
df -h / | tail -1
