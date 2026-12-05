# hosts: a1
# 2026-12-05T07:07:48Z
cd ~/ai-studio
sudo docker builder prune -af </dev/null | tail -1; df -h / | tail -1
sudo docker compose exec -T studio python - </dev/null <<'PY' 2>&1 | sed -E 's/data=[A-Za-z0-9%+\/=]+/data=***/g' | tail -60
import asyncio
from app.config import get_settings
st = get_settings()
async def main():
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch(args=["--no-sandbox"])
        pg = await b.new_page(viewport={"width": 1280, "height": 760})
        pg.on("console", lambda m: print("console:", m.type, m.text[:200]))
        pg.on("response", lambda r: print("resp:", r.status, r.request.method, r.url[:110]) if "/desk" in r.url else None)
        pg.on("requestfailed", lambda r: print("failed:", r.url[:110], r.failure))
        r = await pg.request.post("http://127.0.0.1:8787/api/login", data={"password": st.web_password})
        r = await pg.request.post("http://127.0.0.1:8787/api/desktops/a1/open", headers={"X-Bruce": "1"})
        url = (await r.json())["url"]
        r2 = await pg.request.get("http://127.0.0.1:8787/desk/")
        print("GET /desk/", r2.status, (await r2.text())[:300].replace("\n", " "))
        await pg.goto("http://127.0.0.1:8787" + url)
        await pg.wait_for_timeout(15000)
        print("final url:", pg.url[:80])
        print("canvas:", await pg.evaluate("document.querySelectorAll('canvas').length"))
        print("html:", (await pg.content())[:400].replace("\n", " "))
        await b.close()
asyncio.run(main())
PY
sudo docker compose logs --tail 15 guacamole </dev/null 2>&1 | tail -15
sudo docker compose logs --tail 10 guacd </dev/null 2>&1 | tail -10
