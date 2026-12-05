# hosts: a1
# 2026-12-05T07:42:26Z
cd ~/ai-studio
sudo docker compose exec -T studio python - </dev/null <<'PY' 2>&1 | sed -E 's/data=[A-Za-z0-9%+\/=]+/data=***/g' | tail -60
import asyncio, base64, io, httpx
from app.config import get_settings
from app import desktops as dk
from app.azure_vm import AzureVM
st = get_settings()
async def deepnote():
    h = {"Authorization": f"Bearer {st.deepnote_api_key}"}
    async with httpx.AsyncClient(base_url="https://api.deepnote.com/v2", headers=h, timeout=30) as c:
        for path in ("/me", "/machine-types", "/projects?pageSize=5"):
            r = await c.get(path)
            j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            print("deepnote", path, r.status_code, (j.get("message") or "")[:150], "keys:", list(j)[:6])
            if path == "/me" and r.status_code == 200:
                print("  accessLevel:", j.get("accessLevel"), "| workspace keys:", list((j.get("workspace") or {}))[:8])
            if path == "/machine-types" and r.status_code == 200:
                for m in j.get("machineTypes", [])[:8]:
                    print("  machine:", {k: m.get(k) for k in list(m)[:8]})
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
    im = Image.open(io.BytesIO(png)).convert("RGB"); im.thumbnail((800, 800)); b = io.BytesIO(); im.save(b, "JPEG", quality=55)
    print(f"IMG64-{did}:" + base64.b64encode(b.getvalue()).decode())
async def main():
    try:
        pass
    except Exception as e:
        print("deepnote error", type(e).__name__, str(e)[:200])
    from playwright.async_api import async_playwright
    vm = AzureVM.from_settings(st)
    before = (await vm.status()).power if vm else "none"
    print("vm power before:", before)
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width": 1280, "height": 760})
        pg.on("console", lambda m: print("console:", m.type, m.text[:160]) if m.type == "error" and "unload" not in m.text else None)
        await pg.request.post("http://127.0.0.1:8787/api/login", data={"password": st.web_password})
        await shot(pg, "aws", 10000); print("storage:", await pg.evaluate("Object.keys(localStorage)")); await pg.evaluate("Object.keys(localStorage).filter(k => k.startsWith(\"GUAC\")).forEach(k => localStorage.removeItem(k))"); await pg.goto("about:blank")
        if vm:
            if before != "running":
                await vm.start(); print("vm start requested")
            w = dk.find(st, "windows")
            for i in range(40):
                if await dk.reachable(w.host, w.port, 3):
                    print("rdp reachable after", i * 10, "s"); break
                await asyncio.sleep(10)
            await asyncio.sleep(25)
            await shot(pg, "windows", 25000)
            if before != "running":
                await vm.stop(); print("vm stop (back to", before, ")")
        await b.close()
asyncio.run(main())
PY
