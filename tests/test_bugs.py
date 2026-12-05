"""Bug control and the shared chat context: errors are caught, grouped and fixed on their own; the chat knows the
tasks a message is about, the other chats and what KARA has learned."""
import asyncio
import time
import types

import pytest

from app import bugs
from app import upgrade as up
from app.intent import quick_intent

from .conftest import OWNER, FakeLLM, spec

TRACE = '''Traceback (most recent call last):
  File "/srv/app/executor.py", line 156, in _run_one
    result = await handler(task)
  File "/srv/app/editor.py", line {line}, in handle
    n = len(cp["clips"])
TypeError: object of type 'NoneType' has no len()
'''
EXAM = """=========================== short test summary info ============================
ERROR tests/test_desktop.py
ERROR tests/test_gpu.py
FAILED tests/test_core.py::test_one - AssertionError: 2 != 3
!!!!!!!!!!!!!!!!!!! Interrupted: 2 errors during collection !!!!!!!!!!!!!!!!!!!
1 skipped, 2 errors in 0.89s
"""


def test_grouping_and_classes(db):
    a = bugs.record(db, "TypeError: object of type 'NoneType' has no len()", trace=TRACE.format(line=40),
                    where="edit", task_id=5)
    b = bugs.record(db, "TypeError: object of type 'NoneType' has no len()", trace=TRACE.format(line=41),
                    where="edit", task_id=6)
    assert a == b  # the same bug seen twice: one entry, count 2
    bug = bugs.get(db, a)
    assert bug["kind"] == "code" and bug["count"] == 2 and bug["tasks"] == [5, 6]
    assert bugs.classify("ReadTimeout: timed out") == "external"
    assert bugs.classify("429 rate limit на модели groq") == "external"
    assert bugs.classify("агент-программист не справился") == "task"
    t1 = bugs.record(db, "не удалось собрать ролик: нет кадров в сцене 12", where="video")
    t2 = bugs.record(db, "не удалось собрать ролик: нет кадров в сцене 7", where="video")
    assert t1 == t2 and not bugs.fixable(bugs.get(db, t1))  # a task failure is fixed once it repeats
    bugs.record(db, "не удалось собрать ролик: нет кадров в сцене 3", where="video")
    assert bugs.fixable(bugs.get(db, t1))
    found = bugs.record_exam(db, EXAM)
    assert len(found) == 3 and all(bugs.get(db, i)["source"] == "tests" for i in found)
    assert "test_desktop.py" in bugs.get(db, found[0])["title"]
    assert bugs.worst(db)["source"] == "tests"  # tests failing on the current code go first


def test_history_scan_and_reopen(db):
    from app.tasks import Status, TaskEngine
    tasks = TaskEngine(db)
    for k in range(3):
        tid = tasks.create("смонтируй", kind="edit")
        tasks.set_status(tid, Status.FAILED, error=f"KeyError: 'clips' (сцена {k})")
    tid = tasks.create("x", kind="video")
    tasks.defer(tid, time.time() + 5, "retry in 4s: AttributeError: 'NoneType' object has no attribute 'path'",
                refund_attempt=False)
    assert bugs.scan_history(db) == 4
    rows = bugs.all_(db)
    assert {r["count"] for r in rows} == {3, 1} and all(r["kind"] == "code" for r in rows)
    b = next(r for r in rows if r["count"] == 3)
    bugs.set_status(db, b["id"], "fixed", fixed_at=time.time() - 3600)
    bugs.record(db, "KeyError: 'clips' (сцена 9)", where="edit")
    again = bugs.get(db, b["id"])
    assert again["status"] == "open" and "повторилась" in again["note"]


@pytest.mark.asyncio
async def test_executor_reports_exceptions(make_services):
    s, _ = make_services([spec("p", "p")])

    async def broken(task):
        return task["checkpoint"]["missing"]
    s.executor.handlers["broken"] = broken
    s.executor.max_attempts = 1
    tid = s.tasks.create("x", kind="broken", chat_id=OWNER)
    s.executor.start()
    try:
        for _ in range(200):
            if s.tasks.get(tid)["status"] == "failed":
                break
            await asyncio.sleep(0.02)
    finally:
        await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "failed"
    b = bugs.all_(s.db)[0]
    assert b["kind"] == "code" and tid in b["tasks"] and "broken" in b["trace"] and "KeyError" in b["title"]


@pytest.mark.asyncio
async def test_auto_fix_cycle_and_outcomes(make_services):
    s, _ = make_services([spec("p", "p")])
    db = s.db
    db.set_setting("bugs_scanned_at", time.time())
    bid = bugs.record(db, "KeyError: 'x'", trace=TRACE.format(line=3), where="edit")
    assert bugs.tick(s) is None  # upgrade control is off: nothing starts on its own
    up.set_enabled(db, up.su.update_dir(s.settings.data_dir), True)
    msg = bugs.tick(s)
    assert msg and f"B{bid}" in msg
    b = bugs.get(db, bid)
    it = up.item(db, b["item"])
    assert b["status"] == "fixing" and it["bug"] == bid and it["priority"] == "high" and it["source"] == "ошибки"
    cycle = s.tasks.get(b["fix_task"])
    assert cycle["kind"] == "upgrade" and cycle["checkpoint"]["item"] == it["n"]
    assert bugs.tick(s) is None  # one cycle at a time
    # the cycle's propose prompt carries the whole bug report
    report = bugs.report(db, bid, s.tasks)
    assert "Трассировка" in report and "editor.py" in report
    up.finish_item(db, cycle["id"], "failed", "не прошло экзамен")
    b = bugs.get(db, bid)
    assert b["status"] == "open" and b["attempts"] == 1 and b["item"] is None
    assert bugs.worst(db) is None  # tried just now: waits RETRY_AFTER_S
    assert bugs.worst(db, time.time() + bugs.RETRY_AFTER_S + 1)["id"] == bid
    n = bugs.queue_fix(db, bugs.get(db, bid))
    up.update_item(db, n, status="working", task=999)
    up.finish_item(db, 999, "deployed", "ok")
    assert bugs.get(db, bid)["status"] == "fixed"
    up.finish_item(db, 999, "kept", "прижилось")
    assert bugs.get(db, bid)["status"] == "verified"
    assert "B" in bugs.command(s, "") and "Трассировка" in bugs.command(s, str(bid))
    assert "больше не исправляю" in bugs.command(s, f"ignore {bid}")


def test_owner_asks_to_fix_the_bug_just_reported(make_services):
    s, _ = make_services([spec("p", "p")])
    from app.tasks import Status
    tid = s.tasks.create("плановое самоулучшение", kind="upgrade", chat_id=OWNER)
    s.tasks.set_status(tid, Status.COMPLETED, result="🧬 Upgrade control: ⚠️ не вышло — x\nэкзамен не запускается "
                                                     "даже на текущем коде:\n" + EXAM)
    s.memory.add_turn(OWNER, "assistant", f"[Задача #{tid} (upgrade) готова]")
    assert quick_intent("Что за баг? Можешь сам исправить?") == "fix"
    no_box = s.manager.dispatch(OWNER, "fix", "Что за баг? Можешь сам исправить?")
    assert "песочница" in no_box
    s.upgrade.sandbox = types.SimpleNamespace(enabled=True)
    msg = s.manager.dispatch(OWNER, "fix", "Что за баг? Можешь сам исправить?")
    assert "Исправляю сам" in msg and "test_desktop.py" in msg
    cycle = s.db.one("SELECT id FROM tasks WHERE kind='upgrade' AND status='pending'")
    assert cycle and f"#{cycle['id']}" in msg
    assert s.memory.recent_dialog(OWNER)[-1]["content"] == msg


@pytest.mark.asyncio
async def test_chat_knows_tasks_other_chats_and_learns(make_services):
    seen = []

    def responder(messages):
        seen.append(messages)
        if "долговременные факты" in messages[0]["content"]:
            return '{"facts":[{"section":"prefs","text":"Владелец любит короткие ответы"},' \
                   '{"section":"prefs","text":"пароль от почты 1234"},{"section":"finance","text":"зарплата"}]}'
        return "ответ"
    fake = FakeLLM(responder=responder)
    s, _ = make_services([spec("p", "p", quality=9)], fake)
    from app.tasks import Status
    tid = s.tasks.create("смонтируй ролик", kind="edit", chat_id=OWNER)
    s.tasks.note(tid, "progress", "режиссёр составил план")
    s.tasks.set_status(tid, Status.FAILED, error="TypeError: " + "очень длинная ошибка " * 30 + "КОНЕЦ")
    web_chat = -9_000_000 - 7
    s.memory.add_turn(web_chat, "user", "в веб-чате договорились: ролики делать вертикальными")
    s.memory.add_turn(web_chat, "assistant", "понял")
    q = s.tasks.create(f"почему #{tid} упала?", kind="chat", chat_id=OWNER)
    s.executor.start()
    try:
        for _ in range(200):
            if s.tasks.get(q)["status"] == "completed":
                break
            await asyncio.sleep(0.02)
        system = seen[-1][0]["content"]
        assert f"Задача #{tid}" in system and "КОНЕЦ" in system and "режиссёр составил план" in system
        assert "вертикальными" in system and "веб-чат 7" in system
        assert "bug control" in system  # KARA knows his departments
        for k in range(6):  # after six messages KARA writes down what is worth remembering
            q = s.tasks.create(f"вопрос {k}", kind="chat", chat_id=OWNER)
            for _ in range(200):
                if s.tasks.get(q)["status"] == "completed":
                    break
                await asyncio.sleep(0.02)
        for _ in range(100):
            if s.memory.list():
                break
            await asyncio.sleep(0.02)
    finally:
        await s.executor.stop()
    mems = [m["content"] for m in s.memory.list()]
    assert mems == ["Владелец любит короткие ответы"]  # no secrets, no sensitive sections
    assert s.memory.add_learned([{"section": "prefs", "text": "Владелец любит короткие ответы!"}]) == []


def test_dialog_is_capped_by_size(db):
    from app.memory import Memory
    m = Memory(db, dialog_turns=20, dialog_chars=1000)
    for k in range(10):
        m.add_turn(1, "user", f"q{k} " + "x" * 300)
        m.add_turn(1, "assistant", f"a{k}")
    d = m.recent_dialog(1)
    assert d[0]["role"] == "user" and d[-1]["content"] == "a9" and sum(len(t["content"]) for t in d) <= 1300


def test_tables_are_made_in_every_new_database():
    # regression: tables were remembered by id(db), which a new database can reuse after the old one is closed
    from app import monitor, schedule
    from app.db import Database
    for _ in range(30):
        d = Database(":memory:")
        schedule.all_(d)
        monitor.calls(d)
        bugs.all_(d)
        d.close()
        del d


@pytest.mark.asyncio
async def test_the_owners_series_goes_before_the_bugs(make_services):
    """06.12.2026: bug control started a cycle on an old bug every time upgrade control was free, so the owner's
    series never began. The owner's own items go first; the bugs wait."""
    s, _ = make_services([spec("p", "p")])
    db = s.db
    db.set_setting("bugs_scanned_at", time.time())
    bugs.record(db, "KeyError: 'x'", trace=TRACE.format(line=3), where="edit")
    up.set_enabled(db, up.su.update_dir(s.settings.data_dir), True)
    ns = up.add_series(db, ["задача владельца"])
    assert bugs.tick(s) is None
    up.update_item(db, ns[0], status="kept")  # the series is done: the bugs' turn
    assert bugs.tick(s)
