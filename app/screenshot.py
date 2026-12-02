"""Screenshots of results for Telegram: open a web project's index.html in headless Chromium, wait for it
to draw, save a PNG and collect JavaScript runtime errors (so the builder can fix them too).

Optional: if Playwright/Chromium is not installed, screenshots are simply skipped.
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)


@dataclass
class Shot:
    path: Path | None
    errors: list[str] = field(default_factory=list)


async def screenshot_page(index: Path, out: Path, *, wait_ms: int = 2000, width: int = 1280,
                          height: int = 720) -> Shot:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return Shot(None, [])
    errors: list[str] = []
    try:
        async with async_playwright() as p:
            exe = os.environ.get("CHROMIUM_PATH") or None
            browser = await p.chromium.launch(
                executable_path=exe, args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"])
            try:
                page = await browser.new_page(viewport={"width": width, "height": height})
                page.on("pageerror", lambda e: errors.append(str(e)[:500]))
                page.on("console", lambda m: errors.append(m.text[:500]) if m.type == "error" else None)
                await page.goto(index.resolve().as_uri(), wait_until="load", timeout=20_000)
                await page.wait_for_timeout(wait_ms)
                # many games wait for a key or click to start: try once, then shoot again
                await page.mouse.click(width // 2, height // 2)
                await page.keyboard.press("Enter")
                await page.keyboard.press("Space")
                await page.wait_for_timeout(wait_ms // 2)
                out.parent.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(out))
            finally:
                await browser.close()
    except Exception as e:  # noqa: BLE001 — a missing browser or a crash must not fail the task
        log.warning("screenshot failed: %s", e)
        return Shot(None, errors)
    return Shot(out, list(dict.fromkeys(errors))[:10])
