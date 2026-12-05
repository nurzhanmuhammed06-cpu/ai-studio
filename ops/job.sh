# hosts: a1
# 2026-12-05T07:01:38Z
cd ~/ai-studio
echo "## disk before"; df -h / | tail -1
sudo docker compose exec -T ollama ollama rm qwen3.5:4b </dev/null 2>&1 | tail -1
sudo docker image prune -f </dev/null | tail -1
sudo docker system df </dev/null
setkv() { grep -q "^$1=" .env && sudo sed -i "s|^$1=.*|$1=$2|" .env || echo "$1=$2" | sudo tee -a .env >/dev/null; }
grep -q '^GUAC_JSON_KEY=.' .env || setkv GUAC_JSON_KEY "$(openssl rand -hex 16)"
grep -q '^DESKTOP_VNC_PASSWORD=.' .env || setkv DESKTOP_VNC_PASSWORD "$(openssl rand -base64 12 | tr -dc 'A-Za-z0-9' | head -c 8)"
grep -q '^WIN_RDP_HOST=.' .env || setkv WIN_RDP_HOST 100.105.168.36
for k in GUAC_JSON_KEY DESKTOP_VNC_PASSWORD WIN_RDP_HOST; do grep -q "^$k=." .env && echo "$k set"; done
echo "## ssh to aws?"; timeout 15 ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new ubuntu@100.87.101.81 'echo ok-aws' 2>&1 | tail -1
echo "## update"; sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
git log -1 --oneline
echo "## desktop up"; sudo mkdir -p var/desktop && sudo chown 1000:1000 var/desktop
sudo docker compose --profile desktop up -d --build guacd guacamole desktop </dev/null 2>&1 | tail -4
sleep 25; sudo docker compose ps --format '{{.Name}} {{.Status}}' </dev/null
sudo docker compose logs --tail 8 desktop </dev/null 2>&1 | tail -8
sudo docker compose logs --tail 5 guacamole </dev/null 2>&1 | tail -5
echo "## live"
sudo docker compose exec -T studio python - </dev/null <<'PY' 2>&1 | sed -E 's/(sk-|gsk_|AIza|ghp_|github_pat_|csk-)[A-Za-z0-9_-]+/\1***/g' | tail -20
import asyncio, os, base64, io
from app.config import get_settings
from app import desktops as dk
st = get_settings()
print("machines:", [(m.id, m.missing) for m in dk.machines(st)])
async def main():
    for m in dk.machines(st):
        print(m.id, "reachable:", await dk.reachable(m.host, m.port))
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width": 1280, "height": 760})
        r = await pg.request.post("http://127.0.0.1:8787/api/login", data={"password": st.web_password})
        print("login", r.status)
        r = await pg.request.post("http://127.0.0.1:8787/api/desktops/a1/open", headers={"X-Bruce": "1"})
        print("open", r.status)
        url = (await r.json())["url"]
        await pg.goto("http://127.0.0.1:8787" + url)
        await pg.wait_for_timeout(15000)
        print("title:", await pg.title(), "| url:", pg.url[:60])
        print("canvas:", await pg.evaluate("document.querySelectorAll('canvas').length"))
        txt = (await pg.inner_text("body"))[:200].replace("\n", " ")
        print("text:", txt)
        await pg.screenshot(path="/srv/var/desk-a1.png")
        await b.close()
asyncio.run(main())
PY
sudo python3 - <<'PY'
from PIL import Image; import base64, io
im = Image.open("var/desk-a1.png").convert("RGB"); im.thumbnail((720, 720)); b = io.BytesIO(); im.save(b, "JPEG", quality=55)
print("IMG64:" + base64.b64encode(b.getvalue()).decode())
PY
df -h / | tail -1; free -g | sed -n 2p
