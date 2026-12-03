"""The owner changes Bruce from the chat: «добавь себе …» starts a self-improvement cycle at once (even when
scheduled self-improvement is off), and a request too big for one change becomes steps that run one by one."""
import json
import types

import pytest

from app import upgrade as up
from app.intent import quick_intent
from app.upgrade import UpgradeControl

from .conftest import OWNER, FakeLLM, spec
from .test_upgrade import FakeSandbox, fake_src, wait


def test_owner_requests_to_change_bruce_are_recognised():
    for text in ("Добавь себе команду /weather", "улучши себя: отвечай короче", "Научись монтировать в DaVinci",
                 "сделай, чтобы ты сам проверял свои ответы", "добавь в Bruce вкладку статистики"):
        assert quick_intent(text) == "improve", text
    assert quick_intent("улучши мою игру Космос") == "project_edit"
    assert quick_intent("исправь эту ошибку") == "fix"


def test_request_in_chat_starts_a_cycle_even_when_self_improvement_is_off(make_services):
    s, _ = make_services([spec("p", "p")])
    assert not up.enabled(s.db)
    s.upgrade.sandbox = types.SimpleNamespace(enabled=True)
    msg = s.manager.dispatch(OWNER, "improve", "Добавь себе команду /weather с прогнозом")
    cycle = s.db.one("SELECT id, request FROM tasks WHERE kind='upgrade' AND status='pending'")
    assert cycle and f"#{cycle['id']}" in msg and "/weather" in cycle["request"]
    it = next(i for i in up.plan(s.db) if "weather" in i["text"])
    assert it["source"] == "владелец" and it["priority"] == "high" and it["now"] and it["task"] == cycle["id"]
    assert s.memory.recent_dialog(OWNER)[-1]["content"] == msg
    # a second request while a cycle runs waits for it, then starts on its own although /upgrade is off
    msg2 = s.manager.dispatch(OWNER, "improve", "научись делать субтитры")
    assert "после текущего цикла" in msg2
    s.db.execute("UPDATE tasks SET status='completed' WHERE id=?", (cycle["id"],))
    up.update_item(s.db, it["n"], status="deployed")
    up.tick(s)
    nxt = s.db.one("SELECT checkpoint FROM tasks WHERE kind='upgrade' AND status='pending'")
    assert nxt and "субтитры" in up.item(s.db, json.loads(nxt["checkpoint"])["item"])["text"]


@pytest.mark.asyncio
async def test_a_big_request_is_split_into_steps(make_services, tmp_path):
    def responder(messages):
        if "upgrade control, отдел самоулучшения" in messages[0]["content"]:
            return json.dumps({"title": "", "why": "слишком большое для одной правки",
                               "parts": ["модель данных и тесты", "команда в боте", "вкладка в веб-приложении"]})
        return "{}"
    s, _ = make_services([spec("p", "p", comps=("reasoning",))], FakeLLM(responder=responder))
    projects = s.settings.data_dir / "projects"
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, FakeSandbox(projects), projects,
                         src_root=fake_src(tmp_path / "src"))
    s.upgrade = ctl
    s.executor.handlers["upgrade"] = ctl.handle
    msg = up.improve_from_text(s, OWNER, "добавь себе учёт расходов")
    tid = s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")["id"]
    assert f"#{tid}" in msg
    s.executor.start()
    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()
    assert "разбил на шаги (3)" in s.tasks.get(tid)["result"]
    items = up.plan(s.db)
    orig = next(i for i in items if i["text"] == "добавь себе учёт расходов")
    steps = [i for i in items if i.get("parent") == orig["n"]]
    assert orig["status"] == "split" and len(steps) == 3 and all(i["now"] and i["status"] == "queued" for i in steps)
    assert "шаг 1/3: модель данных и тесты" in up.due_owner_item(s.db)["text"]  # the steps go one after another
