"""The owner changes KARA from the chat: «добавь себе …» starts a self-improvement cycle at once (even when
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
                 "сделай, чтобы ты сам проверял свои ответы", "добавь в KARA вкладку статистики"):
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


def test_when_a_step_fails_the_later_steps_do_not_run_blind(db):
    """The owner (05.12.2026, Camber): step 1 failed, then steps 2 and 3 ran anyway and failed with «шаг зависит от
    ещё не сделанного». Now a failed step stops the later ones of the same task."""
    parent = up.add_idea(db, "подключи Camber")
    steps = [up.add_idea(db, f"подключи Camber — шаг {k}/3: часть {k}", priority="high") for k in (1, 2, 3)]
    for n in steps:
        up.update_item(db, n, now=True, parent=parent)
    up.update_item(db, steps[0], status="working", task=50)
    up.finish_item(db, 50, "failed", "экзамен не сдан")
    later = [up.item(db, n) for n in steps[1:]]
    assert all(i["status"] == "failed" and not i["now"] and "шаг 1 не вышел" in i["result"] for i in later)
    assert up.due_owner_item(db) is None


def test_with_the_owners_stop_no_cycle_spends_the_agents(make_services):
    """/upgrade off writes upgrade.off and the watchdog refuses every self-change: a request is kept in the plan,
    but no cycle starts (it used to code for 40 minutes, then the change was refused)."""
    from app import self_update as su
    s, _ = make_services([spec("p", "p")])
    s.upgrade.sandbox = types.SimpleNamespace(enabled=True)
    up.set_enabled(s.db, su.update_dir(s.settings.data_dir), False)
    msg = up.improve_from_text(s, OWNER, "добавь себе команду /weather")
    assert "выключено" in msg and "/upgrade on" in msg
    assert not s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")
    it = next(i for i in up.plan(s.db) if "weather" in i["text"])
    assert it["status"] == "queued" and not it.get("now")
    up.update_item(s.db, it["n"], now=True)
    assert up.tick(s) is None and not s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")
    up.set_enabled(s.db, su.update_dir(s.settings.data_dir), True)
    up.tick(s)
    assert s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")


@pytest.mark.asyncio
async def test_a_cycle_started_before_the_stop_ends_without_coding(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    projects = s.settings.data_dir / "projects"
    sandbox = FakeSandbox(projects)
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, sandbox, projects, src_root=fake_src(tmp_path / "src"))
    n = up.add_idea(s.db, "быстрее монтаж")
    up.update_item(s.db, n, now=True)
    tid = s.tasks.create("плановое самоулучшение", kind="upgrade")
    s.tasks.checkpoint(tid, {"asked": False, "item": n})
    up.set_enabled(s.db, ctl.update_dir, False)
    out = await ctl.handle(s.tasks.get(tid))
    assert "выключено" in out and sandbox.calls == []
    assert up.item(s.db, n)["status"] == "queued" and not up.item(s.db, n)["now"]


def test_upgrade_now_with_text_is_the_owners_task_not_a_hint(make_services):
    """«/upgrade now\\nтекст» (the web chip, then a new line) used to start a free cycle that ignored the text and
    ended with «нечего улучшать»; now the text becomes the owner's plan item that the cycle must do."""
    from app.web import service_command
    s, _ = make_services([spec("p", "p")])
    s.upgrade.sandbox = types.SimpleNamespace(enabled=True)
    reply, tid = service_command(s, OWNER, "upgrade", "now \nдобавь команду /weather", "web:test")
    assert tid and f"#{tid}" in reply
    it = next(i for i in up.plan(s.db) if "weather" in i["text"])
    assert it["source"] == "владелец" and it["task"] == tid
    assert (s.tasks.get(tid)["checkpoint"] or {}).get("item") == it["n"]


@pytest.mark.asyncio
async def test_owner_item_the_model_refuses_is_reported_with_a_reason(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("reasoning",))], FakeLLM(responder=lambda m: '{"title":"","why":""}'))
    projects = s.settings.data_dir / "projects"
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, FakeSandbox(projects), projects,
                         src_root=fake_src(tmp_path / "src"))
    n = up.add_idea(s.db, "сделай что-то неясное", source="владелец", priority="high")
    tid = s.tasks.create("x", kind="upgrade")
    s.tasks.checkpoint(tid, {"stage": "propose", "item": n})
    res = await ctl.handle(s.tasks.get(tid))
    assert "не вышло" in res and "конкретнее" in res and f"/upgrade now {n}" in res


def test_proposal_is_found_inside_wrappers_and_garbage_is_not_nothing_to_improve():
    """Antigravity wraps its answer ({"response": "...json..."}): KARA used to read the wrapper, find no title
    and end every cycle — owner's tasks and bug fixes too — with «нечего улучшать» and no reason."""
    inner = {"title": "Починить X", "plan": "…"}
    wrapped = json.dumps({"response": "Вот план:\n```json\n" + json.dumps(inner, ensure_ascii=False) + "\n```",
                          "stats": {"tokens": 5}}, ensure_ascii=False)
    assert up.find_proposal(wrapped)["title"] == "Починить X"
    assert up.find_proposal('текст {"title":"", "why":"всё хорошо"} ещё')["why"] == "всё хорошо"
    with pytest.raises(ValueError):
        up.find_proposal('{"response": "не могу", "stats": {}}')
    from app.cli_agents import AntigravityAgent
    pretty = json.dumps({"response": '{"title":"Y"}', "x": 1}, indent=2)
    assert AntigravityAgent.parse(None, pretty) == '{"title":"Y"}'


def test_the_same_idea_with_other_numbers_is_not_written_again(db):
    """The owner (05.12.2026): the plan had the same items three times — only the numbers in them differed."""
    a = "Добавить в app/video.py альтернативный TTS-фолбэк при NoAudioReceived (video: 1/3 готово, 2 провала)"
    b = "Добавить альтернативный TTS-фолбэк в app/video.py при NoAudioReceived (video: 2/5 готово, 3 провала)"
    c = "Проанализировать и сократить причины 11 событий handoff на границе app/intent.py, app/dispatch.py и app/router"
    d = "Проанализировать и сократить причины 27 событий handoff на границе app/intent.py, app/dispatch.py и app/router"
    assert up.same_idea(a, b) and up.same_idea(c, d) and not up.same_idea(a, c)
    first = up.add_bruce_ideas(db, [a, c])
    assert len(first) == 2 and up.add_bruce_ideas(db, [b, d]) == []
    assert [i["text"] for i in up.ideas(db)] == [b, d]  # the waiting items got the fresher numbers
    # duplicates already in the plan (written before this fix) are folded into the earliest item
    n1 = up.add_idea(db, a, source="bruce")
    n2 = up.add_idea(db, "Добавить в app/video.py альтернативный TTS-фолбэк при NoAudioReceived (video: 0/2)",
                     source="bruce")
    up.add_idea(db, "мой пункт про TTS-фолбэк в app/video.py при NoAudioReceived", source="владелец")
    pairs = up.dedupe_plan(db)
    assert sorted(pairs) == sorted([(n1, first[0]), (n2, first[0])])
    assert len([i for i in up.ideas(db) if "TTS" in i["text"]]) == 2  # KARA's one + the owner's own
