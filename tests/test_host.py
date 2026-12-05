"""KARA's hands on the server: the owner's keys into .env after «Да», the coding agents' tools (server, Windows,
GPU, live chat), and questions shown in Telegram and the web app that disappear from both once answered."""
import asyncio
import datetime as dt
import json
import socket
import types

from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import Chat, Message

from app import approvals, host, sandbox_mcp, web
from app.agent_tools import AgentTools, agent_conv
from app.bot import build_dispatcher, notify_owner

from .conftest import OWNER, spec
from .test_approvals import callback
from .test_bot import RecordingBot, update

KEY = "gsk_SuperSecretValue123456"


class MsgBot(RecordingBot):
    """Returns real messages (with ids) and records deletions."""

    def __init__(self):
        super().__init__()
        self.deleted: list[tuple[int, int]] = []
        self.n = 100

    async def __call__(self, method, request_timeout=None):
        if isinstance(method, DeleteMessage):
            self.deleted.append((method.chat_id, method.message_id))
            return True
        if isinstance(method, SendMessage):
            self.sent.append(method.text)
            self.n += 1
            return Message(message_id=self.n, date=dt.datetime.now(), text=method.text,
                           chat=Chat(id=method.chat_id, type="private"))
        return True


def dump(db) -> str:
    rows = []
    for t in ("tasks", "task_events", "web_messages", "settings", "audit_log"):
        try:
            rows += [json.dumps(dict(r), ensure_ascii=False, default=str) for r in db.all(f"SELECT * FROM {t}")]
        except Exception:  # noqa: BLE001 — a table this build does not have
            pass
    return "\n".join(rows)


def test_looking_masking_and_key_lines(make_services):
    s, _ = make_services([spec("p", "p")])
    assert host.is_look("docker compose logs --tail 50 studio") and host.is_look("df -h")
    assert not host.is_look("docker compose restart studio") and not host.is_look("cat .env")
    assert not host.is_look("ls; rm -rf /") and not host.is_look("tail -f x | sh")
    out = host.mask(s, f"TOKEN=abc\nGROQ_API_KEY={KEY}\nbot {s.settings.telegram_bot_token}")
    assert KEY not in out and s.settings.telegram_bot_token not in out and "GROQ_API_KEY=•••" in out
    assert host.parse_env(f"/setenv GROQ_API_KEY {KEY}") == ("GROQ_API_KEY", KEY)
    assert host.parse_env(f"GROQ_API_KEY={KEY}") == ("GROQ_API_KEY", KEY)
    assert host.parse_env("привет, как дела?") is None and host.parse_env("X=1") is None


async def test_owner_key_goes_to_env_only_after_yes_and_never_into_history(make_services):
    s, _ = make_services([spec("p", "p")])
    d = host.host_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    bot, dp = MsgBot(), build_dispatcher(s)
    await dp.feed_update(bot, update(f"GROQ_API_KEY={KEY}", OWNER, 5))
    assert (OWNER, 5) in bot.deleted  # the message with the key is gone from the chat
    t = [t for t in s.tasks.list() if t["kind"] == "setenv"][0]
    s.executor.notify = lambda task: notify_owner(bot, s, task)
    s.bot = bot
    s.executor.start()
    await s.executor.run_until_idle()
    assert s.tasks.get(t["id"])["status"] == "waiting" and "GROQ_API_KEY" in bot.sent[-1]
    assert not list(d.glob("*.req.json"))  # nothing reaches the server before «Да»
    await dp.feed_update(bot, callback(f"ap:{t['id']}:setenv:y", OWNER, 60))
    await s.executor.run_until_idle()
    req = json.loads(next(d.glob("*.req.json")).read_text())
    assert req["kind"] == "setenv" and req["name"] == "GROQ_API_KEY" and KEY not in json.dumps(req)
    assert (d / req["secret"]).read_text() == KEY
    # the host service answers (scripts/bruce_host.sh)
    (d / f"{req['id']}.out.json").write_text(json.dumps({"ok": True}))
    s.tasks.db.execute("UPDATE tasks SET not_before=0 WHERE id=?", (t["id"],))
    s.executor.wake()
    for _ in range(50):
        await s.executor.run_until_idle()
        if s.tasks.get(t["id"])["status"] == "completed":
            break
        await asyncio.sleep(0.05)
        s.tasks.db.execute("UPDATE tasks SET not_before=0 WHERE id=?", (t["id"],))
        s.executor.wake()
    await s.executor.stop()
    assert "записан" in s.tasks.get(t["id"])["result"]
    assert KEY not in dump(s.db)  # not in tasks, events, chats, settings or the audit log


async def test_key_from_the_web_chat_is_masked(make_services):
    s, _ = make_services([spec("p", "p")])
    (host.host_dir(s.settings.data_dir)).mkdir(parents=True)
    (host.host_dir(s.settings.data_dir) / "installed").write_text("1")
    app = web.WebApp(s)
    cid = web.new_conv(s.db) if hasattr(web, "new_conv") else None
    if cid is None:
        web.init(s.db)
        cid = s.db.execute("INSERT INTO web_convs(title, created_at, updated_at) VALUES('Новый чат', 0, 0)").lastrowid

    class Req:
        remote = "127.0.0.1"
        match_info = {"id": str(cid)}

        async def json(self):
            return {"text": f"/setenv OPENROUTER_API_KEY {KEY}"}
    app._conv = lambda request: {"id": cid, "title": "Новый чат"}
    res = await app.send(Req())
    assert json.loads(res.body)["task_id"]
    texts = [r["text"] for r in s.db.all("SELECT text FROM web_messages WHERE conv_id=?", (cid,))]
    assert "🔑 OPENROUTER_API_KEY=•••" in texts and KEY not in dump(s.db)


async def test_question_is_in_both_places_and_answer_removes_it_from_both(make_services):
    s, _ = make_services([spec("p", "p")])
    bot = MsgBot()
    s.bot = bot

    async def handler(task):
        return "ok" if approvals.ask(s.tasks, task, "pub", "Опубликовать?") else "нет"
    s.executor.handlers["needs_ok"] = handler
    s.executor.notify = lambda task: notify_owner(bot, s, task)
    tid = s.tasks.create("x", kind="needs_ok", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    web_q = s.db.all("SELECT id FROM web_messages WHERE task_id=? AND text LIKE '❓%'", (tid,))
    assert web_q and "Опубликовать?" in bot.sent[-1]  # Telegram and the web app both got it
    # answered in the web app: the Telegram message is deleted and the web copy too
    app = web.WebApp(s)

    class Req:
        async def json(self):
            return {"key": "pub", "yes": True}
    app._task = lambda request: s.tasks.get(tid)
    await app.task_approve(Req())
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert (OWNER, 101) in bot.deleted
    assert not s.db.all("SELECT id FROM web_messages WHERE task_id=? AND text LIKE '❓%'", (tid,))
    assert s.tasks.get(tid)["result"] == "ok"


async def test_answer_in_telegram_removes_the_web_copy(make_services):
    s, _ = make_services([spec("p", "p")])
    bot, dp = MsgBot(), build_dispatcher(s)
    s.bot = bot

    async def handler(task):
        return "ok" if approvals.ask(s.tasks, task, "pub", "Опубликовать?") else "нет"
    s.executor.handlers["needs_ok"] = handler
    s.executor.notify = lambda task: notify_owner(bot, s, task)
    tid = s.tasks.create("x", kind="needs_ok", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    await dp.feed_update(bot, callback(f"ap:{tid}:pub:n", OWNER, 70))
    await s.executor.run_until_idle()
    await s.executor.stop()
    assert (OWNER, 70) in bot.deleted
    assert not s.db.all("SELECT id FROM web_messages WHERE task_id=? AND text LIKE '❓%'", (tid,))
    assert s.tasks.get(tid)["result"] == "нет"


async def test_server_tool_looks_freely_and_asks_before_changing(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    ran = []

    async def fake_run(s_, cmd, timeout=120, poll=1.0):
        ran.append(cmd)
        return {"code": 0, "output": "ok"}
    monkeypatch.setattr(host, "run", fake_run)
    tools = AgentTools(s)
    text, failed = await tools.server({"command": "docker compose ps", "agent": "copilot"}, None)
    assert not failed and ran == ["docker compose ps"]
    monkeypatch.setattr("app.agent_tools.WAIT_S", 0.3)
    s.executor.notify = None
    s.executor.start()
    text, failed = await tools.server({"command": "docker compose restart studio", "timeout": 1}, None)
    assert "wait" in text and ran == ["docker compose ps"]  # not run without «Да»
    t = [t for t in s.tasks.list() if t["kind"] == "agent_host"][0]
    assert s.tasks.get(t["id"])["status"] == "waiting"
    q = [a for a in approvals.pending(s.tasks) if a["task"] == t["id"]][0]
    assert "docker compose restart studio" in q["question"]
    approvals.decide(s.tasks, t["id"], q["key"], True)
    s.executor.wake()
    text, failed = await tools.wait({"id": t["id"], "timeout": 5}, None)
    assert "exit code: 0" in text and ran[-1] == "docker compose restart studio"
    # trust: no questions; off: nothing at all
    host.set_mode(s.db, "trust")
    await tools.server({"command": "docker compose restart studio"}, None)
    assert len(ran) == 3
    host.set_mode(s.db, "off")
    text, failed = await tools.server({"command": "df -h"}, None)
    await s.executor.stop()
    assert failed and "ОТКАЗ" in text and len(ran) == 3


async def test_bruce_chat_talks_to_live_bruce_but_not_about_permissions(make_services):
    s, _ = make_services([spec("p", "p")])
    tools = AgentTools(s)
    for bad in ("/agents server trust", f"GROQ_API_KEY={KEY}", "/upgrade off", "включи доверие trust"):
        text, failed = await tools.bruce_chat({"text": bad}, None)
        assert failed and "ОТКАЗ" in text
    text, failed = await tools.bruce_chat({"text": "/status"}, None)
    assert not failed and text
    msgs = [r["text"] for r in s.db.all("SELECT text FROM web_messages WHERE conv_id=?", (agent_conv(s.db),))]
    assert any("/status" in m for m in msgs) and len(msgs) >= 2


async def test_mcp_server_offers_bruce_tools_over_localhost(make_services):
    s, _ = make_services([spec("p", "p")])
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    tools = AgentTools(s, port)
    await tools.start()
    try:
        cfg = {"url": "http://127.0.0.1:9", "token": "x", "cwd": "p", "bruce": tools.conf(), "task": None,
               "agent": "codex"}
        names = [t["name"] for t in sandbox_mcp.handle(cfg, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                 ["result"]["tools"]]
        assert names == ["run", "server", "env", "windows", "gpu_python", "kaggle", "deepnote_python", "ask_owner", "bruce_chat",
                         "wait"]
        msg = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
               "params": {"name": "bruce_chat", "arguments": {"text": "/agents server trust"}}}
        res = (await asyncio.to_thread(sandbox_mcp.handle, cfg, msg))["result"]
        assert res["isError"] and "ОТКАЗ" in res["content"][0]["text"]
        wrong = {**cfg, "bruce": {"url": tools.url, "token": "nope"}}
        res = (await asyncio.to_thread(sandbox_mcp.handle, wrong, msg))["result"]
        assert res["isError"]
        plain = {"url": "x", "token": "x", "cwd": "p"}  # without KARA's part only the terminal
        assert [t["name"] for t in sandbox_mcp.tools(plain)] == ["run"]
    finally:
        await tools.stop()


def test_agents_get_bruce_tools_in_their_config(make_services, tmp_path):
    s, _ = make_services([spec("p", "p")])
    s.terminal.url, s.terminal.token = "http://sandbox:8800", "tok"
    conf = s.terminal.config(tmp_path / "p", 9, "copilot")
    data = json.loads(conf.read_text())
    assert data["bruce"]["url"].startswith("http://127.0.0.1:") and data["task"] == 9 and data["agent"] == "copilot"
    claude = s.claude_agent.command("x", tmp_path, conf)
    assert "mcp__sandbox__server" in claude[claude.index("--allowedTools") + 1]
    from app.web import agents_command
    assert "ask" in agents_command(s, "", "t") and "trust" in agents_command(s, "server trust", "t")
    assert host.mode(s.db) == "trust"


def test_gpu_python_op_runs_code_and_returns_out_files(tmp_path):
    import importlib.util
    from pathlib import Path
    spec_ = importlib.util.spec_from_file_location("worker_agent", Path(__file__).resolve().parents[1] / "worker" / "agent.py")
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    job = types.SimpleNamespace(say=lambda t: None)
    res = mod._gpu_python(job, tmp_path, {"code": "print(6*7)\nopen('out/r.txt','w').write('hi')"})
    assert res["result"]["exit_code"] == 0 and "42" in res["result"]["stdout"]
    assert [f.name for f in res["files"]] == ["r.txt"] and res["result"]["outputs"] == ["r.txt"]


def test_key_is_refused_at_once_without_the_host_service(make_services):
    s, _ = make_services([spec("p", "p")])
    reply = host.start_setenv(s, OWNER, "GROQ_API_KEY", KEY)
    assert "не записан" in reply and not [t for t in s.tasks.list() if t["kind"] == "setenv"]
    assert not (host.host_dir(s.settings.data_dir) / "pending").exists()


def test_secrets_switch_unmasks_for_agents_only_and_is_off_by_default(make_services):
    s, _ = make_services([spec("p", "p")])
    line = f"GROQ_API_KEY={KEY}"
    assert not host.secrets_on(s.db)
    assert KEY not in host.mask_for_agent(s, line)
    host.set_secrets(s.db, True)
    assert host.mask_for_agent(s, line) == line
    assert KEY not in host.mask(s, line)  # the progress shown to the owner and the logs stay masked


async def test_env_list_shows_names_only_until_the_owner_allows_values(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    ran = []

    async def fake_run(s_, cmd, timeout=120, poll=1.0):
        ran.append(cmd)
        return {"code": 0, "output": "GROQ_API_KEY\nWEB_PASSWORD" if cmd == host.ENV_NAMES_CMD
                else f"GROQ_API_KEY={KEY}"}
    monkeypatch.setattr(host, "run", fake_run)
    tools = AgentTools(s)
    text, failed = await tools.env({"action": "list"}, None)
    assert ran == [host.ENV_NAMES_CMD] and "GROQ_API_KEY" in text and KEY not in text and "=" not in text.split("\n")[0]
    assert "/agents secrets on" in text
    host.set_secrets(s.db, True)
    text, failed = await tools.env({"action": "list"}, None)
    assert ran[-1] == host.ENV_VALUES_CMD and KEY in text
    host.set_mode(s.db, "off")
    text, failed = await tools.env({"action": "list"}, None)
    assert failed and "ОТКАЗ" in text


async def test_env_set_by_an_agent_asks_yes_and_the_value_never_leaks(make_services, monkeypatch):
    s, _ = make_services([spec("p", "p")])
    d = host.host_dir(s.settings.data_dir)
    d.mkdir(parents=True)
    (d / "installed").write_text("1")
    tools = AgentTools(s)
    text, failed = await tools.env({"action": "set", "name": "OWNER_TELEGRAM_IDS", "value": "1"}, None)
    assert failed and "ОТКАЗ" in text and not [t for t in s.tasks.list() if t["kind"] == "setenv"]
    text, failed = await tools.env({"action": "set", "name": "bad name", "value": KEY}, None)
    assert failed
    monkeypatch.setattr("app.agent_tools.WAIT_S", 0.5)
    s.executor.notify = None
    s.executor.start()
    text, failed = await tools.env({"action": "set", "name": "GROQ_API_KEY", "value": KEY, "agent": "copilot"}, None)
    t = [t for t in s.tasks.list() if t["kind"] == "setenv"][0]
    assert "wait" in text and KEY not in text and not list(d.glob("*.req.json"))  # nothing before «Да»
    q = [a for a in approvals.pending(s.tasks) if a["task"] == t["id"]][0]
    assert "copilot" in q["question"] and "GROQ_API_KEY" in q["question"] and KEY not in q["question"]
    approvals.decide(s.tasks, t["id"], q["key"], True)
    s.executor.wake()
    await s.executor.run_until_idle()
    req = json.loads(next(d.glob("*.req.json")).read_text())
    assert req["kind"] == "setenv" and (d / req["secret"]).read_text() == KEY and KEY not in json.dumps(req)
    await s.executor.stop()
    assert KEY not in dump(s.db)


def test_agents_secrets_command_in_bot_and_web_and_bruce_chat_cannot_use_it(make_services):
    s, _ = make_services([spec("p", "p")])
    assert "скрыты" in web.agents_command(s, "", "t")
    out = web.agents_command(s, "secrets on", "t")
    assert host.secrets_on(s.db) and "провайдеру" in out and "выключить" in out
    assert "ВИДНЫ" in web.agents_command(s, "", "t")
    assert "не видят" in web.agents_command(s, "secrets off", "t") and not host.secrets_on(s.db)
    from app.agent_tools import FORBIDDEN
    assert FORBIDDEN.search("/agents secrets on")


def test_hint_tells_agents_whether_keys_are_visible():
    from app.cli_agents import bruce_hint
    assert "Значений ключей ты не видишь" in bruce_hint(False) and "env" in bruce_hint(False)
    assert "не печатай их в отчётах" in bruce_hint(True) and "не видишь" not in bruce_hint(True)
    assert "env" in sandbox_mcp.BRUCE_NAMES
