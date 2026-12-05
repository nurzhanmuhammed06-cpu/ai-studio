# hosts: runner
# 2026-12-05T00:26:03Z
$S $AWS 'sudo systemctl stop bruce-relay; systemctl is-active bruce-relay'
sleep 75
$S $A1 'bash -s' <<'R'
cd ~/ai-studio
cat > /tmp/w.py <<'P'
import time, json, asyncio
from app.config import get_settings
from app.db import Database
from app.azure_vm import AzureVM
s = get_settings(); db = Database(s.db_path)
for r in db.all("SELECT name, info, last_seen FROM workers"):
    print(r["name"], json.loads(r["info"]).get("version"), "seen", int(time.time() - r["last_seen"]), "s ago")
P
sudo docker cp /tmp/w.py ai-studio-studio-1:/tmp/w.py
sudo docker compose exec -T -e PYTHONPATH=/srv studio python /tmp/w.py
R
$S $AWS 'sudo systemctl start bruce-relay; systemctl is-active bruce-relay'
