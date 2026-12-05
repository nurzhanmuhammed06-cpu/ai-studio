# hosts: a1
# 2026-12-05T07:09:10Z
cd ~/ai-studio
sudo rm -f var/update/result.json; echo '{}' | sudo tee var/update/request.json >/dev/null; sudo chown 10001:10001 var/update/request.json
for i in $(seq 1 150); do sleep 10; s=$(sudo python3 -c "import json;print(json.load(open('var/update/result.json')).get('state'))" 2>/dev/null); [ "$s" = done ] && break; done
sudo python3 -c "import json;r=json.load(open('var/update/result.json'));print({k:r.get(k) for k in ('ok','message','rolled_back')})"
sudo docker compose exec -T studio python - </dev/null <<'PY' 2>&1 | sed -E 's/data=[A-Za-z0-9%+\/=]+/data=***/g' | grep -v "^resp: 200 GET" | tail -60
import asyncio, base64, io, time
from app.config import get_settings
from app import desktops as dk
from app.azure_vm import AzureVM
st = get_settings()
async def shot(pg, did, wait):
    r = await pg.request.post(f"http://127.0.0.1:8787/api/desktops/{did}/open", headers={"X-Bruce": "1"})
    print(did, "open", r.status)
    if r.status != 200:
        print(await r.text()); return
    await pg.goto("http://127.0.0.1:8787" + (await r.json())["url"])
    await pg.wait_for_timeout(wait)
    print(did, "canvas:", await pg.evaluate("document.querySelectorAll('canvas').length"),
          "| text:", (await pg.inner_text("body"))[:160].replace("\n", " "))
    png = await pg.screenshot()
    from PIL import Image
    im = Image.open(io.BytesIO(png)).convert("RGB"); im.thumbnail((720, 720)); b = io.BytesIO(); im.save(b, "JPEG", quality=50)
    print(f"IMG64-{did}:" + base64.b64encode(b.getvalue()).decode())
async def main():
    from playwright.async_api import async_playwright
    vm = AzureVM.from_settings(st)
    before = (await vm.status()).power if vm else "none"
    print("vm power before:", before)
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width": 1280, "height": 760})
        pg.on("console", lambda m: print("console:", m.type, m.text[:160]) if m.type == "error" else None)
        await pg.request.post("http://127.0.0.1:8787/api/login", data={"password": st.web_password})
        await shot(pg, "a1", 12000)
        if vm:
            if before != "running":
                await vm.start(); print("vm start requested")
            w = dk.find(st, "windows")
            for i in range(40):
                if await dk.reachable(w.host, w.port, 3):
                    print("rdp reachable after", i * 10, "s"); break
                await asyncio.sleep(10)
            else:
                print("rdp NOT reachable")
            await asyncio.sleep(20)
            await shot(pg, "windows", 20000)
            if before != "running":
                await vm.stop(); print("vm stop (back to", before, ")")
        await b.close()
asyncio.run(main())
PY
