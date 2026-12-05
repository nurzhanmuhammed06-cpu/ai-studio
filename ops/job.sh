# hosts: runner
# 2026-12-05T00:18:32Z
echo "## aws relay"
$S $AWS 'bash -s' <<'R'
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -q socat >/dev/null 2>&1; which socat
sudo tee /etc/systemd/system/bruce-relay.service >/dev/null <<'U'
[Unit]
Description=Temporary relay: old core address (AWS Tailscale) -> Bruce on Oracle A1, until the workers move
After=network-online.target tailscaled.service
[Service]
ExecStart=/usr/bin/socat TCP-LISTEN:8787,bind=100.87.101.81,fork,reuseaddr TCP:100.118.221.5:8787
Restart=always
RestartSec=5
[Install]
WantedBy=multi-user.target
U
sudo systemctl daemon-reload && sudo systemctl enable --now bruce-relay.service
sleep 3; systemctl is-active bruce-relay; curl -s -m 10 http://100.87.101.81:8787/health; echo
R
echo "## a1 update"
$S $A1 'bash -s' <<'R'
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sleep 20
curl -s -o /dev/null -D - -m 10 -X POST http://100.118.221.5:8787/worker/agent | grep -i 'x-bruce\|HTTP' 
sudo docker compose exec -T studio python - <<'P' </dev/null
import asyncio
from app.config import get_settings
from app.azure_vm import AzureVM
s=get_settings(); vm=AzureVM.from_settings(s)
async def m():
    if vm is None:
        print("no azure vm configured"); return
    st=await vm.status(); print("vm:", st)
    if "running" not in str(st).lower():
        await vm.start(); print("start requested")
asyncio.run(m())
P
R
