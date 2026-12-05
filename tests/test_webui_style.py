"""The owner's rules for the web app's look (06.12.2026: «убери эмодзи, вкладки снизу экрана, смотрится не очень»):
no emoji in the page's sources and no bottom tab bar — self-improvement must not bring them back."""
from pathlib import Path

UI = Path(__file__).resolve().parent.parent / "app" / "webui"
ALLOWED = set("✓✕✗➤↑↓→←↻⋮·▶↩")


def emoji(ch: str) -> bool:
    o = ord(ch)
    return ((0x1F000 <= o <= 0x1FAFF or o in (0xFE0F, 0x200D) or 0x2300 <= o <= 0x23FF or 0x2B00 <= o <= 0x2BFF
             or 0x2600 <= o <= 0x27BF) and ch not in ALLOWED)


def test_no_emoji_in_the_web_app():
    bad = []
    for f in ("index.html", "app.js", "app.css"):
        for n, line in enumerate((UI / f).read_text(encoding="utf-8").splitlines(), 1):
            if any(emoji(c) for c in line) and "EMOJI = /" not in line:
                bad.append(f"{f}:{n}: {line.strip()[:80]}")
    assert not bad, "эмодзи в веб-приложении:\n" + "\n".join(bad)


def test_no_bottom_tab_bar():
    assert "tabbar" not in (UI / "index.html").read_text(encoding="utf-8")
    assert "tabbar" not in (UI / "app.css").read_text(encoding="utf-8")
