"""«Максимум» spreads parallel tasks over the subscription agents and the free models (owner, 06.12.2026: «в режиме
работы максимум щяс используется только copilot, сделай так чтобы и остальные модели работали»): an agent busy with
as many tasks as the owner allows gives the next one to a free agent, and when every agent is full the task goes to
the free models. The per-agent number is a web setting; the web app's script links carry a version so a browser
never keeps an old app.js (the new Kaggle switch did not show up)."""
import asyncio
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import cli_agents, parallel, web
from app.cli_agents import AgentResult, delegate, spread
from app.worker_api import make_app

from .conftest import spec


class FakeAgent:
    def __init__(self, name, release=None, on=True):
        self.name, self.release, self.on, self.calls = name, release, on, 0

    def allowed(self, task):
        return self.on

    async def run(self, prompt, cwd, task_id, timeout_s=1800):
        self.calls += 1
        cli_agents.RUNNING[self.name] = cli_agents.RUNNING.get(self.name, 0) + 1
        try:
            if self.release is not None:
                await self.release.wait()
            return AgentResult(self.name, True, "готово")
        finally:
            cli_agents.RUNNING[self.name] -= 1


@pytest.fixture(autouse=True)
def _clean():
    cli_agents.RUNNING.clear()
    old = cli_agents.SPREAD_CAP
    yield
    cli_agents.RUNNING.clear()
    cli_agents.SPREAD_CAP = old


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "pw"
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    c = TestClient(TestServer(make_app(s.workers, "tok", s.executor.wake, web.WebApp(s))))
    await c.start_server()
    assert (await c.post("/api/login", json={"password": "pw"})).status == 200
    yield c, s
    await c.close()


def _names(agents):
    return [a.name for a in agents]


def test_outside_max_the_order_stays():
    cli_agents.SPREAD_CAP = lambda: None
    agents = [FakeAgent("codex"), FakeAgent("antigravity"), FakeAgent("copilot")]
    cli_agents.RUNNING["codex"] = 5
    ordered, full = spread(agents)
    assert _names(ordered) == ["codex", "antigravity", "copilot"] and not full


def test_max_puts_free_agents_first_and_leaves_full_ones_out():
    cli_agents.SPREAD_CAP = lambda: 2
    agents = [FakeAgent("codex"), FakeAgent("antigravity"), FakeAgent("copilot")]
    cli_agents.RUNNING.update({"codex": 2, "antigravity": 1})
    ordered, full = spread(agents)
    assert _names(ordered) == ["copilot", "antigravity"] and full == {"codex"}
    # the agent the owner chose for the task is never left out
    ordered, full = spread(agents, prefer="codex")
    assert _names(ordered)[0] == "codex" and not full


def test_a_broken_setting_keeps_the_usual_order():
    def boom():
        raise RuntimeError("db closed")
    cli_agents.SPREAD_CAP = boom
    agents = [FakeAgent("codex"), FakeAgent("copilot")]
    assert _names(spread(agents)[0]) == ["codex", "copilot"]


async def test_parallel_tasks_go_to_different_agents_then_to_the_free_models(tmp_path: Path):
    cli_agents.SPREAD_CAP = lambda: 1
    release = asyncio.Event()
    agents = [FakeAgent("codex", release), FakeAgent("antigravity", release), FakeAgent("copilot", release)]
    notes = []
    jobs = [asyncio.ensure_future(delegate(agents, "сделай", tmp_path, {"id": i}, lambda *a: notes.append(a)))
            for i in range(4)]
    await asyncio.sleep(0.05)
    assert [a.calls for a in agents] == [1, 1, 1]  # one task each, at once — not all on the first agent
    assert jobs[3].done()
    res, tried = jobs[3].result()
    assert res is None and tried == []  # every agent full: the free models take this one (the caller's fallback)
    assert any("бесплатные модели" in n[2] for n in notes)
    release.set()
    done = await asyncio.gather(*jobs[:3])
    assert sorted(r.agent for r, _ in done) == ["antigravity", "codex", "copilot"]


async def test_agent_run_counts_its_running_tasks(db, tmp_path: Path, monkeypatch):
    class Echo(cli_agents.CLIAgent):
        name = "echo"
        setting = "echo_on"

        def command(self, prompt, cwd, term=None):
            import sys
            return [sys.executable, "-c", "import time; time.sleep(0.3); print('ok')"]
    a = Echo(db, "python", True)
    job = asyncio.ensure_future(a.run("x", tmp_path, 0, timeout_s=30))
    await asyncio.sleep(0.1)
    assert cli_agents.running() == {"echo": 1}
    res = await job
    assert res.ok and cli_agents.running() == {}


def test_agent_max_setting(db):
    assert parallel.agent_max(db) == parallel.DEFAULT_AGENT_MAX
    db.set_setting("agent_parallel_max", 99)
    assert parallel.agent_max(db) == parallel.AGENT_MAX_TOP


def test_services_spread_agents_only_in_max(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    assert cli_agents.SPREAD_CAP() is None
    parallel.set_mode(s.db, "max")
    s.db.set_setting("agent_parallel_max", 3)
    assert cli_agents.SPREAD_CAP() == 3


def test_router_sends_the_next_part_to_an_idle_provider_in_max(db):
    from app.router import ModelRouter
    r = ModelRouter(db, [spec("best", "a", quality=9), spec("next", "b", quality=8)])
    r._inflight["a"] = 1  # the best model is answering one question, a second connection is still free
    assert [m.id for m in r.spread_out(r.candidates())][0] == "best"  # not in max: the order stays
    r.spread = lambda: True
    assert [m.id for m in r.spread_out(r.candidates())][0] == "next"


async def test_agent_limit_in_the_web_settings(client):
    c, s = client
    h = {"X-Bruce": "1"}
    await c.post("/api/settings", json={"key": "work_mode", "value": "max"}, headers=h)
    st = await (await c.post("/api/settings", json={"key": "agent_parallel_max", "value": 3}, headers=h)).json()
    assert st["work"]["agent_max"] == 3 and s.db.get_setting("agent_parallel_max") == 3
    st = await (await c.post("/api/settings", json={"key": "agent_parallel_max", "value": 100}, headers=h)).json()
    assert st["work"]["agent_max"] == parallel.AGENT_MAX_TOP


async def test_the_page_links_the_script_with_its_version(client):
    c, _ = client
    html = await (await c.get("/")).text()
    v = web.ui_version()
    assert f'/static/app.js?v={v}' in html and f'/static/app.css?v={v}' in html
