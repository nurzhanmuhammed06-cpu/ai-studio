import os
from pathlib import Path

import pytest

from app.screenshot import screenshot_page

CHROME = os.environ.get("CHROMIUM_PATH") or ("/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else "")
pytest.importorskip("playwright")
needs_browser = pytest.mark.skipif(not CHROME, reason="no Chromium")


@needs_browser
async def test_screenshot_and_runtime_errors(tmp_path, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    (tmp_path / "index.html").write_text(
        "<canvas id=c width=200 height=100></canvas><script>"
        "const x=document.getElementById('c').getContext('2d');x.fillStyle='red';x.fillRect(0,0,200,100);"
        "</script><script src='game.js'></script>")
    (tmp_path / "game.js").write_text("undefinedFunction();")
    shot = await screenshot_page(tmp_path / "index.html", tmp_path / "out.png", wait_ms=200)
    assert shot.path and shot.path.stat().st_size > 1000
    assert any("undefinedFunction" in e for e in shot.errors)


async def test_missing_browser_is_not_fatal(tmp_path, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", "/nonexistent/chrome")
    (tmp_path / "index.html").write_text("<p>hi</p>")
    shot = await screenshot_page(tmp_path / "index.html", tmp_path / "out.png", wait_ms=10)
    assert shot.path is None
