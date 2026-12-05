# hosts: a1
# 2026-12-05T02:29:23Z
cd ~/ai-studio
busy() { sudo docker compose exec -T studio python -c "import sqlite3;c=sqlite3.connect('/srv/var/studio.db');print(c.execute(\"SELECT id||':'||status||':'||coalesce(goal,'') FROM tasks WHERE kind='upgrade' AND status IN ('pending','running','waiting') ORDER BY id DESC LIMIT 1\").fetchone() or '')" </dev/null 2>/dev/null; }
echo "upgrade now: $(busy)"
for i in $(seq 1 50); do b=$(busy); case "$b" in *running*|*pending*) sleep 20;; *) break;; esac; done
echo "upgrade before deploy: $(busy)"
sudo sqlite3 -version >/dev/null 2>&1 || true
sudo docker compose exec -T studio python -c "
import sqlite3;c=sqlite3.connect('/srv/var/studio.db')
for r in c.execute(\"SELECT id,kind,status,substr(goal,1,90),substr(coalesce(result,error,''),1,500) FROM tasks WHERE kind='upgrade' ORDER BY id DESC LIMIT 3\"): print(r)
" </dev/null
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log --oneline -2
sleep 20
for u in https://www.usekara.me/ https://www.usekara.me/static/app.css https://usekara.me/; do echo "$u -> $(curl -s -o /dev/null -w '%{http_code}' --max-time 15 $u)"; done
curl -s https://www.usekara.me/static/app.css | grep -c 'data-theme="kara"'
