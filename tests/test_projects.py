import json
import zipfile
from pathlib import Path

import pytest

from app.manager import classify
from app.projects import check_file, parse_project_plan, safe_path, strip_fences
from tests.conftest import OWNER, FakeLLM, spec




def test_safe_path_blocks_escape():
    assert safe_path("./src/game.js") == "src/game.js"
    assert safe_path("../etc/passwd") is None
    assert safe_path("/abs") is None
    assert safe_path("a\\b.js") == "a/b.js"


def test_plan_parsing_adds_readme_and_dedupes():
    p = parse_project_plan('bla {"name":"My Game!","engine":"html5","files":['
                           '{"path":"index.html","purpose":"x"},{"path":"index.html","purpose":"y"},'
                           '{"path":"../x","purpose":"bad"}]}')
    assert p["name"] == "My-Game" and [f["path"] for f in p["files"]] == ["index.html", "README.md"]


def test_strip_fences_and_checks(tmp_path):
    assert strip_fences("```js\nlet a = 1;\n```") == "let a = 1;\n"
    good, bad = tmp_path / "a.js", tmp_path / "b.py"
    good.write_text("let a = 1;\n")
    bad.write_text("def f(:\n")
    assert check_file(good) is None
    assert "SyntaxError" in check_file(bad)


def test_classify_project_prefix():
    assert classify("!project змейка") == ("project", "змейка")
    assert classify("!игра змейка")[0] == "project"


async def test_project_builds_fixes_and_zips_without_claude(make_services):
    calls = {"main.js": 0}

    def responder(messages):
        sys, user = messages[0]["content"], messages[-1]["content"]
        if "Спроектируй" in sys:
            return json.dumps({"name": "snake", "engine": "html5", "summary": "Змейка", "run": "открыть index.html",
                               "files": [{"path": "index.html", "purpose": "страница"},
                                         {"path": "main.js", "purpose": "логика"}]})
        if "дорабатываешь" in sys:
            return json.dumps({"summary": "добавлю счёт", "change": [{"path": "main.js", "what": "счёт"}],
                               "add": [{"path": "score.js", "purpose": "счёт"}]})
        if "Напиши файл main.js" in user:
            calls["main.js"] += 1
            return "function (" if calls["main.js"] == 1 else "```js\nconst score = 0;\n```"
        if "Напиши файл index.html" in user:
            return "<html><script src='main.js'></script></html>"
        return "# README" if "README" in user else "let x = 1;"

    s, fake = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    s.claude.may_use = lambda *a, **k: (_ for _ in ()).throw(AssertionError("Claude must not be used"))
    sent = []

    async def notify(task):
        sent.append(task)
    s.executor.notify = notify
    tid = s.tasks.create("сделай змейку", kind="project", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()

    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    root = s.projects.dir_for(tid)
    assert (root / "main.js").read_text() == "const score = 0;\n"  # syntax error was fixed
    assert sorted(t["checkpoint"]["done"]) == ["README.md", "index.html", "main.js"]
    with zipfile.ZipFile(t["checkpoint"]["zip"]) as z:
        assert sorted(z.namelist()) == ["README.md", "index.html", "main.js"]
    assert "/project_edit" in t["result"]

    eid = s.tasks.create("добавь счёт", kind="project_edit", chat_id=OWNER)
    s.tasks.checkpoint(eid, {"project": tid})
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    e = s.tasks.get(eid)
    assert e["status"] == "completed", e["error"]
    assert (root / "score.js").exists() and Path(e["checkpoint"]["zip"]).exists()
    assert "score.js" in s.tasks.get(tid)["checkpoint"]["plan"]["files"][-1]["path"]


async def test_project_resumes_from_checkpoint(make_services):
    seen = []

    def responder(messages):
        user = messages[-1]["content"]
        seen.append(user.splitlines()[-1])
        return "let y = 2;"

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    tid = s.tasks.create("игра", kind="project", chat_id=OWNER)
    plan = {"name": "g", "engine": "html5", "summary": "", "run": "",
            "files": [{"path": "a.js", "purpose": "a"}, {"path": "b.js", "purpose": "b"}]}
    s.tasks.checkpoint(tid, {"plan": plan, "done": ["a.js"]})
    (s.projects.dir_for(tid)).mkdir(parents=True)
    (s.projects.dir_for(tid) / "a.js").write_text("let a = 1;\n")

    async def notify(task):
        pass
    s.executor.notify = notify
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert s.tasks.get(tid)["status"] == "completed"
    assert seen[0] == "Напиши файл b.js — b" and not any(x.startswith("Напиши файл a.js") for x in seen)


async def test_critic_finds_bug_and_file_is_fixed(make_services):
    import json as _json
    from app.critic import CRITIC_PROMPT, parse_review
    calls = []

    def responder(messages):
        if messages[0]["content"] == CRITIC_PROMPT:
            calls.append("review")
            return _json.dumps({"score": 5, "verdict": "прыжок не работает",
                                "fixes": [{"path": "a.js", "what": "добавь прыжок"}, {"path": "x.js", "what": "?"}]})
        last = messages[-1]["content"]
        calls.append("fix" if "Ревьюер нашёл" in last else "write")
        return "let jump = true;" if "Ревьюер нашёл" in last else "let a = 1;"

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    tid = s.tasks.create("игра с прыжком", kind="project", chat_id=OWNER)
    plan = {"name": "g", "engine": "html5", "summary": "", "run": "", "files": [{"path": "a.js", "purpose": "a"}]}
    s.tasks.checkpoint(tid, {"plan": plan, "done": []})

    async def notify(task):
        pass
    s.executor.notify = notify
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert calls == ["write", "review", "fix"]
    assert (s.projects.dir_for(tid) / "a.js").read_text().strip() == "let jump = true;"
    assert "5/10" in t["result"] and "исправлено по замечаниям: a.js" in t["result"]
    assert parse_review("нет json") == {"score": 10, "verdict": "", "fixes": []}


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def test_import_unity_and_construct(make_services, tmp_path):
    s, _ = make_services([spec("p", "p", quality=8)])
    c3p = tmp_path / "inner.c3p"
    _zip(c3p, {"project.c3proj": "{}", "eventSheets/Main.json": '{"events": []}'})
    unity = _zip(tmp_path / "DungeonGame.zip", {
        "Assets/Scripts/Player.cs": "class Player {}", "Assets/Scripts/Player.cs.meta": "guid",
        "ProjectSettings/ProjectVersion.txt": "6000", "../evil.txt": "x", "Library/cache.json": "{}"})
    tid = s.tasks.create("imp", kind="project")
    plan = s.projects.import_zip(unity, tid)
    paths = [f["path"] for f in plan["files"]]
    assert plan["engine"] == "unity" and "Assets/Scripts/Player.cs" in paths
    assert not any("evil" in p or p.startswith("Library") or p.endswith(".meta") for p in paths)
    assert not (s.projects.dir_for(tid).parent / "evil.txt").exists()

    c3 = _zip(tmp_path / "construct-game.zip", {"game.c3p": c3p.read_bytes()})
    tid2 = s.tasks.create("imp", kind="project")
    plan2 = s.projects.import_zip(c3, tid2)
    assert plan2["engine"] == "construct3"
    assert "game/eventSheets/Main.json" in [f["path"] for f in plan2["files"]]


async def test_a_strong_agent_builds_a_site_in_its_own_way_first(make_services):
    """The owner (05.12.2026): «если модели умеют создавать приложения, игры, сайты лучше — пусть используют свои
    методы». A site goes to an agent (Codex, Antigravity…) first; KARA does not rewrite its files, only checks."""
    from app.cli_agents import AgentResult

    def responder(messages):
        if "Спроектируй" in messages[0]["content"]:
            return json.dumps({"name": "site", "engine": "html5", "summary": "Сайт", "run": "открыть index.html",
                               "files": [{"path": "index.html", "purpose": "страница"}]})
        raise AssertionError("the free models must not write the files: " + messages[-1]["content"][:80])

    class Agent:
        name = "codex"

        def __init__(self):
            self.prompts = []

        def allowed(self, task):
            return True

        async def run(self, prompt, cwd, task_id, timeout_s):
            self.prompts.append(prompt)
            (cwd / "index.html").write_text("<html><body>Кофейня</body></html>")
            (cwd / "style.css").write_text("body{color:#333}")
            return AgentResult("codex", True, "Сделал сайт кофейни: index.html и style.css")

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    agent = Agent()
    s.projects.agents = [agent]
    tid = s.tasks.create("сделай сайт кофейни", kind="project", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "своими методами" in t["result"] and "codex" in t["result"]
    assert "сайт кофейни" in agent.prompts[0] and "index.html" in agent.prompts[0]  # KARA's draft as a hint
    assert {f["path"] for f in t["checkpoint"]["plan"]["files"]} == {"index.html", "style.css"}
    with zipfile.ZipFile(t["checkpoint"]["zip"]) as z:
        assert sorted(z.namelist()) == ["index.html", "style.css"]

    eid = s.tasks.create("сделай фон тёмным", kind="project_edit", chat_id=OWNER)
    s.tasks.checkpoint(eid, {"project": tid})
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    e = s.tasks.get(eid)
    assert e["status"] == "completed", e["error"]
    assert "своими методами" in e["result"] and len(agent.prompts) == 2
