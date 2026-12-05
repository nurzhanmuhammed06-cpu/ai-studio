"""Upgrade control: the patch it makes applies with git, the exam, the full cycle, the canary and the stop."""
import asyncio
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from app import self_update as su
from app import upgrade as up
from app.upgrade import UpgradeControl, exam_counts, exam_ok, make_patch, patch_problems, snapshot

from .conftest import OWNER, FakeLLM, spec


def fake_src(root: Path) -> Path:
    (root / "app").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "app" / "calc.py").write_text('"""Calculator."""\ndef add(a, b):\n    return a + b\n')
    (root / "app" / "old.py").write_text("x = 1\n")
    (root / "app" / "nonl.py").write_text("y = 2")  # no newline at the end
    (root / "tests" / "test_calc.py").write_text("from app.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n")
    (root / "requirements-dev.txt").write_text("pytest\n")
    (root / "app" / "__pycache__").mkdir()
    (root / "app" / "__pycache__" / "calc.cpython-313.pyc").write_bytes(b"\x00\x01")
    return root


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


def test_patch_applies_with_git_and_reproduces_the_change(tmp_path):
    src = fake_src(tmp_path / "src")
    base, new = tmp_path / "base", tmp_path / "new"
    snapshot(src, base)
    snapshot(src, new)
    assert not (base / "app" / "__pycache__").exists()
    (new / "app" / "calc.py").write_text('"""Calculator."""\ndef add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n')
    (new / "app" / "old.py").unlink()
    (new / "app" / "nonl.py").write_text("y = 3")
    (new / "app" / "fresh.py").write_text("print('новый')\n")
    patch, changed = make_patch(base, new)
    assert changed == ["app/calc.py", "app/fresh.py", "app/nonl.py", "app/old.py"]
    repo = tmp_path / "repo"
    snapshot(src, repo)
    git(repo, "init", "-q")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    (tmp_path / "p.patch").write_text(patch)
    r = git(repo, "apply", "--index", str(tmp_path / "p.patch"))
    assert r.returncode == 0, r.stderr
    assert (repo / "app" / "calc.py").read_text() == (new / "app" / "calc.py").read_text()
    assert (repo / "app" / "nonl.py").read_text() == "y = 3" and not (repo / "app" / "old.py").exists()
    assert (repo / "app" / "fresh.py").read_text() == "print('новый')\n"
    assert make_patch(base, base) == ("", [])


def test_patch_problems_exam_and_settings(tmp_path, db):
    assert patch_problems("+++ b/a\n+key = 'gsk_" + "a" * 30 + "'\n", []) == ["в правке похоже на ключ или пароль"]
    assert patch_problems("+x = 'my-real-password'\n", ["my-real-password"])
    assert patch_problems("+x = 1\n-x = 2\n", []) == []
    out = "....F\n=== 2 failed, 140 passed, 3 skipped, 1 error in 99.1s ==="
    assert exam_counts(out) == {"passed": 140, "failed": 2, "errors": 1}
    assert exam_ok({"passed": 139, "failed": 0, "errors": 0}, {"passed": 141, "failed": 0, "errors": 0})
    assert not exam_ok({"passed": 139, "failed": 0, "errors": 0}, {"passed": 138, "failed": 0, "errors": 0})
    assert not exam_ok({"passed": 139, "failed": 0, "errors": 0}, {"passed": 141, "failed": 1, "errors": 0})
    d = tmp_path / "update"
    up.set_enabled(db, d, False)
    assert (d / "upgrade.off").exists() and not up.enabled(db)
    up.set_enabled(db, d, True)
    assert not (d / "upgrade.off").exists() and up.enabled(db)
    assert up.add_idea(db, "быстрее монтаж") == 1 and up.add_idea(db, "мемы") == 2
    up.drop_idea(db, "1")
    assert [i["text"] for i in up.ideas(db)] == ["мемы"]


class FakeSandbox:
    enabled = True

    def __init__(self, projects: Path):
        self.projects, self.calls = projects, []

    async def run(self, cwd, cmd, timeout=120):
        self.calls.append(cmd)
        root = self.projects / cwd
        assert (root / ".upgrade" / "exam.sh").exists()
        if "install" in cmd:
            return {"code": 0, "stdout": "deps ok", "stderr": ""}
        n = 5 + len(list((root / "tests").glob("test_*.py")))
        broken = "BROKEN" in (root / "app" / "calc.py").read_text()
        return {"code": 1 if broken else 0, "stdout": f"{'1 failed, ' if broken else ''}{n} passed in 1.0s",
                "stderr": ""}


async def wait(pred, n=400):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_full_cycle_exam_fix_review_deploy_and_canary(make_services, tmp_path, monkeypatch):
    monkeypatch.setattr(up, "DEPLOY_POLL_S", 0.1)
    src = fake_src(tmp_path / "src")

    def responder(messages):
        system = messages[0]["content"]
        if "upgrade control, отдел самоулучшения" in system:
            assert "## Задачи за 7 дн." in messages[1]["content"] and "app/calc.py" in messages[1]["content"]
            assert "ИЗ ПЛАНА ВЛАДЕЛЬЦА (пункт 1): умножение" in messages[1]["content"]
            assert "# Карта кода KARA" in messages[1]["content"]  # layer 1: the planner sees the whole system
            return json.dumps({"title": "Умножение в калькуляторе", "kind": "feature", "why": "просил владелец",
                               "plan": "добавить mul", "files": ["app/calc.py"], "test": "test_mul",
                               "risk": "low", "idea": "1", "next": ["деление в калькуляторе"]})
        if "строгий ревьюер изменений" in system:
            assert "def mul" in messages[1]["content"]
            return '{"verdict":"ship","notes":"аккуратно"}'
        return "{}"
    s, _ = make_services([spec("p", "p", comps=("reasoning", "coding", "writing"))], FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.05
    projects = s.settings.data_dir / "projects"
    sandbox = FakeSandbox(projects)
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, sandbox, projects, src_root=src, claude=s.claude)

    class FakeAgent:
        def __init__(self, name, on):
            self.name, self.on = name, on

        def is_on(self):
            return self.on
    ctl.agents = [FakeAgent("claude-code", True), FakeAgent("antigravity", True)]
    s.executor.handlers["upgrade"] = ctl.handle
    codes = []

    async def fake_code(task):  # the coding agent: first try breaks a test, the fix round repairs it
        cp = s.tasks.get(task["id"])["checkpoint"]
        root = projects / cp["project"]
        codes.append((cp["prefer_agent"], s.claude.is_approved(task["id"])))
        # layers 1–2: the map is in the work copy, the prompt names what to read in full (the file and its test)
        assert "app/calc.py" in (root / ".upgrade" / "CODEMAP.md").read_text()
        if len(codes) == 1:  # the first round; the fix round gets the exam result instead
            assert "- app/calc.py" in task["request"] and ".upgrade/CODEMAP.md" in task["request"]
        body = "BROKEN\n" if len(codes) == 1 else ""
        (root / "app" / "calc.py").write_text(f'"""Calculator."""\n{body}def add(a, b):\n    return a + b\n\n\n'
                                              "def mul(a, b):\n    return a * b\n")
        (root / "tests" / "test_mul.py").write_text("def test_mul():\n    pass\n")
        return "сделал"
    s.executor.handlers["code"] = fake_code
    d = su.update_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    up.add_idea(s.db, "умножение")
    s.db.set_setting("upgrade_enabled", True)
    assert up.tick(s) is None
    tid = s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")["id"]
    assert up.start_cycle(s) is None  # one cycle at a time

    async def host():  # the watchdog on the server: takes the request, "applies" the patch, reports
        # first the cycle takes the newest code from GitHub (sync), so it improves what is developed elsewhere
        assert await wait(lambda: (d / "request.json").exists(), n=600)
        req = json.loads((d / "request.json").read_text())
        assert "action" not in req and req["task"] == tid
        (d / "request.json").unlink()
        su._write_json(d / "result.json", {"id": "sync-1", "state": "done", "ok": True, "changed": False,
                                           "action": "update", "task": tid, "changes": []})
        assert await wait(lambda: (d / "request.json").exists(), n=600)
        req = json.loads((d / "request.json").read_text())
        assert req["action"] == "self" and req["task"] == tid and req["message"] == "Умножение в калькуляторе"
        patch = (d / req["patch"]).read_text()
        assert "+def mul(a, b):" in patch and "BROKEN" not in patch and "tests/test_mul.py" in patch
        # the change writes its own journal entry, which reaches git with it
        assert "+## " in patch and f"#{tid} · Умножение в калькуляторе" in patch and up.JOURNAL_FILE in patch
        (d / "request.json").unlink()
        su._write_json(d / "result.json", {"id": f"{int(time.time())}-1", "state": "done", "ok": True,
                                           "changed": True, "new": "bbbbbbb", "old": "aaaaaaa", "action": "self",
                                           "task": tid, "changes": [req["message"]]})
    s.executor.start()
    try:
        await host()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=600), s.tasks.get(tid)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "выкачено" in t["result"] and "Умножение" in t["result"]
    assert codes == [("claude-code", True), ("claude-code", True)]  # exam failed once → one fix round
    assert sum("exam.sh install" in c for c in sandbox.calls) == 1
    assert [i["text"] for i in up.ideas(s.db)] == ["деление в калькуляторе"]  # KARA's idea for later
    assert up.ideas(s.db)[0]["source"] == "bruce" and up.journal(s.db)[-1]["status"] == "deployed"
    assert up.item(s.db, 1)["status"] == "deployed" and up.item(s.db, 1)["task"] == tid
    assert not (projects / f"upgrade-{tid}").exists()
    assert "Самоулучшение выкачено" in su.format_result(su.read_result(d))

    # canary: tasks fail after the change → the host is asked to revert it
    can = s.db.get_setting("upgrade_canary")
    assert can["rev"] == "bbbbbbb"
    for i in range(5):
        x = s.tasks.create(f"t{i}", chat_id=OWNER)
        s.db.execute("UPDATE tasks SET status='failed', updated_at=? WHERE id=?", (time.time(), x))
    msg = up.tick(s, now=time.time() + up.CANARY_S + 1)
    assert msg and "откатываю" in msg
    req = json.loads((d / "request.json").read_text())
    assert req["action"] == "revert" and req["rev"] == "bbbbbbb"
    assert up.journal(s.db)[-1]["status"] == "reverted" and s.db.get_setting("upgrade_canary") is None
    assert up.item(s.db, 1)["status"] == "reverted"
    assert "Upgrade control: включён" in up.status_text(s.db, d)


def test_journal_file_tail_entry_and_failures_since_the_last_entry(db, tmp_path):
    """The journal in git: a deployed change records what it did; cycles that failed or were reverted since the
    previous entry are listed in the next one (a revert removes its own entry from git)."""
    up.log_entry(db, 5, "Сломанная идея", "reverted", "провалов 40% — откатываю")
    up.log_entry(db, 6, "Не прошло", "failed", "не прошло экзамен")
    prop = {"title": "Кэш моделей", "kind": "quality", "why": "медленно", "plan": "добавить кэш", "test": "test_cache"}
    cp = {"exam": {"passed": 12}, "baseline": {"passed": 11}, "agent": "copilot", "review": "ок"}
    e = up.journal_file_entry(db, 7, prop, cp, ["app/router.py", up.JOURNAL_FILE], since=0)
    assert e.startswith("## ") and "#7 · Кэш моделей (quality)" in e and "copilot" in e and "прошло 12" in e
    assert "#5" in e and "откачено" in e and "#6" in e and up.JOURNAL_FILE not in e.split("Файлы:")[1].split("\n")[0]
    assert "#5" not in up.journal_file_entry(db, 7, prop, cp, [], since=time.time() + 1)
    up.append_journal_file(tmp_path, e)
    up.append_journal_file(tmp_path, e)  # a retried stage does not write twice
    text = (tmp_path / up.JOURNAL_FILE).read_text()
    assert text.startswith("# Журнал самоулучшений") and text.count("#7 · Кэш") == 1
    up.append_journal_file(tmp_path, up.journal_file_entry(db, 8, {**prop, "title": "Второе"}, cp, [], since=0))
    tail = up.journal_tail(tmp_path)
    assert tail.startswith("## ") and "#7 · Кэш" in tail and tail.rstrip().endswith(tail.split("\n")[-1])
    assert "#8 · Второе" in up.journal_tail(tmp_path, limit=len(tail) - 10) and \
        "#7 · Кэш" not in up.journal_tail(tmp_path, limit=len(tail) - 10)
    assert "Журнал самоулучшений" in up.observe(db, tmp_path) and "#8 · Второе" in up.observe(db, tmp_path)


@pytest.mark.asyncio
async def test_nothing_to_improve_and_no_sandbox(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", comps=("reasoning",))],
                         FakeLLM(responder=lambda m: '{"title":"","why":"всё работает"}'))
    projects = s.settings.data_dir / "projects"
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, FakeSandbox(projects), projects,
                         src_root=fake_src(tmp_path / "src"))
    s.executor.handlers["upgrade"] = ctl.handle
    tid = up.start_cycle(s)
    s.executor.start()
    try:
        await s.executor.run_until_idle(20)
    finally:
        await s.executor.stop()
    assert "нечего улучшать" in s.tasks.get(tid)["result"]
    off = FakeSandbox(projects)
    off.enabled = False
    ctl2 = UpgradeControl(s.manager, s.tasks, s.settings, off, projects, src_root=tmp_path / "src")
    s.executor.handlers["upgrade"] = ctl2.handle
    tid2 = up.start_cycle(s)
    s.executor.start()
    try:
        await s.executor.run_until_idle(20)
    finally:
        await s.executor.stop()
    assert "SANDBOX_TOKEN" in s.tasks.get(tid2)["error"]


def test_claude_off_hands_its_work_to_the_next_strongest(tmp_path):
    from app.claude_reserve import ClaudeCodeReserve, ClaudeMode
    from app.cli_agents import ClaudeCodeAgent, successor
    from app.db import Database

    db = Database(tmp_path / "db.sqlite")
    reserve = ClaudeCodeReserve(db, "sh", True)
    claude = ClaudeCodeAgent(db, "sh", True, reserve)

    class Agent:
        def __init__(self, name, on):
            self.name, self.on = name, on

        def is_on(self):
            return self.on
    agy, cop, gpt = Agent("antigravity", True), Agent("copilot", True), Agent("codex", True)
    agents = [claude, agy, cop, gpt]
    reserve.set_mode(ClaudeMode.UNRESTRICTED)
    assert successor(agents) == ("claude-code", [])
    reserve.set_mode(ClaudeMode.OFF)  # /claude off: its limits are not touched, ChatGPT/Codex takes over (owner, 05.12)
    assert successor(agents) == ("codex", [])
    assert not reserve.may_use(1, 0)
    reserve.set_mode(ClaudeMode.UNRESTRICTED)
    reserve.rest()  # hit the plan's limit: rests, then comes back
    assert successor(agents) == ("codex", []) and not reserve.may_use(1, 0) and "отдыхает" in reserve.status()
    gpt.on = False
    assert successor(agents) == ("antigravity", [])  # Antigravity is the first spare
    agy.on = False
    assert successor(agents) == ("copilot", [])
    cop.on = False
    assert successor(agents) == ("free", ["claude-code", "codex", "antigravity", "copilot"])
    reserve.set_mode(ClaudeMode.BALANCED)  # switching on again clears the rest
    assert successor(agents) == ("claude-code", [])
    assert successor(agents, "free")[0] == "free" and successor(agents, "codex")[0] == "claude-code"


def test_plan_order_priority_time_and_outcomes(db):
    a = up.add_idea(db, "a")
    b = up.add_idea(db, "b", priority="high")
    c = up.add_idea(db, "c", not_before=time.time() + 3600)
    d = up.add_idea(db, "d")
    assert [i["n"] for i in up.ideas(db)] == [b, a, c, d]  # urgent first, then the owner's order
    assert up.next_item(db)["n"] == b and up.due_owner_item(db) is None
    up.reorder(db, [d, a, c])
    assert [i["n"] for i in up.ideas(db)] == [b, d, a, c]
    assert up.next_item(db, time.time() + 7200)["n"] == b and up.due_owner_item(db, time.time() + 7200)["n"] == c
    up.drop_idea(db, b)
    assert up.item(db, b)["status"] == "dismissed" and up.next_item(db)["n"] == d
    up.update_item(db, d, status="working", task=99)
    up.reconcile(db)  # task 99 does not exist: the cycle died → the item gets its outcome
    assert up.item(db, d)["status"] == "failed"
    assert up.add_bruce_ideas(db, ["x", "a", "y", "z", "w"]) == [d + 1, d + 2]  # at most 3 looked at, dupes skipped
    assert up.item(db, d + 1)["source"] == "bruce" and up.item(db, d + 1)["priority"] == "low"
    db.set_setting(up.PLAN_KEY, None)
    db.set_setting("upgrade_ideas", [{"n": 5, "text": "old", "source": "владелец", "at": 1}])
    assert up.ideas(db)[0]["text"] == "old"  # the older list moves into the plan


@pytest.mark.asyncio
async def test_bug_cycle_gets_the_report_and_baseline_failures_become_bugs(make_services, tmp_path):
    from app import bugs
    src = fake_src(tmp_path / "src")
    seen = []

    def responder(messages):
        if "upgrade control, отдел самоулучшения" in messages[0]["content"]:
            seen.append(messages[1]["content"])
            return json.dumps({"title": "Починить монтаж", "kind": "fix", "why": "падает", "plan": "x",
                               "files": ["app/calc.py"], "test": "t", "risk": "low", "idea": "1"})
        return "{}"
    s, _ = make_services([spec("p", "p", comps=("reasoning", "coding", "writing"))], FakeLLM(responder=responder))
    projects = s.settings.data_dir / "projects"

    class Box(FakeSandbox):
        async def run(self, cwd, cmd, timeout=120):
            r = await super().run(cwd, cmd, timeout)
            if "install" not in cmd:
                r["stdout"] = "FAILED tests/test_old.py::test_x - AssertionError\n1 failed, " + r["stdout"]
            return r
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, Box(projects), projects, src_root=src, claude=s.claude)
    s.executor.handlers["upgrade"] = ctl.handle

    async def no_code(task):
        raise up.PermanentError("агент не смог")
    s.executor.handlers["code"] = no_code
    s.db.set_setting("bugs_scanned_at", time.time())
    bid = bugs.record(s.db, "KeyError: 'clips'", trace='File "/srv/app/editor.py", line 9, in handle\n'
                                                       "KeyError: 'clips'", where="edit")
    _, tid = bugs.start_fix(s, bugs.get(s.db, bid))
    s.executor.start()
    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=400), s.tasks.get(tid)
    finally:
        await s.executor.stop()
    assert "ИСПРАВИТЬ ОШИБКУ" in seen[0] and "editor.py" in seen[0] and f"B{bid}" in seen[0]
    b = bugs.get(s.db, bid)
    assert b["status"] == "open" and b["attempts"] == 1  # the agent failed: it will be tried again later
    old = [x for x in bugs.all_(s.db) if x["source"] == "tests"]
    assert old and "test_old.py" in old[0]["title"]  # a test failing on the current code is a bug too


@pytest.mark.asyncio
async def test_sync_conflict_pauses_self_improvement(make_services, tmp_path, monkeypatch):
    monkeypatch.setattr(up, "DEPLOY_POLL_S", 0.05)
    s, _ = make_services([spec("p", "p", comps=("reasoning", "coding", "writing"))])
    projects = s.settings.data_dir / "projects"
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, FakeSandbox(projects), projects,
                         src_root=fake_src(tmp_path / "src"), claude=s.claude)
    s.executor.handlers["upgrade"] = ctl.handle
    s.executor.min_defer_s = 0.05
    d = su.update_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    s.db.set_setting("upgrade_enabled", True)
    tid = up.start_cycle(s)
    s.executor.start()
    try:
        assert await wait(lambda: (d / "request.json").exists())
        (d / "request.json").unlink()
        su._write_json(d / "result.json", {"id": "c-1", "state": "done", "ok": False, "changed": False,
                                           "action": "update", "task": tid, "conflict": True, "shared": True})
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()
    assert "слей самоулучшения KARA" in s.tasks.get(tid)["result"]
    assert up.blocked(s.db) and up.tick(s, now=time.time() + 30 * 86400) is None  # paused: no new cycles
    assert not s.db.one("SELECT id FROM tasks WHERE kind='upgrade' AND status='pending'")
    assert "На паузе" in up.status_text(s.db, d)


def test_snapshot_carries_pytest_ini_and_the_image_ships_every_source_part(tmp_path):
    # without pytest.ini the exam runs without asyncio_mode=auto: every async test fails on unchanged code
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    snap = tmp_path / "snap"
    snapshot(root, snap)
    assert (snap / "pytest.ini").is_file()
    if not (root / "Dockerfile").exists():  # the exam sandbox holds only the snapshot, not the Dockerfile
        return
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    for part in up.SRC_PARTS:
        assert part.split("/")[0] in dockerfile, f"{part} is copied into the snapshot but not into the image"


class JunitSandbox(FakeSandbox):
    """Writes pytest's junit file the way the real exam does: test_video fails in this sandbox — for lack of a
    browser on the current code, for lack of Kaggle when the change hands /video to the GPU (04.12)."""

    async def run(self, cwd, cmd, timeout=120):
        self.calls.append(cmd)
        root = self.projects / cwd
        if "install" in cmd:
            return {"code": 0, "stdout": "deps ok", "stderr": ""}
        calc = (root / "app" / "calc.py").read_text()
        video = "Видеокарта Kaggle не настроена" if "GPU_VIDEO" in calc else "в контейнере нет браузера"
        cases = [("tests.test_calc", "test_add", None), ("tests.test_video", "test_video", video)]
        cases += [(f"tests.{f.stem}", "test_new", None) for f in (root / "tests").glob("test_new*.py")]
        xml = "".join(f'<testcase classname="{c}" name="{n}">'
                      + (f'<failure message="AssertionError: {m}">trace</failure>' if m else "") + "</testcase>"
                      for c, n, m in cases)
        (root / ".upgrade" / "junit.xml").write_text(f'<testsuites><testsuite name="pytest">{xml}</testsuite></testsuites>')
        n_ok = sum(1 for *_, m in cases if not m)
        return {"code": 1, "stdout": f"1 failed, {n_ok} passed in 1.0s", "stderr": ""}


def _cycle(make_services, tmp_path, fake_code, review='{"verdict":"ship","notes":"ок"}'):
    src = fake_src(tmp_path / "src")
    (src / "tests" / "test_video.py").write_text("def test_video():\n    assert 1\n    assert 2\n")

    def responder(messages):
        system = messages[0]["content"]
        if "upgrade control, отдел самоулучшения" in system:
            return json.dumps({"title": "Видео на видеокарте", "kind": "feature", "why": "w", "plan": "p",
                               "files": ["app/calc.py"], "test": "t", "risk": "low"})
        if "строгий ревьюер изменений" in system:
            return review
        return "{}"
    s, _ = make_services([spec("p", "p", comps=("reasoning", "coding", "writing"))], FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.05
    projects = s.settings.data_dir / "projects"
    sandbox = JunitSandbox(projects)
    ctl = UpgradeControl(s.manager, s.tasks, s.settings, sandbox, projects, src_root=src, claude=s.claude)
    s.executor.handlers["upgrade"] = ctl.handle
    s.executor.handlers["code"] = lambda task: fake_code(s, projects / s.tasks.get(task["id"])["checkpoint"]["project"])
    s.db.set_setting("upgrade_sync", False)
    return s, sandbox


@pytest.mark.asyncio
async def test_exam_catches_a_test_that_fails_for_another_reason(make_services, tmp_path):
    """The 04.12 /video break: same numbers before and after, but the test now fails because of the change."""
    async def fake_code(s, root):
        (root / "app" / "calc.py").write_text("# GPU_VIDEO: /video goes to Kaggle\ndef add(a, b):\n    return a + b\n")
        return "сделал"
    s, sandbox = _cycle(make_services, tmp_path, fake_code)
    tid = up.start_cycle(s)
    s.executor.start()
    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] in ("completed", "failed"), n=600)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert "не прошло экзамен" in (t["result"] or "") and "по другой причине" in t["result"]
    fixes = [r for r in s.db.all("SELECT request FROM tasks WHERE kind='code' ORDER BY id")]
    assert len(fixes) == 1 + up.MAX_FIX_ROUNDS and "по другой причине" in fixes[1]["request"]
    assert any("tests/test_video.py::test_video" in c for c in sandbox.calls)  # the suspect was run again


@pytest.mark.asyncio
async def test_weakening_tests_needs_the_owners_yes(make_services, tmp_path):
    from app import approvals

    async def fake_code(s, root):
        (root / "app" / "calc.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return a * b\n")
        (root / "tests" / "test_video.py").write_text("def test_video():\n    assert 1\n")   # one assert less
        (root / "tests" / "test_new_mul.py").write_text("def test_new():\n    assert 1\n")
        return "сделал"
    s, _ = _cycle(make_services, tmp_path, fake_code)
    tid = up.start_cycle(s)
    s.executor.start()
    try:
        assert await wait(lambda: (s.tasks.get(tid)["checkpoint"] or {}).get("approval"), n=600), s.tasks.get(tid)
        q = s.tasks.get(tid)["checkpoint"]["approval"]
        assert "ослабляет тесты" in q["question"] and "test_video меньше проверок" in q["question"]
        approvals.decide(s.tasks, tid, q["key"], yes=False)
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=600)
    finally:
        await s.executor.stop()
    assert "отклонено" in s.tasks.get(tid)["result"] and "владелец не разрешил" in s.tasks.get(tid)["result"]


@pytest.mark.asyncio
async def test_synthetic_canary_when_there_are_too_few_own_tasks(make_services):
    """Plan 2.5: a personal bot often has fewer than 4 tasks in the watch, so the share of failures says nothing.
    Then the live self-checks run again; one that passed before the deploy and fails now → revert."""
    s, _ = make_services([spec("p", "p", comps=("reasoning",))])
    d = su.update_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    results = {"now": ["веб и интерфейс"]}

    async def fake_probe():
        return results["now"]
    s.upgrade.probe = fake_probe
    t0 = time.time()

    def arm(base):
        s.db.set_setting("upgrade_canary", {"task": 1, "title": "Правка веба", "rev": "ccc", "since": t0,
                                            "base_rate": 0.0, "base_n": 0, "len": 60, "base_probe": base})
    # before the watch is over: nothing runs
    arm([])
    assert await up.canary_probe(s, now=t0 + 10) is False and up.tick(s, now=t0 + 10) is None
    # watch over, one own task only: tick waits for the probe instead of deciding by one task
    x = s.tasks.create("t", chat_id=OWNER)
    s.db.execute("UPDATE tasks SET status='completed', updated_at=? WHERE id=?", (t0 + 5, x))
    assert up.tick(s, now=t0 + 61) is None and s.db.get_setting("upgrade_canary") is not None
    assert await up.canary_probe(s, now=t0 + 61) is True
    assert await up.canary_probe(s, now=t0 + 62) is False  # once
    msg = up.tick(s, now=t0 + 62)
    assert msg and "откатываю" in msg and "веб и интерфейс" in msg
    assert json.loads((d / "request.json").read_text())["rev"] == "ccc"
    (d / "request.json").unlink()
    # a check that was already failing before the change is not the change's fault
    arm(["веб и интерфейс"])
    assert await up.canary_probe(s, now=t0 + 61) is True
    assert up.tick(s, now=t0 + 62) is None and not (d / "request.json").exists()
    assert up.journal(s.db)[-1]["status"] == "kept"
    # the probe itself crashes: no verdict from it, the change stays
    async def broken():
        raise RuntimeError("нет сети")
    s.upgrade.probe = broken
    arm([])
    assert await up.canary_probe(s, now=t0 + 61) is True
    assert up.tick(s, now=t0 + 62) is None and not (d / "request.json").exists()
    # no baseline (old canary records, or the probe failed before the deploy): judged by tasks as before
    arm(None)
    assert await up.canary_probe(s, now=t0 + 61) is False
    assert up.tick(s, now=t0 + 62) is None and up.journal(s.db)[-1]["status"] == "kept"
    # enough own tasks: the share of failures decides, the probe is not needed
    s.upgrade.probe = fake_probe
    arm([])
    for i in range(4):
        y = s.tasks.create(f"u{i}", chat_id=OWNER)
        s.db.execute("UPDATE tasks SET status='completed', updated_at=? WHERE id=?", (t0 + 6, y))
    assert await up.canary_probe(s, now=t0 + 61) is False
    assert up.tick(s, now=t0 + 62) is None and up.journal(s.db)[-1]["status"] == "kept"


@pytest.mark.asyncio
async def test_probe_runs_only_the_code_checks(make_services, monkeypatch):
    from app import selftest
    s, _ = make_services([spec("p", "p", comps=("reasoning",))])
    seen = {}

    async def fake_run(_s, skip=()):
        seen["skip"] = skip
        return [("fail", "модели", "x"), ("ok", "база данных", ""), ("warn", "песочница", "")]
    monkeypatch.setattr(selftest, "run", fake_run)
    assert await up.probe(s) == ["модели"]
    assert "рабочие" in seen["skip"] and "диск и память" in seen["skip"] and "модели" not in seen["skip"]


def test_agent_budget_keeps_the_quota_for_the_owner(make_services):
    """Plan 6.2: self-improvement spends at most N coding-agent runs a day; then the planned cycle waits (it is
    not refused), while the owner's own request to improve still starts."""
    from app import monitor
    from app.tasks import Status
    s, _ = make_services([spec("p", "p", comps=("reasoning",))])
    d = su.update_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    s.db.set_setting("upgrade_enabled", True)
    s.db.set_setting("upgrade_agent_daily", 3)
    cyc = s.tasks.create("цикл", kind="upgrade")
    s.tasks.set_status(cyc, Status.COMPLETED)
    step = s.tasks.create("шаг", kind="code", parent_id=cyc)
    own = s.tasks.create("игра", kind="deep")
    for tid in (cyc, step, cyc):
        monitor.record(s.db, model="antigravity", source="agent", task_id=tid, prompt="x", output="ok")
    monitor.record(s.db, model="antigravity", source="agent", task_id=own, prompt="x", output="ok")
    assert up.agent_runs(s.db) == (3, 1) and up.budget_spent(s.db)
    assert "3 из 3" in up.status_text(s.db, d) and "исчерпан" in up.status_text(s.db, d)
    assert up.tick(s) is None
    assert s.db.one("SELECT COUNT(*) AS n FROM tasks WHERE kind='upgrade' AND status='pending'")["n"] == 0  # waits
    assert up.tick(s, now=time.time() + 2 * 86400) is None  # a new day: the budget is back
    assert s.db.one("SELECT COUNT(*) AS n FROM tasks WHERE kind='upgrade' AND status='pending'")["n"] == 1


def test_size_limits():
    """Plan 3.3: no hard ceiling at 4000 lines any more — a big change asks the owner; only a giant is refused."""
    big = "".join(f"+x{i} = {i}\n" for i in range(up.MAX_PATCH_LINES + 10))
    assert patch_problems(big, []) == [] and up.patch_lines(big) > up.MAX_PATCH_LINES
    giant = "".join(f"+x{i} = {i}\n" for i in range(up.HARD_PATCH_LINES + 1))
    assert "слишком большая" in patch_problems(giant, [])[0]


@pytest.mark.asyncio
async def test_a_very_big_change_needs_the_owners_yes(make_services, tmp_path, monkeypatch):
    from app import approvals
    monkeypatch.setattr(up, "MAX_PATCH_LINES", 5)

    async def fake_code(s, root):
        (root / "app" / "calc.py").write_text("def add(a, b):\n    return a + b\n" +
                                              "".join(f"\n\ndef f{i}():\n    return {i}\n" for i in range(5)))
        return "сделал"
    s, _ = _cycle(make_services, tmp_path, fake_code)
    tid = up.start_cycle(s)
    s.executor.start()
    try:
        assert await wait(lambda: (s.tasks.get(tid)["checkpoint"] or {}).get("approval"), n=600), s.tasks.get(tid)
        q = s.tasks.get(tid)["checkpoint"]["approval"]
        assert "очень большая" in q["question"] and "app/calc.py" in q["question"]
        approvals.decide(s.tasks, tid, q["key"], yes=False)
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed", n=600)
    finally:
        await s.executor.stop()
    assert "владелец не разрешил" in s.tasks.get(tid)["result"]


@pytest.mark.asyncio
async def test_a_bug_fix_without_a_regression_test_goes_back_to_the_agent(make_services, tmp_path):
    """Plan 4.4: bug control's fix must come with a test that catches the bug; without one the agent gets
    another round, and the fix is not shipped until it has it."""
    from app import bugs
    rounds = {"n": 0}

    async def fake_code(s, root):
        rounds["n"] += 1
        (root / "app" / "calc.py").write_text("def add(a, b):\n    return a + b  # fixed\n")
        if rounds["n"] >= 2:
            (root / "tests" / "test_add_regress.py").write_text(
                "from app.calc import add\n\ndef test_add_negative():\n    assert add(-1, 1) == 0\n")
        return "сделал"
    s, sandbox = _cycle(make_services, tmp_path, fake_code)
    bid = bugs.record(s.db, "TypeError in add", where="calc")
    n = bugs.queue_fix(s.db, bugs.get(s.db, bid))
    tid = up.start_cycle(s, item_n=n)
    s.executor.start()
    try:
        assert await wait(lambda: rounds["n"] >= 2, n=600), s.tasks.get(tid)
        fix_req = s.db.all("SELECT request FROM tasks WHERE kind='code' ORDER BY id")[1]["request"]
        assert "НЕТ РЕГРЕССИОННОГО ТЕСТА" in fix_req
    finally:
        await s.executor.stop()


def test_exam_venv_rebuilds_itself_when_broken(tmp_path):
    """A pip install cut short left the shared exam venv half-built, and every later exam failed on import
    (found by the live self-improvement test on 05.12). `exam.sh install` now checks the venv and rebuilds it."""
    import os
    import subprocess
    from app.upgrade import EXAM_SH
    work = tmp_path / "w"
    (work / ".upgrade").mkdir(parents=True)
    (work / ".upgrade" / "exam.sh").write_text(EXAM_SH)
    (work / "requirements.txt").write_text("aiogram\n")
    (work / "requirements-dev.txt").write_text("-r requirements.txt\npytest\n")
    venv, stub = tmp_path / "venv", tmp_path / "stub"
    stub.mkdir()
    log = tmp_path / "log"
    # a fake `python -m venv V`: makes a venv whose python imports fine only when IMPORT_OK exists
    (stub / "python").write_text(f"""#!/bin/sh
echo venv >> {log}; mkdir -p "$3/bin"
printf '#!/bin/sh\\n[ -e {tmp_path}/IMPORT_OK ]\\n' > "$3/bin/python"
printf '#!/bin/sh\\necho pip >> {log}\\n' > "$3/bin/pip"; chmod +x "$3/bin/python" "$3/bin/pip"
""")
    (stub / "python").chmod(0o755)
    env = {**os.environ, "UPGRADE_VENV": str(venv), "PATH": f"{stub}:{os.environ['PATH']}"}

    def install():
        return subprocess.run(["bash", ".upgrade/exam.sh", "install"], cwd=work, env=env, capture_output=True,
                              text=True)
    r = install()  # the install finishes but the imports fail: no half-built venv is left behind
    assert r.returncode == 3 and "broken" in r.stdout and not venv.exists()
    (tmp_path / "IMPORT_OK").touch()
    r = install()
    assert r.returncode == 0 and "fresh" in r.stdout and (venv / ".req").is_file()
    log.write_text("")
    assert "deps ok" in install().stdout and log.read_text() == ""  # healthy: nothing reinstalled
    (tmp_path / "IMPORT_OK").unlink()  # it breaks later (e.g. a cut-off upgrade of a package)
    r = install()
    assert "venv" in log.read_text()  # rebuilt, not trusted
    (tmp_path / "IMPORT_OK").touch()
    (work / "requirements.txt").write_text("aiogram\nnewdep\n")  # requirements changed → rebuilt too
    log.write_text("")
    assert install().returncode == 0 and "pip" in log.read_text()


def test_with_an_empty_plan_kara_thinks_up_an_improvement_every_6_hours(make_services):
    """The owner (05.12.2026): when the plan is empty, every 6 hours KARA comes up with an improvement himself."""
    s, _ = make_services([spec("p", "p")])
    s.db.set_setting("upgrade_enabled", True)
    assert up.every_h(s.db) == 6 and up.ideas(s.db) == []
    now = time.time()
    s.db.set_setting("upgrade_last_start", now - 5 * 3600)
    assert up.tick(s, now=now) is None and not s.db.one("SELECT id FROM tasks WHERE kind='upgrade'")
    s.db.set_setting("upgrade_last_start", now - 6 * 3600 - 1)
    up.tick(s, now=now)
    t = s.db.one("SELECT id, checkpoint FROM tasks WHERE kind='upgrade'")
    assert t and '"asked": false' in t["checkpoint"]  # KARA's own choice, not the owner's request


def test_a_series_runs_back_to_back_and_stops_when_the_improvements_go_bad(db):
    """The owner (06.12.2026): «пусть делает эти задачи подряд и не ждёт, пусть перестанет, если улучшения станут
    некачественными». A series item starts without the schedule; two misses in a row (or a rollback) pause the rest."""
    from app import upgrade as up
    ns = up.add_series(db, ["задача A", "задача B", "задача C", "задача D"])
    assert up.due_owner_item(db)["n"] == ns[0]  # starts at once, without the 6-hour wait

    def run(n, tid, status):
        up.update_item(db, n, status="working", task=tid)
        up.finish_item(db, tid, status, "итог")
    run(ns[0], 501, "deployed")
    run(ns[0], 501, "kept")  # the watch passed
    run(ns[1], 502, "failed")
    assert up.item(db, ns[2])["status"] == "queued"  # one miss is no verdict
    run(ns[2], 503, "rejected")
    assert up.item(db, ns[3])["status"] == "paused" and not up.item(db, ns[3])["now"]
    assert up.due_owner_item(db) is None
    stop = db.get_setting(up.SERIES_STOP_KEY)
    assert "2 улучшения подряд" in stop and "задача B" in stop

    ns = up.add_series(db, ["задача E", "задача F"])
    assert db.get_setting(up.SERIES_STOP_KEY) is None
    run(ns[0], 504, "deployed")
    run(ns[0], 504, "reverted")  # one rollback is enough
    assert up.item(db, ns[1])["status"] == "paused" and "откачена" in db.get_setting(up.SERIES_STOP_KEY)
