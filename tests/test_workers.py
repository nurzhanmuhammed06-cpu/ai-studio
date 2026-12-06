"""Remote workers (R4): leases, the Worker API with the real agent, Unity/Blender flows, VM auto start/stop."""
import asyncio
import json
import socket
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

from app import approvals
from app.intent import quick_intent
from app.remote import IDLE_STOP_S, gimp_script_error, idle_vm_check, parse_script, parse_unity_files
from app.workers import MAX_JOB_ATTEMPTS, WorkerHub

from .conftest import OWNER, FakeLLM, spec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
import agent as worker_agent  # noqa: E402


def test_hub_lease_expiry_and_idempotency(db, tmp_path):
    hub = WorkerHub(db, tmp_path, lease_s=10)
    j1 = hub.enqueue(None, "unity", {"a": 1}, "k1", now=100)
    assert hub.enqueue(None, "unity", {"a": 2}, "k1", now=101) == j1  # same key → same job
    assert hub.lease("w", ["shell"], now=102) is None                 # cannot do unity
    job = hub.lease("w", ["unity"], now=102)
    assert job["id"] == j1 and job["payload"] == {"a": 1}
    assert hub.lease("w2", ["unity"], now=103) is None                # already leased
    assert hub.progress(j1, "w", "half", now=108)                     # extends to 118
    assert hub.lease("w2", ["unity"], now=115) is None
    job = hub.lease("w2", ["unity"], now=120)                          # w went silent → re-leased
    assert job and hub.get(j1)["worker"] == "w2"
    assert not hub.progress(j1, "w", "late", now=121)                 # the old worker is told to stop
    for t in range(MAX_JOB_ATTEMPTS - 2):
        hub.lease("w3", ["unity"], now=200 + 100 * t)
    hub.expire_leases(now=10_000)
    assert hub.get(j1)["status"] == "failed" and "пропал" in hub.get(j1)["error"]


def test_hub_skips_cancelled_tasks_and_complete_is_idempotent(make_services):
    s, _ = make_services([spec("p", "p")])
    hub = s.workers
    tid = s.tasks.create("x", kind="remote")
    jid = hub.enqueue(tid, "shell", {"cmd": "echo"}, "shell:x")
    s.tasks.cancel(tid)
    assert hub.lease("w", ["shell"]) is None
    tid2 = s.tasks.create("y", kind="remote")
    jid2 = hub.enqueue(tid2, "shell", {"cmd": "echo"}, "shell:y")
    assert hub.lease("w", ["shell"])["id"] == jid2
    assert hub.save_file(jid2, "w", "../evil", b"x") is None
    assert hub.save_file(jid2, "w", "out.txt", b"hi")
    assert hub.complete(jid2, "w", True, {"exit_code": 0})
    assert hub.complete(jid2, "w", False, {}, "again")                # repeated report: no change
    j = hub.get(jid2)
    assert j["status"] == "done" and j["files"] == ["out.txt"]
    assert hub.get(jid)["status"] == "queued"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.asyncio
async def test_api_with_real_agent_runs_win_command(make_services, tmp_path):
    from app.worker_api import serve
    s, _ = make_services([spec("p", "p")])
    s.executor.min_defer_s = 0.2
    port = _free_port()
    runner = await serve(s.workers, "tok-123", port, on_change=s.executor.wake)
    env = tmp_path / "w.env"
    env.write_text(f"CORE_URL=http://127.0.0.1:{port}\nWORKER_TOKEN=tok-123\nWORKER_NAME=test-box\n"
                   f"WORK_DIR={tmp_path / 'work'}\n")
    proc = await asyncio.create_subprocess_exec(sys.executable, str(ROOT / "worker/agent.py"), "--env", str(env),
                                                "--once", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    s.executor.start()
    try:
        for _ in range(100):
            if s.workers.online("shell"):
                break
            await asyncio.sleep(0.1)
        assert s.workers.list()[0]["name"] == "test-box"
        tid = s.tasks.create("echo hello-from-worker", kind="remote", chat_id=OWNER)
        s.executor.wake()
        for _ in range(300):
            t = s.tasks.get(tid)
            if t["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.1)
        assert t["status"] == "completed", t["error"]
        assert "hello-from-worker" in t["result"] and "код выхода 0" in t["result"]
        await asyncio.wait_for(proc.wait(), 20)
    finally:
        if proc.returncode is None:
            proc.kill()
        await s.executor.stop()
        await runner.cleanup()


@pytest.mark.asyncio
async def test_api_rejects_bad_token(make_services):
    import httpx
    from app.worker_api import serve
    s, _ = make_services([spec("p", "p")])
    port = _free_port()
    runner = await serve(s.workers, "right", port)
    try:
        async with httpx.AsyncClient() as c:
            r = await c.post(f"http://127.0.0.1:{port}/worker/lease", json={"name": "w", "capabilities": ["shell"]},
                             headers={"Authorization": "Bearer wrong"})
            assert r.status_code == 401
            assert (await c.get(f"http://127.0.0.1:{port}/health")).text == "ok"
    finally:
        await runner.cleanup()


GAME = {"name": "Ball Run", "title": "Шар", "about": "Катим шар", "controls": "стрелки",
        "files": {"Assets/Scripts/Game.cs": "class Game {}", "../evil.cs": "x", "Assets/readme.txt": "no"}}


def test_parsers():
    g = parse_unity_files(json.dumps(GAME))
    assert g["name"] == "BallRun" and list(g["files"]) == ["Assets/Scripts/Game.cs"]
    with pytest.raises(ValueError):
        parse_unity_files('{"files": {"evil.cs": "x"}}')
    assert parse_script('```json\n{"title":"t","script":"import bpy\\nprint(1) # long enough"}\n```')["title"] == "t"
    assert quick_intent("сделай игру в юнити про шарик") == "unity"
    assert quick_intent("сделай 3d модель машины в блендере") == "blender"
    assert quick_intent("нарисуй в фотошопе постер") == "image"
    assert quick_intent("сделай игру змейка") == "deep"


def test_agent_helpers():
    log = ("Assets/Scripts/Game.cs(3,5): error CS0103: The name 'foo' does not exist\n"
           "Scripts have compiler errors.\nsomething else\n")
    errs = worker_agent.unity_errors(log)
    assert len(errs) == 2 and "CS0103" in errs[0]
    assert worker_agent.safe_rel("Assets/A.cs", "Assets/") == "Assets/A.cs"
    assert worker_agent.safe_rel("Assets/../x.cs", "Assets/") is None
    assert worker_agent.safe_rel("C:/x.cs") is None


@pytest.mark.parametrize("log", ["No valid license", "License has expired", "Personal activation required"])
def test_unity_license_errors_are_recognized_from_logs(log):
    assert worker_agent.unity_license_error(log)


def _unity_job_with_license_log(tmp_path, precheck_log, precheck_code=0):
    class FakeJob:
        id = 1
        payload = {"project": "TestGame", "files": {"Assets/Scripts/Game.cs": "class Game {}"}}

        def __init__(self):
            import threading
            self.stopped = threading.Event()
            self.commands = []

        def say(self, _text):
            pass

        def run(self, args, *, cwd, timeout, env=None, log_file=None):
            self.commands.append(args)
            if "-createProject" in args:
                project = Path(args[args.index("-createProject") + 1])
                (project / "ProjectSettings").mkdir(parents=True)
                return 0, ""
            if "WayneBuild.CheckLicense" in args:
                log = Path(args[args.index("-logFile") + 1])
                log.write_text(precheck_log, encoding="utf-8")
                return precheck_code, ""
            if "WayneBuild.BuildWindows" in args:
                return 1, "build failed"
            raise AssertionError(f"unexpected Unity invocation: {args}")

    return FakeJob()


def test_unity_license_precheck_fails_fast_when_no_active_license(tmp_path):
    job = _unity_job_with_license_log(tmp_path, "No valid Unity Editor license found", precheck_code=1)
    result = worker_agent.job_unity(job, tmp_path, {"unity": "Unity.exe"})

    assert result["ok"] is True
    assert result["result"]["fatal"] is True
    assert "нет активной лицензии" in result["result"]["errors"][0]
    assert "Unity Hub" in result["result"]["errors"][0]
    assert len(job.commands) == 2
    assert "WayneBuild.CheckLicense" in job.commands[1]
    assert not (tmp_path / "unity" / "TestGame" / "Assets/Scripts/Game.cs").exists()


def test_unity_license_precheck_requires_editor_confirmation(tmp_path):
    job = _unity_job_with_license_log(tmp_path, "Unity Editor initialized")
    result = worker_agent.job_unity(job, tmp_path, {"unity": "Unity.exe"})

    assert result["result"]["fatal"] is True
    assert "не удалось подтвердить активную лицензию" in result["result"]["errors"][0]
    assert len(job.commands) == 2


def test_unity_license_precheck_allows_build_after_editor_confirmation(tmp_path):
    job = _unity_job_with_license_log(tmp_path, worker_agent.LICENSE_PREFLIGHT_OK)
    result = worker_agent.job_unity(job, tmp_path, {"unity": "Unity.exe"})

    assert any("WayneBuild.BuildWindows" in command for command in job.commands)
    assert result["result"].get("fatal") is not True


class FakeVM:
    name = "vm1"
    ip = ""

    def __init__(self):
        self.calls = []

    async def start(self):
        self.calls.append("start")

    async def stop(self):
        self.calls.append("stop")


@pytest.mark.asyncio
async def test_unity_game_vm_autostart_fix_round_and_autostop(make_services, tmp_path):
    def responder(messages):
        system = messages[0]["content"]
        if "Сборка игры не прошла" in system:
            assert "CS0103" in messages[-1]["content"]
            return json.dumps({"files": {"Assets/Scripts/Game.cs": "class Game { /* fixed */ }"}})
        if "Unity-разработчик" in system:
            return json.dumps(GAME, ensure_ascii=False)
        return "ok"

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    vm = FakeVM()
    s.vm = s.remote.vm = vm
    s.executor.min_defer_s = 0.1
    tid = s.tasks.create("сделай игру в юнити", kind="unity", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=300):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        assert "Шар" in s.tasks.get(tid)["checkpoint"]["approval"]["question"]
        approvals.decide(s.tasks, tid, "unity", True)
        s.executor.wake()
        assert await wait(lambda: "start" in vm.calls)                   # no worker → VM switched on
        assert s.db.get_setting("vm_auto_started_at")
        hub = s.workers
        hub.heartbeat("azure-win", ["shell", "unity"])                   # the worker comes up
        s.executor.wake()
        assert await wait(lambda: bool(hub.active()))
        job = hub.lease("azure-win", ["unity"])
        assert job["payload"]["files"] == {"Assets/Scripts/Game.cs": "class Game {}"}
        hub.complete(job["id"], "azure-win", True, {"built": False, "errors": ["Game.cs(1,1): error CS0103: x"]})
        s.executor.wake()
        assert await wait(lambda: bool(hub.active()))                    # round 2 queued with the fix
        job2 = hub.lease("azure-win", ["unity"])
        assert "fixed" in job2["payload"]["files"]["Assets/Scripts/Game.cs"]
        z = tmp_path / "b.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("BallRun/BallRun.exe", "MZ")
        hub.save_file(job2["id"], "azure-win", "build.zip", z.read_bytes())
        hub.save_file(job2["id"], "azure-win", "shot.png", b"\x89PNG")
        hub.complete(job2["id"], "azure-win", True, {"built": True, "exe": "BallRun/BallRun.exe"})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] in ("completed", "failed"))
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "Шар" in t["result"] and "BallRun/BallRun.exe" in t["result"] and "сборок: 2" in t["result"]
    assert Path(t["checkpoint"]["zip"]).exists() and Path(t["checkpoint"]["screenshot"]).exists()
    # nothing more to do → after the idle time KARA switches the VM off, once
    assert await idle_vm_check(s, now=time.time() + 60) is None
    msg = await idle_vm_check(s, now=time.time() + IDLE_STOP_S + 5)
    assert msg and "выключил" in msg and vm.calls == ["start", "stop"]
    assert await idle_vm_check(s, now=time.time() + 2 * IDLE_STOP_S) is None


@pytest.mark.asyncio
async def test_without_vm_or_worker_the_owner_gets_instructions(make_services):
    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("Get-Date", kind="remote", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(5)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "failed" and "docs/09-worker.md" in t["error"]


@pytest.mark.asyncio
async def test_blender_script_prefers_photoshop_only_when_present(make_services):
    def responder(messages):
        return json.dumps({"title": "Домик", "about": "низкополигональный", "script": "import bpy  # build scene here"})
    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    s.workers.heartbeat("azure-win", ["shell", "blender", "gimp"])
    img = s.tasks.create("нарисуй постер", kind="image", chat_id=OWNER)
    bl = s.tasks.create("домик", kind="blender", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
    finally:
        await s.executor.stop()
    assert s.tasks.get(img)["checkpoint"]["app"] == "gimp"
    assert s.tasks.get(bl)["checkpoint"]["app"] == "blender"
    assert "Blender: Домик" in s.tasks.get(bl)["checkpoint"]["approval"]["question"]


@pytest.mark.asyncio
async def test_unity_orders_assets_from_blender_and_gimp(make_services, tmp_path):
    game = {**GAME, "files": {"Assets/Scripts/Game.cs": "class Game {}"},
            "assets": [{"name": "ship", "kind": "model", "prompt": "космический корабль"},
                       {"name": "bg", "kind": "image", "prompt": "фон космоса"},
                       {"name": "bad name!", "kind": "video", "prompt": "x"}]}

    def responder(messages):
        system = messages[0]["content"]
        if "Unity-разработчик" in system:
            return json.dumps(game, ensure_ascii=False)
        return json.dumps({"title": "ресурс", "about": "a", "script": "import bpy  # make the asset"})

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win", ["shell", "unity", "blender", "gimp"])
    tid = s.tasks.create("игра в юнити про космос", kind="unity", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=300):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    def finish(job, name, data):
        z = tmp_path / f"{job['id']}.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr(name, data)
        hub.save_file(job["id"], "azure-win", "out.zip", z.read_bytes())
        hub.complete(job["id"], "azure-win", True, {"done": True, "outputs": [name]})

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        approvals.decide(s.tasks, tid, "unity", True)
        s.executor.wake()
        jobs = {}
        for _ in range(2):  # the two asset sub-tasks need no extra approval
            assert await wait(lambda: any(j["capability"] in ("blender", "gimp") and j["status"] == "queued"
                                          for j in hub.active()))
            j = hub.lease("azure-win", ["blender", "gimp"])
            jobs[j["capability"]] = j
        finish(jobs["blender"], "ship.fbx", b"FBX-DATA")
        finish(jobs["gimp"], "bg.png", b"PNG-DATA")
        s.executor.wake()
        assert await wait(lambda: any(j["capability"] == "unity" for j in hub.active()))
        uj = hub.lease("azure-win", ["unity"])
        import base64
        assert {k: base64.b64decode(v) for k, v in uj["payload"]["assets"].items()} == {
            "Assets/Resources/Models/ship.fbx": b"FBX-DATA", "Assets/Resources/Images/bg.png": b"PNG-DATA"}
        hub.complete(uj["id"], "azure-win", True, {"built": True, "exe": "BallRun/BallRun.exe"})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] in ("completed", "failed"))
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "ресурсов готово: 2 из 2" in t["result"]
    kids = [x for x in s.tasks.list(limit=50) if x["parent_id"] == tid]
    assert sorted(k["kind"] for k in kids) == ["blender", "image"]


@pytest.mark.asyncio
async def test_art_director_sends_a_weak_asset_back_once(make_services, tmp_path):
    game = {**GAME, "files": {"Assets/Scripts/Game.cs": "class Game {}"},
            "assets": [{"name": "ship", "kind": "model", "prompt": "космический корабль"}]}
    looked = []

    def responder(messages):
        system = messages[0]["content"]
        if "Unity-разработчик" in system:
            return json.dumps(game, ensure_ascii=False)
        if "арт-директор" in system:
            looked.append(messages[-1]["content"][1]["image_url"]["url"][:22])
            return '{"score": 3, "verdict": "каша", "fixes": ["сделай форму корабля читаемой"]}' if len(looked) == 1 \
                else '{"score": 8, "verdict": "ок", "fixes": []}'
        return json.dumps({"title": "ресурс", "about": "a", "script": "import bpy  # make the asset"})

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing", "vision"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win", ["shell", "unity", "blender"])
    tid = s.tasks.create("игра в юнити", kind="unity", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=300):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    def finish(job, data):
        z = tmp_path / f"{job['id']}.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("ship.fbx", data)
            zf.writestr("render.png", b"\x89PNG")
        hub.save_file(job["id"], "azure-win", "out.zip", z.read_bytes())
        hub.save_file(job["id"], "azure-win", "preview.png", b"\x89PNG")
        hub.complete(job["id"], "azure-win", True, {"done": True, "outputs": ["ship.fbx", "render.png"]})

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        approvals.decide(s.tasks, tid, "unity", True)
        s.executor.wake()
        assert await wait(lambda: any(j["capability"] == "blender" for j in hub.active()))
        first = hub.lease("azure-win", ["blender"])
        finish(first, b"BAD")
        s.executor.wake()
        assert await wait(lambda: any(j["capability"] == "blender" for j in hub.active()))  # ordered again
        second = hub.lease("azure-win", ["blender"])
        assert "отклонена арт-директором" in s.tasks.get(hub.get(second["id"])["task_id"])["request"]
        finish(second, b"GOOD")
        s.executor.wake()
        assert await wait(lambda: any(j["capability"] == "unity" for j in hub.active()))
        uj = hub.lease("azure-win", ["unity"])
        import base64
        assert base64.b64decode(uj["payload"]["assets"]["Assets/Resources/Models/ship.fbx"]) == b"GOOD"
    finally:
        await s.executor.stop()
    assert looked == ["data:image/png;base64,"] * 2
    reviews = s.tasks.get(tid)["checkpoint"]["asset_reviews"]
    assert reviews["ship"]["tries"] == 2 and reviews["ship"]["score"] == 8


@pytest.mark.asyncio
async def test_unity_build_screenshot_review_asks_for_one_more_round(make_services):
    fixes = []

    def responder(messages):
        system = messages[0]["content"]
        if "Сборка игры не прошла" in system:
            fixes.append(messages[-1]["content"])
            return json.dumps({"files": {"Assets/Scripts/Game.cs": "class Game { /* prettier */ }"}})
        if "Unity-разработчик" in system:
            return json.dumps({**GAME, "files": {"Assets/Scripts/Game.cs": "class Game {}"}}, ensure_ascii=False)
        if "арт-директор" in system:
            return '{"score": 2, "verdict": "серый экран", "fixes": ["добавь цвет и свет"]}'
        return "ok"

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing", "vision"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win", ["unity"])
    tid = s.tasks.create("игра в юнити", kind="unity", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=300):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        approvals.decide(s.tasks, tid, "unity", True)
        s.executor.wake()
        assert await wait(lambda: bool(hub.active()))
        j = hub.lease("azure-win", ["unity"])
        hub.save_file(j["id"], "azure-win", "shot.png", b"\x89PNG" + b"0" * 500)
        hub.complete(j["id"], "azure-win", True, {"built": True})
        s.executor.wake()
        assert await wait(lambda: bool(hub.active()))
        j2 = hub.lease("azure-win", ["unity"])
        assert "prettier" in j2["payload"]["files"]["Assets/Scripts/Game.cs"]
        hub.complete(j2["id"], "azure-win", True, {"built": True})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] == "completed")
    finally:
        await s.executor.stop()
    assert fixes and "добавь цвет и свет" in fixes[0]


def test_worker_coming_online_wakes_waiting_tasks(make_services):
    s, _ = make_services([spec("p", "p")])
    tid = s.tasks.create("x", kind="unity")
    s.tasks.defer(tid, time.time() + 600, "жду рабочего")
    s.workers.heartbeat("w", ["unity"])
    assert s.db.one("SELECT not_before FROM tasks WHERE id=?", (tid,))["not_before"] == 0


WEBGL_PAGE = """<!doctype html><html><body style="margin:0"><canvas id="c" width="640" height="360"></canvas>
<script>
fetch('Build/game.data').then(r => r.text()).then(t => {   // like Unity: data loaded over HTTP, not file://
  const x = document.getElementById('c').getContext('2d'); let f = 0;
  (function loop() { f++; x.fillStyle = '#123'; x.fillRect(0, 0, 640, 360); x.fillStyle = '#e83';
    x.fillRect((f * 4) % 600, 150, 40, 40); x.fillText(t, 10, 20); requestAnimationFrame(loop); })();
});
</script></body></html>"""


@pytest.mark.asyncio
async def test_unity_webgl_copy_is_playtested_in_the_browser(make_services, monkeypatch, tmp_path):
    pytest.importorskip("playwright.async_api")  # the exam sandbox has no browser
    from .test_studio import CHROME
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)

    def responder(messages):
        system = messages[0]["content"]
        if "Unity-разработчик" in system:
            return json.dumps({**GAME, "files": {"Assets/Scripts/Game.cs": "class Game {}"}}, ensure_ascii=False)
        if "арт-директор" in system:
            return '{"score": 9, "verdict": "красиво", "fixes": []}'
        return "ok"

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing", "vision"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win", ["unity"])
    tid = s.tasks.create("игра в юнити", kind="unity", chat_id=OWNER)
    s.executor.start()

    async def wait(pred, n=600):
        for _ in range(n):
            if pred():
                return True
            await asyncio.sleep(0.05)
        return False

    try:
        assert await wait(lambda: s.tasks.get(tid)["status"] == "waiting")
        approvals.decide(s.tasks, tid, "unity", True)
        s.executor.wake()
        assert await wait(lambda: bool(hub.active()))
        j = hub.lease("azure-win", ["unity"])
        z = tmp_path / "w.zip"
        with zipfile.ZipFile(z, "w") as zf:
            zf.writestr("index.html", WEBGL_PAGE)
            zf.writestr("Build/game.data", "LEVEL-1")
        hub.save_file(j["id"], "azure-win", "webgl.zip", z.read_bytes())
        hub.complete(j["id"], "azure-win", True, {"built": True})
        s.executor.wake()
        assert await wait(lambda: s.tasks.get(tid)["status"] in ("completed", "failed"))
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    cp = t["checkpoint"]
    assert "FPS" in cp["webgl_playtest"] and "Canvas: есть" in cp["webgl_playtest"], cp["webgl_playtest"]
    assert "LEVEL-1" in cp["webgl_playtest"] or "Ошибки JS: 0" in cp["webgl_playtest"]
    assert Path(cp["screenshot"]).exists() and cp["build_review"]["score"] == 9


DRAWING = ('<html><body style="margin:0"><svg width="400" height="300"><rect width="400" height="300" '
           'fill="#123456"/><circle cx="200" cy="150" r="80" fill="#ffcc00"/></svg></body></html>')


@pytest.mark.skipif(not __import__("tests.test_studio", fromlist=["CHROME"]).CHROME, reason="needs Chromium")
async def test_gimp_failure_falls_back_to_drawing_on_the_server(make_services, monkeypatch, tmp_path):
    from tests.test_studio import CHROME
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    asked = []

    def responder(messages):
        system = messages[0]["content"]
        asked.append(system[:40])
        if "иллюстратор" in system:
            return json.dumps({"title": "Солнце", "about": "солнце в ночи", "width": 400, "height": 300,
                               "html": DRAWING})
        return json.dumps({"title": "Солнце", "about": "a", "script": "import os  # gimp 3 script here"})

    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=responder))
    s.executor.min_defer_s = 0.1
    hub = s.workers
    hub.heartbeat("azure-win", ["shell", "gimp"])
    tid = s.tasks.create("нарисуй солнце", kind="image", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(10)
        approvals.decide(s.tasks, tid, "script", True)
        s.executor.wake()
        for _ in range(3):  # GIMP fails every round (as with a model that does not know the GIMP 3 API)
            for _ in range(200):
                j = hub.lease("azure-win", ["gimp"])
                if j:
                    break
                await asyncio.sleep(0.05)
            assert j, "no GIMP job"
            hub.complete(j["id"], "azure-win", False, {"errors": ["AttributeError: 'Buffer' has no get_format"]})
            s.executor.wake()
        await s.executor.run_until_idle(30)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "запасным способом" in t["result"] and "get_format" in t["result"]
    shot = Path(t["checkpoint"]["screenshot"])
    assert shot.exists() and shot.read_bytes()[:4] == b"\x89PNG"
    with zipfile.ZipFile(t["checkpoint"]["zip"]) as zf:
        assert {"image.png", "image.html"} <= set(zf.namelist())


@pytest.mark.asyncio
async def test_gimp_legacy_buffer_api_is_repaired_before_worker_job(make_services):
    from app.executor import Deferred

    calls = []
    bad = "import os\nfmt = Buffer.get_format()\n" + "# procedural drawing\n" * 5
    good = "import os\n# GIMP 3 layer API\n" + "# procedural drawing\n" * 5

    def responder(messages):
        user = messages[-1]["content"]
        calls.append(user)
        script = good if "Ошибки проверки скрипта до запуска" in user else bad
        return json.dumps({"title": "Постер", "about": "тест", "script": script})

    s, fake = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                            FakeLLM(responder=responder))
    s.workers.heartbeat("azure-win", ["shell", "gimp"])
    tid = s.tasks.create("нарисуй постер", kind="image", chat_id=OWNER)
    s.tasks.update_checkpoint(tid, app="gimp", approvals={"script": "yes"})
    task = s.tasks.get(tid)

    with pytest.raises(Deferred):
        await s.remote.handle_script(task)
    jobs = s.workers.active()
    assert len(jobs) == 1
    job = s.workers.get(jobs[0]["id"])
    assert job["payload"]["script"] == good
    assert "get_format" not in job["payload"]["script"]
    assert len(calls) == 2 and "Buffer.get_format" in calls[1]
    assert s.tasks.get(tid)["checkpoint"]["round"] == 1

    leased = s.workers.lease("azure-win", ["gimp"])
    assert leased["id"] == job["id"]
    s.workers.complete(job["id"], "azure-win", True, {"done": True, "outputs": ["image.png"]})
    result = await s.remote.handle_script(s.tasks.get(tid))
    assert "готово" in result and "image.png" in result
    assert s.tasks.get(tid)["checkpoint"]["zip"] is None


def test_gimp_script_error_includes_api_version_and_license():
    error = gimp_script_error("fmt = Buffer.get_format()", "gimp")

    assert error is not None
    assert "GIMP 3 API" in error
    assert "GPL-3.0-or-later" in error
    assert "Buffer.get_format()" in error


@pytest.mark.skipif(not __import__("tests.test_studio", fromlist=["CHROME"]).CHROME, reason="needs Chromium")
async def test_image_without_any_windows_machine_is_drawn_right_away(make_services, monkeypatch):
    from tests.test_studio import CHROME
    monkeypatch.setenv("CHROMIUM_PATH", CHROME)
    s, _ = make_services([spec("p", "p", quality=8, comps=("coding", "reasoning", "writing"))],
                         FakeLLM(responder=lambda m: json.dumps({"title": "Логотип", "about": "a", "html": DRAWING,
                                                                 "transparent": True, "width": 99999})))
    s.remote.vm = None
    tid = s.tasks.create("нарисуй логотип", kind="image", chat_id=OWNER)
    s.executor.start()
    try:
        await s.executor.run_until_idle(20)
    finally:
        await s.executor.stop()
    t = s.tasks.get(tid)
    assert t["status"] == "completed", t["error"]
    assert "2048×720" in t["result"] and not s.workers.active()


@pytest.mark.asyncio
async def test_agent_follows_the_core_to_a_new_server_and_updates_itself(make_services, tmp_path):
    """Moving the core (AWS → Oracle A1) needs no work on the workers: the old address says where the core
    lives now, the agent moves there, saves the address and replaces itself with the core's newer version."""
    import re as _re

    from app.worker_api import serve
    s, _ = make_services([spec("p", "p")])
    old_port, new_port = _free_port(), _free_port()
    new_url = f"http://127.0.0.1:{new_port}"
    old = await serve(s.workers, "tok-123", old_port, core_url=new_url)
    new = await serve(s.workers, "tok-123", new_port, core_url=new_url)
    me = tmp_path / "agent.py"  # an older agent, as installed on the Windows machine before the move
    me.write_text(_re.sub(r'^VERSION = "\d+"', 'VERSION = "4"', (ROOT / "worker/agent.py").read_text(), flags=_re.M))
    env = tmp_path / "w.env"
    env.write_text(f"# worker\nCORE_URL=http://127.0.0.1:{old_port}\nWORKER_TOKEN=tok-123\nWORKER_NAME=mover\n"
                   f"WORK_DIR={tmp_path / 'work'}\n")
    proc = await asyncio.create_subprocess_exec(sys.executable, str(me), "--env", str(env),
                                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        for _ in range(300):
            if new_url in env.read_text() and 'VERSION = "4"' not in me.read_text():
                break
            await asyncio.sleep(0.1)
        text = env.read_text()
        assert f"CORE_URL={new_url}" in text and "WORKER_TOKEN=tok-123" in text and "# worker" in text
        assert worker_agent.VERSION in me.read_text() and 'VERSION = "4"' not in me.read_text()
        for _ in range(100):  # the restarted (new) agent keeps working against the new address
            w = s.workers.list()
            if w and w[0]["info"].get("version") == worker_agent.VERSION:
                break
            await asyncio.sleep(0.1)
        assert s.workers.list()[0]["info"]["version"] == worker_agent.VERSION
    finally:
        proc.kill()
        await proc.wait()
        await old.cleanup()
        await new.cleanup()


def test_agent_refuses_a_broken_update(tmp_path):
    class FakeCore:
        hint_agent = "99"

        def fetch_agent(self):
            return b"def broken(:\n"
    me = tmp_path / "agent.py"
    me.write_text("old")
    assert worker_agent.self_update(FakeCore(), me) is False and me.read_text() == "old"
    assert worker_agent.self_update(FakeCore(), me) is False  # waits before trying again
    worker_agent._update_failed_at = 0.0
    worker_agent.set_env_value(str(tmp_path / "w.env"), "CORE_URL", "http://x:1")
    assert (tmp_path / "w.env").read_text() == "CORE_URL=http://x:1\n"


def test_old_windows_agents_get_one_update_job(db, tmp_path):
    from app.workers import agent_update_job
    hub = WorkerHub(db, tmp_path / "w")
    win = {"os": "Windows-10-10.0.20348-SP0", "version": "4"}
    hub.heartbeat("azure-win", ["shell", "unity"], win)
    jid = agent_update_job(hub, "azure-win", ["shell", "unity"], win, "5")
    assert jid and agent_update_job(hub, "azure-win", ["shell"], win, "5") == jid  # once
    job = hub.get(jid)
    assert "C:\\wayne-worker" in job["payload"]["cmd"] and 'VERSION = "5"' in job["payload"]["cmd"]
    assert agent_update_job(hub, "azure-win-desktop", ["desktop"], win, "5") is None   # shares the file
    assert agent_update_job(hub, "kaggle", ["gpu"], {"os": "Linux", "version": "4"}, "5") is None
    assert agent_update_job(hub, "azure-win", ["shell"], {**win, "version": "5"}, "5") is None
    assert hub.lease("azure-win", ["shell"])["id"] == jid
    # the owner's laptop: even with "off" only the update of the worker program itself reaches it
    lap = {"os": "Windows-11", "version": "4", "personal": True}
    hub.heartbeat("laptop", ["shell"], lap)
    hub.set_policy("laptop", "off")
    hub.enqueue(7, "shell", {"cmd": "work"}, "owner-work")
    lj = agent_update_job(hub, "laptop", ["shell"], lap, "5")
    assert "bruce-laptop" in hub.get(lj)["payload"]["cmd"]
    assert hub.lease("laptop", ["shell"])["id"] == lj
    assert hub.lease("laptop", ["shell"]) is None  # the owner's work still waits for permission
