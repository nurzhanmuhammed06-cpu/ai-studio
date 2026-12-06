"""The web app in a real browser (Chromium): every screen and function the owner uses, clicked like a person.

Each test opens the app, logs in and works through one area; any JavaScript error on the page fails it.
Skipped where there is no Chromium (the server's exam runs it when the image has a browser)."""
import asyncio
import json
import os
from pathlib import Path

import pytest
from aiohttp.test_utils import TestServer

from app import approvals, web
from app.worker_api import make_app

from .conftest import OWNER, FakeLLM, spec

CHROME = os.environ.get("CHROMIUM_PATH") or next(
    (p for p in ("/opt/pw-browsers/chromium", "/usr/bin/chromium", "/usr/bin/chromium-browser") if Path(p).exists()), "")
try:
    from playwright.async_api import async_playwright
except ImportError:  # pragma: no cover
    async_playwright = None
pytestmark = pytest.mark.skipif(not (CHROME and async_playwright), reason="needs Chromium and Playwright")


def answer(messages):
    last = messages[-1]["content"]
    if "JSON" in (messages[0]["content"] if messages[0]["role"] == "system" else ""):
        return '{"kind": "chat"}'
    return f"Ответ KARA: {last[:60]}\n\n**жирный** и список:\n- раз\n- два"


@pytest.fixture
async def app(make_services, settings):
    settings.web_password = "pw"
    s, fake = make_services([spec("p", "p", quality=8, comps=("writing", "reasoning", "coding"))],
                            FakeLLM(responder=answer))
    server = TestServer(make_app(s.workers, "", s.executor.wake, web.WebApp(s)))
    await server.start_server()
    s.executor.start()
    pw = await async_playwright().start()
    browser = await pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
    page = await browser.new_page(viewport={"width": 1280, "height": 860})
    page.set_default_timeout(10000)
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)
    page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))  # confirm() → «OK»
    base = f"http://127.0.0.1:{server.port}"
    await page.goto(base + "/")
    await page.fill("#password", "pw")
    await page.press("#password", "Enter")
    await page.wait_for_selector("#app:not(.hidden)")
    yield page, s, errors
    await browser.close()
    await pw.stop()
    await s.executor.stop()
    await server.close()
    bad = [e for e in errors if "401" not in e]  # the first /api/me before login answers 401 by design
    assert not bad, bad


async def go(page, view):
    await page.click(f"#nav [data-view={view}]")
    await page.wait_for_selector(f"#view-{view}:not(.hidden)")


async def send(page, text):
    await page.fill("#input", text)
    await page.press("#input", "Enter")


async def test_login_rejects_a_wrong_password(make_services, settings):
    settings.web_password = "pw"
    s, _ = make_services([spec("p", "p")])
    server = TestServer(make_app(s.workers, "", None, web.WebApp(s)))
    await server.start_server()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME, args=["--no-sandbox"])
        page = await browser.new_page()
        await page.goto(f"http://127.0.0.1:{server.port}/")
        await page.fill("#password", "wrong")
        await page.press("#password", "Enter")
        await page.wait_for_function("document.querySelector('#loginErr').textContent.length > 0")
        assert await page.is_visible("#login") and not await page.is_visible("#app")
        await browser.close()
    await server.close()


async def test_chat_answers_renders_markdown_and_remembers_the_conversation(app):
    page, s, _ = app
    assert await page.is_visible(".empty-chat")
    await page.click(".suggest button >> nth=1")  # a suggestion fills the input
    assert "нейросети" in await page.input_value("#input")
    await page.fill("#input", "")
    await send(page, "привет, как дела?")
    await page.wait_for_selector(".msg.bruce .md li")  # the answer, with markdown rendered
    text = await page.inner_text("#messages")
    assert "Ответ KARA" in text and "**" not in text
    assert await page.inner_text("#title") == "привет, как дела?"  # the chat got its title
    assert await page.locator("#convs .conv").count() == 1
    # a second chat, then back to the first: its history is still there
    await page.click("#newChat")
    await page.wait_for_selector(".empty-chat")
    await send(page, "второй чат")
    await page.wait_for_selector("text=Ответ KARA: второй чат")
    assert await page.locator("#convs .conv").count() == 2
    await page.click("#convs .conv >> text=привет, как дела?")
    await page.wait_for_selector("text=Ответ KARA: привет, как дела?")
    # delete a chat
    await page.click("#convs .conv:has-text('второй чат') .x")
    await page.wait_for_function("document.querySelectorAll('#convs .conv').length === 1")


async def test_commands_palette_and_service_commands(app):
    page, s, _ = app
    await page.fill("#input", "/sta")
    await page.dispatch_event("#input", "input")
    await page.wait_for_selector("#palette:not(.hidden) [data-cmd=status]")
    await page.press("#input", "Enter")  # picks the highlighted command
    assert (await page.input_value("#input")).startswith("/status")
    await page.press("#input", "Enter")
    await page.wait_for_selector("#messages >> text=Аптайм")
    await send(page, "/agents")
    await page.wait_for_selector("#messages >> text=Агенты на сервере")
    await send(page, "/upgrade agent copilot")
    await page.wait_for_function("document.querySelector('#messages').innerText.includes('GitHub Copilot')")
    from app import upgrade as up
    assert up.agent_choice(s.db) == "copilot"
    # mode chips put a command in front of the text
    await page.fill("#input", "сделай платформер")
    await page.click("#modeChips [data-prefix='/deep ']")
    assert await page.input_value("#input") == "/deep сделай платформер"


async def test_a_key_sent_in_chat_is_never_shown(app):
    page, s, _ = app
    d = s.settings.data_dir / "host"
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    await send(page, "GROQ_API_KEY=gsk_secret_value_1234567")
    await page.wait_for_selector("text=GROQ_API_KEY=•••")
    assert "gsk_secret_value_1234567" not in await page.content()


async def test_approval_in_the_chat_and_its_copy_disappears(app):
    page, s, _ = app

    async def handler(task):
        return "отправлено" if approvals.ask(s.tasks, task, "send", "Отправить форму?") else "не отправлено"
    s.executor.handlers["needs_ok"] = handler

    async def notify(task):  # what main.py does: Telegram (none here) + the web copy
        from app.bot import notify_owner
        await notify_owner(None, s, task)
    s.executor.notify = notify
    await send(page, "привет")
    await page.wait_for_selector("text=Ответ KARA")
    cid = s.db.one("SELECT id FROM web_convs ORDER BY id DESC LIMIT 1")["id"]
    tid = s.tasks.create("форма", kind="needs_ok", goal="Отправить форму", chat_id=web.chat_of(cid))
    web.say_in_chat(s.db, web.chat_of(cid), "Задача принята", tid)
    s.executor.wake()
    await page.wait_for_selector(f".tcard[data-task='{tid}'] .ask >> text=Отправить форму?", timeout=15000)
    await page.click(f".tcard[data-task='{tid}'] [data-approve][data-yes='1']")
    await page.wait_for_selector(f".tcard[data-task='{tid}'] >> text=отправлено", timeout=15000)
    assert not s.db.all("SELECT id FROM web_messages WHERE task_id=? AND text LIKE '❓%'", (tid,))


async def test_task_card_shows_live_progress_and_details(app):
    page, s, _ = app
    gate = asyncio.Event()

    async def slow(task):
        s.tasks.note(task["id"], "agent_step", "copilot: $ pytest -q → exit code: 0")
        await gate.wait()
        return "сделано"
    s.executor.handlers["slow"] = slow
    await send(page, "привет")
    await page.wait_for_selector("text=Ответ KARA")
    cid = s.db.one("SELECT id FROM web_convs ORDER BY id DESC LIMIT 1")["id"]
    tid = s.tasks.create("долгая", kind="slow", goal="Долгая работа", chat_id=web.chat_of(cid))
    web.say_in_chat(s.db, web.chat_of(cid), "Начал", tid)
    s.executor.wake()
    await page.wait_for_selector(f".tcard[data-task='{tid}'] .step >> text=pytest -q", timeout=15000)
    await page.click(f".tcard[data-task='{tid}'] [data-open-task]")
    await page.wait_for_selector("#modal:not(.hidden) >> text=Ход работы")
    assert "pytest -q" in await page.inner_text("#modalBody")
    await page.click("#modalClose")
    gate.set()
    await page.wait_for_selector(f".tcard[data-task='{tid}'] >> text=сделано", timeout=15000)


async def test_cancel_a_task_and_answer_an_input_request(app):
    page, s, _ = app
    gate = asyncio.Event()

    async def wait_forever(task):
        await gate.wait()
        return "x"
    s.executor.handlers["slow"] = wait_forever
    await send(page, "привет")
    await page.wait_for_selector("text=Ответ KARA")
    cid = s.db.one("SELECT id FROM web_convs ORDER BY id DESC LIMIT 1")["id"]
    tid = s.tasks.create("долгая", kind="slow", goal="Отменяемая", chat_id=web.chat_of(cid))
    web.say_in_chat(s.db, web.chat_of(cid), "Начал", tid)
    s.executor.wake()
    await page.wait_for_selector(f".tcard[data-task='{tid}'] [data-cancel]", timeout=15000)
    await page.click(f".tcard[data-task='{tid}'] [data-cancel]")
    await page.wait_for_selector(f".tcard[data-task='{tid}'] >> text=отменено", timeout=15000)
    gate.set()


async def test_tasks_view_filters_and_opens_a_task(app):
    page, s, _ = app
    ok = s.tasks.create("готовая", kind="chat", goal="Готовая задача", chat_id=OWNER)
    s.db.execute("UPDATE tasks SET status='completed', result='итог' WHERE id=?", (ok,))
    bad = s.tasks.create("сломанная", kind="code", goal="Сломанная задача", chat_id=OWNER)
    s.db.execute("UPDATE tasks SET status='failed', error='упала' WHERE id=?", (bad,))
    await go(page, "tasks")
    await page.click("#taskFilter [data-f=failed]")
    await page.wait_for_selector("#taskList >> text=Сломанная задача")
    assert "Готовая задача" not in await page.inner_text("#taskList")
    await page.click("#taskFilter [data-f=all]")
    await page.wait_for_selector("#taskList >> text=Готовая задача")
    await page.click("#taskList >> text=Сломанная задача")
    await page.wait_for_selector("#modal:not(.hidden) >> text=упала")


async def test_plan_items_and_schedules(app):
    page, s, _ = app
    from app import upgrade as up
    await go(page, "plan")
    await page.fill("#ideaText", "отвечать короче")
    await page.click("#ideaForm button")
    await page.wait_for_selector("#planList >> text=отвечать короче")
    await page.fill("#ideaText", "добавить вкладку статистики")
    await page.click("#ideaForm button")
    await page.wait_for_selector("#planList >> text=добавить вкладку статистики")
    await page.click("#planList .pitem:has-text('статистики') [data-pa=up]")
    await page.wait_for_function(
        "document.querySelector('#planList .pitem .txt').innerText.includes('статистики')")
    assert up.ideas(s.db)[0]["text"].startswith("добавить")
    await page.click("#planList .pitem:has-text('короче') [data-pa=drop]")
    await page.click("details.hist summary")
    await page.wait_for_selector("#planHist >> text=отвечать короче")
    # a schedule by phrase, switched off and deleted
    await page.fill("#quickText", "каждый день в 9:00 пришли новости")
    await page.click("#quickSched button")
    await page.wait_for_selector("#schedList .sitem")
    await page.click("#schedList .sitem .switch")
    await page.wait_for_selector("#schedList .sitem.off")
    await page.click("#schedList [data-sa=del]")
    await page.wait_for_selector("#schedList >> text=Заданий по расписанию нет")


async def test_monitor_models_and_settings(app):
    page, s, _ = app
    await send(page, "привет")  # one model call to show
    await page.wait_for_selector("text=Ответ KARA")
    await go(page, "monitor")
    await page.wait_for_selector("#stats .stat")
    assert "память" in await page.inner_text("#stats")
    await go(page, "models")
    await page.wait_for_selector("#modelCards .mcard")
    await page.wait_for_selector("#callList .row-item")
    await page.click("#callList .row-item >> nth=0")
    await page.wait_for_selector("#modal:not(.hidden) >> text=Что получила")
    await page.click("#modalClose")
    await go(page, "settings")
    await page.wait_for_selector("#settingsBox .set-group")
    await page.select_option("select[data-set=upgrade_agent]", "antigravity")
    await page.wait_for_selector("#toast:not(.hidden)")
    from app import upgrade as up
    assert up.agent_choice(s.db) == "antigravity"
    await page.select_option("#themeSel", "dark")
    assert await page.evaluate("document.documentElement.dataset.theme") == "dark"
    await page.click("#settingsBox .set:has-text('Брать новые задачи') .switch")
    await page.wait_for_function("document.querySelector('#statusPill').innerText.includes('пауза')", timeout=8000)
    assert not s.security.accepts_new_work()


async def test_file_upload_attaches_to_the_chat(app, tmp_path):
    page, s, _ = app
    f = tmp_path / "clip.txt"
    f.write_text("hello")
    await page.set_input_files("#fileInput", str(f))
    await page.wait_for_selector("#attached .file-chip >> text=clip.txt")
    await send(page, "вот файл")
    await page.wait_for_selector(".msg.user .file-chip >> text=clip.txt")


async def test_phone_layout_menu_and_send_button(app):
    page, s, _ = app
    await page.set_viewport_size({"width": 390, "height": 800})
    await page.click("#menuBtn")
    await page.wait_for_selector("#sidebar.open")
    await page.click("#scrim", position={"x": 370, "y": 400})
    await page.fill("#input", "с телефона")
    await page.click("#sendBtn")
    await page.wait_for_selector("text=Ответ KARA: с телефона")
    width = await page.evaluate("document.documentElement.scrollWidth")
    assert width <= 392  # no sideways scrolling


def test_this_file_covers_every_screen():
    """A new screen in the app needs a test here too."""
    html = (Path(__file__).resolve().parents[1] / "app" / "webui" / "index.html").read_text(encoding="utf-8")
    import re
    views = set(re.findall(r'id="view-([a-z]+)"', html))
    me = Path(__file__).read_text(encoding="utf-8")
    covered = set(re.findall(r'go\(page, "([a-z]+)"\)', me)) | {"chat"}
    assert views <= covered, views - covered
    json.dumps(sorted(views))


async def test_settings_switch_lets_agents_see_keys_and_is_off_by_default(app):
    page, s, _ = app
    from app import host
    assert not host.secrets_on(s.db)
    await go(page, "settings")
    await page.wait_for_selector("#settingsBox .set-group")
    box = "input[data-set=agents_secrets]"
    assert not await page.is_checked(box)
    await page.click("#settingsBox .set:has-text('Агенты видят ключи') .switch")
    await page.wait_for_function(f"document.querySelector('{box}').checked")
    assert host.secrets_on(s.db)
    await page.click("#settingsBox .set:has-text('Агенты видят ключи') .switch")
    await page.wait_for_function(f"!document.querySelector('{box}').checked")
    assert not host.secrets_on(s.db)


async def test_live_view_shows_what_each_model_does_right_now(app):
    """The owner sees, while it happens: which model or agent works, on which task and stage, what it was asked,
    its output as it streams and how it thinks; and for idle models what they did last."""
    from app import monitor
    page, s, errors = app
    from app.tasks import Status
    tid = s.tasks.create("сделай игру змейка", kind="deep", goal="Игра змейка")
    s.tasks.set_status(tid, Status.WAITING)  # no await in between: the running executor does not take it
    s.tasks.update_checkpoint(tid, stage="code")
    monitor.record(s.db, model="groq-gpt-oss", task_id=tid, prompt="план", output="План: поле 20×20",
                   thinking="Сначала нужно поле, потом змейка", latency_ms=900)
    lid = monitor.live_start(model="antigravity", source="agent", task_id=tid, prompt="Напиши код змейки")
    monitor.live_append(lid, "создаю snake.js\n")
    try:
        await go(page, "live")
        await page.wait_for_selector(".live-card >> text=antigravity")
        card = await page.inner_text(".live-card")
        assert "агент-программист" in card and f"#{tid}" in card and "этап: code" in card
        assert "создаю snake.js" in card
        monitor.live_append(lid, "запускаю тесты: 12 passed\n")      # streams in without a reload
        await page.wait_for_selector(".live-card >> text=12 passed")
        await page.click(".live-card summary")
        assert "Напиши код змейки" in await page.inner_text(".live-card details")
        roster = await page.inner_text("#liveRoster")
        assert "groq-gpt-oss" in roster and "Сначала нужно поле" in roster and "Игра змейка" in roster
        assert await page.inner_text("#badgeLive") == "1"
        # «Остановить» on the card cancels the whole task (the fixture answers confirm() with «OK»)
        await page.click(f'.live-card [data-cancel="{tid}"]')
        for _ in range(100):
            if s.tasks.get(tid)["status"] == "cancelled":
                break
            await asyncio.sleep(0.05)
        assert s.tasks.get(tid)["status"] == "cancelled"
    finally:
        monitor.live_end(lid)
    await page.wait_for_selector("#liveBusy >> text=KARA свободна")
    bad = [e for e in errors if "401" not in e]  # the first /api/me before login answers 401 by design
    assert not bad, bad


async def test_rate_a_finished_task_and_browser_errors_reach_bug_control(app):
    """👍/👎 under a finished task feed self-reflection; a JavaScript error in the page becomes a bug by itself."""
    from app import bugs, reflect
    from app.tasks import Status
    page, s, errors = app
    tid = s.tasks.create("сделай видео про кота", kind="video", goal="Видео про кота")
    s.tasks.set_status(tid, Status.COMPLETED, result="готово")
    await go(page, "tasks")
    await page.click('#taskFilter [data-f="all"]')
    await page.click(f'#taskList [data-open-task="{tid}"]')
    await page.wait_for_selector(f'#modal [data-rate="{tid}"][data-good="1"]')
    await page.click(f'#modal [data-rate="{tid}"][data-good="1"]')
    await page.wait_for_selector(f'#modal [data-rate="{tid}"][data-good="1"].on')
    assert reflect.rating(s.db, tid) is True
    # the fixture answers the "what was wrong?" prompt with an empty «OK»
    await page.click(f'#modal [data-rate="{tid}"][data-good="0"]')
    await page.wait_for_selector(f'#modal [data-rate="{tid}"][data-good="0"].on')
    assert reflect.rating(s.db, tid) is False
    await page.evaluate("setTimeout(() => { throw new Error('проверка: сломалось в браузере') }, 0)")
    for _ in range(100):
        if any("сломалось в браузере" in b["title"] + b["sample"] for b in bugs.all_(s.db)):
            break
        await asyncio.sleep(0.05)
    else:
        raise AssertionError("the browser error did not reach bug control")
    for _ in range(100):  # the page's own error event may come a moment after the bug
        if any("сломалось в браузере" in e for e in errors):
            break
        await asyncio.sleep(0.05)
    errors[:] = [e for e in errors if "сломалось в браузере" not in e]  # that one was thrown on purpose


async def test_task_search_retry_and_notification_setting(app):
    page, s, errors = app
    from app.tasks import Status
    a = s.tasks.create("сделай логотип для кафе", kind="design", goal="Логотип кафе")
    b = s.tasks.create("переведи письмо", kind="writing", goal="Перевод письма")
    for t in (a, b):
        s.tasks.set_status(t, Status.FAILED, error="модель не ответила")
    await go(page, "tasks")
    await page.fill("#taskSearch", "логотип")
    await page.wait_for_selector(f'#taskList [data-open-task="{a}"]')
    assert await page.locator(f'#taskList [data-open-task="{b}"]').count() == 0
    await page.click(f'#taskList [data-open-task="{a}"]')
    await page.click(f'#modal [data-retry="{a}"]:not([data-other])')
    await page.wait_for_selector("#modal >> text=Логотип кафе")
    new = s.db.one("SELECT MAX(id) AS m FROM tasks")["m"]
    assert new > b and s.tasks.get(new)["request"] == "сделай логотип для кафе"
    await page.click("#modalClose")
    await go(page, "settings")
    await page.wait_for_selector("#settingsBox >> text=Уведомления")
    bad = [e for e in errors if "401" not in e]  # the first /api/me before login answers 401 by design
    assert not bad, bad


@pytest.mark.asyncio
async def test_kara_theme_led_and_own_portrait(app, tmp_path):
    """The default theme is «KARA»: the LED ring shows her state, the owner's portrait uploaded in Settings
    replaces the icon at her messages and in the menu, and it comes from the server (any device)."""
    import os
    from PIL import Image
    page, s, _ = app
    shots = os.environ.get("KARA_SHOTS")
    assert await page.get_attribute("html", "data-theme") == "kara"
    assert await page.is_visible("#karaLed")
    await send(page, "привет")
    await page.wait_for_selector(".msg.bruce .md")
    assert await page.get_attribute("#karaLed", "data-state") in ("idle", "busy")
    if shots:
        await page.screenshot(path=f"{shots}/kara-chat.png")
    await go(page, "settings")
    pic = tmp_path / "face.png"
    Image.new("RGB", (600, 800), (40, 90, 160)).save(pic)
    await page.set_input_files("#avatarFile", str(pic))
    await page.wait_for_selector("#avatarClear")
    assert (s.settings.data_dir / "look" / "avatar.jpg").is_file()
    assert "/api/look/avatar" in await page.get_attribute(".brand-icon", "src")
    await go(page, "chat")
    await page.wait_for_selector(".msg.bruce .who img.own")
    await go(page, "tasks")
    await page.click('#taskFilter [data-f="all"]')
    if shots:
        await page.screenshot(path=f"{shots}/kara-tasks.png")


async def test_limits_view_shows_who_rests_and_until_when(app):
    page, s, _ = app
    import time as _t
    s.db.set_setting("agent_rest_until:antigravity", _t.time() + 5 * 3600)
    await go(page, "limits")
    await page.wait_for_selector("#limitModels tr >> nth=1")
    await page.wait_for_selector("#limitAgents .mcard")
    assert "лимит исчерпан" in await page.inner_text("#limitAgents")
    assert "Самоулучшение" in await page.inner_text("#limitBudget")
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.click("#menuBtn")  # no bottom tab bar any more (the owner, 06.12)
    await page.click("#nav [data-view=limits]")  # on the phone too, without sideways scrolling
    await page.wait_for_timeout(400)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392
    shots = os.environ.get("KARA_SHOTS")
    if shots:
        await page.screenshot(path=f"{shots}/kara-limits.png", full_page=True)


async def test_rating_tab_ranks_the_models(app):
    page, s, _ = app
    await go(page, "rating")
    await page.wait_for_selector("#ratingTable tr >> nth=1")
    assert await page.locator("#ratingTable .place.p1").count() == 1
    assert await page.locator("#ratingTrend svg").count() == 1
    assert "успешность пяти лучших моделей за неделю" in (await page.inner_text("#ratingTrend")).lower()
    assert "KARA Bench" in await page.inner_text("#ratingInfo")
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.click("#menuBtn")  # no bottom tab bar any more (the owner, 06.12)
    await page.click("#nav [data-view=rating]")
    await page.wait_for_timeout(400)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392


async def test_desktops_view_lists_machines_and_what_they_need(app):
    """«Экраны»: every machine with its state; what is missing is named (never a value); a ready machine opens
    the remote screen in a full-window frame and the frame closes again."""
    page, s, _ = app
    await go(page, "desktops")
    await page.wait_for_selector("#deskList .desk >> nth=1")
    text = await page.inner_text("#deskList")
    assert "Windows" in text and "WIN_RDP_PASSWORD" in text and "DESKTOP_VNC_PASSWORD" in text
    assert "шлюз" in (await page.inner_text("#deskNote")).lower()
    s.settings.guac_json_key, s.settings.desktop_vnc_password = "00112233445566778899aabbccddeeff", "pw"
    await go(page, "desktops")
    await page.wait_for_selector('[data-desk="a1"] [data-desk-open]:not([disabled])')
    await page.route("**/desk/**", lambda r: r.fulfill(body="<p>guacamole</p>", content_type="text/html"))
    await page.evaluate("localStorage.setItem('GUAC_AUTH_TOKEN', '\"old\"')")  # the previous machine's login
    await page.click('[data-desk="a1"] [data-desk-open]')
    await page.wait_for_selector("#deskOverlay:not(.hidden)")
    assert "/desk/#/?data=" in await page.get_attribute("#deskFrame", "src")
    assert await page.evaluate("localStorage.getItem('GUAC_AUTH_TOKEN')") is None  # forgotten: a fresh login
    await page.click("#deskClose")
    await page.wait_for_selector("#deskOverlay", state="hidden")
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.click("#menuBtn")  # no bottom tab bar any more (the owner, 06.12)
    await page.click("#nav [data-view=desktops]")
    await page.wait_for_timeout(300)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392


async def test_desktops_over_the_domain_open_with_a_telegram_code(app, monkeypatch):
    """Through the public domain the screens stay locked until the code KARA sends to Telegram is typed in."""
    import re

    from app import desktops as dk
    page, s, _ = app
    s.settings.guac_json_key, s.settings.desktop_vnc_password = "00112233445566778899aabbccddeeff", "pw"
    monkeypatch.setattr(dk, "from_tailnet", lambda _remote: False)
    sent = []

    class Bot:
        async def send_message(self, chat, text):
            sent.append(text)
    s.bot = Bot()
    await go(page, "desktops")
    await page.wait_for_selector("#deskUnlock")
    assert await page.is_disabled('[data-desk="a1"] [data-desk-open]')
    await page.click("#deskCode")
    for _ in range(50):
        if sent:
            break
        await page.wait_for_timeout(100)
    code = re.search(r"\b(\d{6})\b", sent[0]).group(1)
    await page.fill("#deskCodeIn", code)
    await page.click("#deskUnlock button.primary")
    await page.wait_for_selector('[data-desk="a1"] [data-desk-open]:not([disabled])')
    assert "12 часов" in await page.inner_text("#deskNote")
    await page.route("**/desk/**", lambda r: r.fulfill(body="<p>guacamole</p>", content_type="text/html"))
    await page.click('[data-desk="a1"] [data-desk-open]')
    await page.wait_for_selector("#deskOverlay:not(.hidden)")
    assert "/desk/#/?data=" in await page.get_attribute("#deskFrame", "src")
    assert await page.inner_text("#deskTitle") == "Linux · сервер KARA"


async def test_mega_tab_shows_projects_and_starts_one(app):
    """«Проекты»: a new mega-project from the form; a waiting one shows its architecture with «Да»; phases,
    milestones and progress of a running one."""
    page, s, _ = app
    tid = s.tasks.create("своя студия", kind="mega", goal="своя студия")
    s.tasks.checkpoint(tid, {"arch": {"title": "Мини-студия", "vision": "Своя AI-студия.", "stack": "Python",
                                      "phases": [{"title": "Ядро", "goal": "чат"}, {"title": "Агенты", "goal": "код"}]},
                             "phase": 1, "milestone": 1, "plans": {"1": [{"title": "Агент", "criteria": ["x"]},
                                                                       {"title": "Интеграция", "criteria": ["y"]}]},
                             "reports": [{"phase": 1, "milestone": 1, "title": "Чат", "passed": True, "score": 9,
                                          "verdict": "ок", "rounds": 1}]})
    await go(page, "mega")
    await page.wait_for_selector(f'[data-mega="{tid}"]')
    text = await page.inner_text(f'[data-mega="{tid}"]')
    assert "Мини-студия" in text and "Ядро" in text and "Интеграция" in text and "75%" in text
    await page.fill("#megaText", "огромная платформа для обучения программированию с агентами")
    await page.click("#megaForm button.primary")
    await page.wait_for_function("document.querySelectorAll('#megaList .mega').length === 2")
    new = [t for t in s.tasks.list(limit=10) if t["kind"] == "mega" and t["id"] != tid]
    assert new and "платформа" in new[0]["request"]
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.wait_for_timeout(300)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392


async def test_mega_tab_restarts_a_saved_project_build(app):
    page, s, _ = app
    from app.tasks import Status

    project_id = s.tasks.create("сделай игру", kind="project", goal="Игра")
    s.tasks.checkpoint(project_id, {
        "plan": {"name": "Игра", "files": [{"path": "README.md", "purpose": "описание"}]},
        "done": ["README.md"],
    })
    s.projects.dir_for(project_id).mkdir(parents=True)
    (s.projects.dir_for(project_id) / "README.md").write_text("Сборка")
    s.tasks.set_status(project_id, Status.FAILED)

    await go(page, "mega")
    button = page.locator(f'[data-project-start="{project_id}"]')
    await button.wait_for()
    await button.click()
    await page.wait_for_function(
        "() => document.querySelector('#toast').textContent.includes('Сборка проекта запущена')",
    )
    assert any(event["event"] == "pending" for event in s.tasks.history(project_id))


async def test_requests_tab_lets_the_owner_answer_kara(app, monkeypatch):
    """«🙋 Просьбы»: KARA's requests with the right field — a password field for a key (it goes to .env, never shown
    again), buttons for a choice, «Готово» for an action; the badge counts what is open."""
    page, s, _ = app
    from app import host
    from app import owner_requests as orq
    written = []
    monkeypatch.setattr(host, "start_setenv", lambda s_, chat, name, value, approved=False:
                        written.append((name, value, approved)) or f"🔑 Записываю {name}")
    key = orq.ask(s.db, "secret", "Ключ Replicate", why="для видео", env="REPLICATE_API_TOKEN")
    pick = orq.ask(s.db, "choice", "Какой стиль игры?", options=["пиксели", "реализм"])
    act = orq.ask(s.db, "action", "Включить студенческий план Camber", how="education.github.com/pack")
    await go(page, "requests")
    await page.wait_for_selector(f'[data-req="{act}"]')
    assert await page.inner_text("#badgeRequests") == "3"
    assert await page.get_attribute(f'[data-req="{key}"] input[name=value]', "type") == "password"
    await page.fill(f'[data-req="{key}"] input[name=value]', "r8_abc")
    await page.click(f'[data-req="{key}"] button.primary')
    await page.wait_for_function(f'!document.querySelector(\'[data-req="{key}"]\')')
    await page.click(f'[data-req="{pick}"] [data-req-pick="пиксели"]')
    await page.wait_for_function(f'!document.querySelector(\'[data-req="{pick}"]\')')
    await page.click(f'[data-req="{act}"] button.primary')
    await page.wait_for_selector("#reqList >> text=ничего от вас не нужно")
    assert written == [("REPLICATE_API_TOKEN", "r8_abc", True)]
    assert orq.get(s.db, pick)["answer"] == "пиксели" and orq.get(s.db, act)["status"] == "done"
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.wait_for_timeout(300)
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392


async def test_home_files_work_mode_and_the_assistants_name(app):
    """06.12.2026: «Сводка» and «Файлы», the work mode in Настройки, and the owner's own name for KARA."""
    page, s, _ = app
    await go(page, "home")
    await page.wait_for_selector("#homeStats .stat")
    assert "бесплатных запросов" in await page.inner_text("#homeStats")
    await go(page, "files")
    await page.wait_for_selector("#fileList .muted")
    await go(page, "settings")
    await page.wait_for_selector("select[data-set=work_mode]")
    await page.select_option("select[data-set=work_mode]", "fixed")
    await page.wait_for_selector("select[data-set=parallel_fixed]")
    from app import parallel
    assert parallel.mode(s.db) == "fixed"
    await page.fill("#nameInput", "Ника")
    await page.click("#nameForm button")
    await page.wait_for_function("document.querySelector('.brand').textContent.includes('Ника')")
    assert "KARA" not in await page.text_content("#sidebar")
    await page.set_viewport_size({"width": 390, "height": 900})
    await page.click("#menuBtn")
    await page.click("#nav [data-view=limits]")
    await page.wait_for_selector("#limitLeft .lcard")
    assert await page.evaluate("document.documentElement.scrollWidth") <= 392
