"""«Максимум» and auto-consent (owner, 06.12.2026): in «максимум» many tasks run at once and self-improvement never
holds the owner's tasks back; a complex request is split into parallel parts spread over different models; the
«Да / Нет» decisions of the «Монитор» tab can be answered automatically (except money, unless «Да всему»)."""
import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import approvals, parallel, web
from app.executor import NeedsApproval
from app.worker_api import make_app

from .conftest import spec


async def _started(started, n, tries=150):
    for _ in range(tries):
        if len(started) >= n:
            return
        await asyncio.sleep(0.02)


async def test_max_runs_many_heavy_tasks_at_once_even_with_a_low_ceiling(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    parallel.set_mode(s.db, "max", 2)  # an old «auto» ceiling of 2 used to leave one heavy task at a time
    started, release = [], asyncio.Event()

    async def slow(task):
        started.append(task["id"])
        await release.wait()
        return "ok"
    s.executor.handlers["video"] = slow
    for i in range(5):
        s.tasks.create(f"видео {i}", kind="video")
    s.executor.start()
    try:
        await _started(started, 5)
        assert len(started) == 5
    finally:
        release.set()
        await s.executor.stop()


async def test_self_improvement_never_holds_the_owners_tasks_back_in_max(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    parallel.set_mode(s.db, "max")
    started, release = [], asyncio.Event()

    async def slow(task):
        started.append(task["kind"])
        await release.wait()
        return "ok"
    s.executor.handlers["upgrade"] = s.executor.handlers["video"] = slow
    for i in range(parallel.MAX_SLOTS // 2):  # self-improvement takes every slot
        s.tasks.create(f"цикл {i}", kind="upgrade")
    s.executor.start()
    try:
        await _started(started, parallel.MAX_SLOTS // 2)
        assert s.executor.load() == parallel.MAX_SLOTS
        s.tasks.create("видео владельца", kind="video")
        s.executor.wake()
        await _started(started, parallel.MAX_SLOTS // 2 + 1)
        assert started[-1] == "video"
        s.tasks.create("ещё цикл", kind="upgrade")  # but KARA's own work still keeps to the limit
        s.executor.wake()
        await asyncio.sleep(0.3)
        assert started.count("upgrade") == parallel.MAX_SLOTS // 2
    finally:
        release.set()
        await s.executor.stop()


async def test_in_auto_background_work_still_counts(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    parallel.set_mode(s.db, "fixed", 2)
    started, release = [], asyncio.Event()

    async def slow(task):
        started.append(task["kind"])
        await release.wait()
        return "ok"
    s.executor.handlers["upgrade"] = s.executor.handlers["video"] = slow
    s.tasks.create("цикл", kind="upgrade")
    s.executor.start()
    try:
        await _started(started, 1)
        s.tasks.create("видео", kind="video")
        s.executor.wake()
        await asyncio.sleep(0.3)
        assert started == ["upgrade"]
    finally:
        release.set()
        await s.executor.stop()


def test_a_complex_request_is_split_only_in_max(db):
    text = ("Сделай обзор рынка мобильных игр в Казахстане. Сравни три жанра по доходу. Предложи идею игры "
            "для нашей студии и оцени, сколько времени займёт прототип на Unity. Напиши план маркетинга на первый год.")
    assert not parallel.wants_split(db, text)
    parallel.set_mode(db, "max")
    assert parallel.wants_split(db, text)
    assert not parallel.wants_split(db, "Привет, как дела?")
    assert not parallel.wants_split(db, "/status " + "x" * 300)


async def test_web_chat_splits_a_complex_request_in_max(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    parallel.set_mode(s.db, "max")
    text = ("Расскажи о рынке онлайн-образования в Казахстане за последние три года. Сравни пять крупных платформ "
            "по цене и качеству курсов. Опиши сильные и слабые стороны каждой. Посоветуй, с чего начать новичку.")
    from app.agent_tools import agent_conv
    _, tid = web.handle_text(s, web.chat_of(agent_conv(s.db)), text, "test")
    assert tid and s.tasks.get(tid)["kind"] == "plan"


def test_router_spreads_parts_over_free_models_in_max(db):
    from app.router import ModelRouter
    r = ModelRouter(db, [spec("best", "a", quality=9), spec("next", "b", quality=8)])
    order = [m.id for m in r.candidates()]
    assert order[0] == "best"
    sem = r._sems["a"]
    sem._value = 0  # every connection to the best model's provider is taken
    assert [m.id for m in r.spread_out(r.candidates())] == order  # not in max: the order stays
    r.spread = lambda: True
    assert [m.id for m in r.spread_out(r.candidates())][0] == "next"
    assert [m.id for m in r.spread_out(r.candidates(), prefer="best")] == order


async def test_brain_takes_at_most_two_parts_at_once_in_max(make_services):
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    m = s.manager
    assert m._brain_free("chatgpt")
    m._inflight["chatgpt"] = 2
    assert m._brain_free("chatgpt")  # not in max: no cap
    parallel.set_mode(s.db, "max")
    assert not m._brain_free("chatgpt")


def _task(s, kind="web"):
    return s.tasks.get(s.tasks.create("задача", kind=kind))


def test_auto_consent_modes(make_services):
    s, _ = make_services([spec("p", "p")])
    t = _task(s)
    with pytest.raises(NeedsApproval):
        approvals.ask(s.tasks, t, "k1", "Нажать «Опубликовать» на сайте?")
    approvals.set_auto_mode(s.db, "safe")
    assert approvals.ask(s.tasks, t, "k1", "Нажать «Опубликовать» на сайте?") is True
    assert s.tasks.get(t["id"])["checkpoint"]["approvals"]["k1"] == "yes"
    with pytest.raises(NeedsApproval):  # money is still asked in «safe»
        approvals.ask(s.tasks, t, "k2", "Нажать «Оплатить 5 $» на сайте?")
    approvals.set_auto_mode(s.db, "all")
    assert approvals.ask(s.tasks, t, "k2", "Нажать «Оплатить 5 $» на сайте?") is True
    with pytest.raises(ValueError):
        approvals.set_auto_mode(s.db, "maybe")


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "pw"
    s, _ = make_services([spec("p", "p", comps=("writing", "reasoning"))])
    app = make_app(s.workers, "tok", s.executor.wake, web.WebApp(s))
    c = TestClient(TestServer(app))
    await c.start_server()
    assert (await c.post("/api/login", json={"password": "pw"})).status == 200
    yield c, s
    await c.close()


async def test_switching_auto_consent_on_answers_what_already_waits(client):
    from app.tasks import Status
    c, s = client
    ids = []
    for q in ("Нажать «Отправить» на сайте?", "Купить подписку за 10 $?"):
        tid = s.tasks.create(q, kind="web")
        s.tasks.update_checkpoint(tid, approval=approvals.stamp(q, "k"))
        s.tasks.set_status(tid, Status.WAITING, detail="approval")
        ids.append(tid)
    st = await (await c.get("/api/settings")).json()
    assert st["auto_approve"]["mode"] == "off"
    r = await c.post("/api/settings", json={"key": "auto_approve", "value": "safe"}, headers={"X-Bruce": "1"})
    assert r.status == 200 and (await r.json())["auto_approve"]["mode"] == "safe"
    assert s.tasks.get(ids[0])["status"] == "pending"  # answered «Да» and back in the queue
    assert s.tasks.get(ids[1])["status"] == "waiting"  # money: still the owner's decision
    assert [a["task"] for a in approvals.pending(s.tasks)] == [ids[1]]


async def test_kaggle_model_switch_in_the_web_settings(client):
    c, s = client
    st = await (await c.get("/api/settings")).json()
    assert st["kaggle_llm"]["on"] is True
    r = await c.post("/api/settings", json={"key": "kaggle_llm_on", "value": False}, headers={"X-Bruce": "1"})
    assert r.status == 200 and (await r.json())["kaggle_llm"]["on"] is False
    assert not s.kaggle_llm.ready()
