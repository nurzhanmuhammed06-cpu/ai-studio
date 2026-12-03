import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app import approvals
from app.coder import OUTSIDE, Sandbox, parse_tool
from app.intent import quick_intent

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def sandbox_server(settings):
    work = settings.data_dir / "projects"
    work.mkdir(parents=True, exist_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {**os.environ, "SANDBOX_ROOT": str(work), "SANDBOX_TOKEN": "t0k"}


    proc = subprocess.Popen([sys.executable, "-c",
                             f"import runpy;g=runpy.run_path({str(ROOT / 'sandbox' / 'server.py')!r});"
                             f"g['ThreadingHTTPServer'](('127.0.0.1',{port}),g['Handler']).serve_forever()"], env=env)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), 0.1).close()
            break
        except OSError:
            time.sleep(0.1)
    yield f"http://127.0.0.1:{port}"
    proc.terminate()


def test_parse_and_rules():
    assert parse_tool('{"tool":"run","cmd":"ls"}')["cmd"] == "ls"
    with pytest.raises(ValueError):
        parse_tool('{"tool":"rm"}')
    assert OUTSIDE.search("git push origin main") and OUTSIDE.search("curl -X POST https://x")
    assert not OUTSIDE.search("python main.py && pytest -q")
    assert quick_intent("напиши телеграм-бота на python") == "code"
    assert quick_intent("запусти и протестируй мой скрипт") == "code"
    assert quick_intent("создай игру змейка") == "project"


async def test_agent_writes_runs_fixes_and_asks_before_push(make_services, sandbox_server):
    script = [
        {"tool": "write", "path": "main.py", "content": "print(1/0)\n"},
        {"tool": "run", "cmd": "python main.py"},
        {"tool": "edit", "path": "main.py", "old": "1/0", "new": "'ok'"},
        {"tool": "run", "cmd": "python main.py"},
        {"tool": "run", "cmd": "git push origin main", "why": "выложить"},
        {"tool": "done", "summary": "Скрипт печатает ok, проверено запуском."},
    ]
    seen = []

    def responder(messages):
        seen.append(messages[-1]["content"])
        return json.dumps(script[min(len(seen) - 1, len(script) - 1)], ensure_ascii=False)

    s, _ = make_services([spec("p", "p", quality=8)], FakeLLM(responder=responder))
    agent = s.executor.handlers["code"].__self__
    agent.sandbox = Sandbox(sandbox_server, "t0k")

    async def notify(task):
        pass
    s.executor.notify = notify
    tid = s.tasks.create("напиши скрипт", kind="code", chat_id=OWNER)
    s.executor.start()
    await s.executor.run_until_idle()
    t = s.tasks.get(tid)
    assert t["status"] == "waiting", t["error"]
    assert "ZeroDivisionError" in seen[2]          # the agent saw the real error
    assert "exit code 0" in seen[4] and "ok" in seen[4]
    approvals.decide(s.tasks, tid, t["checkpoint"]["approval"]["key"], False)
    s.executor.wake()
    await s.executor.run_until_idle()
    await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "отклонено владельцем" in t["result"] and "проверено запуском" in t["result"]
    assert Path(t["checkpoint"]["zip"]).exists()


async def test_sandbox_rejects_bad_token_and_escape(sandbox_server):
    import httpx
    async with httpx.AsyncClient() as c:
        r = await c.post(f"{sandbox_server}/run", headers={"X-Token": "bad"}, json={"cwd": "1", "cmd": "id"})
        assert r.status_code == 403
    res = await Sandbox(sandbox_server, "t0k").run("../..", "ls")
    assert res["code"] == -1
