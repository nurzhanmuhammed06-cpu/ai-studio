"""The owner's laptop as a worker: used only with permission (/laptop on | ask | off, «Да» per task)."""
import asyncio
import sys
from pathlib import Path

import pytest

from app import approvals
from app.workers import WorkerHub

from .conftest import OWNER, spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402

LAPTOP = {"personal": True}


def test_hub_gives_the_laptop_only_what_the_owner_allowed(db, tmp_path):
    hub = WorkerHub(db, tmp_path / "w")
    hub.heartbeat("laptop", ["shell", "blender"], LAPTOP)
    a = hub.enqueue(11, "shell", {"cmd": "a"}, "k1")
    b = hub.enqueue(12, "shell", {"cmd": "b"}, "k2")
    assert hub.policy("laptop") == "ask"
    assert not hub.online("shell", 11) and hub.undecided("shell", 11) == ["laptop"]
    assert hub.lease("laptop", ["shell"]) is None              # nobody said yes yet
    hub.grant("laptop", 12, True)
    hub.grant("laptop", 11, False)
    assert hub.undecided("shell", 11) == [] and hub.online("shell", 12) and not hub.online("shell", 11)
    assert hub.lease("laptop", ["shell"])["id"] == b           # only the allowed task, not the older one
    assert hub.lease("laptop", ["shell"]) is None
    hub.set_policy("laptop", "on")
    assert hub.online("shell", 11) and hub.lease("laptop", ["shell"])["id"] == a
    hub.set_policy("laptop", "off")
    c = hub.enqueue(13, "blender", {}, "k3")
    assert not hub.online("blender", 13) and hub.lease("laptop", ["blender"]) is None
    hub.heartbeat("azure-win", ["shell", "blender"])            # the VM is not personal: no questions
    assert hub.online("blender", 13) and hub.lease("azure-win", ["blender"])["id"] == c


@pytest.mark.asyncio
async def test_win_command_asks_before_using_the_laptop(make_services):
    s, _ = make_services([spec("p", "p")])
    hub = s.workers
    hub.heartbeat("laptop", ["shell"], LAPTOP)
    tid = s.tasks.create("Get-Date", kind="remote", chat_id=OWNER)
    s.executor.min_defer_s = 0.05
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
        t = s.tasks.get(tid)
        assert t["status"] == "waiting" and t["checkpoint"]["approval"]["key"] == "use:laptop"
        assert "ваш компьютер «laptop»" in t["checkpoint"]["approval"]["question"]
        assert hub.lease("laptop", ["shell"]) is None
        approvals.decide(s.tasks, tid, "use:laptop", True)
        s.executor.wake()
        for _ in range(100):
            j = hub.lease("laptop", ["shell"])
            if j:
                break
            await asyncio.sleep(0.05)
        assert j and j["payload"]["cmd"] == "Get-Date"
        hub.complete(j["id"], "laptop", True, {"exit_code": 0, "stdout": "среда", "stderr": ""})
        s.executor.wake()
        for _ in range(100):
            if s.tasks.get(tid)["status"] == "completed":
                break
            await asyncio.sleep(0.05)
    finally:
        await s.executor.stop()
    assert "среда" in s.tasks.get(tid)["result"]


def test_agent_laptop_helpers():
    assert worker_agent.on_battery() is False  # not Windows here: never paused
    assert worker_agent.VERSION == "4"
    text = (ROOT / "worker" / "install-laptop.ps1").read_text()
    assert text.isascii() and "--laptop" in text and "AtStartup" not in text
