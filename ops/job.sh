# hosts: a1
# 2026-12-05T00:28:03Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 120); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sleep 25
cat > /tmp/v.py <<'P'
import asyncio
from app.config import get_settings
from app.azure_vm import AzureVM
vm = AzureVM.from_settings(get_settings())
async def m():
    await vm.stop(); print("vm stop requested:", await vm.status())
asyncio.run(m())
P
sudo docker cp /tmp/v.py ai-studio-studio-1:/tmp/v.py
sudo docker compose exec -T -e PYTHONPATH=/srv studio python /tmp/v.py
sudo docker compose logs --since 2m studio 2>&1 | grep -E "ERROR|Traceback|polling" | sed -E 's/(bot[0-9]+:)[A-Za-z0-9_-]+/\1***/g' | tail -5
