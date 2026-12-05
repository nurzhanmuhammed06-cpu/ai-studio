"""The «Работа» view's data: live entries from model calls and agents, the router's model, reasoning."""
import asyncio
import sys

from app import monitor
from app.cli_agents import communicate_live
from app.web import live_view

from .conftest import FakeLLM, spec


async def test_a_model_call_is_live_while_it_runs_and_keeps_its_thinking(make_services):
    seen = {}

    def responder(messages):
        seen["live"] = monitor.live()
        return "ответ"
    s, fake = make_services([spec("p", "p")], FakeLLM(responder=responder))

    async def think_handler(request):  # a provider that returns its reasoning next to the answer
        import httpx
        return httpx.Response(200, json={"choices": [{"message": {"content": "42",
                                                                  "reasoning_content": "6 × 7 = 42"}}]})
    tid = s.tasks.create("сколько будет 6×7", kind="chat")
    task = s.tasks.get(tid)
    text, model = await s.manager._ask(task, [{"role": "user", "content": "6×7?"}], competency=None, sensitive=False)
    assert text == "ответ" and seen["live"] and seen["live"][0]["model"] == "p" and seen["live"][0]["task_id"] == tid
    assert monitor.live() == []  # gone when the call ended
    import httpx
    s.router.client = httpx.AsyncClient(transport=httpx.MockTransport(think_handler))
    await s.manager._ask(task, [{"role": "user", "content": "6×7?"}], competency=None, sensitive=False)
    row = monitor.calls(s.db, limit=1, full=True)[0]
    assert row["output"] == "42" and row["thinking"] == "6 × 7 = 42"
    view = live_view(s)
    assert view["roster"][0]["model"] == "p" and view["roster"][0]["last_thinking"] == "6 × 7 = 42"
    assert view["roster"][0]["last_task"]["id"] == tid


async def test_agent_output_streams_into_the_live_entry():
    lid = monitor.live_start(model="codex", source="agent", task_id=None, prompt="x")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", "import sys,time\nprint('шаг 1', flush=True)\ntime.sleep(0.4)\nprint('шаг 2')",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    task = asyncio.ensure_future(communicate_live(proc, lid, 10))
    for _ in range(50):
        if "шаг 1" in monitor.live()[0]["output"]:
            break
        await asyncio.sleep(0.02)
    assert "шаг 1" in monitor.live()[0]["output"] and "шаг 2" not in monitor.live()[0]["output"]  # before the end
    out, _ = await task
    assert "шаг 2" in out.decode() and proc.returncode == 0
    monitor.live_end(lid)
    slow = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(5)",
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        await communicate_live(slow, 0, 0.2)
        raise AssertionError("no timeout")
    except TimeoutError:
        slow.kill()
