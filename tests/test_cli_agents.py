import json
import os
import stat
from pathlib import Path

from app.claude_reserve import ClaudeMode
from app.cli_agents import ClaudeCodeAgent, CodexAgent, clean_env

from .conftest import OWNER, FakeLLM, spec


def fake_cli(dir_: Path, name: str, body: str) -> str:
    p = dir_ / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return str(p)


def test_clean_env_hides_bot_secrets(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "x")
    monkeypatch.setenv("CODEX_HOME", "/h/.codex")
    env = clean_env()
    assert "TELEGRAM_BOT_TOKEN" not in env and env["CODEX_HOME"] == "/h/.codex"


def test_claude_switch_and_reserve(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    cli = fake_cli(tmp_path, "claude", "exit 0\n")
    a = ClaudeCodeAgent(s.db, cli, True, s.claude)
    s.claude.enabled, s.claude.cli_path = True, cli
    task = {"id": 1, "priority": 2}
    assert a.is_on() and not a.allowed(task)        # RESERVE: only urgent tasks
    a.set_on(True)
    assert s.claude.mode == ClaudeMode.UNRESTRICTED and a.allowed(task)
    a.set_on(False)
    assert s.claude.mode == ClaudeMode.OFF and not a.is_on()
    assert not s.claude.may_use(1, 0)                # OFF also stops the old fallback
    assert not ClaudeCodeAgent(s.db, cli, False, s.claude).available()  # not enabled in .env


async def test_code_task_uses_gpt_then_falls_back_to_claude_and_free_models_verify(make_services, tmp_path):
    seen = []

    def responder(messages):
        seen.append(messages[-1]["content"])
        if len(seen) == 1:
            return json.dumps({"tool": "read", "path": "main.py"})
        return json.dumps({"tool": "done", "summary": "Проверено."})

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    codex = fake_cli(tmp_path, "codex", 'echo "usage limit reached" >&2; exit 1\n')
    claude = fake_cli(tmp_path, "claude",
                      "printf 'print(42)\\n' > main.py\n"
                      'echo \'{"result":"Создал main.py"}\'\n')
    s.codex.path, s.codex.installed_enabled = codex, True
    s.claude_agent.path, s.claude_agent.installed_enabled = claude, True
    s.claude.enabled, s.claude.cli_path = True, claude
    s.claude_agent.set_on(True)

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("напиши скрипт", kind="code", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "Создал main.py" in seen[0] and "print(42)" in seen[1]
    assert "claude-code: написал код" in t["result"]
    events = [r["detail"] or "" for r in s.db.all("SELECT detail FROM task_events WHERE task_id=?", (tid,))]
    assert any("codex: лимит" in e for e in events) and any("claude-code: ok" in e for e in events)


async def test_gpt_off_skips_it(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    s.codex.path, s.codex.installed_enabled = fake_cli(tmp_path, "codex", "exit 0\n"), True
    assert s.codex.is_on()
    s.codex.set_on(False)
    assert not s.codex.is_on() and not s.codex.allowed({"id": 1, "priority": 0})
    assert isinstance(s.codex, CodexAgent)
    assert os.path.basename(s.codex.command("x", tmp_path)[0]) == "codex"


async def test_antigravity_edits_files_and_hands_over_on_limit(make_services, tmp_path):
    from app.cli_agents import AntigravityAgent, delegate
    s, _ = make_services([spec("p", "p")])
    agy = fake_cli(tmp_path, "agy", """
case "$*" in *"--mode accept-edits"*) ;; *) echo "wrong mode" >&2; exit 2;; esac
if [ -f LIMIT ]; then echo '{"status":"error","response":"Quota exhausted for this week"}'; exit 1; fi
echo "print('hi')" > main.py
echo 'progress line'
echo '{"conversation_id":"c1","status":"success","response":"Создал main.py","num_turns":3}'
""")
    a = AntigravityAgent(s.db, agy, True)
    root = tmp_path / "proj"
    root.mkdir()
    res = await a.run("сделай программу", root, 1)
    assert res.ok and res.text == "Создал main.py" and (root / "main.py").exists()

    (root / "LIMIT").write_text("")
    codex = CodexAgent(s.db, fake_cli(tmp_path, "codex", "echo done-by-codex\n"), True)
    tid = s.tasks.create("x", kind="code")
    got, tried = await delegate([a, codex], "x", root, {"id": tid, "priority": 2}, s.tasks.note)
    assert tried == ["antigravity", "codex"] and got.agent == "codex"
    a.set_on(False)
    assert not a.is_on()


async def test_antigravity_uses_its_own_persistent_home(make_services, tmp_path):
    from app.cli_agents import AntigravityAgent
    s, _ = make_services([spec("p", "p")])
    home = tmp_path / "agy-home"
    agy = fake_cli(tmp_path, "agy", 'echo "{\\"status\\":\\"success\\",\\"response\\":\\"$HOME\\"}"\n')
    root = tmp_path / "p"
    root.mkdir()
    res = await AntigravityAgent(s.db, agy, True, str(home)).run("x", root, 1)
    assert res.ok and res.text == str(home) and home.is_dir()


async def test_agy_brain_takes_heavy_calls_only_and_backs_off(make_services, tmp_path):
    from app.cli_agents import AgyBrain, AntigravityAgent
    s, llm = make_services([spec("p", "p")], FakeLLM(responder=lambda m: "от бесплатной"))
    agy = fake_cli(tmp_path, "agy", """
if [ -f "%s" ]; then echo '{"status":"error","response":"Quota exhausted"}'; exit 1; fi
echo '{"status":"success","response":"думал antigravity"}'
""" % (tmp_path / "LIMIT"))
    brain = AgyBrain(s.db, AntigravityAgent(s.db, agy, True), tmp_path / "brain", daily=2)
    brain.set_wanted(True)  # off by default since 05.12; these tests check how it works when on
    s.manager.heavy_brain = brain
    tid = s.tasks.create("x", kind="deep")
    task = s.tasks.get(tid)
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert await s.manager._ask(task, msgs, heavy=True, competency="reasoning", sensitive=False) == ("думал antigravity", "antigravity")
    assert (await s.manager._ask(task, msgs, competency="reasoning", sensitive=False))[0] == "от бесплатной"  # everyday calls stay on free models
    assert (await s.manager._ask(task, msgs, heavy=True, competency="reasoning", sensitive=True))[0] == "от бесплатной"
    assert brain.used_today() == 1

    (tmp_path / "LIMIT").write_text("")
    assert (await s.manager._ask(task, msgs, heavy=True, competency="reasoning", sensitive=False))[0] == "от бесплатной"
    (tmp_path / "LIMIT").unlink()
    assert not brain.active() and "отдыхает" in brain.status()  # 30 minutes of rest after a limit
    brain.set_wanted(True)  # /brain agy on resets the rest
    assert brain.used_today() == 2 and not brain.active()  # daily=2: the failed call counts too
    brain.daily = 3
    assert brain.active()
    await brain.ask(msgs, tid)
    assert brain.used_today() == 3 and not brain.active() and "исчерпан" in brain.status()


async def test_agy_brain_asks_again_without_tools_when_headless_agy_denied_its_shell(make_services, tmp_path):
    from app.cli_agents import AgyBrain, AntigravityAgent
    s, _ = make_services([spec("p", "p")])
    # first run: agy wanted a shell command, headless mode denied it, the answer is empty (seen on the live server)
    agy = fake_cli(tmp_path, "agy", """
case "$*" in *"команды и инструменты сейчас недоступны"*) echo '{"status":"SUCCESS","response":"{\\"title\\":\\"x\\"}"}';;
*) echo '{"status":"SUCCESS","response":"","denied_actions":[{"action":"command","display_name":"Bash"}]}';; esac
""")
    brain = AgyBrain(s.db, AntigravityAgent(s.db, agy, True), tmp_path / "brain", daily=5)
    brain.set_wanted(True)  # off by default since 05.12; these tests check how it works when on
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    assert await brain.ask(msgs, s.tasks.create("x", kind="deep")) == '{"title":"x"}'


def test_antigravity_headless_allows_only_brucess_terminal_server(db, tmp_path):
    from app.cli_agents import AntigravityAgent
    agy = AntigravityAgent(db, "agy", True)
    cmd = agy.command("x", tmp_path, tmp_path / "c.json")
    assert json.loads(cmd[cmd.index("--settings") + 1]) == {"permissions": {"allow": ["mcp(sandbox/*)"]}}
    assert "--settings" not in agy.command("x", tmp_path)  # no terminal: nothing is opened up
    assert "dangerously" not in " ".join(cmd)


async def test_antigravity_denied_without_an_answer_is_a_failure_so_the_next_agent_takes_over(make_services, tmp_path):
    from app.cli_agents import AntigravityAgent
    s, _ = make_services([spec("p", "p")])
    agy = fake_cli(tmp_path, "agy", """echo '{"status":"SUCCESS","response":"","denied_actions":[{"action":"mcp"}]}'\n""")
    root = tmp_path / "p"
    root.mkdir()
    res = await AntigravityAgent(s.db, agy, True).run("x", root, 1)
    assert not res.ok and "отклонён" in res.text


def test_codex_trusts_karas_own_terminal_only_when_the_cli_knows_how(tmp_path):
    """Codex 0.17x waits for a confirmation before MCP tools in an untrusted project — headless that never comes
    (the live self-improvement test, 05.12). With the terminal attached, --trust is added; an older Codex that
    does not know the flag is not given it; without a terminal nothing changes."""
    from app import cli_agents
    new, old = tmp_path / "codex-new", tmp_path / "codex-old"
    new.write_text("#!/bin/sh\necho '  --skip-git-repo-check'\necho '  --trust   Save trust for this project'\n")
    old.write_text("#!/bin/sh\necho '  --skip-git-repo-check'\n")
    for f in (new, old):
        f.chmod(0o755)
    term = tmp_path / "term.json"
    assert "--trust" in cli_agents.codex_terminal_args(term, str(new))
    assert 'mcp_servers.sandbox.default_tools_approval_mode="approve"' in cli_agents.codex_terminal_args(term, str(new))
    assert "--trust" not in cli_agents.codex_terminal_args(term, str(old))
    assert cli_agents.codex_terminal_args(None, str(new)) == []


async def test_agent_rests_until_its_stated_limit_resets(make_services, tmp_path):
    """Antigravity said «Resets in 151h» and was asked again every 30 minutes for days: now an agent that hits
    its plan limit rests until the reset it names (or 30 min when it names none), and the work goes on with
    the next agent meanwhile."""
    import time
    from app.cli_agents import AntigravityAgent, delegate, reset_after, rest_for
    assert reset_after("Individual quota reached. Resets in 151h47m55s.") == 151 * 3600 + 47 * 60 + 55
    assert reset_after("Rate limited, try again in 2h 5m") == 2 * 3600 + 5 * 60
    assert reset_after("retry after 90 seconds") == 90
    assert reset_after("Quota exhausted") is None and rest_for("Quota exhausted") == 30 * 60
    assert rest_for("Resets in 900h") == 8 * 86400  # capped
    s, _ = make_services([spec("p", "p")])
    agy = AntigravityAgent(s.db, fake_cli(tmp_path, "agy", """
echo 'AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 151h47m55s."}' >&2
exit 1
"""), True)
    root = tmp_path / "p"
    root.mkdir()
    task = {"id": s.tasks.create("x", kind="code"), "priority": 2}
    res = await agy.run("x", root, task["id"])
    assert res.limited and agy.resting() and agy.rest_until() > time.time() + 151 * 3600
    codex = CodexAgent(s.db, fake_cli(tmp_path, "codex", "echo done-by-codex\n"), True)
    got, tried = await delegate([agy, codex], "x", root, task, s.tasks.note)
    assert tried == ["codex"] and got.agent == "codex"  # Antigravity is not even asked while resting


def test_successor_skips_an_agent_resting_after_its_limit(db):
    """«Код пишет: …» must name who will actually write: not an agent resting until its plan limit resets."""
    from app.cli_agents import AntigravityAgent, successor
    agy, codex = AntigravityAgent(db, "sh", True), CodexAgent(db, "sh", True)
    assert successor([agy, codex])[0] == "codex"  # ChatGPT/Codex first since 05.12
    codex.rest("Resets in 2h")
    assert successor([agy, codex])[0] == "antigravity"


def test_agy_brain_is_off_by_default_and_skips_a_resting_antigravity(db, tmp_path):
    """Its weekly Google quota ran out in two days when thinking and coding shared it (05.12): by default ChatGPT
    thinks and Antigravity only writes code; switched on, it still leaves a resting Antigravity alone."""
    from app.cli_agents import AGY_BRAIN_DAILY, AgyBrain, AntigravityAgent
    agy = AntigravityAgent(db, "sh", True)
    brain = AgyBrain(db, agy, tmp_path / "b")
    assert not brain.wanted() and not brain.active() and AGY_BRAIN_DAILY == 10
    brain.set_wanted(True)
    assert brain.active()
    agy.rest("Resets in 151h")
    assert not brain.active()


def _claude_writes(s, tmp_path):
    claude = fake_cli(tmp_path, "claude", "printf 'print(42)\\n' > main.py\necho '{\"result\":\"Создал main.py\"}'\n")
    s.claude_agent.path, s.claude_agent.installed_enabled = claude, True
    s.claude.enabled, s.claude.cli_path = True, claude
    s.claude_agent.set_on(True)
    s.codex.installed_enabled = False


async def test_self_improvement_trusts_the_agent_no_free_model_pass(make_services, tmp_path):
    """Task #87 (05.12.2026): Codex had written the change, then the extra check by free models stalled on «нет
    доступной модели». A self-improvement child is checked by the parent's exam and review, so it ends here."""
    asked = []
    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=lambda m: asked.append(1) or "{}"))
    _claude_writes(s, tmp_path)
    tid = s.tasks.create("правка", kind="code", chat_id=OWNER)
    s.tasks.checkpoint(tid, {"quiet": True, "trust_agent": True, "prefer_agent": "claude-code"})
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "Создал main.py" in t["result"] and asked == []


async def test_no_free_model_after_the_agent_did_the_work_still_finishes(make_services, tmp_path):
    def down(messages):
        raise RuntimeError("503 service unavailable")
    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=down))
    _claude_writes(s, tmp_path)
    tid = s.tasks.create("напиши скрипт", kind="code", chat_id=OWNER)
    s.tasks.checkpoint(tid, {"quiet": True, "prefer_agent": "claude-code"})
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "проверка бесплатными моделями пропущена" in t["result"]


def test_codex_flags_are_asked_again_after_an_empty_answer(tmp_path):
    """Right after a restart `codex exec --help` answered nothing; that empty answer was cached for the whole run,
    --trust was never passed again and every terminal command waited for a confirmation (tasks #89, #91)."""
    from app import cli_agents
    flag = tmp_path / "started"
    cli = tmp_path / "codex-slow"
    cli.write_text(f"#!/bin/sh\nif [ -f {flag} ]; then echo '  --trust   Save trust'; else touch {flag}; fi\n")
    cli.chmod(0o755)
    assert not cli_agents.codex_has_flag(str(cli), "--trust")  # the first answer is empty
    assert cli_agents.codex_has_flag(str(cli), "--trust")      # asked again, not stuck


async def test_an_agent_that_changed_nothing_hands_the_job_to_the_next(make_services, tmp_path):
    """Tasks #89, #91: Codex could not run its tools, changed nothing and said so — and that counted as done.
    In self-improvement «done» without a changed file is a failure: the next agent takes the job."""
    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=lambda m: "{}"))
    _claude_writes(s, tmp_path)
    s.codex.path = fake_cli(tmp_path, "codex", "echo 'Не смог выполнить задачу: терминал недоступен'\n")
    s.codex.installed_enabled = True
    tid = s.tasks.create("правка", kind="code", chat_id=OWNER)
    s.tasks.checkpoint(tid, {"quiet": True, "trust_agent": True, "prefer_agent": "codex"})
    s.executor.start()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert t["result"].startswith("claude-code:") and "Создал main.py" in t["result"]
    events = [r["detail"] or "" for r in s.db.all("SELECT detail FROM task_events WHERE task_id=?", (tid,))]
    assert any("codex: ничего не изменил" in e for e in events)
