# hosts: a1
# 2026-12-05T01:50:01Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -1
echo "## env names present (values hidden)"
sudo grep -oE '^(KAGGLE_[A-Z_]+|LIGHTNING_[A-Z_]+|TAILSCALE_AUTHKEY|BRUCE_BRANCH|GPU_CORE_URL|WEB_PASSWORD|WORKER_API_BIND|CORE_URL)=.' .env | sed 's/=.$/=<set>/'
echo "## public ports"
sudo iptables -S INPUT | head -20
sudo ss -ltnp | grep -E ':(80|443|8787)\b' | sed 's/users:.*//'
sleep 30
echo "## bot name"
TOKEN=$(sudo grep -oP '^TELEGRAM_BOT_TOKEN=\K.*' .env); curl -s "https://api.telegram.org/bot$TOKEN/getMe" | python3 -c "import sys,json;d=json.load(sys.stdin)['result'];print(d['first_name'], d['username'])"; unset TOKEN
sudo docker compose logs --since 3m studio </dev/null 2>&1 | grep -E "ERROR|Traceback|polling|rename|set_my_name" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -6
