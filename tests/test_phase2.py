"""Phase 2: memory, dialog context, planner / Task Graph, accounts."""
import json

import pytest

from app.manager import classify, parse_plan
from app.memory import Memory, SecretRefused

from .conftest import OWNER, FakeLLM, spec
from .test_bot import RecordingBot, update
from app.bot import build_dispatcher


def test_memory_crud_and_secret_refusal(db):
    mem = Memory(db)
    a = mem.remember("Отвечай короче, без воды")
    b = mem.remember("Бюджет на месяц 150 000 тенге", "finance")
    assert [r["id"] for r in mem.list()] == [b, a]
    assert mem.list("finance")[0]["sensitive"] == 1
    assert mem.update(a, "Отвечай очень коротко")
    for secret in ("мой пароль qwerty123", "ключ AIzaSyA1234567890abcdefghij", "4400 4301 2345 6789",
                   "123456789:AAEhBP0av18rHo4jbuEXdWMoCi7AvQvGvGc"):
        with pytest.raises(SecretRefused):
            mem.remember(secret)
    assert mem.forget(b) and not mem.forget(b)


def test_memory_context_hides_sensitive_unless_needed(db):
    mem = Memory(db)
    mem.remember("Пиши на русском")
    mem.remember("Долг другу 20 000 тенге до пятницы", "finance")
    mem.remember("Проект: игра на Unity про космос", "project")
    plain = mem.context_for("помоги с unity проектом", include_sensitive=False)
    assert any("Unity" in x for x in plain) and any("русском" in x for x in plain)
    assert not any("Долг" in x for x in plain)
    assert any("Долг" in x for x in mem.context_for("сколько мой долг другу", include_sensitive=True))


def test_dialog_window(db):
    mem = Memory(db, dialog_turns=2)
    for i in range(5):
        mem.add_turn(1, "user", f"q{i}")
        mem.add_turn(1, "assistant", f"a{i}")
    assert [d["content"] for d in mem.recent_dialog(1)] == ["q3", "a3", "q4", "a4"]
    mem.clear_dialog(1)
    assert mem.recent_dialog(1) == []


def test_classify_and_parse_plan():
    assert classify("!plan сделай игру")[0] == "plan"
    assert classify("привет")[0] == "chat"
    long = "Подготовь лабораторную:\n" + "\n".join(f"{i}. пункт задания номер {i} " + "x" * 80 for i in range(1, 5))
    assert classify(long)[0] == "plan"
    steps = parse_plan('Вот план: {"steps":[{"title":"A","instruction":"a"},'
                       '{"title":"B","instruction":"b","depends_on":[1, 5, "x"]}]}')
    assert [s["depends_on"] for s in steps] == [[], [1]]


async def test_chat_uses_memory_and_dialog(make_services):
    s, fake = make_services([spec("p", "p")])
    s.memory.remember("Меня зовут Тест")
    tid = s.tasks.create("как меня зовут?", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    tid2 = s.tasks.create("а ещё раз?", chat_id=OWNER)
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    first, second = fake.requests
    assert "Меня зовут Тест" in first["messages"][0]["content"]
    # second request carries the previous exchange
    assert [m["role"] for m in second["messages"]] == ["system", "user", "assistant", "user"]
    assert s.tasks.get(tid2)["status"] == "completed"


async def test_plan_builds_graph_runs_parallel_and_synthesizes(make_services):
    def responder(messages):
        sys = messages[0]["content"]
        if "Разбей задачу" in sys:
            return json.dumps({"steps": [
                {"title": "Механики", "instruction": "опиши механики", "competency": "writing"},
                {"title": "Код", "instruction": "напиши код", "competency": "coding"},
                {"title": "Тесты", "instruction": "тест-план", "depends_on": [1, 2]},
            ]})
        user = messages[-1]["content"]
        if "Результаты шагов" in user:
            return "ИТОГ"
        return "результат шага: " + user.splitlines()[-1]

    s, fake = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    root = s.tasks.create("сделай прототип игры", kind="plan", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()

    rows = {t["id"]: t for t in s.tasks.list(limit=50)}
    assert len(rows) == 5 and all(t["status"] == "completed" for t in rows.values())
    steps = [t for t in rows.values() if t["kind"] == "step"]
    synth = next(t for t in rows.values() if t["kind"] == "synthesize")
    assert all(t["parent_id"] == root for t in steps + [synth])
    assert synth["result"].startswith("ИТОГ")
    tests_step = next(t for t in steps if t["goal"] == "Тесты")
    assert len(json.loads(tests_step["depends_on"])) == 2
    # the dependent step saw its dependencies' results
    dep_prompt = next(r for r in fake.requests if "тест-план" in r["messages"][-1]["content"])
    assert "Результаты предыдущих шагов" in dep_prompt["messages"][-1]["content"]
    # only the plan summary and the final answer reached the chat; steps stayed internal
    assert sorted(t["kind"] for t in sent if t.get("chat_id")) == ["plan", "synthesize"]


async def test_failed_dependency_fails_dependents(db):
    from app.tasks import Status, TaskEngine
    te = TaskEngine(db)
    a = te.create("a")
    b = te.create("b", depends_on=[a])
    te.claim_next()
    te.set_status(a, Status.FAILED, error="x")
    assert te.claim_next() is None
    assert te.get(b)["status"] == "failed"


async def test_memory_and_accounts_commands(make_services):
    s, _ = make_services([spec("p", "p")])
    s.router.models[0].api_key = "gsk_abcdefghijklmnop1234"
    bot, dp = RecordingBot(), build_dispatcher(s)
    await dp.feed_update(bot, update("/remember project: делаю AI Studio", OWNER, 1))
    await dp.feed_update(bot, update("/remember мой пароль 12345", OWNER, 2))
    await dp.feed_update(bot, update("/memory", OWNER, 3))
    await dp.feed_update(bot, update("/accounts", OWNER, 4))
    await dp.feed_update(bot, update("!plan сделай игру", OWNER, 5))
    assert "Запомнил" in bot.sent[0] and "🔒" in bot.sent[1]
    assert "AI Studio" in bot.sent[2] and "пароль" not in bot.sent[2]
    assert "…1234" in bot.sent[3] and "abcdefghijklmnop" not in bot.sent[3]
    assert s.tasks.list()[0]["kind"] == "plan"
