"""Every model gets a terminal in the isolated sandbox: the CLI agents (Claude Code, ChatGPT/Codex,
Antigravity) and the brains through the MCP server app/sandbox_mcp.py, the free models in chat through <run>."""
import asyncio
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import types
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from app import cli_agents as ca
from app import sandbox_mcp

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """The real sandbox server (sandbox/server.py) on a free port, its root in tmp_path/projects."""
    spec_ = importlib.util.spec_from_file_location("sandbox_server", ROOT / "sandbox" / "server.py")
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    root = tmp_path / "projects"
    root.mkdir()
    monkeypatch.setattr(mod, "ROOT", root.resolve())
    monkeypatch.setattr(mod, "TOKEN", "tok")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", root
    srv.shutdown()


def rpc(proc, msg):
    proc.stdin.write(json.dumps(msg) + "\n")
    proc.stdin.flush()
    return json.loads(proc.stdout.readline())


def test_mcp_server_runs_commands_in_the_project_folder(sandbox, tmp_path):
    url, root = sandbox
    term = ca.Terminal(root, url, "tok", tmp_path / "conf")
    (root / "p1").mkdir()
    (root / "p1" / "a.txt").write_text("hello")
    conf = term.config(root / "p1", 7)
    assert stat.S_IMODE(conf.stat().st_mode) == 0o600 and json.loads(conf.read_text())["cwd"] == "p1"
    assert term.sandbox_cwd(tmp_path / "elsewhere", 7) == "scratch/7"  # outside the projects: a scratch folder
    srv = ca.Terminal.server(conf)
    proc = subprocess.Popen([srv["command"], *srv["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                            env={"PATH": os.environ["PATH"]})
    try:
        init = rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {}}})
        assert init["result"]["capabilities"] == {"tools": {}}
        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
        tools = rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        assert [t["name"] for t in tools] == ["run"]
        res = rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "run", "arguments": {"command": "cat a.txt; echo made > b.txt"}}})["result"]
        assert not res["isError"] and "hello" in res["content"][0]["text"] and "exit code: 0" in res["content"][0]["text"]
        assert (root / "p1" / "b.txt").read_text().strip() == "made"  # the agent sees what the command made
        bad = rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                         "params": {"name": "run", "arguments": {"command": "python3 -c 'import sys; sys.exit(3)'"}}})
        assert bad["result"]["isError"] and "exit code: 3" in bad["result"]["content"][0]["text"]
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


def test_mcp_server_without_a_sandbox_says_so():
    text, failed = sandbox_mcp.run({"url": "http://127.0.0.1:9", "token": "x", "cwd": "p"}, "ls", 2)
    assert failed and "песочница недоступна" in text
    assert sandbox_mcp.handle({}, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert "error" in sandbox_mcp.handle({}, {"jsonrpc": "2.0", "id": 1, "method": "nope"})


def test_each_agent_is_told_about_its_terminal(db, tmp_path):
    term = ca.Terminal(tmp_path, "http://sandbox:8800", "tok", tmp_path / "conf")
    conf = term.config(tmp_path / "p", 1)
    claude = ca.ClaudeCodeAgent(db, "claude", True, reserve=None).command("x", tmp_path / "p", conf)
    tools = claude[claude.index("--allowedTools") + 1]
    assert "mcp__sandbox__run" in tools and "WebSearch" in tools and "Bash" not in tools.split(",")
    assert json.loads(claude[claude.index("--mcp-config") + 1])["mcpServers"]["sandbox"]["args"][-1] == str(conf)
    assert "Bash" in claude[claude.index("--disallowedTools") + 1]
    codex = ca.CodexAgent(db, "codex", True).command("x", tmp_path / "p", conf)
    assert any(a.startswith("mcp_servers.sandbox.command=") for a in codex)
    assert f"mcp_servers.sandbox.args={json.dumps(ca.Terminal.server(conf)['args'])}" in codex
    cop = ca.CopilotAgent(db, "copilot", True).command("x", tmp_path / "p", conf)
    assert cop[cop.index("--deny-tool") + 1] == "shell" and "--allow-all-tools" in cop  # its own shell is off
    srv = json.loads(cop[cop.index("--additional-mcp-config") + 1])["mcpServers"]["sandbox"]
    assert srv["type"] == "local" and srv["args"][-1] == str(conf) and srv["tools"] == ["*"]
    # without a sandbox nobody gets a terminal and the commands stay as before
    off = ca.Terminal(tmp_path, "", "", tmp_path / "conf")
    assert off.config(tmp_path / "p", 1) is None
    assert "--mcp-config" not in ca.ClaudeCodeAgent(db, "claude", True, reserve=None).command("x", tmp_path, None)


def test_antigravity_gets_the_terminal_in_the_project_and_it_is_removed(db, tmp_path):
    agy = ca.AntigravityAgent(db, "agy", True)
    p = tmp_path / "p"
    p.mkdir()
    agy.attach_terminal(p, tmp_path / "c.json")
    assert "sandbox" in json.loads((p / ".agents" / "mcp_config.json").read_text())["mcpServers"]
    agy.detach_terminal(p)
    assert not (p / ".agents").exists()  # the project is left as it was
    (p / ".agents").mkdir()
    own = {"mcpServers": {"mine": {"command": "x"}}}
    (p / ".agents" / "mcp_config.json").write_text(json.dumps(own))
    agy.attach_terminal(p, tmp_path / "c.json")
    assert set(json.loads((p / ".agents" / "mcp_config.json").read_text())["mcpServers"]) == {"mine", "sandbox"}
    agy.detach_terminal(p)
    assert json.loads((p / ".agents" / "mcp_config.json").read_text()) == own


@pytest.mark.asyncio
async def test_agent_run_passes_the_terminal_and_cleans_up(db, tmp_path):
    seen = tmp_path / "seen.json"
    fake = tmp_path / "fake-claude"
    fake.write_text(f"#!{sys.executable}\nimport json, sys, pathlib\n"
                    "a = sys.argv[1:]\nconf = json.loads(a[a.index('--mcp-config') + 1])['mcpServers']['sandbox']['args'][-1]\n"
                    f"pathlib.Path({str(seen)!r}).write_text(json.dumps({{'prompt': a[1], "
                    "'conf': json.loads(open(conf).read())}))\n"
                    "print(json.dumps({'result': 'готово'}))\n")
    fake.chmod(0o755)
    agent = ca.ClaudeCodeAgent(db, str(fake), True, reserve=types.SimpleNamespace(rest=lambda: None))
    agent.terminal = ca.Terminal(tmp_path / "projects", "http://sandbox:8800", "tok", tmp_path / "conf")
    work = tmp_path / "projects" / "upgrade-5"
    work.mkdir(parents=True)
    res = await agent.run("сделай", work, 5)
    assert res.ok and res.text == "готово"
    got = json.loads(seen.read_text())
    assert got["conf"]["cwd"] == "upgrade-5" and "терминал" in got["prompt"]
    assert not list((tmp_path / "conf").iterdir())  # the config with the sandbox token is gone


@pytest.mark.asyncio
async def test_free_models_in_chat_use_the_terminal(make_services):
    def responder(messages):
        last = messages[-1]["content"]
        if last.startswith("Вывод команды"):
            return "Получилось 42." if "42" in last else "не вижу"
        return "<run>python3 -c 'print(6*7)'</run>"
    s, _ = make_services([spec("p", "p", quality=9)], FakeLLM(responder=responder))
    ran = []

    async def run(cwd, cmd, timeout=120):
        ran.append((cwd, cmd))
        return {"code": 0, "stdout": "42\n", "stderr": ""}
    s.manager.sandbox = types.SimpleNamespace(enabled=True, run=run)
    q = s.tasks.create("сколько будет шесть на семь, посчитай точно", kind="chat", chat_id=OWNER)
    answer = await s.manager.handle_chat(s.tasks.get(q))
    assert answer.startswith("Получилось 42.") and ran == [(f"scratch/chat-{OWNER}", "python3 -c 'print(6*7)'")]
    assert "терминал" in " ".join(e["detail"] or "" for e in s.tasks.history(q))

    # a model that only ever asks for commands stops after a few rounds and never shows raw tags
    s.manager.sandbox = types.SimpleNamespace(enabled=True, run=run)
    ran.clear()

    def stubborn(messages):
        return "<run>echo again</run>"
    s2, _ = make_services([spec("p", "p", quality=9)], FakeLLM(responder=stubborn))
    s2.manager.sandbox = s.manager.sandbox
    q2 = s2.tasks.create("проверь", kind="chat", chat_id=OWNER)
    answer2 = await s2.manager.handle_chat(s2.tasks.get(q2))
    assert "<run>" not in answer2 and len(ran) == 3
    await asyncio.sleep(0)


def test_copilot_is_wired_as_a_spare_and_switchable(make_services, monkeypatch, tmp_path):
    s, _ = make_services([spec("p", "p")])
    # owner's order since 05.12: Claude → ChatGPT/Codex → Antigravity → Copilot
    assert ca.SUCCESSION == ("claude-code", "codex", "antigravity", "copilot") and s.copilot in s.upgrade.agents
    assert s.copilot.terminal is not None
    monkeypatch.setenv("COPILOT_GITHUB_TOKEN", "owner-own-token")
    assert s.copilot.env()["COPILOT_GITHUB_TOKEN"] == "owner-own-token"
    assert "COPILOT_GITHUB_TOKEN" not in ca.clean_env()  # the other agents never see it
    from app.web import service_command
    from app import upgrade as up
    reply, _ = service_command(s, OWNER, "copilot", "off", "web:test")
    assert "выключен" in reply and not s.db.get_setting("copilot_on", True)
    assert up.set_agent_choice(s.db, "github") == "copilot"


@pytest.mark.asyncio
async def test_next_agent_continues_after_a_limit(db, tmp_path):
    prompts = []

    class Fake(ca.CLIAgent):
        def __init__(self, name, ok, limited=False):
            super().__init__(db, name, True)
            self.name, self.ok, self.limited = name, ok, limited

        def allowed(self, task):
            return True

        async def run(self, prompt, cwd, task_id, timeout_s=1800):
            prompts.append((self.name, prompt))
            return ca.AgentResult(self.name, self.ok, "готово" if self.ok else "usage limit reached", self.limited)
    notes = []
    res, tried = await ca.delegate([Fake("claude-code", False, True), Fake("antigravity", True)], "сделай X",
                                   tmp_path, {"id": 1}, lambda *a: notes.append(a))
    assert res.ok and res.agent == "antigravity" and tried == ["claude-code", "antigravity"]
    assert "ПРОДОЛЖЕНИЕ" not in prompts[0][1]
    assert "ПРОДОЛЖЕНИЕ ЧУЖОЙ РАБОТЫ" in prompts[1][1] and "Claude Code (закончился лимит" in prompts[1][1]
    assert [n[2] for n in notes if n[1] == "handoff"] == ["→ claude-code: лимит", "→ antigravity: ok"]
    assert [n[1] for n in notes].count("agent_start") == 2  # the owner sees who works now


@pytest.mark.asyncio
async def test_owner_sees_the_agent_work_live(db, tmp_path, monkeypatch):
    """Every minute while an agent works: how long, which files it changed; and each terminal command it runs."""
    from app.tasks import TaskEngine
    tasks = TaskEngine(db)
    tid = tasks.create("x", kind="code")
    fake = tmp_path / "fake-agent"
    fake.write_text(f"#!{sys.executable}\nimport time, pathlib\ntime.sleep(0.3)\n"
                    "pathlib.Path('app.py').write_text('x')\ntime.sleep(0.5)\nprint('готово')\n")
    fake.chmod(0o755)
    agent = ca.CodexAgent(db, str(fake), True)
    agent.command = lambda prompt, cwd, term=None: [str(fake)]
    monkeypatch.setattr(ca.CLIAgent, "HEARTBEAT_S", 0.5)
    work = tmp_path / "w"
    work.mkdir()
    res = await agent.run("сделай", work, tid)
    assert res.ok
    steps = [e["detail"] for e in tasks.history(tid) if e["event"] == "agent_step"]
    assert steps and "codex работает" in steps[0] and "app.py" in " ".join(steps)


def test_terminal_commands_are_reported_to_bruce(monkeypatch):
    sent = []
    monkeypatch.setattr(sandbox_mcp, "run", lambda cfg, cmd, t=120: ("exit code: 0\nok", False))
    monkeypatch.setattr(sandbox_mcp, "report", lambda cfg, text: sent.append(text))
    cfg = {"url": "u", "token": "t", "cwd": "p", "bruce": {"url": "b", "token": "x"}, "task": 5, "agent": "copilot"}
    sandbox_mcp.handle(cfg, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "run", "arguments": {"command": "pytest -q"}}})
    assert sent == ["$ pytest -q → exit code: 0"]
