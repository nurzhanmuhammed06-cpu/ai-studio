"""Automatic playtest of an HTML5 game: is it a game, or a blank or frozen page?

Opens index.html in headless Chromium and plays a little: clicks to start, holds the keys the design asks
for, takes screenshots along the way, and measures what a model cannot tell from the code alone:
- JavaScript errors and failed resource loads;
- frames per second (requestAnimationFrame);
- whether the canvas is blank (one colour) and whether the picture changes over time (animation);
- whether the picture reacts to the controls (screens before and after the keys differ);
- visible text (menus, score, "Game over").
The numbers go to the milestone judge together with the code; the screenshots go to Telegram.
"""
from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULT_KEYS = ["ArrowRight", "ArrowLeft", "ArrowUp", "Space"]
KEY_NAMES = {"space": "Space", "пробел": "Space", "enter": "Enter", "left": "ArrowLeft", "right": "ArrowRight",
             "up": "ArrowUp", "down": "ArrowDown", "w": "KeyW", "a": "KeyA", "s": "KeyS", "d": "KeyD",
             "esc": "Escape", "shift": "Shift"}

FPS_JS = """() => new Promise(res => { let n = 0; const t0 = performance.now();
  function f(t) { n++; if (t - t0 < 1000) requestAnimationFrame(f); else res(n); } requestAnimationFrame(f); })"""

# The biggest canvas shrunk to 160x90 (every pixel counts, small sprites too): how many colours are on it.
# A WebGL canvas cannot be read back reliably, so it is reported as "webgl" and not judged blank.
COLORS_JS = """() => { const cs = [...document.querySelectorAll('canvas')];
  if (!cs.length) return null;
  const c = cs.sort((a, b) => b.width * b.height - a.width * a.height)[0];
  let probe = null; try { probe = c.getContext('2d'); } catch (e) {}
  if (!probe) return {webgl: true};
  const o = document.createElement('canvas'); o.width = 160; o.height = 90;
  const ox = o.getContext('2d'); ox.drawImage(c, 0, 0, 160, 90);
  const d = ox.getImageData(0, 0, 160, 90).data; const seen = new Set();
  for (let k = 0; k < d.length && seen.size < 50; k += 4) seen.add((d[k] >> 3) + ',' + (d[k + 1] >> 3) + ',' + (d[k + 2] >> 3));
  return {webgl: false, colors: seen.size}; }"""


def normalize_keys(keys: list[str] | None) -> list[str]:
    out = []
    for k in keys or []:
        k = str(k).strip()
        out.append(KEY_NAMES.get(k.lower(), k))
    return [k for k in out if k][:8] or DEFAULT_KEYS


def _sig(png: bytes) -> str:
    return hashlib.md5(png).hexdigest()


@dataclass
class PlaytestReport:
    ok: bool = False                      # page opened at all
    errors: list[str] = field(default_factory=list)
    fps: int = 0
    canvas: str = "нет"                   # нет | пустой | есть | webgl
    animates: bool = False
    reacts: bool | None = False           # None: cannot tell (the picture moves on its own)
    text: str = ""
    screenshots: list[str] = field(default_factory=list)
    note: str = ""

    def summary(self) -> str:
        if not self.ok:
            return f"Плейтест не удался: {self.note or 'страница не открылась'}"
        lines = [f"FPS: {self.fps}", f"Canvas: {self.canvas}",
                 f"Картинка меняется со временем: {'да' if self.animates else 'нет'}",
                 "Реагирует на управление: " + ({True: "да", False: "нет"}.get(self.reacts)
                                                 or "не проверить автоматически (картинка движется сама)"),
                 f"Ошибки JS: {len(self.errors)}" + ("\n  " + "\n  ".join(self.errors[:6]) if self.errors else "")]
        if self.text:
            lines.append(f"Текст на экране: {self.text[:400]}")
        return "\n".join(lines)

    def as_dict(self) -> dict:
        return asdict(self)


class _Server:
    """A local HTTP server for the game folder (Unity WebGL builds cannot load their data over file://)."""

    def __init__(self, root: Path):
        import functools
        import http.server
        import threading
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a, **k):
                pass

            def do_GET(self):
                if self.path.startswith("/favicon.ico"):  # browsers ask for it; a 404 is not the game's error
                    self.send_response(204)
                    self.end_headers()
                    return
                super().do_GET()

        handler = functools.partial(Quiet, directory=str(root))
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


async def playtest(index: Path, out_dir: Path, *, keys: list[str] | None = None, hold_ms: int = 700,
                   width: int = 1280, height: int = 720, prefix: str = "pt", serve: bool = False,
                   load_wait_ms: int = 1200) -> PlaytestReport:
    rep = PlaytestReport()
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        rep.note = "в контейнере нет браузера (INSTALL_BROWSER=1)"
        return rep
    if not index.exists():
        rep.note = "нет index.html"
        return rep
    out_dir.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    server = _Server(index.parent) if serve else None
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                                              args=["--no-sandbox", "--disable-dev-shm-usage",
                                                    "--autoplay-policy=no-user-gesture-required"])
            try:
                page = await browser.new_page(viewport={"width": width, "height": height})
                page.on("pageerror", lambda e: errors.append(f"pageerror: {str(e)[:300]}"))
                page.on("console", lambda m: errors.append(m.text[:300]) if m.type == "error" else None)
                page.on("requestfailed", lambda r: errors.append(f"не загрузилось: {r.url[-120:]}"))
                url = f"http://127.0.0.1:{server.port}/{index.name}" if server else index.resolve().as_uri()
                await page.goto(url, wait_until="load", timeout=60_000)
                await page.wait_for_timeout(load_wait_ms)

                async def shot(name: str | None = None) -> str:
                    png = await page.screenshot()
                    if name:
                        path = out_dir / f"{prefix}-{name}.png"
                        path.write_bytes(png)
                        rep.screenshots.append(str(path))
                    return _sig(png)

                await shot("1-start")
                # start the game the usual ways
                await page.mouse.click(width // 2, height // 2)
                for k in ("Enter", "Space"):
                    await page.keyboard.press(k)
                await page.wait_for_timeout(800)
                s1 = await shot()
                await page.wait_for_timeout(700)
                s2 = await shot("2-started")
                rep.animates = s1 != s2
                for k in normalize_keys(keys):
                    await page.keyboard.down(k)
                    await page.wait_for_timeout(hold_ms)
                    await page.keyboard.up(k)
                s3 = await shot("3-played")
                rep.reacts = None if rep.animates else s2 != s3
                rep.fps = int(await page.evaluate(FPS_JS))
                colors = await page.evaluate(COLORS_JS)
                if colors is None:
                    rep.canvas = "нет"
                elif colors.get("webgl"):
                    rep.canvas = "webgl"
                else:
                    rep.canvas = "пустой" if colors["colors"] <= 1 else "есть"
                rep.text = " ".join((await page.inner_text("body")).split())[:600]
                rep.ok = True
            finally:
                await browser.close()
    except Exception as e:  # noqa: BLE001 — report, do not crash the project
        log.warning("playtest failed: %s", e)
        rep.note = str(e).splitlines()[0][:200]
    finally:
        if server:
            server.close()
    rep.errors = list(dict.fromkeys(errors))[:10]
    return rep
