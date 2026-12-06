"""The web app: password and session, chat through tasks, approvals, model call log, files, the notify branch."""
import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app import monitor, web
from app.tasks import Status
from app.worker_api import make_app

from .conftest import spec

H = {"X-Bruce": "1"}


async def wait(pred, n=300):
    for _ in range(n):
        if await pred() if asyncio.iscoroutinefunction(pred) else pred():
            return True
        await asyncio.sleep(0.05)
    return False


@pytest.fixture
async def client(make_services, settings):
    settings.web_password = "correct horse"
    settings.worker_token = "tok"
    s, fake = make_services([spec("p", "p", comps=("writing", "reasoning", "coding"))])
    app = make_app(s.workers, "tok", s.executor.wake, web.WebApp(s))
    c = TestClient(TestServer(app))
    await c.start_server()
    s.executor.start()
    yield c, s, fake
    await s.executor.stop()
    await c.close()


async def login(c):
    r = await c.post("/api/login", json={"password": "correct horse"})
    assert r.status == 200


@pytest.mark.asyncio
async def test_login_required_and_wrong_password_locks(client):
    c, _s, _ = client
    assert (await c.get("/api/convs")).status == 401
    assert (await c.get("/")).status == 200  # the page itself loads (it shows the login form)
    assert (await c.get("/sw.js")).status == 200 and (await c.get("/static/manifest.webmanifest")).status == 200
    manifest = await (await c.get("/static/manifest.webmanifest")).json(content_type=None)
    for icon in manifest["icons"] + [{"src": "/static/apple-touch-icon.png"}]:  # every app icon is really served
        assert (await c.get(icon["src"])).status == 200, icon["src"]
    for _ in range(5):
        assert (await c.post("/api/login", json={"password": "nope"})).status == 401
    assert (await c.post("/api/login", json={"password": "correct horse"})).status == 429  # locked
    c.server.app[web.WEB_KEY].fails.clear()
    await login(c)
    assert (await c.get("/api/convs")).status == 200
    assert (await c.post("/api/convs", json={})).status == 403  # no X-Bruce header: refused
    # the worker API still wants its own token
    assert (await c.post("/worker/heartbeat", json={"name": "w"})).status == 401
    assert (await c.post("/worker/heartbeat", json={"name": "w", "capabilities": []},
                         headers={"Authorization": "Bearer tok"})).status == 200


@pytest.mark.asyncio
async def test_ui_refresh_preserves_chat_and_monitor_scroll(client):
    c, _s, _ = client
    response = await c.get("/static/app.js")
    assert response.status == 200
    script = await response.text()

    assert "box.scrollHeight - box.scrollTop - box.clientHeight < 50" in script
    assert "if (scroll || nearBottom) box.scrollTop = box.scrollHeight;" in script

    feed_refresh = script.split("async function pollFeed(first) {", 1)[1].split(
        "// browser notifications", 1
    )[0]
    assert 'feed.insertAdjacentHTML("afterbegin"' in feed_refresh
    assert "scrollTop" not in feed_refresh
    assert "scrollTo(" not in feed_refresh


@pytest.mark.asyncio
async def test_api_settings_returns_json(client):
    c, s, _ = client
    await login(c)
    version_dir = s.settings.data_dir / "update"
    version_dir.mkdir()
    (version_dir / "version.json").write_text(json.dumps({"rev": "test-revision"}), encoding="utf-8")

    response = await c.get("/api/settings")
    assert response.status == 200
    data = await response.json()
    assert {"version", "mode", "status", "claude", "upgrade", "work"} <= data.keys()
    assert data["version"] == {"rev": "test-revision"}
    assert data["mode"] == s.security.mode.value
    assert data["status"] == s.modes.mode.value


@pytest.mark.asyncio
async def test_api_settings_returns_json_error_when_collection_fails(client, monkeypatch):
    c, _s, _ = client
    await login(c)

    def fail(_services):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(web, "settings_view", fail)
    response = await c.get("/api/settings")
    assert response.status == 500
    assert await response.json() == {"error": "Не удалось загрузить настройки"}


@pytest.mark.asyncio
async def test_chat_message_becomes_a_task_and_the_answer_and_model_call_show(client):
    c, s, _fake = client
    await login(c)
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    r = await c.post(f"/api/convs/{cid}/send", json={"text": "Привет, как дела?"}, headers=H)
    tid = (await r.json())["task_id"]
    task = s.tasks.get(tid)
    assert task["kind"] == "chat" and task["chat_id"] == web.chat_of(cid)

    async def done():
        d = await (await c.get(f"/api/convs/{cid}/messages")).json()
        t = d["tasks"].get(str(tid))
        return t and t["status"] == "completed" and d
    assert await wait(done)
    d = await (await c.get(f"/api/convs/{cid}/messages")).json()
    assert d["conv"]["title"].startswith("Привет") and "answer from p" in d["tasks"][str(tid)]["result"]
    calls = await (await c.get(f"/api/calls?task={tid}")).json()
    assert calls and calls[0]["model"] == "p" and calls[0]["ok"]
    full = await (await c.get(f"/api/calls/{calls[0]['id']}")).json()
    assert "Привет, как дела?" in full["prompt"] and "answer from p" in full["output"]
    models = await (await c.get("/api/models")).json()
    assert models["models"][0]["stats"]["calls"] >= 1
    feed = await (await c.get("/api/feed?since=0&calls=0")).json()
    assert any(e["task_id"] == tid for e in feed["events"]) and feed["last_call"] >= 1
    detail = await (await c.get(f"/api/tasks/{tid}")).json()
    assert detail["events"] and detail["calls"]


@pytest.mark.asyncio
async def test_commands_approvals_and_answers(client):
    c, s, _ = client
    await login(c)
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    r = await (await c.post(f"/api/convs/{cid}/send", json={"text": "/upgrade agent agy"}, headers=H)).json()
    assert r["task_id"] is None and s.db.get_setting("upgrade_agent") == "antigravity"
    await c.post(f"/api/convs/{cid}/send", json={"text": "/stop"}, headers=H)
    assert s.security.mode.value == "MAINTENANCE"
    await c.post(f"/api/convs/{cid}/send", json={"text": "/resume"}, headers=H)
    # a waiting task: the web app answers its question
    from app.approvals import stamp
    from app.tasks import Status
    tid = s.tasks.create("x", kind="noop_kind", chat_id=web.chat_of(cid))
    s.tasks.checkpoint(tid, {"approval": stamp("Опубликовать?", "pub")})
    s.tasks.set_status(tid, Status.WAITING)
    feed = await (await c.get("/api/feed?since=0&calls=0")).json()
    assert feed["approvals"] and feed["approvals"][0]["task"] == tid
    ok = await (await c.post(f"/api/tasks/{tid}/approve", json={"key": "pub", "yes": True}, headers=H)).json()
    assert ok["ok"] and s.tasks.get(tid)["checkpoint"]["approvals"]["pub"] == "yes"
    st = await (await c.post("/api/settings", json={"key": "claude_mode", "value": "OFF"}, headers=H)).json()
    assert st["claude"]["mode"] == "OFF"
    assert (await c.post("/api/settings", json={"key": "nope", "value": 1}, headers=H)).status == 400


@pytest.mark.asyncio
async def test_files_upload_into_the_bin_and_no_path_escape(client, tmp_path):
    c, s, _ = client
    await login(c)
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    import aiohttp
    form = aiohttp.FormData()
    form.add_field("conv", str(cid))
    form.add_field("file", b"VIDEO", filename="../../evil clip.mp4", content_type="video/mp4")
    r = await (await c.post("/api/upload", data=form, headers=H)).json()
    path = r["files"][0]
    assert "evil clip.mp4" in path and "/inputs/web/" in path
    from app.editor import bin_files
    assert bin_files(s.db, web.chat_of(cid)) == [path]
    got = await c.get("/api/file", params={"path": path})
    assert got.status == 200 and await got.read() == b"VIDEO"
    outside = tmp_path.parent / "secret.txt"
    outside.write_text("no")
    assert (await c.get("/api/file", params={"path": str(outside)})).status == 404
    assert (await c.get("/api/file", params={"path": str(s.settings.data_dir / ".." / "secret.txt")})).status == 404


@pytest.mark.asyncio
async def test_web_task_questions_also_go_to_telegram(make_services):
    from app.bot import notify_owner
    s, _ = make_services([spec("p", "p")])
    web.init(s.db)
    sent = []

    class Bot:
        async def send_message(self, chat_id, text, **kw):
            sent.append((chat_id, text))
    tid = s.tasks.create("x", kind="chat", chat_id=web.chat_of(1))
    await notify_owner(Bot(), s, {**s.tasks.get(tid), "progress": "шаг 1 из 3"})
    assert not sent and any(e["detail"] == "шаг 1 из 3" for e in s.tasks.history(tid))
    await notify_owner(Bot(), s, {**s.tasks.get(tid), "approval": {"key": "k", "question": "Можно?"}})
    assert sent and sent[0][0] == s.settings.owner_telegram_ids[0]


def test_monitor_masks_secrets_and_vision(db):
    monitor.SECRETS[:] = ["supersecretvalue"]
    try:
        monitor.record(db, model="m", prompt=monitor.preview_messages(
            [{"role": "user", "content": [{"type": "text", "text": "ключ supersecretvalue"},
                                          {"type": "image_url", "image_url": {"url": "data:..."}}]}]),
            output="ok")
        row = monitor.calls(db, full=True)[0]
        assert "supersecretvalue" not in row["prompt"] and "[картинка]" in row["prompt"]
        assert json.loads(monitor.as_json(row))["model"] == "m"
    finally:
        monitor.SECRETS[:] = []


@pytest.mark.asyncio
async def test_planner_api_plan_and_schedules(client):
    c, s, _ = client
    await login(c)
    from app import schedule as sc
    from app import upgrade as up
    for text, prio in (("быстрее монтаж", "normal"), ("смешнее шутки", "high")):
        assert (await c.post("/api/plan/items", json={"text": text, "priority": prio}, headers=H)).status == 200
    d = await (await c.get("/api/plan")).json()
    assert [i["text"] for i in d["upgrade"]["queue"]] == ["смешнее шутки", "быстрее монтаж"]
    await c.post("/api/plan/items/reorder", json={"order": ["1", "2"]}, headers=H)
    await c.patch("/api/plan/items/2", json={"priority": "normal", "text": "смешнее шутки в роликах"}, headers=H)
    assert [i["text"] for i in up.ideas(s.db)] == ["быстрее монтаж", "смешнее шутки в роликах"]
    await c.patch("/api/plan/items/1", json={"status": "dismissed"}, headers=H)
    r = await (await c.post("/api/plan/items/2/now", headers=H)).json()
    assert s.tasks.get(r["task_id"])["kind"] == "upgrade"
    assert (await c.post("/api/plan/items/1/now", headers=H)).status == 409  # dismissed
    await c.patch("/api/plan/items/1", json={"status": "queued"}, headers=H)
    assert up.item(s.db, 1)["status"] == "queued"
    # schedules: the form, a phrase, a model chosen in advance, the web chat as the place for results
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    await c.post("/api/settings", json={"key": "owner_tz", "value": "Asia/Almaty"}, headers=H)
    r = await c.post("/api/schedules", json={"text": "новости про ИИ", "repeat": "days", "days": [0, 1, 2, 3, 4],
                                             "at": "9:00", "model": "p", "conv": cid}, headers=H)
    sid = (await r.json())["id"]
    row = sc.get(s.db, sid)
    assert row["model"] == "p" and row["at"] == "09:00" and web.is_web_chat(row["chat_id"])
    r = await c.post("/api/schedules", json={"phrase": "каждые 3 ч проверь сайт", "model": "free"}, headers=H)
    assert sc.get(s.db, (await r.json())["id"])["model"] == "free"
    assert (await c.post("/api/schedules", json={"phrase": "когда-нибудь"}, headers=H)).status == 400
    assert (await c.patch(f"/api/schedules/{sid}", json={"model": "nonsense"}, headers=H)).status == 400
    d = await (await c.get("/api/plan")).json()
    assert d["tz"] == "Asia/Almaty" and len(d["schedules"]) == 2 and any(m["id"] == "free" for m in d["models"])
    r = await (await c.post(f"/api/schedules/{sid}/run", headers=H)).json()
    t = s.tasks.get(r["task_id"])
    assert t["checkpoint"]["model"] == "p" and t["chat_id"] == web.chat_of(cid)
    await c.delete(f"/api/schedules/{sid}", headers=H)
    assert sc.get(s.db, sid) is None


@pytest.mark.asyncio
async def test_bugs_api(client):
    c, s, _ = client
    await login(c)
    from app import bugs
    bid = bugs.record(s.db, "KeyError: 'clips'", trace='File "/srv/app/editor.py", line 3, in handle\nKeyError: '
                                                       "'clips'", where="edit")
    d = await (await c.get("/api/plan")).json()
    assert d["bugs"]["items"][0]["id"] == bid and d["bugs"]["items"][0]["kind"] == "code"
    assert "editor.py" in (await (await c.get(f"/api/bugs/{bid}")).json())["report"]
    r = await (await c.post(f"/api/bugs/{bid}/ignore", headers=H)).json()
    assert "не исправляю" in r["message"] and bugs.get(s.db, bid)["status"] == "ignored"
    await c.post(f"/api/bugs/{bid}/reopen", headers=H)
    assert bugs.get(s.db, bid)["status"] == "open"
    r = await (await c.post("/api/bugs", json={"auto": False}, headers=H)).json()
    assert r["bugs"]["auto"] is False
    assert (await c.post(f"/api/bugs/{bid}/fix")).status == 403  # writes need the header
    # a plain request in the web chat goes to bug control
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    await c.post(f"/api/convs/{cid}/send", json={"text": "/bugs"}, headers=H)
    msgs = await (await c.get(f"/api/convs/{cid}/messages")).json()
    assert "Bug control" in json.dumps(msgs, ensure_ascii=False)


@pytest.mark.asyncio
async def test_every_telegram_command_works_in_the_web_chat(client):
    c, s, _ = client
    await login(c)
    s.memory.remember("люблю короткие ответы")
    cid = (await (await c.post("/api/convs", json={}, headers=H)).json())["id"]
    for cmd in ("/vm on", "/memory", "/tasks", "/models"):
        await c.post(f"/api/convs/{cid}/send", json={"text": cmd}, headers=H)
    msgs = [m for m in (await (await c.get(f"/api/convs/{cid}/messages")).json())["messages"] if m["role"] == "bruce"]
    texts = [m["text"] for m in msgs]
    assert len(texts) == 4 and not any("Команды" in t and "/deep" in t for t in texts)  # not the help text
    assert "короткие ответы" in texts[1]
    assert all("<b>" not in t for t in texts)


@pytest.mark.asyncio
async def test_rate_a_task_and_browser_errors_go_to_bug_control(client):
    c, s, _ = client
    await login(c)
    from app import bugs, reflect
    from app.tasks import Status
    tid = s.tasks.create("сделай видео", kind="video")
    s.tasks.set_status(tid, Status.COMPLETED)
    assert (await (await c.get(f"/api/tasks/{tid}")).json())["rating"] is None
    assert (await c.post(f"/api/tasks/{tid}/rate", json={"good": False})).status == 403  # writes need the header
    r = await c.post(f"/api/tasks/{tid}/rate", json={"good": False, "note": "не тот голос"}, headers=H)
    assert r.status == 200 and reflect.rating(s.db, tid) is False
    assert (await (await c.get(f"/api/tasks/{tid}")).json())["rating"] is False
    await c.post(f"/api/tasks/{tid}/rate", json={"good": True}, headers=H)  # changing one's mind replaces it
    assert reflect.rating(s.db, tid) is True
    assert (await c.post("/api/tasks/999999/rate", json={"good": True}, headers=H)).status == 404
    # a JavaScript error in the browser becomes a bug, cut to size
    r = await c.post("/api/client-error", json={"message": "TypeError: x is undefined" + "!" * 5000,
                                                "stack": "at loadLive (app.js:900)", "where": "live"}, headers=H)
    assert r.status == 200
    items = bugs.all_(s.db)
    bug = next(b for b in items if "TypeError: x is undefined" in b["sample"])
    assert bug["source"] == "web" and bug["kind"] == "code"
    assert bug["title"].startswith("[web/live]")
    assert bug["trace"] == "at loadLive (app.js:900)"
    assert all(len(b["sample"]) <= 1100 for b in items)
    assert (await c.post("/api/client-error", json={"message": ""}, headers=H)).status == 200  # empty: ignored
    assert len(bugs.all_(s.db)) == len(items)


@pytest.mark.asyncio
async def test_task_search_and_retry_with_a_remark(client):
    c, s, _ = client
    await login(c)
    from app.tasks import Status
    a = s.tasks.create("сделай видео про кота", kind="video", goal="Видео про кота")
    b = s.tasks.create("напиши стих про море", kind="writing", goal="Стих про море")
    for t in (a, b):
        s.tasks.set_status(t, Status.FAILED, error="x")
    found = [t["id"] for t in (await (await c.get("/api/tasks?q=кота")).json())["tasks"]]
    assert a in found and b not in found
    assert [t["id"] for t in (await (await c.get(f"/api/tasks?q=%23{b}")).json())["tasks"]] == [b]
    assert (await (await c.get("/api/tasks?q=100%25")).json())["tasks"] == []  # wildcards are plain text
    assert (await c.post(f"/api/tasks/{a}/retry", json={})).status == 403
    r = await (await c.post(f"/api/tasks/{a}/retry", json={"note": "покороче"}, headers=H)).json()
    new = s.tasks.get(r["id"])
    assert new["kind"] == "video" and new["goal"] == "Видео про кота" and new["id"] != a
    assert new["request"].startswith("сделай видео про кота") and "покороче" in new["request"] and f"#{a}" in new["request"]
    r = await (await c.post(f"/api/tasks/{b}/retry", json={}, headers=H)).json()
    assert s.tasks.get(r["id"])["request"] == "напиши стих про море"


@pytest.mark.asyncio
async def test_owner_hint_reaches_the_next_calls_of_the_task_and_its_steps(client):
    c, s, _ = client
    await login(c)
    from app.tasks import hints_block, hints_for
    root = s.tasks.create("сделай игру змейка", kind="deep", goal="Змейка")
    step = s.tasks.create("код змейки", kind="code", parent_id=root)
    other = s.tasks.create("стих", kind="writing")
    assert (await c.post(f"/api/tasks/{root}/hint", json={"text": "сделай поле 30×30"})).status == 403
    assert (await c.post(f"/api/tasks/{root}/hint", json={"text": "  "}, headers=H)).status == 400
    assert (await c.post(f"/api/tasks/{root}/hint", json={"text": "сделай поле 30×30"}, headers=H)).status == 200
    assert hints_for(s.db, step) == ["сделай поле 30×30"] and hints_for(s.db, other) == []
    assert "поле 30×30" in hints_block(s.db, step)
    assert "поле 30×30" in s.manager._system("x", False, s.tasks.get(step))  # the next model call sees it
    assert "поле 30×30" not in s.manager._system("x", False, s.tasks.get(other))
    ev = s.db.all("SELECT detail FROM task_events WHERE task_id=?", (root,))
    assert any("подсказка владельца" in (e["detail"] or "") for e in ev)


@pytest.mark.asyncio
async def test_search_chats_by_title_and_text(client):
    c, s, _ = client
    await login(c)
    a = (await (await c.post("/api/convs", json={"title": "Игра змейка"}, headers=H)).json())["id"]
    b = (await (await c.post("/api/convs", json={"title": "Разное"}, headers=H)).json())["id"]
    s.db.execute("INSERT INTO web_messages(conv_id, role, text, at) VALUES(?,?,?,?)",
                 (b, "user", "сделай логотип для кафе", 1.0))
    ids = lambda r: [x["id"] for x in r]  # noqa: E731
    assert ids(await (await c.get("/api/convs?q=змейка")).json()) == [a]
    assert ids(await (await c.get("/api/convs?q=логотип")).json()) == [b]
    assert ids(await (await c.get("/api/convs?q=100%25")).json()) == []
    assert set(ids(await (await c.get("/api/convs")).json())) >= {a, b}


def test_client_ip_and_https_behind_the_domain_proxy():
    """The public domain goes through Caddy: the lockout must count the visitor, not the proxy, and the
    session cookie must be Secure; a Tailscale device or a direct client cannot fake its address."""
    from aiohttp.test_utils import make_mocked_request
    from app.web import client_ip, is_https

    def req(remote, headers):
        r = make_mocked_request("POST", "/api/login", headers=headers)
        return r.clone(remote=remote)
    via_proxy = req("172.18.0.5", {"X-Forwarded-For": "6.6.6.6, 203.0.113.9", "X-Forwarded-Proto": "https"})
    assert client_ip(via_proxy) == "203.0.113.9" and is_https(via_proxy)
    tailnet = req("100.64.1.2", {"X-Forwarded-For": "1.2.3.4", "X-Forwarded-Proto": "https"})
    assert client_ip(tailnet) == "100.64.1.2" and not is_https(tailnet)
    direct = req("8.8.8.8", {"X-Forwarded-For": "1.2.3.4"})
    assert client_ip(direct) == "8.8.8.8"


@pytest.mark.asyncio
async def test_own_look_is_kept_on_the_server_and_stability_shows(client):
    """Theme «KARA»: the owner's background and KARA's portrait are stored on his server (not in git) and
    served only after login; anything but a JPEG is refused; the feed reports the day's stability."""
    import base64
    c, s, _ = client
    assert (await c.get("/api/look/avatar")).status == 401
    await login(c)
    h = {"X-Bruce": "1"}
    assert await (await c.get("/api/look")).json() == {"bg": None, "avatar": None}
    jpeg = b"\xff\xd8\xff\xe0" + b"0" * 100
    r = await c.post("/api/look", json={"kind": "avatar", "data": "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()},
                     headers=h)
    assert r.status == 200
    got = await c.get("/api/look/avatar")
    assert got.status == 200 and await got.read() == jpeg
    assert (await (await c.get("/api/look")).json())["avatar"]
    bad = await c.post("/api/look", json={"kind": "avatar", "data": base64.b64encode(b"<svg/>").decode()}, headers=h)
    assert bad.status == 400
    assert (await c.post("/api/look", json={"kind": "../x", "data": ""}, headers=h)).status == 404
    assert (await c.post("/api/look", json={"kind": "avatar", "clear": True}, headers=h)).status == 200
    assert (await c.get("/api/look/avatar")).status == 404
    a = s.tasks.create("x", kind="deep", goal="a")
    b = s.tasks.create("y", kind="deep", goal="b")
    from app.tasks import Status
    s.tasks.set_status(a, Status.COMPLETED, result="ok")
    s.tasks.set_status(b, Status.FAILED, error="no")
    feed = await (await c.get("/api/feed")).json()
    assert feed["stability"] == 50


def test_waiting_for_a_subtask_is_not_waiting_for_the_owner(make_services):
    """Task #84 showed «ждёт вас» while it only waited for its coding sub-task (05.12.2026): the view says what
    the task is waiting for, so the web app says «ждёт вас» only when an answer is really needed."""
    s, _ = make_services([spec("p", "p")])
    parent = s.tasks.create("цикл", kind="noop_kind")
    s.tasks.update_checkpoint(parent, waiting_on=[parent + 1])
    s.tasks.set_status(parent, Status.WAITING)
    v = web.task_view(s, s.tasks.get(parent))
    assert v["waiting_on"] == [parent + 1] and not v["approval"]
    s.tasks.update_checkpoint(parent, approval={"key": "k", "question": "Выкатить?"})
    s.tasks.set_status(parent, Status.COMPLETED)
    assert web.task_view(s, s.tasks.get(parent))["waiting_on"] == []


async def test_limits_tab_shows_usage_rests_and_budgets(client):
    """The owner (05.12.2026): a tab to follow the AI models' limits — who rests after a limit and until when."""
    import time as _t
    c, s, _ = client
    await login(c)
    s.db.set_setting("agent_rest_until:antigravity", _t.time() + 3600)
    from app.native_media import IMAGE_MODELS, MUSIC_MODEL, TTS_MODELS, NativeMedia
    s.videos.native = NativeMedia(s.db, "test-key")
    voice_until = _t.time() + 1800
    s.db.set_setting(f"native_rest:{TTS_MODELS[0]}", voice_until)
    s.db.set_setting(f"native_why:{TTS_MODELS[0]}", "сбой аудио")
    monitor.record(s.db, model="antigravity", task=None, prompt="x", ok=False, source="agent",
                   error="Resets in 151h47m55s: quota exhausted")
    r = await c.get("/api/limits")
    assert r.status == 200
    d = await r.json()
    m = d["models"][0]
    assert m["id"] == "p" and {"minute", "rpm", "day", "rpd", "resume_in_s"} <= set(m)
    agy = next(a for a in d["agents"] if a["id"] == "antigravity")
    assert agy["rest_until"] and agy["calls_24h"] == 1 and "Resets in 151h" in agy["last_limit"]
    assert {b["id"] for b in d["brains"]} == {"chatgpt", "antigravity-brain"}
    voice, music, image = d["generators"]
    assert voice["state"] == "отдыхает" and voice["resting_until"] == voice_until
    assert voice["why"] == "сбой аудио"
    assert music["state"] == image["state"] == "работает"
    assert music["resting_until"] is image["resting_until"] is None
    assert {"used", "budget"} <= set(d["upgrade"]) and "cost" in d["month"]
    page = await (await c.get("/static/app.js")).text()
    html = await (await c.get("/static/index.html")).text()
    assert "loadLimits" in page and "/api/limits" in page
    assert "limitGenerators" in page and "Встроенные генераторы" in html


async def test_limits_are_detailed_and_the_rating_ranks_models_by_facts(client):
    """The owner (05.12.2026): «лимиты подробнее» and a «Рейтинг» tab."""
    import time as _t
    c, s, _ = client
    await login(c)
    m = s.router.models[0]
    now = _t.time()
    for i, ok in enumerate((1, 1, 0)):
        s.db.execute("INSERT INTO usage(provider, model, task_id, prompt_tokens, completion_tokens, cost_usd, latency_ms,"
                     " ok, error, at) VALUES(?,?,?,?,?,?,?,?,?,?)", (m.provider, m.model, None, 100, 50, 0, 800, ok,
                                                                 None if ok else "HTTP 429", now - 60 * i))
    d = await (await c.get("/api/limits")).json()
    x = d["models"][0]
    assert x["day"] == 3 and x["left"] == m.rpd - 3 and x["tokens_in"] == 300 and x["tokens_out"] == 150
    assert x["failed"] == 1 and x["limited"] == 1 and x["avg_ms"] == 800 and x["hour"] == 3
    assert d["providers"][0]["provider"] == m.provider and d["providers"][0]["day"] == 3
    assert "free_left" in d
    for ok in (1, 1, 1, 0):
        monitor.record(s.db, model=m.id, task=None, prompt="x", ok=bool(ok), latency_ms=1200)
    r = await (await c.get("/api/rating")).json()
    top = r["models"][0]
    assert top["place"] == 1 and {"effective", "ok_7d", "bench", "calls_7d", "up", "down"} <= set(top)
    assert r["facts"]["weight"] == 0 and r["facts"]["ramp_days"] == 14  # the rating starts with strength first
    me = next(y for y in r["models"] if y["id"] == m.id)
    assert me["calls_7d"] == 4 and me["ok_7d"] == 0.75
    page = await (await c.get("/static/index.html")).text()
    assert 'data-view="rating"' in page and "loadRating" in await (await c.get("/static/app.js")).text()


@pytest.mark.asyncio
async def test_rating_api_returns_seven_daily_shares_for_top_five_models(client, monkeypatch):
    from datetime import datetime, timezone
    from tests.conftest import spec

    c, s, _ = client
    await login(c)
    now = datetime(2026, 12, 6, 12, tzinfo=timezone.utc).timestamp()
    monkeypatch.setattr(web.time, "time", lambda: now)
    best = [spec(f"best-{i}", f"provider-{i}", quality=10) for i in range(5)]
    s.router.models.extend(best + [spec("lower", "provider-lower", quality=1)])
    monitor._init(s.db)

    def call(model, day, ok, source="model"):
        at = datetime.fromisoformat(f"{day}T12:00:00+00:00").timestamp()
        s.db.execute("INSERT INTO model_calls(at, model, source, latency_ms, ok) VALUES(?,?,?,?,?)",
                     (at, model, source, 7000, int(ok)))

    call("best-0", "2026-11-30", True)
    call("best-0", "2026-11-30", True)
    call("best-0", "2026-11-30", False)
    call("best-0", "2026-12-01", False)
    call("best-0", "2026-12-03", True)
    call("best-1", "2026-12-02", True, source="agent")  # other call sources do not enter the graph
    call("best-1", "2026-12-04", True)
    call("lower", "2026-12-05", True)

    result = await (await c.get("/api/rating")).json()
    trend = result["trend"]
    assert trend["days"] == ["2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03",
                              "2026-12-04", "2026-12-05", "2026-12-06"]
    assert [model["id"] for model in trend["models"]] == [f"best-{i}" for i in range(5)]
    assert [len(model["values"]) for model in trend["models"]] == [7] * 5
    assert trend["models"][0]["values"] == [round(2 / 3, 3), 0.0, None, 1.0, None, None, None]
    assert trend["models"][1]["values"] == [None, None, None, None, 1.0, None, None]
    assert all(value is None for model in trend["models"][2:] for value in model["values"])
    assert {"models", "facts", "bench_at"} <= set(result)
    assert {"effective", "ok_7d", "bench", "calls_7d", "up", "down"} <= set(result["models"][0])
    page = await (await c.get("/static/app.js")).text()
    html = await (await c.get("/static/index.html")).text()
    assert "renderRatingTrend" in page and 'id="ratingTrend"' in html
