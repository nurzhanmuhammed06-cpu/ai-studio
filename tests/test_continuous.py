"""Self-improvement «подряд» and the hotfix (the owner, 06.12.2026): cycles one after another without waiting,
several at once by the parallel module's slots, deploys one at a time; a task that falls on a bug in KARA's own
code waits for the fix and goes on; a cycle failing on the machinery is a bug that bug control sees."""
import asyncio
import json
import time
from types import SimpleNamespace

from app import bugs, parallel
from app import upgrade as up
from app.upgrade import _git_apply, make_patch, snapshot

from .conftest import OWNER, spec

TRACE = '''Traceback (most recent call last):
  File "/srv/app/executor.py", line 156, in _run_one
    result = await handler(task)
  File "/srv/app/editor.py", line 7, in handle
    n = len(cp["clips"])
TypeError: object of type 'NoneType' has no len()
'''


def _on(s):
    up.set_enabled(s.db, up.su.update_dir(s.settings.data_dir), True)
    s.db.set_setting("bugs_scanned_at", time.time())
    s.upgrade.sandbox = SimpleNamespace(enabled=True)


def test_continuous_takes_the_plan_one_after_another_and_several_at_once(make_services):
    s, _ = make_services([spec("p", "p")])
    _on(s)
    for t in ("первое", "второе", "третье", "четвёртое"):
        up.add_idea(s.db, t)
    now = time.time()
    s.db.set_setting("upgrade_last_start", now)  # on a schedule the next cycle would wait 6 hours
    assert up.tick(s, now=now) is None and not up.active_cycles(s.db)
    up.set_continuous(s.db, True)
    parallel.set_mode(s.db, "fixed", 8)  # 8 slots → 3 cycles at once
    assert up.cycles_allowed(s) == 3
    for _ in range(5):
        up.tick(s, now=now)
    cycles = up.active_cycles(s.db)
    assert len(cycles) == 3  # no more than the slots allow
    taken = [s.tasks.get(t)["checkpoint"]["item"] for t in cycles]
    assert taken == [1, 2, 3]  # each cycle its own item, in the plan's order
    assert [i["text"] for i in up.ideas(s.db)] == ["четвёртое"]
    parallel.set_mode(s.db, "economy")
    assert up.cycles_allowed(s) == 1
    assert up.next_cycle_at(s.db) <= time.time()


def test_continuous_with_an_empty_plan_thinks_up_an_improvement_at_once(make_services):
    s, _ = make_services([spec("p", "p")])
    _on(s)
    up.set_continuous(s.db, True)
    s.db.set_setting("upgrade_last_start", time.time())
    up.tick(s)
    t = s.db.one("SELECT checkpoint FROM tasks WHERE kind='upgrade'")
    assert t and "item" not in json.loads(t["checkpoint"])  # KARA's own idea (the propose stage)


def test_steps_and_series_wait_for_the_earlier_ones(db):
    a = up.add_idea(db, "шаг 1")
    b = up.add_idea(db, "шаг 2")
    up.update_item(db, a, parent=99)
    up.update_item(db, b, parent=99)
    items = up.plan(db)
    first, second = (i for i in items if i["n"] in (a, b))
    first["text"], second["text"] = "x — шаг 1/2: a", "x — шаг 2/2: b"
    up._save(db, items)
    up.update_item(db, a, status="working", task=5)
    assert up.next_item(db) is None  # step 2 builds on step 1, which is still being done
    up.update_item(db, a, status="deployed")
    assert up.next_item(db)["n"] == b


def test_deploys_go_one_at_a_time_and_wait_for_the_watch(make_services):
    s, _ = make_services([spec("p", "p")])
    t1 = s.tasks.create("a", kind="upgrade")
    t2 = s.tasks.create("b", kind="upgrade")
    assert up.deploy_blocker(s.db, t2) is None
    s.tasks.update_checkpoint(t1, stage="deploy", requested_at=time.time())
    assert "#%d" % t1 in up.deploy_blocker(s.db, t2)
    s.tasks.update_checkpoint(t1, stage="review", requested_at=None)
    s.db.set_setting("upgrade_canary", {"task": 1, "since": time.time()})
    assert up.deploy_blocker(s.db, t2) is None  # on a schedule a deploy does not wait for the watch
    up.set_continuous(s.db, True)
    assert "наблюдение" in up.deploy_blocker(s.db, t2)


def test_the_daily_agent_budget_does_not_apply_in_continuous(make_services, monkeypatch):
    # the owner, 06.12.2026: «в режиме подряд не работало ограничение запусков агентов за сутки для самоулучшения»
    s, _ = make_services([spec("p", "p")])
    monkeypatch.setattr(up, "agent_runs", lambda db, now=None: (999, 0))
    assert up.budget_spent(s.db)  # on a schedule the budget still holds
    up.set_continuous(s.db, True)
    assert not up.budget_spent(s.db)
    for p in ("balanced", "max", "careful"):
        up.set_pace(s.db, p)
        assert up.writer_choice(s.db) == up.agent_choice(s.db)  # the strong agents keep writing the code


async def test_a_change_overtaken_by_another_is_put_onto_the_fresh_code(tmp_path):
    root = tmp_path / "src"
    (root / "app").mkdir(parents=True)
    lines = [f"v{k} = {k}\n" for k in range(12)]
    (root / "app" / "a.py").write_text("".join(lines))
    base, new = tmp_path / "base", tmp_path / "new"
    snapshot(root, base)
    snapshot(root, new)
    (new / "app" / "a.py").write_text("".join(lines).replace("v6 = 6", "v6 = 66"))
    patch, _ = make_patch(base, new)
    pf = tmp_path / "p.patch"
    pf.write_text(patch)
    fresh = tmp_path / "fresh"  # another change was deployed first, elsewhere in the file
    snapshot(root, fresh)
    (fresh / "app" / "a.py").write_text("w = 0\n" + "".join(lines))
    assert await _git_apply(fresh, pf)
    assert (fresh / "app" / "a.py").read_text() == "w = 0\n" + "".join(lines).replace("v6 = 6", "v6 = 66")
    clash = tmp_path / "clash"  # the other change touched the same line: this one is done anew
    snapshot(root, clash)
    other = "".join(lines).replace("v6 = 6", "v6 = 9")
    (clash / "app" / "a.py").write_text(other)
    assert not await _git_apply(clash, pf)
    assert (clash / "app" / "a.py").read_text() == other


async def test_a_task_that_falls_on_a_bug_waits_for_the_fix_and_goes_on(make_services):
    s, _ = make_services([spec("p", "p")])
    _on(s)
    runs = []

    async def broken(task):
        runs.append(1)
        if len(runs) == 1:
            raise TypeError("object of type 'NoneType' has no len()")
        return "готово"

    async def fix(task):
        await asyncio.sleep(0.05)
        return "исправлено"
    s.executor.handlers["edit"] = broken
    s.executor.handlers["upgrade"] = fix
    tid = s.tasks.create("смонтируй", kind="edit", chat_id=OWNER)
    s.executor.start()
    try:
        for _ in range(300):
            if s.tasks.get(tid)["status"] == "completed":
                break
            await asyncio.sleep(0.02)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    hf = t["checkpoint"]["hotfix"]
    assert t["status"] == "completed" and t["result"] == "готово" and len(runs) == 2
    fixer = s.tasks.get(hf["fix"])
    assert fixer["kind"] == "upgrade" and fixer["priority"] == 1  # the fix went first, the task waited for it
    b = bugs.get(s.db, hf["bug"])
    assert b["kind"] == "code" and b["status"] == "fixing"


def test_no_hotfix_for_chat_self_improvement_or_when_switched_off(make_services):
    s, _ = make_services([spec("p", "p")])
    _on(s)
    bid = bugs.record(s.db, "TypeError: x", trace=TRACE, where="edit")
    chat = s.tasks.get(s.tasks.create("привет", kind="chat"))
    assert bugs.hotfix(s, chat, bid) is None  # the owner is answered at once; the bug waits for tick
    cyc = s.tasks.create("цикл", kind="upgrade")
    child = s.tasks.get(s.tasks.create("код", kind="code", parent_id=cyc))
    assert bugs.hotfix(s, child, bid) is None  # no fixing the fixer in a loop
    s.db.set_setting(bugs.HOTFIX_KEY, False)
    assert bugs.hotfix(s, s.tasks.get(s.tasks.create("монтаж", kind="edit")), bid) is None
    s.db.set_setting(bugs.HOTFIX_KEY, True)
    edit = s.tasks.get(s.tasks.create("монтаж", kind="edit"))
    fix = bugs.hotfix(s, edit, bid)
    assert fix and bugs.hotfix(s, s.tasks.get(s.tasks.create("ещё", kind="edit")), bid) == fix  # one fix, shared


def test_a_waiting_task_goes_on_when_the_fix_ends_or_takes_too_long(make_services):
    s, _ = make_services([spec("p", "p")])
    from app.tasks import Status
    fix = s.tasks.create("цикл", kind="upgrade")
    t = s.tasks.create("монтаж", kind="edit")
    s.tasks.update_checkpoint(t, waiting_on=[fix], hotfix={"bug": 1, "fix": fix, "at": time.time()})
    s.tasks.set_status(t, Status.WAITING)
    assert bugs.release_waiters(s) == []
    assert bugs.release_waiters(s, time.time() + bugs.HOTFIX_MAX_WAIT_S + 1) == [t]
    t2 = s.tasks.create("монтаж 2", kind="edit")
    s.tasks.update_checkpoint(t2, waiting_on=[fix], hotfix={"bug": 1, "fix": fix, "at": time.time()})
    s.tasks.set_status(t2, Status.WAITING)
    s.tasks.set_status(fix, Status.COMPLETED, result="ok")
    assert s.tasks.wake_waiters(fix) == [t2] and s.tasks.get(t2)["status"] == "pending"


def test_a_cycle_failing_on_the_machinery_is_a_bug(make_services):
    """Six cycles in a row failed on «новая версия не запустилась» (06.12.2026) and bug control never heard."""
    s, _ = make_services([spec("p", "p")])
    ctl = s.upgrade
    ids = []
    for _ in range(3):
        tid = s.tasks.create("цикл", kind="upgrade")
        s.tasks.update_checkpoint(tid, stage="sync")
        ctl._end(s.tasks.get(tid), "", "failed", "не удалось взять свежий код: новая версия не запустилась за 4 минуты")
        ids.append(tid)
    found = [b for b in bugs.all_(s.db) if b["source"] == "upgrade"]
    assert len(found) == 1 and found[0]["count"] == 3 and set(ids) <= set(found[0]["tasks"])
    assert bugs.fixable(found[0])  # repeats: bug control fixes it
    tid = s.tasks.create("цикл", kind="upgrade")
    s.tasks.update_checkpoint(tid, stage="exam")
    ctl._end(s.tasks.get(tid), "x", "failed", "не прошло экзамен")  # the agent's bad change: not a bug
    assert len([b for b in bugs.all_(s.db) if b["source"] == "upgrade"]) == 1


def test_paces_of_continuous_live_inside_the_work_mode(make_services, monkeypatch):
    """The owner: «проверь, не конфликтует ли режим работы и самоулучшения подряд; хочу выбирать режимы»."""
    s, _ = make_services([spec("p", "p")])
    _on(s)
    up.set_continuous(s.db, True)
    parallel.set_mode(s.db, "fixed", 8)
    assert up.pace(s.db) == "balanced" and up.cycles_allowed(s) == 3
    up.set_pace(s.db, "max")
    assert up.cycles_allowed(s) == 3
    parallel.set_mode(s.db, "fixed", 4)
    assert up.cycles_allowed(s) == 2  # «максимум» still within the work mode's slots
    up.set_pace(s.db, "balanced")
    assert up.cycles_allowed(s) == 1
    for p in ("careful", "economy"):
        up.set_pace(s.db, p)
        parallel.set_mode(s.db, "fixed", 16)
        assert up.cycles_allowed(s) == 1
    assert up.writer_choice(s.db) == "free"  # «экономия»: the subscriptions are not spent
    up.set_pace(s.db, "careful")
    assert up.writer_choice(s.db) == up.agent_choice(s.db)  # «качество»: strong agents only, no daily limit
    up.set_pace(s.db, "plan")
    up.tick(s)
    assert not up.active_cycles(s.db)  # «только мой план»: an empty plan — nothing is thought up
    up.add_idea(s.db, "моё")
    up.tick(s)
    assert len(up.active_cycles(s.db)) == 1
    parallel.set_mode(s.db, "quiet")  # «только мои задачи» pauses «подряд» as well
    up.add_idea(s.db, "ещё")
    up.tick(s)
    st = up.continuous_status(s)
    assert len(up.active_cycles(s.db)) == 1 and "на паузе" in st["held"]
    try:
        up.set_pace(s.db, "turbo")
        raise AssertionError("no such pace")
    except ValueError:
        pass
