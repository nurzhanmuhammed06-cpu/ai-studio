import zipfile

from app.intent import find_project, parse_route, quick_intent

from .conftest import OWNER, FakeLLM, spec
from .test_bot import RecordingBot, update
from app.bot import build_dispatcher


def test_quick_intent():
    assert quick_intent("создай игру змейка") == "deep"
    assert quick_intent("Сделай сайт-портфолио") == "project"
    assert quick_intent("смонтируй и сделай ролик про космос") == "video"
    assert quick_intent("улучши мою игру ShortRoute: добавь меню") == "project_edit"
    assert quick_intent("найди бесплатные курсы по Unity") == "web"
    assert quick_intent("как дела?") is None
    assert quick_intent("объясни, что такое рекурсия") is None


def test_parse_route():
    assert parse_route('ok {"kind":"video","project":null}') == {"kind": "video", "project": None}
    assert parse_route("garbage")["kind"] == "chat"


async def test_plain_message_starts_project_and_edit_imports_by_name(make_services, settings):
    s, _ = make_services([spec("p", "p")])
    imports = settings.data_dir / "imports"
    imports.mkdir(parents=True)
    with zipfile.ZipFile(imports / "ShortRouteAstana.zip", "w") as z:
        z.writestr("index.html", "<html></html>")
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("создай игру змейка", OWNER, 1))
    assert s.tasks.list()[0]["kind"] == "deep" and "Делаю как студия" in bot.sent[-1]
    s.tasks.cancel(s.tasks.list()[0]["id"])
    await dp.feed_update(bot, update("сделай сайт-портфолио", OWNER, 4))
    assert s.tasks.list()[0]["kind"] == "project" and "Делаю проект" in bot.sent[-1]

    await dp.feed_update(bot, update("улучши мою игру ShortRouteAstana: добавь звук", OWNER, 2))
    rows = s.tasks.list(limit=10)
    edit = next(t for t in rows if t["kind"] == "project_edit")
    pid = s.tasks.get(edit["id"])["checkpoint"]["project"]
    assert s.tasks.get(pid)["status"] == "completed"
    assert find_project(s.tasks, imports, "доработай ShortRouteAstana")[0] == pid


async def test_chat_handler_routes_ambiguous_action(make_services):
    def responder(messages):
        if "Определи, что хочет" in messages[0]["content"]:
            return '{"kind":"video","project":null}'
        return "обычный ответ"

    s, _ = make_services([spec("p", "p")], FakeLLM(responder=responder))

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("напиши и озвучь рассказ про зиму", kind="chat", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert "#" in s.tasks.get(tid)["result"]
    assert any(t["kind"] == "video" for t in s.tasks.list(limit=10))
