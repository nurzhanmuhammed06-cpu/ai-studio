"""Parallel work (app/parallel.py): how many tasks run at once by the work mode and the situation, heavy tasks
take two slots, a chat answer never waits; plan steps go to models by difficulty; the settings of the web app."""
import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import parallel, persona, web
from app.worker_api import make_app

from .conftest import FakeLLM, spec


def test_auto_limit_follows_the_tightest_resource():
    n, why = parallel.auto_limit(demand=10, cpus=4, mem_mb=4096, models=20, storm=False, top=8)
    assert n == 6 and why == "процессор"
    n, why = parallel.auto_limit(demand=2, cpus=4, mem_mb=4096, models=20, storm=False, top=8)
    assert n == 2 and why == "очередь"  # no slots without work
    n, why = parallel.auto_limit(demand=10, cpus=16, mem_mb=1024, models=20, storm=False, top=16)
    assert n == 4 and why == "память"
    n, _ = parallel.auto_limit(demand=10, cpus=16, mem_mb=8192, models=3, storm=False, top=16)
    assert n == 3  # two tasks on one model only queue
    n, why = parallel.auto_limit(demand=10, cpus=4, mem_mb=4096, models=20, storm=True, top=8)
    assert n == 3 and "сбавляю" in why


def test_modes_decide_the_limit(db):
    p = parallel.Parallel(db, cpus=4, mem_mb=4096)
    assert parallel.mode(db) == "auto"
    parallel.set_mode(db, "fixed", 5)
    assert p.decide() == (5, "задано вручную")
    parallel.set_mode(db, "economy")
    assert p.decide()[0] == parallel.ECONOMY_SLOTS
    parallel.set_mode(db, "max")
    assert p.decide()[0] == parallel.DEFAULT_MAX and parallel.background_allowed(db)  # not the «auto» ceiling
    parallel.set_mode(db, "max", 24)
    assert p.decide()[0] == 24 and parallel.max_tasks(db) == 24
    parallel.set_mode(db, "quiet")
    assert not parallel.background_allowed(db)
    with pytest.raises(ValueError):
        parallel.set_mode(db, "turbo")
    st = p.status()
    assert st["mode"] == "quiet" and {m["id"] for m in st["modes"]} == set(parallel.MODES)


def test_steps_go_to_models_by_difficulty(db):
    assert parallel.step_call(db, "hard")["strong"] and parallel.step_call(db, "hard")["min_quality"] == 8
    assert not parallel.step_call(db, "easy")["strong"]
    assert parallel.level_of("сложный") == "hard" and parallel.level_of("???") == "medium"
    parallel.set_mode(db, "max")
    assert parallel.step_call(db, "easy")["strong"]  # «максимум»: every step to a strong model


async def test_the_executor_keeps_to_the_limit_but_chat_never_waits(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    parallel.set_mode(s.db, "fixed", 2)
    started, release = [], asyncio.Event()

    async def slow(task):
        started.append(task["kind"])
        await release.wait()
        return "ok"
    for k in ("video", "step", "chat"):
        s.executor.handlers[k] = slow
    s.tasks.create("видео 1", kind="video")
    s.tasks.create("видео 2", kind="video")
    s.executor.start()
    try:
        for _ in range(100):
            if started:
                break
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.2)
        assert started == ["video"]  # a heavy task takes both slots: the second video waits
        s.tasks.create("ответь", kind="chat")
        for _ in range(100):
            if "chat" in started:
                break
            await asyncio.sleep(0.02)
        assert started == ["video", "chat"]  # the owner is always answered
        assert s.executor.load() == 2
    finally:
        release.set()
        await s.executor.stop()


async def test_planner_marks_levels_and_steps_use_them(make_services):
    plan = ('{"steps":[{"title":"Факты","instruction":"собери","competency":"research","level":"easy"},'
            '{"title":"Архитектура","instruction":"спроектируй","competency":"reasoning","level":"hard",'
            '"depends_on":[1]}]}')
    s, _ = make_services([spec("p", "p", quality=9, comps=("writing", "reasoning", "research"))],
                         FakeLLM(responder=lambda m: plan))
    tid = s.tasks.create("спроектируй сервис", kind="plan")
    text = await s.manager.handle_plan(s.tasks.get(tid))
    assert "[простой]" in text and "[сложный]" in text
    kids = s.db.all("SELECT id FROM tasks WHERE parent_id=? AND kind='step' ORDER BY id", (tid,))
    assert [s.tasks.get(k["id"])["checkpoint"]["level"] for k in kids] == ["easy", "hard"]


def test_the_local_model_is_off_until_the_owner_switches_it_on(db):
    from app.router import ModelRouter
    r = ModelRouter(db, [spec("cloud", "c"), spec("loc", "l", local=True)])
    assert {m.id for m in r.candidates()} == {"cloud", "loc"}  # tests and old setups: on
    r.local_default = False  # what app/services.py sets on the server
    assert {m.id for m in r.candidates()} == {"cloud"}
    db.set_setting("local_model_on", True)
    assert {m.id for m in r.candidates()} == {"cloud", "loc"}


def test_the_assistant_name(db):
    assert persona.name(db) == "KARA" and persona.prompt_line(db) == ""
    assert persona.set_name(db, '  Ника <b>"  ') == "Ника b"
    assert "«Ника b»" in persona.prompt_line(db)
    assert persona.set_name(db, "") == "KARA"


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "pw"
    s, fake = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    app = make_app(s.workers, "tok", s.executor.wake, web.WebApp(s))
    c = TestClient(TestServer(app))
    await c.start_server()
    assert (await c.post("/api/login", json={"password": "pw"})).status == 200
    yield c, s
    await c.close()


H = {"X-Bruce": "1"}


async def test_settings_home_and_files_in_the_web_app(client, tmp_path):
    c, s = client

    async def put(key, value):
        r = await c.post("/api/settings", json={"key": key, "value": value}, headers=H)
        assert r.status == 200, await r.text()
        return await r.json()
    st = await put("work_mode", "fixed")
    assert st["work"]["mode"] == "fixed"
    st = await put("parallel_fixed", 6)
    assert st["work"]["limit"] == 6
    assert (await c.post("/api/settings", json={"key": "work_mode", "value": "turbo"}, headers=H)).status == 400
    st = await put("assistant_name", "Ника")
    assert st["name"] == "Ника" and (await (await c.get("/api/me")).json())["name"] == "Ника"
    assert st["local_model"]["on"] is True  # the test router keeps its default
    st = await put("local_model_on", False)
    assert st["local_model"]["on"] is False

    from app.tasks import Status
    video = tmp_path / "projects" / "v" / "final.mp4"
    video.parent.mkdir(parents=True)
    video.write_bytes(b"\0" * 2048)
    tid = s.tasks.create("ролик про кота", kind="video", goal="Ролик про кота")
    s.tasks.update_checkpoint(tid, video=str(video))
    s.tasks.set_status(tid, Status.COMPLETED, result="готово")
    files = (await (await c.get("/api/files")).json())["files"]
    assert files[0]["name"] == "final.mp4" and files[0]["type"] == "video" and files[0]["task_id"] == tid
    assert (await (await c.get("/api/files?type=image")).json())["files"] == []
    home = await (await c.get("/api/home")).json()
    assert home["today"]["done"] == 1 and home["work"]["limit"] == 6 and home["name"] == "Ника"
    assert home["recent"][0]["id"] == tid and home["files"] == 1


async def test_a_paid_model_without_a_budget_is_shown_as_off(client):
    """The owner, 05.12.2026: «раз уж дипсик платный, то почему он в веб-приложении стоит?» — it stays listed
    (ready for a budget) but is marked off and is not counted in the free allowance."""
    c, s = client
    from .conftest import spec as mk
    paid = mk("deep", "d")
    paid.cost_per_mtok_usd = 0.6
    s.router.models.append(paid)
    assert "бюджет $0" in s.router.off_reason(paid)
    assert "deep" not in {m.id for m in s.router.candidates()}
    lim = await (await c.get("/api/limits")).json()
    row = next(m for m in lim["models"] if m["id"] == "deep")
    assert row["off"] and "бюджет" in row["off"]
    assert next(m for m in lim["models"] if m["id"] == "p")["off"] is None
    mods = await (await c.get("/api/models")).json()
    assert next(m for m in mods["models"] if m["id"] == "deep")["off"]
