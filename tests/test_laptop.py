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
    assert worker_agent.VERSION == "6"  # 5: follows the core and updates itself; 6: input files for scripts
    text = (ROOT / "worker" / "install-laptop.ps1").read_text()
    assert text.isascii() and "--laptop" in text and "AtStartup" not in text


def test_pinned_jobs_go_only_to_their_machine(db, tmp_path):
    hub = WorkerHub(db, tmp_path / "w")
    hub.heartbeat("azure-win-desktop", ["desktop"])
    hub.heartbeat("laptop-desktop", ["desktop"], LAPTOP)
    hub.set_policy("laptop-desktop", "on")
    j = hub.enqueue(5, "desktop", {"actions": [], "only": "laptop-desktop"}, "d1")
    assert hub.lease("azure-win-desktop", ["desktop"]) is None
    assert hub.online("desktop", 5, only="laptop-desktop") and not hub.online("desktop", 5, only="nope")
    assert hub.lease("laptop-desktop", ["desktop"])["id"] == j
    free = hub.enqueue(6, "desktop", {"actions": []}, "d2")
    assert hub.lease("azure-win-desktop", ["desktop"])["id"] == free
    assert hub.machine("laptop-desktop") == "laptop" and hub.machine("azure-win") == "azure-win"


async def _until(pred, n=200):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.mark.asyncio
async def test_pc_on_the_laptop_asks_twice_and_stays_on_the_laptop(make_services):
    from app.desktop import target
    s, _ = make_services([spec("p", "p", comps=("vision", "writing"))])
    hub = s.workers
    hub.heartbeat("azure-win-desktop", ["desktop"])
    hub.heartbeat("laptop-desktop", ["desktop"], LAPTOP)
    assert target("открой блокнот на ноутбуке", hub) == "laptop-desktop"
    assert target("открой блокнот на azure", hub) == "azure" and target("открой блокнот", hub) is None
    tid = s.tasks.create("открой блокнот на ноутбуке", kind="desktop", chat_id=OWNER)
    s.executor.min_defer_s = 0.05
    s.executor.start()
    try:
        assert await _until(lambda: s.tasks.get(tid)["status"] == "waiting")
        q = s.tasks.get(tid)["checkpoint"]["approval"]
        assert q["key"] == "desktop" and "на вашем ноутбуке" in q["question"]
        approvals.decide(s.tasks, tid, "desktop", True)
        s.executor.wake()
        assert await _until(lambda: (s.tasks.get(tid)["checkpoint"].get("approval") or {}).get("key")
                            == "use:laptop-desktop")
        assert hub.lease("azure-win-desktop", ["desktop"]) is None      # the VM never gets the laptop's job
        approvals.decide(s.tasks, tid, "use:laptop-desktop", True)
        s.executor.wake()
        got = []
        assert await _until(lambda: got.append(hub.lease("laptop-desktop", ["desktop"])) or got[-1])
        assert got[-1]["payload"]["only"] == "laptop-desktop"
    finally:
        await s.executor.stop()
