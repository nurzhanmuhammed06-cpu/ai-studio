"""KARA asks the owner for help (app/owner_requests.py): the web app's «🙋 Просьбы», Telegram /req, the agents'
tool ask_owner, tasks that wait for the answer; keys and passwords go to .env, never into the database."""
import pytest

from app import owner_requests as orq
from app.executor import Deferred

from .conftest import spec
from .test_web import H, client  # noqa: F401 — the web app fixture


class FakeHost:
    def __init__(self, monkeypatch):
        self.calls = []
        from app import host

        def start_setenv(s, chat_id, name, value, approved=False):
            self.calls.append((name, value, approved))
            return f"🔑 Записываю {name} в .env (задача #1)."
        monkeypatch.setattr(host, "start_setenv", start_setenv)


def test_requests_are_asked_once_and_answered_by_kind(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    host = FakeHost(monkeypatch)
    sent = []
    monkeypatch.setattr(orq, "NOTIFY", sent.append)
    a = orq.ask(s.db, "secret", "Ключ OpenWeather", why="для прогноза", env="OPENWEATHER_API_KEY")
    assert orq.ask(s.db, "secret", "Ключ OpenWeather", env="OPENWEATHER_API_KEY") == a and len(sent) == 1
    assert "OPENWEATHER_API_KEY" in orq.notice(sent[0])
    b = orq.ask(s.db, "login", "Вход на itch.io", env="ITCH")
    c = orq.ask(s.db, "choice", "Какой стиль?", options=["пиксели", "реализм"])
    d = orq.ask(s.db, "action", "Подтвердите почту на itch.io", how="откройте письмо и нажмите ссылку")
    assert [r["id"] for r in orq.open_requests(s.db)] == [a, b, c, d]
    with pytest.raises(ValueError):
        orq.ask(s.db, "secret", "Пароль веба", env="WEB_PASSWORD")  # KARA's own doors are never asked this way
    with pytest.raises(ValueError):
        orq.answer(s, c, {"text": "аниме"})  # not one of the options
    orq.answer(s, a, {"value": "abc123"})
    orq.answer(s, b, {"login": "me@x.io", "password": "p4ss"})
    orq.answer(s, c, {"text": "пиксели"})
    orq.answer(s, d, {"decline": True, "text": "нет доступа к почте"})
    assert host.calls == [("OPENWEATHER_API_KEY", "abc123", True), ("ITCH_LOGIN", "me@x.io", True),
                          ("ITCH_PASSWORD", "p4ss", True)]
    assert orq.open_requests(s.db) == []
    done = {r["id"]: r for r in orq.recent(s.db)}
    assert done[c]["answer"] == "пиксели" and done[d]["status"] == "declined"
    dump = str(s.db.all("SELECT * FROM owner_requests"))
    assert "abc123" not in dump and "p4ss" not in dump  # secrets never reach the database
    with pytest.raises(ValueError):
        orq.answer(s, a, {"value": "again"})  # closed


async def test_a_task_waits_for_the_owner_and_continues_with_his_answer(make_services):
    s, _ = make_services([spec("p", "p")])
    seen = {}

    async def handler(task):
        seen["answer"] = orq.need(s, task, "style", "text", "Какой стиль игры?", why="от него зависят спрайты")
        return f"делаю в стиле {seen['answer']}"
    s.executor.handlers["probe"] = handler
    tid = s.tasks.create("игра", kind="probe")
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
        t = s.tasks.get(tid)
        assert t["status"] == "waiting" and t["attempts"] == 0
        rid = orq.open_requests(s.db)[0]["id"]
        assert orq.get(s.db, rid)["task_id"] == tid
        orq.answer(s, rid, {"text": "пиксель-арт"})
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    assert s.tasks.get(tid)["result"] == "делаю в стиле пиксель-арт"


async def test_web_answers(client, monkeypatch):
    c, s, _ = client
    FakeHost(monkeypatch)
    await c.post("/api/login", json={"password": "correct horse"})
    rid = orq.ask(s.db, "action", "Включить студенческий план Camber", key="camber_plan")
    d = await (await c.get("/api/requests")).json()
    assert d["open"][0]["title"].startswith("Включить") and (await (await c.get("/api/feed")).json())["requests"] == 1
    r = await c.post(f"/api/requests/{rid}", json={"done": True}, headers=H)
    assert r.status == 200 and orq.get(s.db, rid)["status"] == "done"
    r = await c.post(f"/api/requests/{rid}", json={"done": True}, headers=H)
    assert r.status == 400  # already closed


async def test_the_agents_tool_asks_and_checks(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    FakeHost(monkeypatch)
    text, failed = await s.agent_tools.ask_owner({"kind": "secret", "title": "Ключ Replicate", "env": "REPLICATE_API_TOKEN",
                                                  "why": "для генерации видео"}, None)
    assert not failed and "просьба #" in text
    rid = orq.open_requests(s.db)[0]["id"]
    assert "ещё не ответил" in (await s.agent_tools.ask_owner({"action": "status", "id": rid}, None))[0]
    orq.answer(s, rid, {"value": "r8_secret"})
    out = (await s.agent_tools.ask_owner({"action": "status", "id": rid}, None))[0]
    assert "сделано" in out and "r8_secret" not in out
    text, failed = await s.agent_tools.ask_owner({"kind": "secret", "title": "x", "env": "bad name"}, None)
    assert failed


def test_deferred_is_still_importable():  # NeedsOwner lives next to the executor's other signals
    assert Deferred and orq.NeedsOwner


def test_a_key_pasted_into_an_ordinary_answer_is_not_stored(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    monkeypatch.setattr(orq, "NOTIFY", None)
    rid = orq.ask(s.db, "action", "Включить студенческий план Camber")
    key = "5bc77870d9666c0f7efb1f082a25fc53e0bf6471"[::-1]
    reply = orq.answer(s, rid, {"done": True, "text": f"Student там уже стоит, проверь этот api {key}"})
    stored = orq.get(s.db, rid)["answer"]
    assert key not in stored and orq.HIDDEN in stored and "Student там уже стоит" in stored
    assert "не сохранил" in reply
    # ordinary words, versions, links and dates are left alone
    for text in ("готово, версия 1.0.45, https://app.cambercloud.com/settings", "сделал 05.12.2026 в 16:40",
                 "Сделано", "qwen3.6-35b-a3b"):
        assert orq.redact(text) == (text, False)
    assert orq.redact("ключ sk-proj-AAAAbbbbCCCCdddd1234")[1]
