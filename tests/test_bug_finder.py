"""Bug finder: walks the web app, its chat, the interface and the data like a tester; problems go to bug control.
And the web app gets what Telegram gets (update results, notifications)."""
import os
import time
from pathlib import Path

import pytest

from app import bug_finder, bugs, web

from .conftest import OWNER, spec

CHROMIUM = "/opt/pw-browsers/chromium"


@pytest.fixture
def svc(make_services, settings):
    settings.web_password = "correct horse"
    settings.worker_token = "tok"
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning", "coding"))])
    return s


@pytest.mark.asyncio
async def test_patrol_finds_a_broken_page_a_stuck_task_and_reports(svc, monkeypatch):
    s = svc

    async def broken_plan(self, request):
        raise KeyError("upgrade")
    monkeypatch.setattr(web.WebApp, "plan", broken_plan)
    tid = s.tasks.create("x", kind="video", chat_id=OWNER)
    s.db.execute("UPDATE tasks SET status='running', updated_at=? WHERE id=?", (time.time() - 5 * 3600, tid))

    async def no_ui(self, url):
        self.notes.append("интерфейс пропущен в тесте")
    monkeypatch.setattr(bug_finder.BugFinder, "check_ui", no_ui)
    run = await bug_finder.run_and_report(s, bug_finder.MANUAL)
    assert run["checked"] > 30
    probs = "\n".join(run["problems"])
    assert "GET /api/plan → ошибка сервера 500" in probs
    assert "висит в статусе «выполняется»" in probs
    assert not any("/api/" in p and "/api/plan" not in p for p in run["problems"]), probs  # the rest works
    assert not any("[chat]" in p for p in run["problems"]), probs  # every command answers in the web chat
    found = [b for b in bugs.all_(s.db) if b["source"] == "finder"]
    assert {b["kind"] for b in found} == {"code"} and len(run["new"]) == len(found) == 2
    # the report is in the web app; the test chat and test schedule are gone
    titles = [r["title"] for r in s.db.all("SELECT title FROM web_convs")]
    assert bug_finder.CONV_TITLE in titles and bug_finder.TEST_CONV_TITLE not in titles
    msgs = s.db.all("SELECT text FROM web_messages WHERE conv_id=?", (web.conv_of(bug_finder.conv_chat(s.db)),))
    assert "найдено проблем: 2" in msgs[-1]["text"]
    assert not s.db.one("SELECT id FROM schedules")
    # the same problems next time: known bugs, counted, not new
    run2 = await bug_finder.BugFinder(s).patrol()
    assert not run2["new"] and len(run2["known"]) == 2
    assert "Bug finder" in bugs.listing(s.db)


def test_due_after_start_and_every_few_hours(db):
    started = time.time() - 10
    assert not bug_finder.due(db, started_at=started)  # gives the new version a few minutes
    assert bug_finder.due(db, now=started + bug_finder.FIRST_RUN_AFTER_S + 1, started_at=started)
    db.set_setting("bugfinder_last", {"at": started + 200})
    assert not bug_finder.due(db, now=started + 3600, started_at=started)
    assert bug_finder.due(db, now=started + 200 + 6 * 3600 + 1, started_at=started)
    db.set_setting("bugfinder_enabled", False)
    assert not bug_finder.due(db, now=started + 99 * 3600, started_at=started)


@pytest.mark.asyncio
async def test_ui_check_counter_before_fix(svc):
    class Locator:
        first = None

        def __init__(self):
            self.first = self

        async def is_hidden(self):
            return False

        async def count(self):
            return 0

    class Page:
        def on(self, *_args):
            pass

        async def goto(self, *_args, **_kwargs):
            pass

        async def fill(self, *_args):
            pass

        async def click(self, *_args):
            pass

        async def wait_for_selector(self, *_args, **_kwargs):
            pass

        async def wait_for_timeout(self, *_args):
            pass

        async def evaluate(self, *_args):
            return False

        def locator(self, *_args):
            return Locator()

    class Context:
        async def new_page(self):
            return Page()

        async def close(self):
            pass

    class Browser:
        async def new_context(self, **_kwargs):
            return Context()

    finder = bug_finder.BugFinder(svc)
    assert finder.checked == 0
    await finder._ui_once(Browser(), "http://example.test", "компьютер",
                          {"viewport": {"width": 1360, "height": 860}})
    assert finder.checked == len(bug_finder.UI_VIEWS) + 1


@pytest.mark.asyncio
@pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="no Chromium here")
async def test_ui_check_in_a_real_browser(svc, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", os.environ.get("CHROMIUM_PATH", CHROMIUM))
    f = bug_finder.BugFinder(svc)
    try:
        url = await f.check_web()
        await f.check_ui(url)
    finally:
        await f._client.close()
    assert not [x for x in f.findings if x["area"] == "ui"], f.findings
    assert not [n for n in f.notes if "браузер" in n], f.notes
    assert f.checked > 40


def test_update_result_and_notices_reach_the_web_app(svc):
    s = svc
    from app import self_update as su
    from app.web import service_command
    d = su.update_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    cid = web.init(s.db) or s.db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES('t',0,0)").lastrowid
    reply, _ = service_command(s, web.chat_of(cid), "update", "", "web:test")
    assert "сюда" in reply and s.db.get_setting("update_reply_chat") == web.chat_of(cid)
    web.broadcast(s, "✅ Обновился до версии abc", chat=web.chat_of(cid))
    texts = [r["text"] for r in s.db.all("SELECT text FROM web_messages WHERE conv_id=?", (cid,))]
    assert texts == ["✅ Обновился до версии abc"]
    sys_conv = web.system_conv(s.db)
    assert s.db.one("SELECT title FROM web_convs WHERE id=?", (sys_conv,))["title"] == web.SYSTEM_CONV_TITLE
    assert s.db.one("SELECT COUNT(*) AS n FROM web_messages WHERE conv_id=?", (sys_conv,))["n"] == 1


@pytest.mark.asyncio
@pytest.mark.skipif(not Path(CHROMIUM).exists(), reason="no Chromium here")
async def test_ui_check_sees_a_server_error_behind_a_tab(svc, monkeypatch):
    monkeypatch.setenv("CHROMIUM_PATH", os.environ.get("CHROMIUM_PATH", CHROMIUM))

    async def broken_models(self, request):
        raise ValueError("broken")

    async def broken_settings(self, request):
        raise ValueError("broken")

    monkeypatch.setattr(web.WebApp, "models", broken_models)
    monkeypatch.setattr(web.WebApp, "api_settings", broken_settings)
    f = bug_finder.BugFinder(svc)
    try:
        await f.check_ui(await f.check_web())
    finally:
        await f._client.close()
    ui = [x["what"] for x in f.findings if x["area"] == "ui"]
    assert any("500 GET api/models" in w for w in ui), ui
    assert any("500 GET api/settings" in w for w in ui), ui
