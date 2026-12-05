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
    # web chat 05.12: these went to the read-only chat instead of upgrade control
    assert quick_intent("Продолжай улучшение связанное с camber") == "improve"
    assert quick_intent("продолжи доработку Camber") == "improve"
    assert quick_intent("продолжай улучшение моей игры") != "improve"
    from app.intent import looks_like_action
    assert looks_like_action("Так меняй код и файлы") and looks_like_action("внеси правки")
    assert not looks_like_action("как дела?")


def test_parse_route():
    assert parse_route('ok {"kind":"video","project":null}') == {"kind": "video", "project": None, "request": ""}
    assert parse_route('{"kind":"improve","project":null,"request":"Добавь тёмную тему"}')["request"] == "Добавь тёмную тему"
    assert parse_route('{"kind":"chat","request":"x"}')["request"] == ""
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


async def test_mid_conversation_go_ahead_starts_the_whole_task_not_three_words(make_services):
    """A long chat about an idea, then «давай, сделай это»: the router sees the talk and the work gets the task
    restated in full (self-improvement got just «давай, сделай это» before, 05.12)."""
    def responder(messages):
        if "Определи, что хочет" in messages[0]["content"]:
            assert "уведомления о готовности" in messages[1]["content"]  # the router saw the conversation
            return ('{"kind":"improve","project":null,"request":"Добавь себе уведомления о готовности задачи '
                    'на почту владельца"}')
        return "обычный ответ"

    s, _ = make_services([spec("p", "p")], FakeLLM(responder=responder))
    got = []
    s.manager.dispatch = lambda chat, kind, text, prio, project: got.append((kind, text)) or "🧬 Принял"
    s.memory.add_turn(OWNER, "user", "хочу, чтобы ты присылала уведомления о готовности задачи на почту")
    s.memory.add_turn(OWNER, "assistant", "Могу сделать: добавлю отправку письма, когда задача готова.")

    async def notify(task):
        pass
    s.executor.notify = notify
    s.tasks.create("давай, сделай это", kind="chat", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    kind, text = got[0]
    assert kind == "improve" and "уведомления о готовности" in text and "давай, сделай это" in text
